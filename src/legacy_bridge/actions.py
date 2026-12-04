from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import logging
import os
import re
import smtplib
import ssl
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlparse

import httpx

from .control_models import (
    ActionAttempt, ActionCondition, ActionRule, ActionRun, ActionStep,
    ActionStepRun, LiveEvent,
)
from .models import BridgeEvent, utc_now
from .workflow_activities import ActivityResult, WorkflowActivityMixin

log = logging.getLogger(__name__)
_FORBIDDEN_PAYLOAD_KEYS = {
    "content", "content_base64", "document_bytes", "password", "token", "secret",
    "access_token", "refresh_token", "client_secret", "api_key", "apikey", "authorization",
}
_SECRET_PATTERN = re.compile(r"(?i)(bearer\s+)[a-z0-9._~+/=-]+|((?:password|token|secret|api[_-]?key)[\"']?\s*[:=]\s*[\"']?)[^\s,\"'}]+")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: str | None) -> datetime:
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _path_value(context: dict[str, Any], path: str) -> Any:
    value: Any = context
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _forbidden_payload_key(key: Any) -> bool:
    normalized = str(key).casefold()
    return normalized in _FORBIDDEN_PAYLOAD_KEYS or normalized.endswith(("_password", "_secret", "_token"))


def _safe_payload_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _safe_payload_value(item) for key, item in value.items() if not _forbidden_payload_key(key)}
    if isinstance(value, list):
        return [_safe_payload_value(item) for item in value]
    return value


def _condition_matches(condition: ActionCondition, context: dict[str, Any]) -> bool:
    actual = _path_value(context, condition.path)
    expected = condition.value
    try:
        if condition.operator == "exists":
            return (actual is not None) is bool(expected if expected is not None else True)
        if condition.operator == "eq":
            return actual == expected
        if condition.operator == "ne":
            return actual != expected
        if condition.operator == "in":
            return actual in (expected if isinstance(expected, list) else [expected])
        if condition.operator == "contains":
            return expected in actual if isinstance(actual, (str, list, dict)) else False
        if condition.operator == "matches":
            return fnmatch.fnmatchcase(str(actual or ""), str(expected or ""))
        if condition.operator == "gt":
            return float(actual) > float(expected)
        if condition.operator == "gte":
            return float(actual) >= float(expected)
        if condition.operator == "lt":
            return float(actual) < float(expected)
        if condition.operator == "lte":
            return float(actual) <= float(expected)
    except (TypeError, ValueError):
        return False
    return False


def _redact(value: str, limit: int = 2000) -> str:
    return _SECRET_PATTERN.sub(lambda match: (match.group(1) or match.group(2) or "") + "[redacted]", value)[:limit]


