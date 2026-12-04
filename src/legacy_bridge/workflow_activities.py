from __future__ import annotations

import asyncio
import copy
import json
import math
from dataclasses import dataclass
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from .documents.pipeline import DocumentValidationError
from .models import BridgeEvent
from .observability import DOCUMENT_LATENCY


@dataclass(slots=True)
class ActivityResult:
    status_code: int | None = None
    excerpt: str = ""
    detail: str = ""
    awaiting_approval: bool = False


def _path_value(values: dict[str, Any], path: str) -> Any:
    value: Any = values
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _safe_payload_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _safe_payload_value(item) for key, item in value.items()
            if not _forbidden_key(key)
        }
    if isinstance(value, list):
        return [_safe_payload_value(item) for item in value]
    return value


def _forbidden_key(key: Any) -> bool:
    normalized = str(key).casefold()
    return normalized in {
        "content", "content_base64", "document_bytes", "password", "token", "secret",
        "access_token", "refresh_token", "client_secret", "api_key", "apikey", "authorization",
    } or normalized.endswith(("_password", "_secret", "_token"))


class DecisionRejectedError(ValueError):
    def __init__(self, detail: str, *, status_code: int, excerpt: str = ""):
        super().__init__(detail)
        self.response_status = status_code
        self.response_excerpt = excerpt


def _path_parts(path: str) -> list[str]:
    return path.split(".")


def _coerce_output(value: Any, *, data_type: str, source: str) -> Any:
    if value is None:
        raise ValueError(f"Required action output is missing: {source}")
    if isinstance(value, bool) and data_type != "boolean":
        raise ValueError(f"Action output {source} must be {data_type}")
    if data_type == "string":
        if not isinstance(value, str):
            raise ValueError(f"Action output {source} must be a string")
        return value
    if data_type == "number":
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"Action output {source} must be a finite number")
        return value
    if data_type == "integer":
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Action output {source} must be a finite integer")
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int):
            raise ValueError(f"Action output {source} must be an integer")
        return value
    if data_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"Action output {source} must be a boolean")
        return value
    if data_type == "date":
        if not isinstance(value, str):
            raise ValueError(f"Action output {source} must be an ISO date")
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ValueError(f"Action output {source} must be an ISO date") from exc
    if data_type == "datetime":
        if not isinstance(value, str):
            raise ValueError(f"Action output {source} must be an ISO datetime")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Action output {source} must be an ISO datetime") from exc
        if parsed.tzinfo is None:
            raise ValueError(f"Action output {source} must include a timezone")
        return parsed.isoformat()
    if data_type == "object" and not isinstance(value, dict):
        raise ValueError(f"Action output {source} must be an object")
    if data_type == "array" and not isinstance(value, list):
        raise ValueError(f"Action output {source} must be an array")
    return value


def _assign_path(context: dict[str, Any], path: str, value: Any) -> None:
    parts = _path_parts(path)
    current = context
    for part in parts[:-1]:
        child = current.get(part)
        if child is None:
            child = {}
            current[part] = child
        if not isinstance(child, dict):
            raise ValueError(f"Action output target crosses a non-object value: {path}")
        current = child
    current[parts[-1]] = value


