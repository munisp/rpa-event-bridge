from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

import yaml
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .access import AccessManager
from .config import APIConfig, AppConfig, BrowserStep
from .control_api import create_control_router
from .documents.worker import DocumentWorker
from .models import (
    BridgeEvent, EventLedgerEntry, EventTransition, Observation, SystemName, utc_now,
)
from .observability import API_REQUESTS, observe_circuit
from .orchestration import RolloutRequest
from .telemetry import increment, trace_attributes, traced_async
from .workflows import WorkflowService

if TYPE_CHECKING:
    from .runtime import BridgeRuntime

log = logging.getLogger(__name__)


class EventIngestRequest(BaseModel):
    source: SystemName
    event_type: str = Field(min_length=1, max_length=200)
    record_id: str = Field(min_length=1, max_length=500)
    version: str = Field(min_length=1, max_length=500)
    payload: dict[str, Any]
    event_id: str | None = Field(default=None, max_length=200)
    correlation_id: str | None = Field(default=None, max_length=200)
    occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value

    def observation(self, idempotency_key: str | None) -> Observation:
        event_id = self.event_id
        if idempotency_key:
            event_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL, f"legacy-bridge:api:{self.source}:{idempotency_key}"
            ))
        return Observation(
            system=self.source,
            record_id=self.record_id,
            version=self.version,
            event_type=self.event_type,
            payload=self.payload,
            event_id=event_id,
            occurred_at=self.occurred_at or utc_now(),
        )


class RPAClaimRequest(BaseModel):
    robot_id: str = Field(min_length=1, max_length=200)
    target_system: SystemName
    lease_seconds: int = Field(default=180, ge=30, le=3600)


class RPACompleteRequest(BaseModel):
    robot_id: str = Field(min_length=1, max_length=200)
    status: Literal["successful", "retry", "failed"]
    target_record_id: str | None = Field(default=None, max_length=500)
    target_version: str = Field(default_factory=lambda: utc_now().isoformat())
    receipt: dict[str, Any] = Field(default_factory=dict)
    error: str = Field(default="", max_length=4000)


class RecordingStartRequest(BaseModel):
    platform: SystemName
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=200)
    created_by: str = Field(min_length=1, max_length=200)
    required_successful_replays: int = Field(default=2, ge=1, le=100)
    target_record_id: str = "{{ mapped_record_id or event.source_record_id }}"
    target_id_from_url_regex: str | None = None
    target_id_selector: str | None = None
    target_id_selector_candidates: list[str] = Field(default_factory=list, max_length=10)
    target_id_attribute: str | None = None


class RecordingStepRequest(BaseModel):
    step: BrowserStep
    verification: bool = False
    sensitive_env: str | None = None


class PlaywrightImportRequest(BaseModel):
    platform: SystemName
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=200)
    created_by: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=500000)
    required_successful_replays: int = Field(default=2, ge=1, le=100)
    sensitive_fields: dict[str, str] = Field(default_factory=dict)


class ReplayEvidenceRequest(BaseModel):
    successful: bool
    detail: str = Field(default="", max_length=4000)


class WorkflowTransitionRequest(BaseModel):
    actor: str = Field(default="", max_length=200)


class WorkflowReplayRequest(BaseModel):
    event: BridgeEvent
    mapped_record_id: str | None = None


class CircuitResetRequest(BaseModel):
    actor: str = Field(default="", max_length=200)


class BulkReplayRequest(BaseModel):
    route: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=100, ge=1, le=500)
    rate_per_second: float = Field(default=10, gt=0, le=100)
    actor: str = Field(default="", max_length=200)


class SetupPreviewRequest(BaseModel):
    """Validate a complete configuration without persisting secrets or changing runtime."""

    config: dict[str, Any]


