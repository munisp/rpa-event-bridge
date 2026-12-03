from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .access import AccessManager, Principal
from .config import BrowserStep
from .control_models import (
    FieldMapping, NotificationRule, ReconciliationFinding, ReconciliationRun,
)
from .mapping import mapping_preview
from .workflows import WorkflowService


class PreflightBody(BaseModel):
    platforms: list[str] = Field(default_factory=list, max_length=100)
    online: bool = False


class TaskAction(BaseModel):
    action: Literal["assign", "resolve", "cancel"]
    resolution: str = Field(default="", max_length=4000)
    actor: str = Field(default="", max_length=200)


class MappingPreviewBody(BaseModel):
    payload: dict[str, Any]
    mappings: list[FieldMapping] = Field(max_length=500)


class FindingDecision(BaseModel):
    decision: Literal["source_wins", "target_wins", "merge", "ignore"]
    merged: dict[str, Any] | None = None
    actor: str = Field(default="", max_length=200)


class ReconciliationBody(BaseModel):
    route: str
    limit: int = Field(default=100, ge=1, le=1000)
    actor: str = Field(default="", max_length=200)


class SessionBody(BaseModel):
    platform: str
    worker_pool: str = "default"
    provider: Literal["environment", "kubernetes", "vault", "openbao"] = "environment"
    credential_reference: str = ""
    storage_reference: str = ""
    sticky_worker: str = ""
    expires_at: str | None = None


class SessionTransition(BaseModel):
    state: Literal["healthy", "expired", "quarantined", "revoked"]
    detail: str = Field(default="", max_length=1000)
    actor: str = Field(default="", max_length=200)