class EventActionMixin(WorkflowActivityMixin):
    """Versioned business actions with durable, at-least-once execution evidence."""

    def _action_semaphores(self) -> tuple[asyncio.Semaphore, dict[str, asyncio.Semaphore], dict[str, asyncio.Semaphore]]:
        if not hasattr(self, "_action_worker_slots"):
            self._action_worker_slots = asyncio.Semaphore(self.runtime.config.actions.worker_concurrency)
            self._action_client_slots = {}
            self._action_destination_slots = {}
            self._action_slot_lock = asyncio.Lock()
        return self._action_worker_slots, self._action_client_slots, self._action_destination_slots

    async def _action_slot(self, kind: str, key: str, limit: int) -> asyncio.Semaphore:
        self._action_semaphores()
        async with self._action_slot_lock:
            slots = self._action_client_slots if kind == "client" else self._action_destination_slots
            return slots.setdefault(key, asyncio.Semaphore(limit))

    async def save_action_rule(self, actor: str, **values: Any) -> ActionRule:
        values["rule_id"] = re.sub(r"[^a-zA-Z0-9_-]", "-", str(values.get("rule_id") or uuid.uuid4()))[:100]
        existing = await self.list("action_rule", ActionRule, 5000)
        versions = [item.version for item in existing if item.rule_id == values["rule_id"]]
        values["version"] = int(values.get("version") or (max(versions, default=0) + 1))
        if values["version"] in versions:
            raise ValueError("Action rule version already exists")
        values.update(status="draft", created_by=actor, approved_by="")
        rule = ActionRule.model_validate(values)
        for step in rule.steps:
            step.max_attempts = min(step.max_attempts, self.runtime.config.actions.max_step_attempts)
        await self.put("action_rule", f"{rule.rule_id}:v{rule.version}", rule)
        await self.audit("action_rule_drafted", actor, rule.rule_id, {"version": rule.version})
        return rule

    async def get_action_rule(self, rule_id: str, version: int | None = None) -> ActionRule | None:
        items = [item for item in await self.list("action_rule", ActionRule, 5000) if item.rule_id == rule_id]
        if version is not None:
            items = [item for item in items if item.version == version]
        return max(items, key=lambda item: item.version) if items else None

    async def list_action_rules(self, limit: int = 1000) -> list[ActionRule]:
        return await self.list("action_rule", ActionRule, limit)

    async def activate_action_rule(self, rule_id: str, actor: str, version: int | None = None) -> ActionRule:
        rule = await self.get_action_rule(rule_id, version)
        if rule is None or rule.status != "draft":
            raise ValueError("Action rule is not a draft")
        if not actor or rule.created_by == actor:
            raise ValueError("Action activation requires a different approver from its creator")
        for existing in await self.list_action_rules(5000):
            if existing.rule_id == rule_id and existing.status == "active":
                existing.status = "retired"
                await self.put("action_rule", f"{existing.rule_id}:v{existing.version}", existing)
        rule.status = "active"
        rule.approved_by = actor
        await self.put("action_rule", f"{rule.rule_id}:v{rule.version}", rule)
        await self.audit("action_rule_activated", actor, rule.rule_id, {"version": rule.version})
        return rule

    @staticmethod
    def _bridge_context(event: BridgeEvent) -> dict[str, Any]:
        return event.model_dump(mode="json")

    @staticmethod
    def _live_context(event: LiveEvent) -> dict[str, Any]:
        return {
            "event_id": f"live:{event.sequence}", "event_type": event.event_type,
            "origin": event.platform, "source_record_id": event.reference_id,
            "source_version": str(event.sequence), "route": event.route,
            "detail": event.detail, "occurred_at": event.occurred_at, "payload": {},
        }

    @staticmethod
    def _allowed_context(context: dict[str, Any], allowlist: list[str]) -> dict[str, Any]:
        safe = {key: value for key, value in context.items() if key != "payload"}
        payload: dict[str, Any] = {}
        for item in allowlist:
            path = item if item.startswith("payload.") else f"payload.{item}"
            value = _path_value(context, path)
            if value is None:
                continue
            cursor = payload
            parts = path.split(".")[1:]
            if any(_forbidden_payload_key(part) for part in parts):
                continue
            for part in parts[:-1]:
                cursor = cursor.setdefault(part, {})
            cursor[parts[-1]] = _safe_payload_value(value)
        safe["payload"] = payload
        safe["client_id"] = str(payload.get("client_id") or "")[:100]
        return safe

    async def preview_action_event(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        context = {
            "event_id": "preview", "event_type": event_type, "origin": "custom_app",
            "source_record_id": "preview", "source_version": "1",
            "correlation_id": "preview", "occurred_at": utc_now().isoformat(), "payload": payload,
        }
        matches = []
        active: dict[str, ActionRule] = {}
        for rule in await self.list_action_rules(5000):
            if rule.status == "active" and (rule.rule_id not in active or rule.version > active[rule.rule_id].version):
                active[rule.rule_id] = rule
        for rule in active.values():
            if any(fnmatch.fnmatchcase(event_type, pattern) for pattern in rule.event_patterns) and all(
                _condition_matches(condition, context) for condition in rule.conditions
            ):
                matches.append({"rule": rule, "context": self._allowed_context(context, rule.payload_allowlist)})
        return {"matched": len(matches), "rules": matches}

    async def enqueue_actions(self, context: dict[str, Any]) -> list[ActionRun]:
        if not self.runtime.config.actions.enabled:
            return []
        payload = context.get("payload") if isinstance(context.get("payload"), dict) else {}
        if int(payload.get("_bridge_action_depth", 0) or 0) >= 1:
            return []
        active: dict[str, ActionRule] = {}
        for rule in await self.list_action_rules(5000):
            if rule.status == "active" and (rule.rule_id not in active or rule.version > active[rule.rule_id].version):
                active[rule.rule_id] = rule
        runs: list[ActionRun] = []
        for rule in active.values():
            if not any(fnmatch.fnmatchcase(str(context.get("event_type", "")), pattern) for pattern in rule.event_patterns):
                continue
            if not all(_condition_matches(condition, context) for condition in rule.conditions):
                continue
            safe = self._allowed_context(context, rule.payload_allowlist)
            identity = str(context.get("event_id") or context.get("correlation_id") or uuid.uuid4())
            key = hashlib.sha256(f"{rule.rule_id}:{rule.version}:{identity}".encode()).hexdigest()
            run = ActionRun(
                run_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"action:{key}")), rule_id=rule.rule_id,
                rule_version=rule.version, event_id=identity[:200],
                event_type=str(context.get("event_type") or "")[:200], client_id=safe["client_id"],
                idempotency_key=key, event_context=safe,
                steps=[ActionStepRun(step_id=step.step_id, name=step.name, kind=step.kind) for step in rule.steps],
            )
            try:
                await self.put("action_run", run.run_id, run, insert_only=True)
                runs.append(run)
            except ValueError:
                existing = await self.get("action_run", run.run_id, ActionRun)
                if existing is not None:
                    runs.append(existing)
        return runs

    async def observe_bridge_event(self, event: BridgeEvent) -> None:
        try:
            await self.enqueue_actions(self._bridge_context(event))
        except Exception:
            log.warning("Action event observation failed", exc_info=True)

    async def list_action_runs(self, limit: int = 500) -> list[ActionRun]:
        return await self.list("action_run", ActionRun, limit)

    async def get_action_run(self, run_id: str) -> ActionRun | None:
        return await self.get("action_run", run_id, ActionRun)

    async def _save_action_run(self, run: ActionRun) -> None:
        expected = run.revision
        run.revision += 1
        run.updated_at = utc_now().isoformat()
        try:
            await self.put("action_run", run.run_id, run, expected_revision=expected)
        except ValueError:
            run.revision = expected
            raise

    async def dispatch_actions(self) -> list[str]:
        if not self.runtime.config.actions.enabled:
            return []
        now = _now()
        dispatched: list[str] = []
        for run in await self.list_action_runs(self.runtime.config.actions.dispatch_batch_size):
            if run.status not in {"queued", "retry_wait", "running"}:
                continue
            lease_expired = _parse_time(run.lease_until) <= now
            if _parse_time(run.available_at) > now or (run.status == "running" and not lease_expired):
                continue
            claimed = run.model_copy(deep=True)
            claimed.status = "running"
            claimed.lease_owner = str(uuid.uuid4())
            claimed.lease_until = (now + timedelta(
                seconds=self.runtime.config.actions.lease_seconds
            )).isoformat()
            try:
                await self._save_action_run(claimed)
            except ValueError:
                continue
            try:
                await self._execute_action_run(claimed)
            except Exception:
                log.exception("Action run execution failed", extra={"run_id": run.run_id})
                try:
                    claimed.status = "failed"
                    claimed.lease_owner = claimed.lease_until = ""
                    claimed.completed_at = utc_now().isoformat()
                    await self._save_action_run(claimed)
                except ValueError:
                    pass
            dispatched.append(run.run_id)
        return dispatched

    async def _execute_action_run(self, run: ActionRun) -> None:
        rule = await self.get_action_rule(run.rule_id, run.rule_version)
        if rule is None:
            run.status = "failed"
            run.completed_at = utc_now().isoformat()
            await self._save_action_run(run)
            return
        step_map = {step.step_id: step for step in rule.steps}
        pending = [item for item in run.steps if item.status in {"pending", "retry_wait"} and (
            item.status == "pending" or _parse_time(item.next_attempt_at) <= _now()
        )]
        if rule.execution_mode == "parallel":
            await asyncio.gather(*(self._execute_action_step(run, step_map[item.step_id], item) for item in pending))
        else:
            for item in pending:
                await self._execute_action_step(run, step_map[item.step_id], item)
                if item.status == "awaiting_approval":
                    break
                if item.status in {"retry_wait", "dead_letter", "failed"}:
                    if rule.stop_on_failure:
                        if item.status in {"dead_letter", "failed"}:
                            for later in run.steps:
                                if later.status == "pending":
                                    later.status = "skipped"
                        break
        if any(item.status == "awaiting_approval" for item in run.steps):
            run.status = "awaiting_approval"
        elif any(item.status == "retry_wait" for item in run.steps):
            run.status = "retry_wait"
            due = [_parse_time(item.next_attempt_at) for item in run.steps if item.status == "retry_wait"]
            run.available_at = min(due).isoformat()
        elif any(item.status in {"dead_letter", "failed"} for item in run.steps):
            run.status = "dead_letter"
            run.completed_at = utc_now().isoformat()
        elif all(item.status in {"succeeded", "skipped"} for item in run.steps):
            run.status = "completed"
            run.completed_at = utc_now().isoformat()
        run.lease_owner = run.lease_until = ""
        await self._save_action_run(run)

    async def approve_action_run(self, run_id: str, actor: str) -> ActionRun:
        run = await self.get_action_run(run_id)
        if run is None or run.status != "awaiting_approval":
            raise ValueError("Action run is not awaiting approval")
        rule = await self.get_action_rule(run.rule_id, run.rule_version)
        if rule is None or actor == rule.created_by or not actor:
            raise ValueError("Sensitive action approval requires a different approver")
        awaiting = [item for item in run.steps if item.status == "awaiting_approval"]
        if not awaiting:
            raise ValueError("No action step is awaiting approval")
        for item in awaiting:
            item.status = "pending"
            item.approved_by = actor
        run.status = "queued"
        run.available_at = utc_now().isoformat()
        await self._save_action_run(run)
        await self.audit("action_run_approved", actor, run_id, {"steps": [item.step_id for item in awaiting]})
        return run

    async def replay_action_run(self, run_id: str, actor: str) -> ActionRun:
        original = await self.get_action_run(run_id)
        if original is None or original.status not in {"dead_letter", "failed", "cancelled"}:
            raise ValueError("Only dead-lettered, failed, or cancelled action runs can be replayed")
        replay_id = str(uuid.uuid4())
        run = original.model_copy(deep=True, update={
            "run_id": replay_id, "status": "queued", "revision": 0,
            "idempotency_key": hashlib.sha256(f"{original.idempotency_key}:replay:{replay_id}".encode()).hexdigest(),
            "available_at": utc_now().isoformat(), "lease_owner": "", "lease_until": None,
            "created_at": utc_now().isoformat(), "updated_at": utc_now().isoformat(), "completed_at": None,
            "steps": [ActionStepRun(step_id=item.step_id, name=item.name, kind=item.kind) for item in original.steps],
        })
        await self.put("action_run", run.run_id, run, insert_only=True)
        await self.audit("action_run_replayed", actor, run_id, {"replay_run_id": run.run_id})
        return run

    async def cancel_action_run(self, run_id: str, actor: str) -> ActionRun:
        run = await self.get_action_run(run_id)
        if run is None or run.status in {"completed", "dead_letter", "failed", "cancelled"}:
            raise ValueError("Action run cannot be cancelled")
        for item in run.steps:
            if item.status in {"pending", "retry_wait", "awaiting_approval"}:
                item.status = "skipped"
        run.status = "cancelled"
        run.completed_at = utc_now().isoformat()
        await self._save_action_run(run)
        await self.audit("action_run_cancelled", actor, run_id)
        return run

    async def _execute_action_step(self, run: ActionRun, step: ActionStep, state: ActionStepRun) -> None:
        if step.approval_required and not state.approved_by:
            state.status = "awaiting_approval"
            return
        state.status = "running"
        state.attempts += 1
        started = utc_now().isoformat()
        idempotency_key = f"{run.idempotency_key}:{step.step_id}"
        outcome = "failed"
        status_code: int | None = None
        excerpt = ""
        detail = ""
        try:
            worker_slots, _, _ = self._action_semaphores()
            client_slot = await self._action_slot("client", run.client_id or "unassigned", self.runtime.config.actions.per_client_concurrency)
            destination = step.destination or step.target
            destination_slot = await self._action_slot("destination", destination, self.runtime.config.actions.per_destination_concurrency)
            async with worker_slots, client_slot, destination_slot:
                response = await asyncio.wait_for(
                    self._perform_action(run, step, idempotency_key, state),
                    timeout=step.timeout_seconds + 1,
                )
            if isinstance(response, ActivityResult):
                status_code, excerpt, detail = response.status_code, response.excerpt, response.detail
            elif isinstance(response, tuple):
                status_code, excerpt = response
            outcome = "succeeded"
            if isinstance(response, ActivityResult) and response.awaiting_approval:
                state.status = "awaiting_approval"
            else:
                state.status = "succeeded"
            state.detail = detail or "Completed"
        except Exception as exc:
            detail = _redact(str(exc))
            status_code = getattr(exc, "response_status", None)
            excerpt = getattr(exc, "response_excerpt", "")
            retryable = isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException, httpx.NetworkError))
            retryable = retryable or bool(status_code and (status_code in {408, 425, 429} or status_code >= 500))
            if retryable and state.attempts < min(step.max_attempts, self.runtime.config.actions.max_step_attempts):
                outcome = "retry"
                state.status = "retry_wait"
                delay = min(step.retry_backoff_seconds * (2 ** (state.attempts - 1)), self.runtime.config.actions.max_backoff_seconds)
                state.next_attempt_at = (_now() + timedelta(seconds=delay)).isoformat()
                state.detail = detail
            else:
                state.status = "dead_letter"
                state.detail = detail
        finally:
            state.evidence.append(ActionAttempt(
                attempt=state.attempts, started_at=started, finished_at=utc_now().isoformat(),
                outcome=outcome, idempotency_key=idempotency_key,
                response_status=status_code, response_excerpt=_redact(excerpt), detail=detail,
            ))
            state.evidence = state.evidence[-100:]

    async def _perform_action(
        self, run: ActionRun, step: ActionStep, idempotency_key: str, state: ActionStepRun,
    ) -> ActivityResult | tuple[int, str] | None:
        if step.kind == "email":
            await asyncio.to_thread(self._send_action_email, run, step)
            return None
        if step.kind in {"route", "robot"}:
            await self._run_target_action(run, step)
            return None
        if step.kind == "document_analysis":
            return await self._analyze_document_activity(run, step)
        return await self._send_http_action(run, step, idempotency_key, state)

    def _action_url(self, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Business action endpoints require HTTPS")
        if parsed.username or parsed.password:
            raise ValueError("Use secret environment references instead of URL credentials")
        if parsed.hostname not in self.runtime.config.actions.allowed_hosts:
            raise ValueError(f"Action host {parsed.hostname} is not allowlisted")
        return value

    def _render(self, value: Any, context: dict[str, Any]) -> Any:
        if isinstance(value, dict):
            return {key: self._render(item, context) for key, item in value.items()}
        if isinstance(value, list):
            return [self._render(item, context) for item in value]
        if not isinstance(value, str):
            return value
        exact = re.fullmatch(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", value)
        if exact:
            return _path_value(context, exact.group(1))
        def replace(match):
            resolved = _path_value(context, match.group(1))
            return "" if resolved is None else str(resolved)
        return re.sub(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", replace, value)

    async def _send_http_action(
        self, run: ActionRun, step: ActionStep, idempotency_key: str, state: ActionStepRun,
    ) -> ActivityResult | tuple[int, str]:
        destination = os.environ.get(step.secret_env, "") if step.secret_env else step.destination
        if not destination:
            raise RuntimeError(f"Action destination secret {step.secret_env} is unavailable")
        url = self._action_url(destination)
        headers = {key: str(self._render(value, run.event_context)) for key, value in step.headers.items()}
        for name, value in list(headers.items()):
            if value.startswith("env:"):
                env_name = value[4:]
                headers[name] = os.environ.get(env_name, "")
                if not headers[name]:
                    raise RuntimeError(f"Action header secret {env_name} is unavailable")
        headers["Idempotency-Key"] = idempotency_key
        if step.kind == "oauth2_api" or (step.kind == "decision_service" and step.token_url):
            token_url = self._action_url(step.token_url)
            client_id = os.environ.get(step.client_id_env, "")
            secret = os.environ.get(step.client_secret_env, "")
            if not client_id or not secret:
                raise RuntimeError("OAuth2 client credentials are unavailable")
            async with httpx.AsyncClient(timeout=step.timeout_seconds, follow_redirects=False) as token_client:
                token_response = await token_client.post(
                    token_url, data={"grant_type": "client_credentials", **({"scope": step.scope} if step.scope else {})},
                    auth=(client_id, secret),
                )
                if token_response.status_code >= 400:
                    error = httpx.HTTPStatusError("OAuth2 token request failed", request=token_response.request, response=token_response)
                    error.response_status = token_response.status_code
                    raise error
                token = token_response.json().get("access_token")
                if not token:
                    raise RuntimeError("OAuth2 token response did not contain access_token")
            headers["Authorization"] = f"Bearer {token}"
        body = self._render(step.payload, run.event_context) if step.payload else run.event_context
        if step.kind in {"slack", "teams"}:
            body = step.payload and self._render(step.payload, run.event_context) or {"text": self._render(step.body or step.subject, run.event_context)}
        async with httpx.AsyncClient(timeout=step.timeout_seconds, follow_redirects=False) as client:
            response = await client.request(step.method, url, json=body, headers=headers)
            content = getattr(response, "content", None)
            response_size = len(content) if content is not None else len(response.text.encode("utf-8"))
            if response_size > self.runtime.config.actions.max_response_bytes:
                raise ValueError("Action response exceeds the configured size limit")
            excerpt = response.text[:2000]
            if response.status_code >= 400:
                error = httpx.HTTPStatusError(f"Action endpoint returned HTTP {response.status_code}", request=response.request, response=response)
                error.response_status = response.status_code
                error.response_excerpt = excerpt
                raise error
            if step.kind == "decision_service":
                return self._decision_service_response(run, step, state, response, excerpt)
            return response.status_code, excerpt

    def _send_action_email(self, run: ActionRun, step: ActionStep) -> None:
        config = self.runtime.config.notifications
        destination = os.environ.get(step.secret_env, "") if step.secret_env else step.destination
        recipients = [item.strip() for item in destination.split(",") if item.strip()]
        if not config.smtp_host:
            raise RuntimeError("SMTP is not configured")
        if not recipients or any(not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", item) for item in recipients):
            raise ValueError("Email action requires valid recipients")
        message = EmailMessage()
        message["From"] = config.from_address
        message["To"] = ", ".join(recipients)
        message["Subject"] = self._render(step.subject or f"Bridge event {run.event_type}", run.event_context)
        message.set_content(self._render(step.body or json.dumps(run.event_context, indent=2), run.event_context))
        username = os.environ.get(config.smtp_username_env, "")
        password = os.environ.get(config.smtp_password_env, "")
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=step.timeout_seconds) as server:
            server.starttls(context=ssl.create_default_context())
            if username:
                server.login(username, password)
            server.send_message(message)

    async def _run_target_action(self, run: ActionRun, step: ActionStep) -> None:
        target = self.runtime.targets.get(step.target)
        if target is None:
            raise ValueError(f"Action target {step.target} is not registered")
        mode = self.runtime.config.targets[step.target].mode
        robot_modes = {"openrpa", "uipath", "automation_anywhere", "desktop", "mainframe"}
        if step.kind == "robot" and mode not in robot_modes:
            raise ValueError(f"Target {step.target} is not a robot adapter")
        if step.kind == "route" and mode in robot_modes:
            raise ValueError("Use a robot action for robot-backed targets")
        context = run.event_context
        try:
            origin = str(context.get("origin") or "custom_app")
            event = BridgeEvent(
                event_id=f"action-{run.run_id}-{step.step_id}"[:200], event_type=run.event_type,
                origin=origin, source_record_id=str(context.get("source_record_id") or run.run_id)[:500],
                source_version=str(context.get("source_version") or run.rule_version),
                correlation_id=str(context.get("correlation_id") or run.run_id),
                payload={**context.get("payload", {}), "_bridge_action_depth": 1},
            )
        except Exception as exc:
            raise ValueError("Action event context cannot construct a target event") from exc
        await target.apply(step.operation, event)