class EventIntakeService:
    """Validate and durably publish events from SDKs, webhooks, and robots."""

    def __init__(self, config: AppConfig, runtime: BridgeRuntime):
        self.config = config
        self.runtime = runtime

    def matching_routes(self, source: SystemName, event_type: str):
        return [
            route for route in self.config.routes
            if route.source == source and route.event_type == event_type
        ]

    @traced_async("bridge.api.ingest", "api")
    async def publish(
        self, request: EventIngestRequest, idempotency_key: str | None = None
    ) -> tuple[BridgeEvent, list[str], bool]:
        trace_attributes(bridge_source=request.source, bridge_event_type=request.event_type)
        routes = self.matching_routes(request.source, request.event_type)
        document_triggers = [
            trigger for trigger in self.config.documents.triggers
            if self.config.documents.enabled
            and trigger.source == request.source and trigger.event_type == request.event_type
        ]
        document_trigger = bool(document_triggers)
        ledger_routes = list(routes) + [
            DocumentWorker.claim_route(trigger) for trigger in document_triggers
        ]
        if not routes and not document_trigger:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"No route or document trigger accepts {request.source}:{request.event_type}",
            )
        observation = request.observation(idempotency_key)
        event = observation.to_event()
        if request.correlation_id:
            event = event.model_copy(update={"correlation_id": request.correlation_id})
        if routes and all(route.fields for route in routes):
            owned_fields = sorted({field for route in routes for field in route.fields})
            event = event.filtered(owned_fields)
        previous = await self.runtime.store.get_snapshot(event.origin, event.source_record_id)
        if previous and previous.version == event.source_version and previous.fingerprint == event.fingerprint:
            for route in ledger_routes:
                await self.runtime.store.record_event(EventLedgerEntry.for_route(
                    route, event, "duplicate",
                ))
            return event, [route.name for route in routes], True
        for route in ledger_routes:
            await self.runtime.store.record_event(EventLedgerEntry.for_route(
                route, event, "received",
            ))
            await self.runtime.store.record_event(EventLedgerEntry.for_route(
                route, event, "accepted",
            ))
        await self.runtime.bus.publish(event)
        for route in ledger_routes:
            await self.runtime.store.record_event(EventLedgerEntry.for_route(
                route, event, "published",
            ))
        from .models import Snapshot
        await self.runtime.store.record_snapshot(event.origin, event.source_record_id, Snapshot(
            version=event.source_version, fingerprint=event.fingerprint, event_id=event.event_id,
        ))
        await self.runtime.store.audit("api", event.event_id, "external_ingested", {
            "source": event.origin, "event_type": event.event_type,
            "routes": [route.name for route in routes], "document_trigger": document_trigger,
        })
        return event, [route.name for route in routes], False

    async def event_status(self, event_id: str) -> dict[str, Any]:
        routes = list(self.config.routes)
        if self.config.documents.enabled:
            routes.extend(DocumentWorker.claim_route(trigger) for trigger in self.config.documents.triggers)
        statuses = []
        for route in routes:
            current = await self.runtime.store.claim_status(route.name, event_id)
            if current is not None:
                statuses.append({"route": route.name, "status": current})
        state = "queued"
        if statuses:
            values = {item["status"] for item in statuses}
            state = (
                "dead_letter" if "dead_letter" in values else
                "processing" if values & {"processing", "retry"} else
                "completed" if values == {"completed"} else "partially_completed"
            )
        history = await self.runtime.store.event_history(event_id)
        return {
            "event_id": event_id, "state": state, "routes": statuses,
            "history": [entry.model_dump(mode="json") for entry in history],
        }


