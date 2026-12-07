from __future__ import annotations

import asyncio
import base64
import json
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .access import AccessManager, Principal
from .config import BrowserStep
from .control_models import (
    ActionRule, DocumentIntelligenceJob, DocumentMappingProfile, DocumentSchema,
    FieldMapping, NotificationRule, ReconciliationFinding, ReconciliationRun,
)
from .mapping import mapping_preview
from .models import BridgeEvent, SystemName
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
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    actor: str = Field(default="", max_length=200)


class DocumentIntake(BaseModel):
    # Any registered platform name; submit_document() still refuses a source with no document trigger.
    source: SystemName = "custom_app"
    event_type: str = Field(default="document.uploaded", min_length=1, max_length=200)
    record_id: str = Field(min_length=1, max_length=200)
    version: str = Field(default="1", min_length=1, max_length=200)
    event_id: str = Field(default="", max_length=200)
    correlation_id: str = Field(default="", max_length=200)
    document_id: str = Field(default="", max_length=200)
    document_ref: str = Field(default="", max_length=64)
    content_base64: str = ""
    client_id: str = Field(default="", max_length=100)
    document_type: str = Field(default="", max_length=100)
    schema_id: str = Field(default="", max_length=200)
    schema_version: int | None = Field(default=None, ge=1)
    profile_id: str = Field(default="", max_length=200)
    profile_version: int | None = Field(default=None, ge=1)


class DocumentPolicyActivation(BaseModel):
    version: int | None = Field(default=None, ge=1)
    actor: str = Field(default="", max_length=200)


class DocumentApproval(BaseModel):
    publish: bool = True
    actor: str = Field(default="", max_length=200)


class DocumentRejection(BaseModel):
    resolution: str = Field(min_length=1, max_length=2000)
    actor: str = Field(default="", max_length=200)


class TrainingSampleBody(BaseModel):
    content_base64: str = Field(min_length=1)
    filename: str = Field(min_length=1, max_length=500)
    client_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=100)
    document_type: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)
    schema_id: str
    schema_version: int | None = Field(default=None, ge=1)
    profile_id: str
    profile_version: int | None = Field(default=None, ge=1)
    split: Literal["training", "evaluation"] = "training"


class TrainingAnnotation(BaseModel):
    expected_fields: dict[str, Any]
    accepted_aliases: dict[str, list[str]] = Field(default_factory=dict)
    rejected_aliases: dict[str, list[str]] = Field(default_factory=dict)
    absent_fields: list[str] = Field(default_factory=list)
    actor: str = Field(default="", max_length=200)


class TrainingEvaluationBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    schema_id: str
    schema_version: int = Field(ge=1)
    profile_id: str
    profile_version: int = Field(ge=1)
    sample_ids: list[str] = Field(min_length=1, max_length=500)
    baseline_evaluation_id: str = ""
    actor: str = Field(default="", max_length=200)


