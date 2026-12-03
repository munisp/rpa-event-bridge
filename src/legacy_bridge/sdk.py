from __future__ import annotations

import base64
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import httpx


class BridgeAPIError(RuntimeError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(f"Bridge API returned HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _event_body(
    source: str,
    event_type: str,
    record_id: str,
    version: str,
    payload: dict[str, Any],
    event_id: str | None,
    correlation_id: str | None,
    occurred_at: datetime | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "source": source, "event_type": event_type, "record_id": record_id,
        "version": version, "payload": payload,
    }
    if event_id:
        body["event_id"] = event_id
    if correlation_id:
        body["correlation_id"] = correlation_id
    if occurred_at:
        body["occurred_at"] = occurred_at.isoformat()
    return body


def _count_params(
    platform: str | None, route: str | None, transition: str | None,
    event_type: str | None, occurred_after: datetime | None,
    occurred_before: datetime | None,
) -> dict[str, str]:
    values = {
        "platform": platform, "route": route, "transition": transition,
        "event_type": event_type,
        "occurred_after": occurred_after.isoformat() if occurred_after else None,
        "occurred_before": occurred_before.isoformat() if occurred_before else None,
    }
    return {key: value for key, value in values.items() if value is not None}


def _document_body(
    record_id: str, *, path: str | Path | None = None, document_ref: str = "",
    source: str = "custom_app", event_type: str = "document.uploaded", version: str = "1",
    document_id: str = "", client_id: str = "", document_type: str = "",
    schema_id: str = "", schema_version: int | None = None,
    profile_id: str = "", profile_version: int | None = None,
    event_id: str = "", correlation_id: str = "",
) -> dict[str, Any]:
    if bool(path) == bool(document_ref):
        raise ValueError("Supply exactly one document path or document reference")
    return {
        "record_id": record_id, "source": source, "event_type": event_type,
        "version": version, "document_id": document_id or (Path(path).stem if path else ""),
        "document_ref": document_ref,
        "content_base64": base64.b64encode(Path(path).read_bytes()).decode("ascii") if path else "",
        "client_id": client_id, "document_type": document_type,
        "schema_id": schema_id, "schema_version": schema_version,
        "profile_id": profile_id, "profile_version": profile_version,
        "event_id": event_id, "correlation_id": correlation_id,
    }


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except (ValueError, AttributeError):
        return response.text


class LegacyBridgeClient:
    """Synchronous Python SDK; suitable for services and OpenIAP Python agents."""

    def __init__(
        self, base_url: str, api_key: str = "", timeout: float = 30.0,
        *, bearer_token: str = "", csrf_token: str = "",
    ):
        headers = {"X-API-Key": api_key} if api_key else {}
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token
        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, headers=headers)

    def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        response = self.client.request(method, path, **kwargs)
        if response.is_error:
            raise BridgeAPIError(response.status_code, _detail(response))
        return response.json()

    def _content(self, path: str, **params: Any) -> bytes:
        response = self.client.get(path, params=params)
        if response.is_error:
            raise BridgeAPIError(response.status_code, _detail(response))
        return response.content

    def capabilities(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/capabilities")

    def preview_setup(self, config: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/v1/setup/preview", json={"config": config})

    def list_platforms(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/platforms")

    def platform_circuit(self, platform: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/platforms/{platform}/circuit")

    def reset_platform_circuit(self, platform: str, *, actor: str = "") -> dict[str, Any]:
        return self._request(
            "POST", f"/api/v1/platforms/{platform}/circuit/reset", json={"actor": actor},
        )

    def list_routes(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/routes")

    def publish_event(
        self, source: str, event_type: str, record_id: str, version: str,
        payload: dict[str, Any], *, event_id: str | None = None,
        correlation_id: str | None = None, occurred_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request(
            "POST", "/api/v1/events", headers=headers,
            json=_event_body(source, event_type, record_id, version, payload, event_id, correlation_id, occurred_at),
        )

    def event_status(self, event_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/events/{event_id}")

    def event_counts(
        self, *, platform: str | None = None, route: str | None = None,
        transition: str | None = None, event_type: str | None = None,
        occurred_after: datetime | None = None, occurred_before: datetime | None = None,
    ) -> dict[str, Any]:
        return self._request("GET", "/api/v1/event-counts", params=_count_params(
            platform, route, transition, event_type, occurred_after, occurred_before,
        ))

    def list_dead_letters(self, *, route: str | None = None, limit: int = 100) -> dict[str, Any]:
        return self._request("GET", "/api/v1/dead-letters", params={"route": route, "limit": limit})

    def replay_dead_letter(self, route: str, event_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/dead-letters/{route}/{event_id}/replay")

    def replay_dead_letters(
        self, *, route: str | None = None, limit: int = 100,
        rate_per_second: float = 10, actor: str = "",
    ) -> dict[str, Any]:
        return self._request("POST", "/api/v1/dead-letters/replay", json={
            "route": route, "limit": limit, "rate_per_second": rate_per_second, "actor": actor,
        })

    def claim_openrpa_job(
        self, robot_id: str, target_system: str, lease_seconds: int = 180
    ) -> dict[str, Any]:
        return self._request("POST", "/api/v1/openrpa/jobs/claim", json={
            "robot_id": robot_id, "target_system": target_system, "lease_seconds": lease_seconds,
        })

    def complete_openrpa_job(
        self, job_id: str, robot_id: str, status: str, *,
        target_record_id: str | None = None, target_version: str | None = None,
        receipt: dict[str, Any] | None = None, error: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "robot_id": robot_id, "status": status, "receipt": receipt or {}, "error": error,
        }
        if target_record_id:
            body["target_record_id"] = target_record_id
        if target_version:
            body["target_version"] = target_version
        return self._request("POST", f"/api/v1/openrpa/jobs/{job_id}/complete", json=body)

    def list_workflows(
        self, *, platform: str | None = None, name: str | None = None,
    ) -> dict[str, Any]:
        params = {key: value for key, value in {"platform": platform, "name": name}.items() if value}
        return self._request("GET", "/api/v1/workflows", params=params)

    def start_workflow_recording(
        self, platform: str, name: str, created_by: str,
        required_successful_replays: int = 2, **target_identifiers: Any,
    ) -> dict[str, Any]:
        return self._request("POST", "/api/v1/workflow-recordings", json={
            "platform": platform, "name": name, "created_by": created_by,
            "required_successful_replays": required_successful_replays, **target_identifiers,
        })

    def get_workflow_recording(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/workflow-recordings/{session_id}")

    def add_workflow_step(
        self, session_id: str, step: dict[str, Any], *, verification: bool = False,
        sensitive_env: str | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflow-recordings/{session_id}/steps", json={
            "step": step, "verification": verification, "sensitive_env": sensitive_env,
        })

    def complete_workflow_recording(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflow-recordings/{session_id}/complete")

    def import_playwright_workflow(
        self, platform: str, name: str, source: str, created_by: str,
        required_successful_replays: int = 2,
        sensitive_fields: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", "/api/v1/workflows/import/playwright", json={
            "platform": platform, "name": name, "source": source, "created_by": created_by,
            "required_successful_replays": required_successful_replays,
            "sensitive_fields": sensitive_fields or {},
        })

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/workflows/{workflow_id}")

    def record_workflow_replay(
        self, workflow_id: str, successful: bool, detail: str = "",
    ) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{workflow_id}/replay-evidence", json={
            "successful": successful, "detail": detail,
        })

    def replay_workflow(
        self, workflow_id: str, event: dict[str, Any], mapped_record_id: str | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{workflow_id}/replay", json={
            "event": event, "mapped_record_id": mapped_record_id,
        })

    def approve_workflow(self, workflow_id: str, actor: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{workflow_id}/approve", json={"actor": actor})

    def canary_workflow(self, workflow_id: str, actor: str = "") -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{workflow_id}/canary", json={"actor": actor})

    def activate_workflow(self, workflow_id: str, actor: str = "") -> dict[str, Any]:
        return self._request("POST", f"/api/v1/workflows/{workflow_id}/activate", json={"actor": actor})

    def rollback_workflow(self, platform: str, name: str, actor: str = "") -> dict[str, Any]:
        return self._request(
            "POST", f"/api/v1/workflows/rollback/{platform}/{name}", json={"actor": actor},
        )

    def start_rollout(
        self, workflow_id: str, actor: str, *, canary_wait_seconds: int = 900,
        approval_timeout_seconds: int = 604800,
    ) -> dict[str, Any]:
        return self._request("POST", "/api/v1/orchestrations/rollouts", json={
            "workflow_id": workflow_id, "actor": actor,
            "canary_wait_seconds": canary_wait_seconds,
            "approval_timeout_seconds": approval_timeout_seconds,
        })

    def rollout_status(self, workflow_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/orchestrations/rollouts/{workflow_id}")

    def control_get(self, path: str, **params: Any) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/control/{path.lstrip('/')}", params=params)

    def control_post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/control/{path.lstrip('/')}", json=body or {})

    def run_preflight(self, platforms: list[str] | None = None, online: bool = False) -> dict[str, Any]:
        return self.control_post("preflights", {"platforms": platforms or [], "online": online})

    def preview_mapping(self, payload: dict[str, Any], mappings: list[dict[str, Any]]) -> dict[str, Any]:
        return self.control_post("routes/preview", {"payload": payload, "mappings": mappings})

    def list_human_tasks(self, status: str | None = None) -> dict[str, Any]:
        return self.control_get("tasks", status=status)

    def update_human_task(self, task_id: str, action: str, *, resolution: str = "", actor: str = "") -> dict[str, Any]:
        return self.control_post(f"tasks/{task_id}", {"action": action, "resolution": resolution, "actor": actor})

    def save_notification_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("notifications/rules", rule)

    def register_connector(self, manifest: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("connectors", manifest)

    def save_template(self, template: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("templates", template)

    def run_reconciliation(self, route: str, *, limit: int = 100, actor: str = "") -> dict[str, Any]:
        return self.control_post("reconciliation/runs", {"route": route, "limit": limit, "actor": actor})

    def resolve_reconciliation(self, finding_id: str, decision: str, *, merged: dict[str, Any] | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"reconciliation/findings/{finding_id}", {"decision": decision, "merged": merged, "actor": actor})

    def register_browser_session(self, session: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("sessions", session)

    def transition_browser_session(self, session_id: str, state: str, *, detail: str = "", actor: str = "") -> dict[str, Any]:
        return self.control_post(f"sessions/{session_id}", {"state": state, "detail": detail, "actor": actor})

    def create_change(self, title: str, environment: str, configuration: dict[str, Any], *, actor: str = "") -> dict[str, Any]:
        return self.control_post("changes", {"title": title, "environment": environment, "configuration": configuration, "actor": actor})

    def approve_change(self, change_id: str) -> dict[str, Any]:
        return self.control_post(f"changes/{change_id}/approve")

    def activate_change(self, change_id: str) -> dict[str, Any]:
        return self.control_post(f"changes/{change_id}/activate")

    def submit_document(self, path: str | Path, record_id: str, **options: Any) -> dict[str, Any]:
        return self.control_post("documents/intake", _document_body(record_id, path=path, **options))

    def submit_document_reference(self, document_ref: str, record_id: str, **options: Any) -> dict[str, Any]:
        return self.control_post("documents/intake", _document_body(record_id, document_ref=document_ref, **options))

    def list_document_reviews(self) -> dict[str, Any]:
        return self.control_get("documents")

    def list_document_jobs(self, *, status: str | None = None, limit: int = 500) -> dict[str, Any]:
        return self.control_get("documents/jobs", status=status, limit=limit)

    def get_document_job(self, job_id: str) -> dict[str, Any]:
        return self.control_get(f"documents/jobs/{job_id}")

    def list_document_schemas(self) -> dict[str, Any]:
        return self.control_get("documents/schemas")

    def create_document_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("documents/schemas", schema)

    def activate_document_schema(self, schema_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/schemas/{schema_id}/activate", {"version": version, "actor": actor})

    def list_document_profiles(self) -> dict[str, Any]:
        return self.control_get("documents/profiles")

    def create_document_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("documents/profiles", profile)

    def activate_document_profile(self, profile_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/profiles/{profile_id}/activate", {"version": version, "actor": actor})

    def document_content(self, review_id: str, *, preview: bool = False) -> bytes:
        return self._content(f"/api/v1/control/documents/{review_id}/content", preview=preview)

    def correct_document(self, review_id: str, fields: dict[str, Any], *, aliases: dict[str, list[str]] | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/{review_id}/correct", {"fields": fields, "aliases": aliases or {}, "actor": actor})

    def approve_document(self, review_id: str, *, publish: bool = True, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/{review_id}/approve", {"publish": publish, "actor": actor})

    def reject_document(self, review_id: str, resolution: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/{review_id}/reject", {"resolution": resolution, "actor": actor})

    def create_training_sample(self, path: str | Path, *, client_id: str, document_type: str, schema_id: str, profile_id: str, schema_version: int | None = None, profile_version: int | None = None, split: str = "training") -> dict[str, Any]:
        source = Path(path)
        return self.control_post("documents/training/samples", {
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
            "filename": source.name, "client_id": client_id, "document_type": document_type,
            "schema_id": schema_id, "schema_version": schema_version,
            "profile_id": profile_id, "profile_version": profile_version, "split": split,
        })

    def list_training_samples(self) -> dict[str, Any]:
        return self.control_get("documents/training/samples")

    def training_content(self, sample_id: str) -> bytes:
        return self._content(f"/api/v1/control/documents/training/samples/{sample_id}/content")

    def annotate_training_sample(self, sample_id: str, expected_fields: dict[str, Any], *, accepted_aliases: dict[str, list[str]] | None = None, rejected_aliases: dict[str, list[str]] | None = None, absent_fields: list[str] | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/training/samples/{sample_id}/annotate", {
            "expected_fields": expected_fields, "accepted_aliases": accepted_aliases or {},
            "rejected_aliases": rejected_aliases or {}, "absent_fields": absent_fields or [], "actor": actor,
        })

    def build_training_revision(self, sample_id: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"documents/training/samples/{sample_id}/revision", {"actor": actor})

    def evaluate_training_policy(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("documents/training/evaluations", evaluation)

    def list_document_evaluations(self) -> dict[str, Any]:
        return self.control_get("documents/training/evaluations")

    def save_action_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("actions/rules", rule)

    def list_action_rules(self) -> dict[str, Any]:
        return self.control_get("actions/rules")

    def activate_action_rule(self, rule_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"actions/rules/{rule_id}/activate", {"version": version, "actor": actor})

    def preview_actions(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("actions/preview", {"event_type": event_type, "payload": payload})

    def list_action_runs(self, *, status: str | None = None) -> dict[str, Any]:
        return self.control_get("actions/runs", status=status)

    def get_action_run(self, run_id: str) -> dict[str, Any]:
        return self.control_get(f"actions/runs/{run_id}")

    def dispatch_actions(self) -> dict[str, Any]:
        return self.control_post("actions/dispatch")

    def approve_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"actions/runs/{run_id}/approve", {"actor": actor})

    def replay_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"actions/runs/{run_id}/replay", {"actor": actor})

    def cancel_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"actions/runs/{run_id}/cancel", {"actor": actor})

    def suggest_selector(self, suggestion: dict[str, Any]) -> dict[str, Any]:
        return self.control_post("selectors", suggestion)

    def resolve_selector(self, suggestion_id: str, decision: str, *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"selectors/{suggestion_id}", {"decision": decision, "actor": actor})

    def debug_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self.control_get(f"workflows/{workflow_id}/debug")

    def revise_workflow(self, workflow_id: str, steps: list[dict[str, Any]], verify: list[dict[str, Any]], *, actor: str = "") -> dict[str, Any]:
        return self.control_post(f"workflows/{workflow_id}/revisions", {"steps": steps, "verify": verify, "actor": actor})

    def stream_live_events(self, after: int = 0) -> Iterator[str]:
        with self.client.stream("GET", f"/api/v1/control/events/stream?after={after}") as response:
            if response.is_error:
                raise BridgeAPIError(response.status_code, _detail(response))
            yield from response.iter_lines()

    claim_robot_job = claim_openrpa_job
    complete_robot_job = complete_openrpa_job

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> LegacyBridgeClient:
        return self

    def __exit__(self, *args) -> None:
        self.close()


class AsyncLegacyBridgeClient:
    """Async Python SDK with the same API surface as LegacyBridgeClient."""

    def __init__(
        self, base_url: str, api_key: str = "", timeout: float = 30.0,
        *, bearer_token: str = "", csrf_token: str = "",
    ):
        headers = {"X-API-Key": api_key} if api_key else {}
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout, headers=headers)

    async def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        response = await self.client.request(method, path, **kwargs)
        if response.is_error:
            raise BridgeAPIError(response.status_code, _detail(response))
        return response.json()

    async def _content(self, path: str, **params: Any) -> bytes:
        response = await self.client.get(path, params=params)
        if response.is_error:
            raise BridgeAPIError(response.status_code, _detail(response))
        return response.content

    async def capabilities(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/capabilities")

    async def preview_setup(self, config: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/setup/preview", json={"config": config})

    async def list_platforms(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/platforms")

    async def platform_circuit(self, platform: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/platforms/{platform}/circuit")

    async def reset_platform_circuit(self, platform: str, *, actor: str = "") -> dict[str, Any]:
        return await self._request(
            "POST", f"/api/v1/platforms/{platform}/circuit/reset", json={"actor": actor},
        )

    async def list_routes(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/routes")

    async def publish_event(
        self, source: str, event_type: str, record_id: str, version: str,
        payload: dict[str, Any], *, event_id: str | None = None,
        correlation_id: str | None = None, occurred_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return await self._request(
            "POST", "/api/v1/events", headers=headers,
            json=_event_body(source, event_type, record_id, version, payload, event_id, correlation_id, occurred_at),
        )

    async def event_status(self, event_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/events/{event_id}")

    async def event_counts(
        self, *, platform: str | None = None, route: str | None = None,
        transition: str | None = None, event_type: str | None = None,
        occurred_after: datetime | None = None, occurred_before: datetime | None = None,
    ) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/event-counts", params=_count_params(
            platform, route, transition, event_type, occurred_after, occurred_before,
        ))

    async def list_dead_letters(self, *, route: str | None = None, limit: int = 100) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/dead-letters", params={"route": route, "limit": limit})

    async def replay_dead_letter(self, route: str, event_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/dead-letters/{route}/{event_id}/replay")

    async def replay_dead_letters(
        self, *, route: str | None = None, limit: int = 100,
        rate_per_second: float = 10, actor: str = "",
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/dead-letters/replay", json={
            "route": route, "limit": limit, "rate_per_second": rate_per_second, "actor": actor,
        })

    async def claim_openrpa_job(
        self, robot_id: str, target_system: str, lease_seconds: int = 180
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/openrpa/jobs/claim", json={
            "robot_id": robot_id, "target_system": target_system, "lease_seconds": lease_seconds,
        })

    async def complete_openrpa_job(
        self, job_id: str, robot_id: str, status: str, *,
        target_record_id: str | None = None, target_version: str | None = None,
        receipt: dict[str, Any] | None = None, error: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "robot_id": robot_id, "status": status, "receipt": receipt or {}, "error": error,
        }
        if target_record_id:
            body["target_record_id"] = target_record_id
        if target_version:
            body["target_version"] = target_version
        return await self._request("POST", f"/api/v1/openrpa/jobs/{job_id}/complete", json=body)

    async def list_workflows(
        self, *, platform: str | None = None, name: str | None = None,
    ) -> dict[str, Any]:
        params = {key: value for key, value in {"platform": platform, "name": name}.items() if value}
        return await self._request("GET", "/api/v1/workflows", params=params)

    async def start_workflow_recording(
        self, platform: str, name: str, created_by: str,
        required_successful_replays: int = 2, **target_identifiers: Any,
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/workflow-recordings", json={
            "platform": platform, "name": name, "created_by": created_by,
            "required_successful_replays": required_successful_replays, **target_identifiers,
        })

    async def get_workflow_recording(self, session_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/workflow-recordings/{session_id}")

    async def add_workflow_step(
        self, session_id: str, step: dict[str, Any], *, verification: bool = False,
        sensitive_env: str | None = None,
    ) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflow-recordings/{session_id}/steps", json={
            "step": step, "verification": verification, "sensitive_env": sensitive_env,
        })

    async def complete_workflow_recording(self, session_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflow-recordings/{session_id}/complete")

    async def import_playwright_workflow(
        self, platform: str, name: str, source: str, created_by: str,
        required_successful_replays: int = 2,
        sensitive_fields: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/workflows/import/playwright", json={
            "platform": platform, "name": name, "source": source, "created_by": created_by,
            "required_successful_replays": required_successful_replays,
            "sensitive_fields": sensitive_fields or {},
        })

    async def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/workflows/{workflow_id}")

    async def record_workflow_replay(
        self, workflow_id: str, successful: bool, detail: str = "",
    ) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflows/{workflow_id}/replay-evidence", json={
            "successful": successful, "detail": detail,
        })

    async def replay_workflow(
        self, workflow_id: str, event: dict[str, Any], mapped_record_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflows/{workflow_id}/replay", json={
            "event": event, "mapped_record_id": mapped_record_id,
        })

    async def approve_workflow(self, workflow_id: str, actor: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflows/{workflow_id}/approve", json={"actor": actor})

    async def canary_workflow(self, workflow_id: str, actor: str = "") -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflows/{workflow_id}/canary", json={"actor": actor})

    async def activate_workflow(self, workflow_id: str, actor: str = "") -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/workflows/{workflow_id}/activate", json={"actor": actor})

    async def rollback_workflow(self, platform: str, name: str, actor: str = "") -> dict[str, Any]:
        return await self._request(
            "POST", f"/api/v1/workflows/rollback/{platform}/{name}", json={"actor": actor},
        )

    async def start_rollout(
        self, workflow_id: str, actor: str, *, canary_wait_seconds: int = 900,
        approval_timeout_seconds: int = 604800,
    ) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/orchestrations/rollouts", json={
            "workflow_id": workflow_id, "actor": actor,
            "canary_wait_seconds": canary_wait_seconds,
            "approval_timeout_seconds": approval_timeout_seconds,
        })

    async def rollout_status(self, workflow_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/orchestrations/rollouts/{workflow_id}")

    async def control_get(self, path: str, **params: Any) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/control/{path.lstrip('/')}", params=params)

    async def control_post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/control/{path.lstrip('/')}", json=body or {})

    async def run_preflight(self, platforms: list[str] | None = None, online: bool = False) -> dict[str, Any]:
        return await self.control_post("preflights", {"platforms": platforms or [], "online": online})

    async def preview_mapping(self, payload: dict[str, Any], mappings: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.control_post("routes/preview", {"payload": payload, "mappings": mappings})

    async def list_human_tasks(self, status: str | None = None) -> dict[str, Any]:
        return await self.control_get("tasks", status=status)

    async def update_human_task(self, task_id: str, action: str, *, resolution: str = "", actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"tasks/{task_id}", {"action": action, "resolution": resolution, "actor": actor})

    async def save_notification_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("notifications/rules", rule)

    async def register_connector(self, manifest: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("connectors", manifest)

    async def save_template(self, template: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("templates", template)

    async def run_reconciliation(self, route: str, *, limit: int = 100, actor: str = "") -> dict[str, Any]:
        return await self.control_post("reconciliation/runs", {"route": route, "limit": limit, "actor": actor})

    async def resolve_reconciliation(self, finding_id: str, decision: str, *, merged: dict[str, Any] | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"reconciliation/findings/{finding_id}", {"decision": decision, "merged": merged, "actor": actor})

    async def register_browser_session(self, session: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("sessions", session)

    async def transition_browser_session(self, session_id: str, state: str, *, detail: str = "", actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"sessions/{session_id}", {"state": state, "detail": detail, "actor": actor})

    async def create_change(self, title: str, environment: str, configuration: dict[str, Any], *, actor: str = "") -> dict[str, Any]:
        return await self.control_post("changes", {"title": title, "environment": environment, "configuration": configuration, "actor": actor})

    async def approve_change(self, change_id: str) -> dict[str, Any]:
        return await self.control_post(f"changes/{change_id}/approve")

    async def activate_change(self, change_id: str) -> dict[str, Any]:
        return await self.control_post(f"changes/{change_id}/activate")

    async def submit_document(self, path: str | Path, record_id: str, **options: Any) -> dict[str, Any]:
        return await self.control_post("documents/intake", _document_body(record_id, path=path, **options))

    async def submit_document_reference(self, document_ref: str, record_id: str, **options: Any) -> dict[str, Any]:
        return await self.control_post("documents/intake", _document_body(record_id, document_ref=document_ref, **options))

    async def list_document_reviews(self) -> dict[str, Any]:
        return await self.control_get("documents")

    async def list_document_jobs(self, *, status: str | None = None, limit: int = 500) -> dict[str, Any]:
        return await self.control_get("documents/jobs", status=status, limit=limit)

    async def get_document_job(self, job_id: str) -> dict[str, Any]:
        return await self.control_get(f"documents/jobs/{job_id}")

    async def list_document_schemas(self) -> dict[str, Any]:
        return await self.control_get("documents/schemas")

    async def create_document_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("documents/schemas", schema)

    async def activate_document_schema(self, schema_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/schemas/{schema_id}/activate", {"version": version, "actor": actor})

    async def list_document_profiles(self) -> dict[str, Any]:
        return await self.control_get("documents/profiles")

    async def create_document_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("documents/profiles", profile)

    async def activate_document_profile(self, profile_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/profiles/{profile_id}/activate", {"version": version, "actor": actor})

    async def document_content(self, review_id: str, *, preview: bool = False) -> bytes:
        return await self._content(f"/api/v1/control/documents/{review_id}/content", preview=preview)

    async def correct_document(self, review_id: str, fields: dict[str, Any], *, aliases: dict[str, list[str]] | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/{review_id}/correct", {"fields": fields, "aliases": aliases or {}, "actor": actor})

    async def approve_document(self, review_id: str, *, publish: bool = True, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/{review_id}/approve", {"publish": publish, "actor": actor})

    async def reject_document(self, review_id: str, resolution: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/{review_id}/reject", {"resolution": resolution, "actor": actor})

    async def create_training_sample(self, path: str | Path, *, client_id: str, document_type: str, schema_id: str, profile_id: str, schema_version: int | None = None, profile_version: int | None = None, split: str = "training") -> dict[str, Any]:
        source = Path(path)
        return await self.control_post("documents/training/samples", {
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
            "filename": source.name, "client_id": client_id, "document_type": document_type,
            "schema_id": schema_id, "schema_version": schema_version,
            "profile_id": profile_id, "profile_version": profile_version, "split": split,
        })

    async def list_training_samples(self) -> dict[str, Any]:
        return await self.control_get("documents/training/samples")

    async def training_content(self, sample_id: str) -> bytes:
        return await self._content(f"/api/v1/control/documents/training/samples/{sample_id}/content")

    async def annotate_training_sample(self, sample_id: str, expected_fields: dict[str, Any], *, accepted_aliases: dict[str, list[str]] | None = None, rejected_aliases: dict[str, list[str]] | None = None, absent_fields: list[str] | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/training/samples/{sample_id}/annotate", {
            "expected_fields": expected_fields, "accepted_aliases": accepted_aliases or {},
            "rejected_aliases": rejected_aliases or {}, "absent_fields": absent_fields or [], "actor": actor,
        })

    async def build_training_revision(self, sample_id: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"documents/training/samples/{sample_id}/revision", {"actor": actor})

    async def evaluate_training_policy(self, evaluation: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("documents/training/evaluations", evaluation)

    async def list_document_evaluations(self) -> dict[str, Any]:
        return await self.control_get("documents/training/evaluations")

    async def save_action_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("actions/rules", rule)

    async def list_action_rules(self) -> dict[str, Any]:
        return await self.control_get("actions/rules")

    async def activate_action_rule(self, rule_id: str, *, version: int | None = None, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"actions/rules/{rule_id}/activate", {"version": version, "actor": actor})

    async def preview_actions(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("actions/preview", {"event_type": event_type, "payload": payload})

    async def list_action_runs(self, *, status: str | None = None) -> dict[str, Any]:
        return await self.control_get("actions/runs", status=status)

    async def get_action_run(self, run_id: str) -> dict[str, Any]:
        return await self.control_get(f"actions/runs/{run_id}")

    async def dispatch_actions(self) -> dict[str, Any]:
        return await self.control_post("actions/dispatch")

    async def approve_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"actions/runs/{run_id}/approve", {"actor": actor})

    async def replay_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"actions/runs/{run_id}/replay", {"actor": actor})

    async def cancel_action_run(self, run_id: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"actions/runs/{run_id}/cancel", {"actor": actor})

    async def suggest_selector(self, suggestion: dict[str, Any]) -> dict[str, Any]:
        return await self.control_post("selectors", suggestion)

    async def resolve_selector(self, suggestion_id: str, decision: str, *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"selectors/{suggestion_id}", {"decision": decision, "actor": actor})

    async def debug_workflow(self, workflow_id: str) -> dict[str, Any]:
        return await self.control_get(f"workflows/{workflow_id}/debug")

    async def revise_workflow(self, workflow_id: str, steps: list[dict[str, Any]], verify: list[dict[str, Any]], *, actor: str = "") -> dict[str, Any]:
        return await self.control_post(f"workflows/{workflow_id}/revisions", {"steps": steps, "verify": verify, "actor": actor})

    async def stream_live_events(self, after: int = 0) -> AsyncIterator[str]:
        async with self.client.stream("GET", f"/api/v1/control/events/stream?after={after}") as response:
            if response.is_error:
                raise BridgeAPIError(response.status_code, _detail(response))
            async for line in response.aiter_lines():
                yield line

    claim_robot_job = claim_openrpa_job
    complete_robot_job = complete_openrpa_job

    async def close(self) -> None:
        await self.client.aclose()

    async def __aenter__(self) -> AsyncLegacyBridgeClient:
        return self

    async def __aexit__(self, *args) -> None:
        await self.close()