class ChangeBody(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    environment: Literal["development", "staging", "production"]
    configuration: dict[str, Any]
    actor: str = Field(default="", max_length=200)


class DocumentCorrection(BaseModel):
    fields: dict[str, Any]
    actor: str = Field(default="", max_length=200)


class DocumentApproval(BaseModel):
    publish: bool = True
    actor: str = Field(default="", max_length=200)


class DocumentRejection(BaseModel):
    resolution: str = Field(min_length=1, max_length=2000)
    actor: str = Field(default="", max_length=200)


class SelectorBody(BaseModel):
    workflow_id: str
    step_index: int = Field(ge=0)
    current: dict[str, Any] = Field(default_factory=dict)
    proposed: dict[str, Any]
    strategy: Literal["semantic", "visual_anchor", "element_fingerprint"]
    confidence: float = Field(ge=0, le=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    actor: str = Field(default="", max_length=200)


class SelectorDecision(BaseModel):
    decision: Literal["accepted", "rejected"]
    actor: str = Field(default="", max_length=200)


class RevisionBody(BaseModel):
    steps: list[BrowserStep]
    verify: list[BrowserStep] = Field(default_factory=list)
    actor: str = Field(default="", max_length=200)


def create_control_router(runtime, access: AccessManager) -> APIRouter:
    router = APIRouter(prefix="/api/v1/control", tags=["control-plane"])
    control = runtime.control_plane
    workflows = WorkflowService(runtime.config, runtime.store, getattr(runtime, "targets", {}))
    viewer = Depends(access.require("viewer", "operator", "developer", "approver"))
    operator = Depends(access.require("operator"))
    developer = Depends(access.require("developer"))
    approver = Depends(access.require("approver"))

    async def call(operation):
        try:
            return await operation
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/overview", dependencies=[viewer])
    async def overview():
        task_items = await control.list("human_task", __import__("legacy_bridge.control_models", fromlist=["HumanTask"]).HumanTask)
        findings = await control.list("reconciliation_finding", ReconciliationFinding)
        reviews = await control.scan_documents()
        return {
            "open_tasks": sum(item.status in {"open", "assigned"} for item in task_items),
            "open_findings": sum(item.status == "open" for item in findings),
            "pending_documents": sum(item.status in {"pending", "corrected"} for item in reviews),
            "notifications": runtime.config.notifications.enabled,
            "oidc": runtime.config.access.oidc.enabled,
            "promotion": runtime.config.promotion.enabled,
        }

    @router.post("/preflights", dependencies=[operator])
    async def run_preflight(body: PreflightBody, principal: Principal = operator):
        return await call(control.run_preflight(body.platforms, body.online, access.actor(principal)))

    @router.get("/preflights", dependencies=[viewer])
    async def preflights(limit: int = 50):
        from .control_models import PreflightReport
        return {"items": [item.model_dump(mode="json") for item in await control.list("preflight", PreflightReport, min(limit, 200))]}

    @router.get("/routes", dependencies=[viewer])
    async def routes():
        return {"routes": [route.model_dump(mode="json") for route in runtime.config.routes]}

    @router.post("/routes/preview", dependencies=[developer])
    async def preview_mapping(body: MappingPreviewBody):
        try:
            return mapping_preview(body.payload, body.mappings)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/tasks", dependencies=[viewer])
    async def tasks(status: str | None = None):
        from .control_models import HumanTask
        items = await control.list("human_task", HumanTask)
        if status:
            items = [item for item in items if item.status == status]
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.post("/tasks/{task_id}", dependencies=[operator])
    async def update_task(task_id: str, body: TaskAction, principal: Principal = operator):
        item = await call(control.update_task(task_id, access.actor(principal, body.actor), body.action, body.resolution))
        return item.model_dump(mode="json")

    @router.get("/notifications/rules", dependencies=[viewer])
    async def notification_rules():
        return {"items": [item.model_dump(mode="json") for item in await control.list("notification_rule", NotificationRule)]}

    @router.post("/notifications/rules", dependencies=[operator])
    async def save_notification_rule(rule: NotificationRule, principal: Principal = operator):
        values = rule.model_dump()
        values["created_by"] = access.actor(principal, rule.created_by)
        if rule.channel in {"webhook", "slack", "teams"}:
            # Validate scheme/allowlist without sending or revealing a secret destination.
            control.notifications._url(rule)
        return (await control.save_notification_rule(**values)).model_dump(mode="json")

    @router.get("/notifications/deliveries", dependencies=[viewer])
    async def notification_deliveries():
        from .control_models import NotificationDelivery
        return {"items": [item.model_dump(mode="json") for item in await control.list("notification_delivery", NotificationDelivery)]}

    @router.post("/notifications/dispatch", dependencies=[operator])
    async def dispatch_notifications():
        return await control.dispatch_notifications()

    @router.get("/events", dependencies=[viewer])
    async def live_events(after: int = 0, limit: int = 200):
        items = await control.store.events(max(0, after), min(max(limit, 1), 500))
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.get("/events/stream", dependencies=[viewer])
    async def event_stream(request: Request, after: int = 0):
        cursor = after
        header = request.headers.get("last-event-id", "")
        if header.isdigit():
            cursor = max(cursor, int(header))

        async def stream():
            nonlocal cursor
            idle = 0
            while not await request.is_disconnected():
                items = await control.store.events(cursor, 200)
                for item in items:
                    cursor = item.sequence
                    yield f"id: {item.sequence}\nevent: {item.event_type}\ndata: {item.model_dump_json()}\n\n"
                idle = 0 if items else idle + 1
                if idle >= 15:
                    yield ": keepalive\n\n"
                    idle = 0
                await asyncio.sleep(1)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })

    @router.get("/connectors", dependencies=[viewer])
    async def connectors():
        from .control_models import ConnectorManifest
        return {"items": [item.model_dump(mode="json") for item in await control.list("connector", ConnectorManifest)]}

    @router.post("/connectors", dependencies=[developer])
    async def register_connector(manifest: dict[str, Any], principal: Principal = developer):
        entry_point = str(manifest.get("entry_point", ""))
        if entry_point and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*", entry_point):
            raise HTTPException(status_code=422, detail="entry_point must be a versioned module:Class manifest reference")
        manifest["created_by"] = access.actor(principal, str(manifest.get("created_by", "")))
        # Registration stores metadata only. Connector code is never imported or executed by this endpoint.
        return (await control.register_connector(**manifest)).model_dump(mode="json")

    @router.get("/templates", dependencies=[viewer])
    async def templates():
        from .control_models import IntegrationTemplate
        return {"items": [item.model_dump(mode="json") for item in await control.list("template", IntegrationTemplate)]}

    @router.post("/templates", dependencies=[developer])
    async def save_template(template: dict[str, Any], principal: Principal = developer):
        template["created_by"] = access.actor(principal, str(template.get("created_by", "")))
        return (await control.save_template(**template)).model_dump(mode="json")

    @router.get("/reconciliation/runs", dependencies=[viewer])
    async def reconciliation_runs():
        return {"items": [item.model_dump(mode="json") for item in await control.list("reconciliation_run", ReconciliationRun)]}

    @router.get("/reconciliation/findings", dependencies=[viewer])
    async def reconciliation_findings(status: str | None = None):
        items = await control.list("reconciliation_finding", ReconciliationFinding)
        if status:
            items = [item for item in items if item.status == status]
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.post("/reconciliation/runs", dependencies=[operator])
    async def run_reconciliation(body: ReconciliationBody, principal: Principal = operator):
        return (await call(control.run_reconciliation(body.route, access.actor(principal, body.actor), body.limit))).model_dump(mode="json")

    @router.post("/reconciliation/findings/{finding_id}", dependencies=[operator])
    async def resolve_finding(finding_id: str, body: FindingDecision, principal: Principal = operator):
        item = await call(control.resolve_finding(finding_id, access.actor(principal, body.actor), body.decision, body.merged))
        return item.model_dump(mode="json")

    @router.get("/sessions", dependencies=[viewer])
    async def sessions():
        from .control_models import BrowserSessionInfo
        return {"items": [item.model_dump(mode="json") for item in await control.list("browser_session", BrowserSessionInfo)]}

    @router.post("/sessions", dependencies=[operator])
    async def save_session(body: SessionBody):
        return (await control.save_session(**body.model_dump())).model_dump(mode="json")

    @router.post("/sessions/{session_id}", dependencies=[operator])
    async def transition_session(session_id: str, body: SessionTransition, principal: Principal = operator):
        item = await call(control.transition_session(session_id, body.state, access.actor(principal, body.actor), body.detail))
        return item.model_dump(mode="json")

    @router.get("/changes", dependencies=[developer])
    async def changes():
        from .control_models import ChangeRequest
        return {"items": [item.model_dump(mode="json") for item in await control.list("change_request", ChangeRequest)]}

    @router.post("/changes", dependencies=[developer])
    async def create_change(body: ChangeBody, principal: Principal = developer):
        item = await call(control.create_change(body.title, body.environment, body.configuration, access.actor(principal, body.actor)))
        return item.model_dump(mode="json")

    @router.post("/changes/{change_id}/approve", dependencies=[approver])
    async def approve_change(change_id: str, principal: Principal = approver):
        return (await call(control.approve_change(change_id, principal.subject))).model_dump(mode="json")

    @router.post("/changes/{change_id}/activate", dependencies=[approver])
    async def activate_change(change_id: str, principal: Principal = approver):
        return (await call(control.activate_change(change_id, principal.subject))).model_dump(mode="json")

    @router.get("/documents", dependencies=[viewer])
    async def documents():
        return {"items": [item.model_dump(mode="json") for item in await control.scan_documents()]}

    @router.post("/documents/{review_id}/correct", dependencies=[operator])
    async def correct_document(review_id: str, body: DocumentCorrection, principal: Principal = operator):
        item = await call(control.correct_document(review_id, access.actor(principal, body.actor), body.fields))
        return item.model_dump(mode="json")

    @router.post("/documents/{review_id}/approve", dependencies=[approver])
    async def approve_document(review_id: str, body: DocumentApproval, principal: Principal = approver):
        item = await call(control.approve_document(review_id, access.actor(principal, body.actor), body.publish))
        return item.model_dump(mode="json")

    @router.post("/documents/{review_id}/reject", dependencies=[approver])
    async def reject_document(review_id: str, body: DocumentRejection, principal: Principal = approver):
        item = await call(control.reject_document(review_id, access.actor(principal, body.actor), body.resolution))
        return item.model_dump(mode="json")

    @router.get("/selectors", dependencies=[viewer])
    async def selectors():
        from .control_models import SelectorSuggestion
        return {"items": [item.model_dump(mode="json") for item in await control.list("selector_suggestion", SelectorSuggestion)]}

    @router.post("/selectors", dependencies=[developer])
    async def suggest_selector(body: SelectorBody, principal: Principal = developer):
        values = body.model_dump()
        values["actor"] = access.actor(principal, body.actor)
        return (await call(control.suggest_selector(**values))).model_dump(mode="json")

    @router.post("/selectors/{suggestion_id}", dependencies=[approver])
    async def resolve_selector(suggestion_id: str, body: SelectorDecision, principal: Principal = approver):
        item = await call(control.resolve_selector(suggestion_id, access.actor(principal, body.actor), body.decision))
        return item.model_dump(mode="json")

    @router.get("/workflows/{workflow_id}/debug", dependencies=[viewer])
    async def debug_workflow(workflow_id: str):
        workflow = await workflows.get(workflow_id)
        if workflow is None:
            raise HTTPException(status_code=404, detail="Unknown workflow")
        return workflows.debug_evidence(workflow)

    @router.post("/workflows/{workflow_id}/revisions", dependencies=[developer])
    async def revise_workflow(workflow_id: str, body: RevisionBody, principal: Principal = developer):
        item = await call(workflows.create_revision(
            workflow_id, access.actor(principal, body.actor), steps=body.steps, verify=body.verify,
        ))
        return item.model_dump(mode="json")

    return router