class WorkflowActivityMixin:
    """Durable document and rules activities; clinical rules stay in the external service."""

    def _apply_action_outputs(self, run, step, values: dict[str, Any]) -> None:
        # Validate and serialize every value before mutating the durable event context.
        mapped: list[tuple[str, Any]] = []
        for output in step.outputs:
            value = _path_value(values, output.source)
            if value is None and not output.required:
                continue
            value = _coerce_output(value, data_type=output.data_type, source=output.source)
            if output.data_type in {"number", "integer"}:
                if output.minimum is not None and value < output.minimum:
                    raise ValueError(f"Action output {output.source} is below the allowed minimum")
                if output.maximum is not None and value > output.maximum:
                    raise ValueError(f"Action output {output.source} exceeds the allowed maximum")
            value = _safe_payload_value(value)
            if len(json.dumps(value, default=str, ensure_ascii=False).encode("utf-8")) > 100_000:
                raise ValueError(f"Action output {output.source} exceeds the durable value limit")
            mapped.append((output.target, value))
        next_context = copy.deepcopy(run.event_context)
        next_context.setdefault("payload", {})
        for target, value in mapped:
            _assign_path(next_context, target, value)
        run.event_context = next_context

    async def _analyze_document_activity(self, run, step) -> ActivityResult:
        worker = getattr(self.runtime, "document_worker", None)
        if worker is None:
            raise ValueError("Inline document analysis requires the documents runtime in the actions workload")
        context = run.event_context
        payload = dict(context.get("payload") or {})
        event = BridgeEvent(
            event_id=run.event_id,
            event_type=run.event_type,
            origin=str(context.get("origin") or "custom_app"),
            source_record_id=str(context.get("source_record_id") or run.run_id),
            source_version=str(context.get("source_version") or run.rule_version),
            correlation_id=str(context.get("correlation_id") or run.run_id),
            payload=payload,
        )
        try:
            schema, profile = await self.resolve_document_policy(event)
        except ValueError as exc:
            raise DocumentValidationError(str(exc)) from exc

        async def execute():
            located_id, located_path = await worker.fetcher.locate(event)
            try:
                reference, repository_path = worker.repository.put_file(located_path)
            except (OSError, ValueError) as exc:
                raise DocumentValidationError(str(exc)) from exc
            return await worker.pipeline.analyze(
                located_id, repository_path, schema=schema, profile=profile,
                client_id=str(payload.get("client_id") or run.client_id or ""),
                document_type=str(payload.get("document_type") or ""),
            )

        slot = await worker._client_slot(str(payload.get("client_id") or run.client_id or event.origin))
        async with worker.worker_slots, slot:
            with DOCUMENT_LATENCY.labels("action_pipeline").time():
                result, result_path = await asyncio.wait_for(
                    execute(), timeout=worker.config.job_timeout_seconds,
                )
        if result.review_required:
            review = await self.register_document_review(
                trigger=SimpleNamespace(result_event_type="action.document.approved"),
                event=event, result=result, result_path=result_path,
            )
            raise ValueError(
                f"Document extraction requires human review ({review.review_id}); "
                "the rules service and subsequent RPA steps were not called"
            )
        self._apply_action_outputs(run, step, {
            "fields": result.fields,
            "document_id": result.document_id,
            "document_ref": result.document_ref,
            "sha256": result.sha256,
            "confidence": result.confidence,
            "schema_id": result.schema_id,
            "schema_version": result.schema_version,
            "profile_id": result.profile_id,
            "profile_version": result.profile_version,
            "page_count": result.page_count,
            "engines": result.engines,
        })
        return ActivityResult(detail=(
            f"Document {result.document_id} analyzed with {','.join(result.engines)}; "
            f"{len(step.outputs)} governed output(s) mapped"
        ))

    def _decision_service_response(self, run, step, state, response, excerpt: str) -> ActivityResult:
        try:
            values = response.json()
        except Exception as exc:
            raise ValueError("Decision service must return a JSON object") from exc
        if not isinstance(values, dict):
            raise ValueError("Decision service must return a JSON object")
        decision = _path_value(values, step.decision_path)
        if not isinstance(decision, str) or not decision:
            raise ValueError(f"Decision service response is missing string outcome {step.decision_path}")
        if decision in step.review_decisions and not state.approved_by:
            return ActivityResult(
                status_code=response.status_code, excerpt=excerpt,
                detail=f"Decision '{decision}' requires approval before governed outputs and RPA continue",
                awaiting_approval=True,
            )
        if decision not in step.allowed_decisions and decision not in step.review_decisions:
            raise DecisionRejectedError(
                f"Decision service outcome '{decision}' is not allowed; subsequent RPA steps were stopped",
                status_code=response.status_code, excerpt=excerpt,
            )
        self._apply_action_outputs(run, step, values)
        return ActivityResult(
            status_code=response.status_code, excerpt=excerpt,
            detail=f"Decision '{decision}' accepted; {len(step.outputs)} governed output(s) mapped",
        )