class ActionEventPreview(BaseModel):
    event_type: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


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
        from pydantic import ValidationError
        try:
            return await operation
        except ValidationError as exc:
            # a ValueError subclass: bad input is a 422 with readable field problems, not a 409 conflict
            problems = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or 'body'}: {err['msg']}" for err in exc.errors())
            raise HTTPException(status_code=422, detail=f"Invalid {exc.title}: {problems}") from exc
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
            "actions": runtime.config.actions.enabled,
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
            try:
                control.notifications._url(rule)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return (await call(control.save_notification_rule(**values))).model_dump(mode="json")

    @router.get("/notifications/deliveries", dependencies=[viewer])
    async def notification_deliveries():
        from .control_models import NotificationDelivery
        return {"items": [item.model_dump(mode="json") for item in await control.list("notification_delivery", NotificationDelivery)]}

    @router.post("/notifications/dispatch", dependencies=[operator])
    async def dispatch_notifications():
        return await control.dispatch_notifications()

    @router.get("/actions/rules", dependencies=[viewer])
    async def action_rules():
        return {"items": [item.model_dump(mode="json") for item in await control.list_action_rules()]}

    @router.post("/actions/rules", dependencies=[developer])
    async def save_action_rule(rule: ActionRule, principal: Principal = developer):
        values = rule.model_dump(exclude={"created_by", "approved_by", "status"})
        if "version" not in rule.model_fields_set:
            values.pop("version", None)          # the model defaults to 1; a new draft takes the next free version
        item = await call(control.save_action_rule(access.actor(principal, rule.created_by), **values))
        return item.model_dump(mode="json")

    @router.post("/actions/rules/{rule_id}/activate", dependencies=[approver])
    async def activate_action_rule(rule_id: str, body: DocumentPolicyActivation, principal: Principal = approver):
        item = await call(control.activate_action_rule(rule_id, access.actor(principal, body.actor), body.version))
        return item.model_dump(mode="json")

    @router.get("/actions/runs", dependencies=[viewer])
    async def action_runs(status: str | None = None):
        items = await control.list_action_runs()
        if status:
            items = [item for item in items if item.status == status]
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.get("/actions/runs/{run_id}", dependencies=[viewer])
    async def action_run(run_id: str):
        item = await control.get_action_run(run_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown action run")
        return item.model_dump(mode="json")

    @router.post("/actions/preview", dependencies=[developer])
    async def preview_actions(body: ActionEventPreview):
        result = await control.preview_action_event(body.event_type, body.payload)
        return {
            "matched": result["matched"],
            "rules": [{"rule": item["rule"].model_dump(mode="json"), "context": item["context"]} for item in result["rules"]],
        }

    @router.post("/actions/dispatch", dependencies=[operator])
    async def dispatch_actions():
        return {"items": await control.dispatch_actions()}

    @router.post("/actions/runs/{run_id}/approve", dependencies=[approver])
    async def approve_action_run(run_id: str, body: DocumentPolicyActivation, principal: Principal = approver):
        item = await call(control.approve_action_run(run_id, access.actor(principal, body.actor)))
        return item.model_dump(mode="json")

    @router.post("/actions/runs/{run_id}/replay", dependencies=[operator])
    async def replay_action_run(run_id: str, body: DocumentPolicyActivation, principal: Principal = operator):
        item = await call(control.replay_action_run(run_id, access.actor(principal, body.actor)))
        return item.model_dump(mode="json")

    @router.post("/actions/runs/{run_id}/cancel", dependencies=[operator])
    async def cancel_action_run(run_id: str, body: DocumentPolicyActivation, principal: Principal = operator):
        item = await call(control.cancel_action_run(run_id, access.actor(principal, body.actor)))
        return item.model_dump(mode="json")

    @router.get("/events", dependencies=[viewer])
    async def live_events(after: int = 0, limit: int = 200, latest: bool = False):
        bounded = min(max(limit, 1), 500)
        # latest=true: the newest events, newest first (the console's opening view); otherwise ascending after a cursor.
        items = await (control.store.latest_events(bounded) if latest else control.store.events(max(0, after), bounded))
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
        return (await call(control.register_connector(**manifest))).model_dump(mode="json")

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

    @router.post("/documents/intake", dependencies=[operator])
    async def submit_document(body: DocumentIntake):
        if bool(body.content_base64) == bool(body.document_ref):
            raise HTTPException(status_code=422, detail="Supply exactly one of content_base64 or document_ref")
        reference = body.document_ref
        if body.content_base64:
            encoded_limit = 4 * ((runtime.config.documents.max_file_bytes + 2) // 3) + 4
            if len(body.content_base64) > encoded_limit:
                raise HTTPException(status_code=413, detail="Encoded document exceeds the configured size limit")
            try:
                content = base64.b64decode(body.content_base64, validate=True)
                reference, _ = control.document_repository.put(content)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        payload = {
            key: value for key, value in {
                "document_id": body.document_id, "document_ref": reference,
                "client_id": body.client_id, "document_type": body.document_type,
                "schema_id": body.schema_id, "schema_version": body.schema_version,
                "profile_id": body.profile_id, "profile_version": body.profile_version,
            }.items() if value not in (None, "")
        }
        event = BridgeEvent(
            event_id=body.event_id or str(uuid.uuid4()), event_type=body.event_type,
            origin=body.source, source_record_id=body.record_id, source_version=body.version,
            correlation_id=body.correlation_id or str(uuid.uuid4()), payload=payload,
        )
        return (await call(control.submit_document(event))).model_dump(mode="json")

    @router.get("/documents/triggers", dependencies=[viewer])
    async def document_triggers():
        """Which sources and event types the intake accepts (the console offers these as choices)."""
        documents = runtime.config.documents
        items = [item.model_dump(mode="json") for item in documents.triggers] if documents.enabled else []
        return {"items": items}

    @router.get("/documents/jobs", dependencies=[viewer])
    async def document_jobs(status: str | None = None, limit: int = 500):
        items = await control.list_document_jobs(min(max(limit, 1), 5000))
        if status:
            items = [item for item in items if item.status == status]
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.get("/documents/jobs/{job_id}", dependencies=[viewer])
    async def document_job(job_id: str):
        item = await control.get("document_job", job_id, DocumentIntelligenceJob)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown document job")
        return item.model_dump(mode="json")

    @router.get("/documents/schemas", dependencies=[viewer])
    async def document_schemas():
        items = await control.list("document_schema", DocumentSchema, 5000)
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.post("/documents/schemas", dependencies=[developer])
    async def create_document_schema(values: dict[str, Any], principal: Principal = developer):
        item = await call(control.save_document_schema(access.actor(principal, str(values.get("created_by", ""))), **{
            key: value for key, value in values.items() if key not in {"created_by", "approved_by", "status"}
        }))
        return item.model_dump(mode="json")

    @router.post("/documents/schemas/{schema_id}/activate", dependencies=[approver])
    async def activate_document_schema(schema_id: str, body: DocumentPolicyActivation, principal: Principal = approver):
        item = await call(control.activate_document_schema(schema_id, access.actor(principal, body.actor), body.version, admin=principal.is_admin))
        return item.model_dump(mode="json")

    @router.get("/documents/profiles", dependencies=[viewer])
    async def document_profiles():
        items = await control.list("document_profile", DocumentMappingProfile, 5000)
        return {"items": [item.model_dump(mode="json") for item in items]}

    @router.post("/documents/profiles", dependencies=[developer])
    async def create_document_profile(values: dict[str, Any], principal: Principal = developer):
        item = await call(control.save_document_profile(access.actor(principal, str(values.get("created_by", ""))), **{
            key: value for key, value in values.items() if key not in {"created_by", "approved_by", "status"}
        }))
        return item.model_dump(mode="json")

    @router.post("/documents/profiles/{profile_id}/activate", dependencies=[approver])
    async def activate_document_profile(profile_id: str, body: DocumentPolicyActivation, principal: Principal = approver):
        item = await call(control.activate_document_profile(profile_id, access.actor(principal, body.actor), body.version, admin=principal.is_admin))
        return item.model_dump(mode="json")

    @router.get("/documents/training/samples", dependencies=[viewer])
    async def training_samples():
        return {"items": [item.model_dump(mode="json") for item in await control.list_training_samples()]}

    @router.post("/documents/training/samples", dependencies=[operator])
    async def create_training_sample(body: TrainingSampleBody, principal: Principal = operator):
        encoded_limit = 4 * ((runtime.config.documents.max_file_bytes + 2) // 3) + 4
        if len(body.content_base64) > encoded_limit:
            raise HTTPException(status_code=413, detail="Encoded training document exceeds the configured size limit")
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Training content is not valid base64") from exc
        item = await call(control.create_training_sample(
            access.actor(principal), content=content, **body.model_dump(exclude={"content_base64"}),
        ))
        return item.model_dump(mode="json")

    @router.get("/documents/training/samples/{sample_id}/content", dependencies=[viewer])
    async def training_sample_content(sample_id: str):
        item = await control.get_training_sample(sample_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown training sample")
        return FileResponse(
            control.document_repository.path(item.document_ref), media_type=item.media_type or "application/octet-stream",
            filename=item.filename, content_disposition_type="inline",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.post("/documents/training/samples/{sample_id}/annotate", dependencies=[operator])
    async def annotate_training_sample(sample_id: str, body: TrainingAnnotation, principal: Principal = operator):
        item = await call(control.annotate_training_sample(
            sample_id, access.actor(principal, body.actor), **body.model_dump(exclude={"actor"}),
        ))
        return item.model_dump(mode="json")

    @router.post("/documents/training/samples/{sample_id}/revision", dependencies=[operator])
    async def build_training_revision(sample_id: str, body: DocumentPolicyActivation, principal: Principal = operator):
        result = await call(control.build_training_revision(sample_id, access.actor(principal, body.actor)))
        return {"profile": result["profile"].model_dump(mode="json"), "schema": result["schema"].model_dump(mode="json")}

    @router.get("/documents/training/evaluations", dependencies=[viewer])
    async def training_evaluations():
        return {"items": [item.model_dump(mode="json") for item in await control.list_document_evaluations()]}

    @router.post("/documents/training/evaluations", dependencies=[operator])
    async def evaluate_training_policy(body: TrainingEvaluationBody, principal: Principal = operator):
        item = await call(control.evaluate_training_policy(
            access.actor(principal, body.actor), **body.model_dump(exclude={"actor"}),
        ))
        return item.model_dump(mode="json")

    @router.get("/documents/{review_id}/content", dependencies=[viewer])
    async def document_content(review_id: str, preview: bool = False):
        path, media_type, filename = await call(control.document_content(review_id, preview))
        return FileResponse(
            path, media_type=media_type, filename=filename, content_disposition_type="inline",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/documents", dependencies=[viewer])
    async def documents():
        return {"items": [item.model_dump(mode="json") for item in await control.scan_documents()]}

    @router.post("/documents/{review_id}/correct", dependencies=[operator])
    async def correct_document(review_id: str, body: DocumentCorrection, principal: Principal = operator):
        item = await call(control.correct_document(
            review_id, access.actor(principal, body.actor), body.fields, body.aliases,
        ))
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