def create_api(runtime: BridgeRuntime, api_key: str | None = None) -> FastAPI:
    config = runtime.config.api
    expected_key = api_key if api_key is not None else os.environ.get(config.api_key_env, "")
    if not expected_key and not runtime.config.access.oidc.enabled:
        raise RuntimeError(f"API is enabled but {config.api_key_env} is not set")
    access = AccessManager(runtime.config.access, expected_key)
    docs_url = "/docs" if config.docs_enabled else None
    app = FastAPI(
        title="Legacy Event Bridge API",
        version="3.3.0",
        docs_url=docs_url,
        redoc_url=None,
        openapi_url="/openapi.json" if config.docs_enabled else None,
    )
    intake = EventIntakeService(runtime.config, runtime)
    workflows = WorkflowService(runtime.config, runtime.store, getattr(runtime, "targets", {}))

    async def workflow_call(operation):
        try:
            return await operation
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    async def authorize(request: Request):
        principal = await access.authenticate(request)
        request.state.principal = principal
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not principal.is_admin:
            path = request.url.path
            required = {"operator"}
            if any(part in path for part in ("/approve", "/activate", "/canary", "/rollback", "/orchestrations/")):
                required = {"approver"}
            elif "/workflow" in path or "/setup/" in path:
                required = {"developer"}
            if not required.intersection(principal.roles):
                raise HTTPException(status_code=403, detail="Insufficient bridge role")
        return principal

    @app.middleware("http")
    async def request_controls(request: Request, call_next) -> Response:
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > config.max_request_bytes:
            return JSONResponse(status_code=413, content={"detail": "Request body is too large"})
        request_id = request.headers.get("x-request-id", str(uuid.uuid4()))[:200]
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        API_REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        increment("legacy_bridge_api_requests_total", {
            "method": request.method, "path": path, "status_code": response.status_code,
        })
        return response

    @app.get("/api/v1/auth/oidc/login", include_in_schema=False)
    async def oidc_login(request: Request):
        if not access.oidc_enabled:
            raise HTTPException(status_code=404, detail="OIDC is not enabled")
        return {"authorization_url": access.login_url(request)}

    @app.get("/api/v1/auth/oidc/callback", include_in_schema=False)
    async def oidc_callback(request: Request, code: str = "", state: str = ""):
        if not access.oidc_enabled:
            raise HTTPException(status_code=404, detail="OIDC is not enabled")
        # Browser callbacks return to the installed console; API clients retain JSON.
        # Set the session and CSRF on the exact response object being returned.
        browser = "text/html" in request.headers.get("accept", "")
        response: Response = RedirectResponse(url="/console/", status_code=303) if browser else JSONResponse({})
        principal = await access.complete_login(request, response, code, state)
        await remember_person(principal)
        if browser:
            return response
        result = JSONResponse({
            "subject": principal.subject, "roles": list(principal.roles), "csrf_token": principal.csrf,
        })
        for name, value in response.raw_headers:
            if name.lower() in {b"set-cookie", b"x-csrf-token"}:
                result.raw_headers.append((name, value))
        return result

    auth_roles = Depends(access.require("viewer", "operator", "developer", "approver"))

    @app.get("/api/v1/auth/me", include_in_schema=False)
    async def auth_me(principal=auth_roles):
        return {
            "subject": principal.subject, "name": principal.name, "roles": list(principal.roles),
            "auth_type": principal.auth_type, "csrf_token": principal.csrf,
        }

    # Audit fields keep the stable OIDC subject (a UUID); the console shows people by name through this directory,
    # filled at each sign-in. Display only: approvals still compare subjects.
    async def remember_person(principal) -> None:
        if principal.name and hasattr(runtime, "control_plane"):
            try:
                await runtime.control_plane.store.put("person", principal.subject, {"subject": principal.subject, "name": principal.name})
            except Exception:
                pass  # a missing display name must never block a sign-in

    @app.get("/api/v1/auth/people", include_in_schema=False)
    async def auth_people(principal=auth_roles):
        await remember_person(principal)
        people = await runtime.control_plane.store.list("person", 1000) if hasattr(runtime, "control_plane") else []
        return {"items": {item["subject"]: item["name"] for item in people if item.get("subject") and item.get("name")}}

    @app.post("/api/v1/auth/logout", include_in_schema=False)
    async def auth_logout(response: Response, principal=auth_roles):
        response.delete_cookie("bridge_session", path="/")
        return {"signed_out": True}

    @app.get("/api/v1/platforms", dependencies=[Depends(authorize)])
    async def list_platforms() -> dict[str, Any]:
        return {"platforms": [{
            "name": name,
            **platform.model_dump(),
            "source_connector": runtime.config.sources.get(name, None).mode if name in runtime.config.sources else None,
            "target_connector": runtime.config.targets.get(name, None).mode if name in runtime.config.targets else None,
            "route_count": sum(route.source == name or route.target == name for route in runtime.config.routes),
        } for name, platform in sorted(runtime.config.platforms.items())]}

    @app.get("/api/v1/platforms/{platform}/circuit", dependencies=[Depends(authorize)])
    async def get_platform_circuit(platform: SystemName) -> dict[str, Any]:
        if platform not in runtime.config.platforms:
            raise HTTPException(status_code=404, detail="Unknown platform")
        circuit = await runtime.store.get_platform_circuit(platform)
        observe_circuit(platform, circuit.state)
        return circuit.model_dump(mode="json")

    @app.post("/api/v1/platforms/{platform}/circuit/reset", dependencies=[Depends(authorize)])
    async def reset_platform_circuit(
        platform: SystemName, body: CircuitResetRequest, request: Request,
    ) -> dict[str, Any]:
        if platform not in runtime.config.platforms:
            raise HTTPException(status_code=404, detail="Unknown platform")
        circuit = await runtime.store.reset_platform_circuit(platform)
        observe_circuit(platform, circuit.state, transitioned=True)
        await runtime.store.audit("platform", None, "circuit_reset", {
            "platform": platform, "actor": access.actor(request.state.principal, body.actor), "generation": circuit.generation,
        })
        return circuit.model_dump(mode="json")

    @app.get("/api/v1/capabilities", dependencies=[Depends(authorize)])
    async def capabilities() -> dict[str, Any]:
        return {
            "version": app.version,
            "console": True,
            "workflow_replay": config.allow_workflow_replay,
            "temporal": runtime.config.temporal.model_dump(),
            "documents": runtime.config.documents.enabled,
            "document_formats": ["pdf", "docx", "doc"],
            "document_governance": hasattr(runtime, "control_plane"),
            "document_training": runtime.config.documents.enabled and hasattr(runtime, "control_plane"),
            "event_actions": runtime.config.actions.enabled,
            "control_plane": hasattr(runtime, "control_plane"),
            "oidc": runtime.config.access.oidc.enabled,
            "notifications": runtime.config.notifications.enabled,
            "promotion": runtime.config.promotion.enabled,
            "capture_modes": ["playwright", "outbox", "database", "cdc", "file", "simulated"],
            "robot_modes": ["openrpa", "uipath", "automation_anywhere", "desktop", "mainframe"],
        }

    @app.post("/api/v1/setup/preview", dependencies=[Depends(authorize)])
    async def setup_preview(body: SetupPreviewRequest) -> dict[str, Any]:
        try:
            validated = AppConfig.model_validate(body.config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Round-trip through the typed model; never persist this browser-supplied data.
        rendered = yaml.safe_dump(
            validated.model_dump(mode="json", exclude_none=True), sort_keys=False,
        )
        return {
            "valid": True, "yaml": rendered,
            "platforms": len(validated.platforms), "routes": len(validated.routes),
            "restart_required": True,
        }

    @app.get("/api/v1/routes", dependencies=[Depends(authorize)])
    async def list_routes() -> dict[str, Any]:
        return {"routes": [{
            "name": route.name, "event_type": route.event_type, "source": route.source,
            "target": route.target, "operation": route.operation, "fields": route.fields,
        } for route in runtime.config.routes]}

    @app.get("/api/v1/event-counts", dependencies=[Depends(authorize)])
    async def event_counts(
        platform: SystemName | None = None,
        route: str | None = None,
        transition: EventTransition | None = None,
        event_type: str | None = None,
        occurred_after: datetime | None = None,
        occurred_before: datetime | None = None,
    ) -> dict[str, Any]:
        if any(value is not None and value.tzinfo is None for value in (occurred_after, occurred_before)):
            raise HTTPException(status_code=422, detail="Time filters must include a timezone")
        counts = await runtime.store.count_events(
            platform=platform, route=route, transition=transition, event_type=event_type,
            occurred_after=occurred_after, occurred_before=occurred_before,
        )
        return {
            **counts,
            "filters": {
                "platform": platform, "route": route, "transition": transition,
                "event_type": event_type, "occurred_after": occurred_after,
                "occurred_before": occurred_before,
            },
        }

    @app.post("/api/v1/events", status_code=202, dependencies=[Depends(authorize)])
    async def publish_event(
        body: EventIngestRequest,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    ) -> dict[str, Any]:
        event, routes, duplicate = await intake.publish(body, idempotency_key)
        increment("legacy_bridge_api_events_total", {
            "source": event.origin, "event_type": event.event_type,
            "result": "duplicate" if duplicate else "accepted",
        })
        return {
            "event_id": event.event_id, "correlation_id": event.correlation_id,
            "status": "duplicate" if duplicate else "accepted", "routes": routes,
        }

    @app.post("/api/v1/cdc/{source}", status_code=202, dependencies=[Depends(authorize)])
    async def ingest_debezium(source: SystemName, body: dict[str, Any]) -> dict[str, Any]:
        source_config = runtime.config.sources.get(source)
        if source_config is None or source_config.mode != "cdc":
            raise HTTPException(status_code=404, detail="CDC source is not registered")
        message = body.get("payload", body)
        if not isinstance(message, dict):
            raise HTTPException(status_code=422, detail="Debezium payload must be an object")
        operation = str(message.get("op", "r"))
        after = message.get("after") if isinstance(message.get("after"), dict) else {}
        before = message.get("before") if isinstance(message.get("before"), dict) else {}
        record = before if operation == "d" else after
        if not record and operation != "d" and "op" not in message:
            record = message
        record_id = str(record.get(source_config.record_id_field, ""))
        if not record_id:
            raise HTTPException(status_code=422, detail=f"CDC record requires {source_config.record_id_field}")
        event_type = source_config.delete_event_type if operation == "d" else source_config.event_type
        if not event_type:
            raise HTTPException(status_code=422, detail="CDC delete received but delete_event_type is not configured")
        metadata = message.get("source", {}) if isinstance(message.get("source"), dict) else {}
        version_parts = [metadata.get(key) for key in ("ts_us", "ts_ms", "lsn", "sequence") if metadata.get(key) is not None]
        version = ":".join(str(item) for item in version_parts) if version_parts else hashlib.sha256(
            json.dumps(message, sort_keys=True, default=str, separators=(",", ":")).encode(),
        ).hexdigest()
        identity = f"debezium:{source}:{record_id}:{version}:{operation}"
        request = EventIngestRequest(
            source=source, event_type=event_type, record_id=record_id, version=version,
            payload=record, event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
        )
        event, routes, duplicate = await intake.publish(request)
        return {
            "event_id": event.event_id, "correlation_id": event.correlation_id,
            "status": "duplicate" if duplicate else "accepted", "routes": routes,
            "operation": operation,
        }

    @app.get("/api/v1/events/{event_id}", dependencies=[Depends(authorize)])
    async def event_status(event_id: str) -> dict[str, Any]:
        return await intake.event_status(event_id)

    @app.get("/api/v1/dead-letters", dependencies=[Depends(authorize)])
    async def list_dead_letters(
        route: str | None = None, limit: int = 100,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 500")
        if route and route not in {item.name for item in runtime.config.routes}:
            raise HTTPException(status_code=404, detail="Unknown route")
        return {"items": await runtime.store.list_dead_letters(route, limit)}

    @app.post("/api/v1/dead-letters/replay", status_code=202, dependencies=[Depends(authorize)])
    async def replay_dead_letters(body: BulkReplayRequest) -> dict[str, Any]:
        if body.route and body.route not in {route.name for route in runtime.config.routes}:
            raise HTTPException(status_code=404, detail="Unknown route")
        candidates = await runtime.store.list_dead_letters(body.route, body.limit)
        replayed: list[dict[str, str]] = []
        errors: list[dict[str, str]] = []
        started = time.monotonic()
        for index, item in enumerate(candidates):
            try:
                event = await runtime.store.replay_dead_letter(item["route"], item["event_id"])
                if event is None:
                    continue
                await runtime.bus.publish(event)
                await runtime.store.audit(item["route"], item["event_id"], "api_bulk_replayed", {
                    "actor": body.actor, "rate_per_second": body.rate_per_second,
                })
                replayed.append(item)
            except Exception as exc:
                log.exception("Bulk dead-letter replay stopped", extra={
                    "route": item["route"], "event_id": item["event_id"],
                })
                errors.append({**item, "error": str(exc)[:1000]})
                break
            if index + 1 < len(candidates):
                delay = started + (index + 1) / body.rate_per_second - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
        return {
            "requested": len(candidates), "replayed": len(replayed), "items": replayed,
            "errors": errors, "rate_per_second": body.rate_per_second,
        }

    @app.post(
        "/api/v1/dead-letters/{route_name}/{event_id}/replay",
        status_code=202,
        dependencies=[Depends(authorize)],
    )
    async def replay_dead_letter(route_name: str, event_id: str) -> dict[str, Any]:
        if route_name not in {route.name for route in runtime.config.routes}:
            raise HTTPException(status_code=404, detail="Unknown route")
        event = await runtime.store.replay_dead_letter(route_name, event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="No unresolved dead letter exists")
        await runtime.bus.publish(event)
        await runtime.store.audit(route_name, event_id, "api_replayed", {})
        return {"replayed": True, "route": route_name, "event_id": event_id}

    @app.post("/api/v1/openrpa/jobs/claim", dependencies=[Depends(authorize)])
    async def claim_rpa_job(body: RPAClaimRequest) -> dict[str, Any]:
        job = await runtime.store.claim_rpa_job(body.robot_id, body.target_system, body.lease_seconds)
        if job is None:
            return {"job": None}
        await runtime.store.audit("openrpa", job.event.event_id, "rpa_job_claimed", {
            "job_id": job.job_id, "robot_id": body.robot_id, "operation": job.operation,
        })
        return {"job": job.model_dump(mode="json")}

    @app.post("/api/v1/openrpa/jobs/{job_id}/complete", dependencies=[Depends(authorize)])
    async def complete_rpa_job(job_id: str, body: RPACompleteRequest) -> dict[str, Any]:
        if body.status == "successful" and not body.target_record_id:
            raise HTTPException(status_code=422, detail="Successful jobs require target_record_id")
        if body.status in {"retry", "failed"} and not body.error:
            raise HTTPException(status_code=422, detail="Retry/failed jobs require an error")
        result = {
            "target_record_id": body.target_record_id,
            "target_version": body.target_version,
            "receipt": body.receipt,
        }
        try:
            job = await runtime.store.complete_rpa_job(
                job_id, body.robot_id, body.status, result, body.error
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await runtime.store.audit("openrpa", job.event.event_id, f"rpa_job_{body.status}", {
            "job_id": job_id, "robot_id": body.robot_id, "error": body.error,
        })
        return {"job_id": job_id, "status": job.status, "event_id": job.event.event_id}

    @app.get("/api/v1/workflows", dependencies=[Depends(authorize)])
    async def list_workflows(platform: str | None = None, name: str | None = None) -> dict[str, Any]:
        items = await workflows.list(platform, name)
        return {"workflows": [item.model_dump(mode="json") for item in items]}

    @app.post("/api/v1/workflow-recordings", status_code=201, dependencies=[Depends(authorize)])
    async def start_workflow_recording(body: RecordingStartRequest, request: Request) -> dict[str, Any]:
        identifiers = body.model_dump(exclude={
            "platform", "name", "created_by", "required_successful_replays",
        }, exclude_none=True)
        session = await workflow_call(workflows.start_recording(
            body.platform, body.name, access.actor(request.state.principal, body.created_by),
            body.required_successful_replays, **identifiers,
        ))
        return session.model_dump(mode="json")

    @app.get("/api/v1/workflow-recordings/{session_id}", dependencies=[Depends(authorize)])
    async def get_workflow_recording(session_id: str) -> dict[str, Any]:
        session = await runtime.store.get_recording_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Unknown recording session")
        return session.model_dump(mode="json")

    @app.post("/api/v1/workflow-recordings/{session_id}/steps", dependencies=[Depends(authorize)])
    async def add_workflow_recording_step(session_id: str, body: RecordingStepRequest) -> dict[str, Any]:
        session = await workflow_call(workflows.add_step(
            session_id, body.step, verification=body.verification, sensitive_env=body.sensitive_env,
        ))
        return session.model_dump(mode="json")

    @app.post("/api/v1/workflow-recordings/{session_id}/complete", status_code=201, dependencies=[Depends(authorize)])
    async def complete_workflow_recording(session_id: str) -> dict[str, Any]:
        workflow = await workflow_call(workflows.complete_recording(session_id))
        await runtime.store.audit("workflow", workflow.workflow_id, "recorded", {
            "platform": workflow.platform, "name": workflow.name, "version": workflow.version,
        })
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/import/playwright", status_code=201, dependencies=[Depends(authorize)])
    async def import_playwright_workflow(body: PlaywrightImportRequest, request: Request) -> dict[str, Any]:
        try:
            workflow = await workflows.import_playwright(
                body.platform, body.name, body.source,
                access.actor(request.state.principal, body.created_by),
                body.required_successful_replays, body.sensitive_fields,
            )
        except (ValueError, SyntaxError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return workflow.model_dump(mode="json")

    @app.get("/api/v1/workflows/{workflow_id}", dependencies=[Depends(authorize)])
    async def get_workflow(workflow_id: str) -> dict[str, Any]:
        workflow = await workflows.get(workflow_id)
        if workflow is None:
            raise HTTPException(status_code=404, detail="Unknown workflow")
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/{workflow_id}/replay-evidence", dependencies=[Depends(authorize)])
    async def record_workflow_replay_evidence(workflow_id: str, body: ReplayEvidenceRequest) -> dict[str, Any]:
        workflow = await workflow_call(workflows.record_replay(workflow_id, body.successful, body.detail))
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/{workflow_id}/replay", dependencies=[Depends(authorize)])
    async def replay_workflow(workflow_id: str, body: WorkflowReplayRequest) -> dict[str, Any]:
        if not config.allow_workflow_replay:
            raise HTTPException(
                status_code=409,
                detail="Remote browser replay is disabled; use the isolated workflow-replay CLI workload",
            )
        try:
            workflow = await workflows.replay(workflow_id, body.event, body.mapped_record_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/{workflow_id}/approve", dependencies=[Depends(authorize)])
    async def approve_workflow(workflow_id: str, body: WorkflowTransitionRequest, request: Request) -> dict[str, Any]:
        actor = access.actor(request.state.principal, body.actor)
        workflow = await workflow_call(workflows.transition(workflow_id, "approved", actor))
        await runtime.store.audit("workflow", workflow_id, "approved", {"actor": actor})
        if runtime.orchestrator is not None:
            try:
                await runtime.orchestrator.signal_approval(workflow_id, actor)
            except Exception as exc:
                log.warning("Approved workflow rollout signal failed", exc_info=True)
                return {**workflow.model_dump(mode="json"), "orchestration_warning": str(exc)[:500]}
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/{workflow_id}/canary", dependencies=[Depends(authorize)])
    async def canary_workflow(workflow_id: str, body: WorkflowTransitionRequest, request: Request) -> dict[str, Any]:
        actor = access.actor(request.state.principal, body.actor)
        workflow = await workflow_call(workflows.transition(workflow_id, "canary", actor))
        await runtime.store.audit("workflow", workflow_id, "canary", {"actor": actor})
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/workflows/{workflow_id}/activate", dependencies=[Depends(authorize)])
    async def activate_workflow(workflow_id: str, body: WorkflowTransitionRequest, request: Request) -> dict[str, Any]:
        actor = access.actor(request.state.principal, body.actor)
        workflow = await workflow_call(workflows.transition(workflow_id, "active", actor))
        await runtime.store.audit("workflow", workflow_id, "active", {"actor": actor})
        return workflow.model_dump(mode="json")

    @app.post("/api/v1/orchestrations/rollouts", status_code=202, dependencies=[Depends(authorize)])
    async def start_governed_rollout(body: RolloutRequest, request: Request) -> dict[str, Any]:
        if runtime.orchestrator is None:
            raise HTTPException(status_code=409, detail="Temporal orchestration is not enabled")
        definition = await workflows.get(body.workflow_id)
        if definition is None:
            raise HTTPException(status_code=404, detail="Unknown workflow")
        try:
            result = await runtime.orchestrator.start_rollout(body)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Temporal rollout unavailable: {exc}") from exc
        await runtime.store.audit("workflow", body.workflow_id, "temporal_rollout_started", {
            "actor": access.actor(request.state.principal, body.actor), "execution_id": result.execution_id,
        })
        return result.model_dump(mode="json")

    @app.get("/api/v1/orchestrations/rollouts/{workflow_id}", dependencies=[Depends(authorize)])
    async def governed_rollout_status(workflow_id: str) -> dict[str, Any]:
        if runtime.orchestrator is None:
            raise HTTPException(status_code=409, detail="Temporal orchestration is not enabled")
        try:
            result = await runtime.orchestrator.rollout_status(workflow_id)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Temporal rollout unavailable: {exc}") from exc
        return result.model_dump(mode="json")

    @app.post("/api/v1/workflows/rollback/{platform}/{name}", dependencies=[Depends(authorize)])
    async def rollback_workflow(platform: SystemName, name: str, body: WorkflowTransitionRequest, request: Request) -> dict[str, Any]:
        workflow = await workflow_call(workflows.rollback(platform, name))
        if workflow is None:
            raise HTTPException(status_code=404, detail="No validated previous workflow version exists")
        await runtime.store.audit("workflow", workflow.workflow_id, "rollback", {
            "platform": platform, "name": name,
            "actor": access.actor(request.state.principal, body.actor),
        })
        return workflow.model_dump(mode="json")

    if hasattr(runtime, "control_plane"):
        app.include_router(create_control_router(runtime, access))

    # In-console browser recorder (Workflows -> Record in browser)
    from .recorder import create_recorder_router
    create_recorder_router(runtime, access, workflows, router=app)

    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        FastAPIInstrumentor.instrument_app(app)
    except ImportError:
        if runtime.config.telemetry.enabled:
            raise
    console = Path(__file__).with_name("console")
    if console.is_dir():
        @app.get("/", include_in_schema=False)
        async def console_entry() -> RedirectResponse:
            return RedirectResponse(url="/console/")

        app.mount("/console", StaticFiles(directory=console, html=True), name="console")
    return app


class APIServer:
    def __init__(self, config: APIConfig, runtime: BridgeRuntime):
        import uvicorn
        self.config = config
        self.app = create_api(runtime)
        server_config = uvicorn.Config(
            self.app,
            host=config.host,
            port=config.port,
            log_config=None,
            access_log=False,
            server_header=False,
            # Gateways (APISIX/nginx) keep idle upstream connections for 60 s and never retry a POST, so a
            # shorter server keep-alive (uvicorn's default is 5 s) intermittently fails saves with 502.
            timeout_keep_alive=75,
        )
        self.server = uvicorn.Server(server_config)
        self.task: asyncio.Task | None = None

    async def start(self) -> None:
        self.task = asyncio.create_task(self.server.serve(), name="public-api")
        for _ in range(100):
            if self.server.started:
                log.info("Public API listening", extra={"host": self.config.host, "port": self.config.port})
                return
            if self.task.done():
                await self.task
            await asyncio.sleep(0.05)
        raise TimeoutError("Public API did not start within 5 seconds")

    async def close(self) -> None:
        if self.task is None:
            return
        self.server.should_exit = True
        await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
