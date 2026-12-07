from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .control_models import (
    BrowserSessionInfo, ChangeRequest, ConnectorManifest, DocumentIntelligenceJob,
    DocumentMappingProfile, DocumentReview, DocumentSchema, HumanTask,
    IntegrationTemplate, LiveEvent, NotificationDelivery, NotificationRule,
    ReconciliationFinding, ReconciliationRun, SelectorSuggestion,
)
from .actions import EventActionMixin
from .control_store import ControlStore
from .document_control import DocumentControlMixin
from .documents.intelligence import validate_canonical_values
from .documents.repository import DocumentRepository
from .mapping import transform_payload
from .models import BridgeEvent, EventLedgerEntry, utc_now
from .notifications import NotificationDispatcher
from .preflight import PreflightService
from .promotion import PromotionService
from .sessions import BrowserSessionManager, SecretResolver
from .training import DocumentTrainingMixin

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class ControlPlaneService(DocumentControlMixin, DocumentTrainingMixin, EventActionMixin):
    """Durable operator services; never stores legacy credentials or browser cookies."""

    def __init__(self, runtime, store: ControlStore):
        self.runtime = runtime
        self.store = store
        self.preflight = PreflightService(runtime)
        self.notifications = NotificationDispatcher(runtime.config.notifications)
        self.promotion = PromotionService(runtime.config.promotion)
        self.sessions = BrowserSessionManager(runtime.config.sessions)
        self.secrets = SecretResolver(runtime.config.sessions)
        self.document_repository = DocumentRepository(runtime.config.documents)
        self._document_policy_lock = asyncio.Lock()

    async def start(self) -> None:
        await self.store.start()

    async def close(self) -> None:
        await self.store.close()

    async def put(
        self, kind: str, record_id: str, model: BaseModel, *, insert_only: bool = False,
        expected_revision: int | None = None,
    ) -> None:
        await self.store.put(
            kind, record_id, model.model_dump(mode="json"), insert_only=insert_only,
            expected_revision=expected_revision,
        )

    async def get(self, kind: str, record_id: str, model: type[T]) -> T | None:
        value = await self.store.get(kind, record_id)
        return model.model_validate(value) if value is not None else None

    async def list(self, kind: str, model: type[T], limit: int = 500) -> list[T]:
        values = await self.store.list(kind, limit)
        return [model.model_validate(value) for value in values]

    async def audit(self, action: str, actor: str, reference: str, details: dict[str, Any] | None = None) -> None:
        await self.runtime.store.audit("control_plane", reference or None, action, {
            "actor": actor, **(details or {}),
        })

    async def publish(self, event_type: str, *, platform: str = "", route: str = "", reference_id: str = "", detail: str = "") -> LiveEvent:
        event = LiveEvent(
            event_type=event_type, platform=platform, route=route,
            reference_id=reference_id[:200], detail=detail[:1000],
        )
        try:
            event = await self.store.append_event(event)
            await self._queue_notifications(event)
            await self.enqueue_actions(self._live_context(event))
            return event
        except Exception:
            # Operational streaming and notifications must never alter event delivery authority.
            log.warning("Control-plane event publication failed", exc_info=True)
            return event

    async def run_preflight(self, platforms: list[str], online: bool, actor: str):
        report = await self.preflight.run(platforms, online, actor)
        await self.put("preflight", report.report_id, report)
        await self.audit("preflight_completed", actor, report.report_id, {"status": report.status, "online": online})
        await self.publish("preflight.completed", reference_id=report.report_id, detail=report.status)
        return report

    async def create_task(self, **values: Any) -> HumanTask:
        task = HumanTask(task_id=str(uuid.uuid4()), **values)
        await self.put("human_task", task.task_id, task, insert_only=True)
        await self.audit("human_task_created", task.created_by, task.task_id, {"kind": task.kind})
        await self.publish("human_task.created", platform=task.platform or "", route=task.route, reference_id=task.task_id, detail=task.title)
        return task

    async def update_task(self, task_id: str, actor: str, action: str, resolution: str = "") -> HumanTask:
        task = await self.get("human_task", task_id, HumanTask)
        if task is None:
            raise ValueError("Unknown human task")
        if action == "assign":
            if task.status not in {"open", "assigned"}:
                raise ValueError("Only open tasks can be assigned")
            task.status, task.assignee = "assigned", actor
        elif action in {"resolve", "cancel"}:
            if task.status in {"resolved", "cancelled"}:
                raise ValueError("Task is already closed")
            if action == "resolve" and not resolution:
                raise ValueError("Resolution requires a resolution note")
            task.status = "resolved" if action == "resolve" else "cancelled"
            task.resolution = resolution
        else:
            raise ValueError("Unknown task action")
        task.updated_at = utc_now().isoformat()
        await self.put("human_task", task.task_id, task)
        await self.audit(f"human_task_{task.status}", actor, task.task_id, {"resolution": resolution})
        await self.publish(f"human_task.{task.status}", platform=task.platform or "", reference_id=task_id)
        return task

    async def save_notification_rule(self, **values: Any) -> NotificationRule:
        rule = NotificationRule(rule_id=values.pop("rule_id", None) or str(uuid.uuid4()), **values)
        await self.put("notification_rule", rule.rule_id, rule)
        await self.audit("notification_rule_saved", rule.created_by, rule.rule_id, {"channel": rule.channel})
        return rule

    async def _queue_notifications(self, event: LiveEvent) -> None:
        for rule in await self.list("notification_rule", NotificationRule):
            if not rule.enabled or not any(fnmatch.fnmatch(event.event_type, pattern) for pattern in rule.event_patterns):
                continue
            # One incident per rule/platform/route during the configured window.
            window = int(time.time() // (rule.dedup_minutes * 60))
            identity = f"{rule.rule_id}:{event.event_type}:{event.platform}:{event.route}:{window}"
            dedup = hashlib.sha256(identity.encode()).hexdigest()
            delivery = NotificationDelivery(
                delivery_id=str(uuid.uuid5(uuid.NAMESPACE_URL, identity)), rule_id=rule.rule_id,
                event_type=event.event_type, dedup_key=dedup,
            )
            try:
                await self.put("notification_delivery", delivery.delivery_id, delivery, insert_only=True)
            except ValueError:
                continue

    async def dispatch_notifications(self) -> dict[str, int]:
        results = {"sent": 0, "failed": 0, "pending": 0}
        deliveries = await self.list("notification_delivery", NotificationDelivery)
        for delivery in deliveries:
            if delivery.status != "pending":
                continue
            if delivery.attempts >= self.runtime.config.notifications.max_attempts:
                delivery.status = "failed"
                await self.put("notification_delivery", delivery.delivery_id, delivery)
                results["failed"] += 1
                continue
            rule = await self.get("notification_rule", delivery.rule_id, NotificationRule)
            if rule is None or not rule.enabled:
                continue
            event = LiveEvent(event_type=delivery.event_type, reference_id=delivery.delivery_id)
            try:
                await self.notifications.send(rule, event)
                delivery.status = "sent"
                delivery.delivered_at = utc_now().isoformat()
                delivery.detail = ""
                results["sent"] += 1
            except Exception as exc:
                delivery.attempts += 1
                delivery.detail = f"{type(exc).__name__}: {str(exc)[:500]}"
                if delivery.attempts >= self.runtime.config.notifications.max_attempts:
                    delivery.status = "failed"
                    results["failed"] += 1
                else:
                    results["pending"] += 1
            await self.put("notification_delivery", delivery.delivery_id, delivery)
        return results

    async def register_connector(self, **values: Any) -> ConnectorManifest:
        connector = ConnectorManifest(connector_id=values.pop("connector_id", None) or str(uuid.uuid4()), **values)
        await self.put("connector", connector.connector_id, connector)
        await self.audit("connector_registered", connector.created_by, connector.connector_id, {"version": connector.version, "modes": connector.modes})
        await self.publish("connector.registered", reference_id=connector.connector_id, detail=f"{connector.name} v{connector.version}")
        return connector

    async def save_template(self, **values: Any) -> IntegrationTemplate:
        template = IntegrationTemplate(template_id=values.pop("template_id", None) or str(uuid.uuid4()), **values)
        await self.put("template", template.template_id, template)
        await self.audit("template_saved", template.created_by, template.template_id, {"approved": template.approved})
        return template

    async def run_reconciliation(self, route_name: str, actor: str, limit: int = 100) -> ReconciliationRun:
        route = next((item for item in self.runtime.config.routes if item.name == route_name), None)
        if route is None:
            raise ValueError("Unknown route")
        if route.source not in self.runtime.sources or route.target not in self.runtime.sources:
            raise ValueError("Reconciliation requires readable source views on both platforms")
        run = ReconciliationRun(run_id=str(uuid.uuid4()), route=route_name, actor=actor)
        try:
            source_rows = await self.runtime.sources[route.source].fetch()
            from .reconcile import fetch_target_rows
            target_rows = await fetch_target_rows(self.runtime, route)
            target_index = {row.record_id: row for row in target_rows}
            target_fields = [rule.target for rule in route.mappings] or route.fields
            seen_targets: dict[str, str] = {}
            for observation in source_rows:
                if observation.event_type != route.event_type or run.scanned >= limit:
                    continue
                run.scanned += 1
                source_payload = transform_payload(observation.payload, route.mappings) if route.mappings else {
                    key: value for key, value in observation.payload.items() if not route.fields or key in route.fields
                }
                mapping = await self.runtime.store.get_mapping(route, observation.record_id)
                linked = await self.runtime.store.get_linked_record(route.source, observation.record_id, route.target)
                target_id = mapping.target_record_id if mapping else linked or observation.record_id
                if target_id in seen_targets:
                    await self._finding(run, route, observation.record_id, target_id, "duplicate_mapping", source_payload, {})
                    continue
                seen_targets[target_id] = observation.record_id
                target = target_index.get(target_id)
                target_payload = {
                    key: value for key, value in (target.payload if target else {}).items()
                    if not target_fields or key in target_fields
                }
                if target is None:
                    await self._finding(run, route, observation.record_id, target_id, "missing_target", source_payload, {})
                elif source_payload != target_payload:
                    await self._finding(run, route, observation.record_id, target_id, "field_mismatch", source_payload, target_payload)
            run.findings = sum(item.run_id == run.run_id for item in await self.list("reconciliation_finding", ReconciliationFinding))
        except Exception as exc:
            run.status = "failed"
            run.detail = f"{type(exc).__name__}: {str(exc)[:500]}"
        await self.put("reconciliation_run", run.run_id, run)
        await self.audit("reconciliation_completed", actor, run.run_id, {"route": route_name, "status": run.status, "scanned": run.scanned})
        await self.publish("reconciliation.completed", route=route_name, reference_id=run.run_id, detail=run.status)
        return run

    async def _finding(self, run: ReconciliationRun, route, source_id: str, target_id: str, kind: str, source: dict, target: dict) -> None:
        finding_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"reconcile:{route.name}:{source_id}:{target_id}:{kind}"))
        finding = ReconciliationFinding(
            finding_id=finding_id, run_id=run.run_id, route=route.name,
            source_record_id=source_id, target_record_id=target_id, kind=kind,
            source=source, target=target,
        )
        await self.put("reconciliation_finding", finding_id, finding)

    async def resolve_finding(self, finding_id: str, actor: str, decision: str, merged: dict[str, Any] | None = None) -> ReconciliationFinding:
        finding = await self.get("reconciliation_finding", finding_id, ReconciliationFinding)
        if finding is None or finding.status != "open":
            raise ValueError("Reconciliation finding is not open")
        route = next(item for item in self.runtime.config.routes if item.name == finding.route)
        if decision == "ignore":
            finding.status, finding.resolution, finding.actor = "ignored", "operator_ignored", actor
        else:
            if decision not in {"source_wins", "target_wins", "merge"}:
                raise ValueError("Unknown reconciliation decision")
            if route.conflict_policy == "manual" and decision != "merge" and merged is None:
                raise ValueError("Manual conflict policy requires a merge or explicit field decision")
            selected_route = route
            if decision == "target_wins":
                reverse = next((item for item in self.runtime.config.routes if item.source == route.target and item.target == route.source), None)
                if reverse is None:
                    raise ValueError("Target-wins requires a reverse route")
                selected_route = reverse
                payload = finding.target
                origin, record_id = route.target, finding.target_record_id
            else:
                payload = {**finding.source, **(merged or {})} if decision == "merge" else finding.source
                origin, record_id = route.source, finding.source_record_id
            event = BridgeEvent(
                event_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"reconciliation-resolution:{finding_id}:{decision}")),
                event_type=selected_route.event_type, origin=origin, source_record_id=record_id,
                source_version=utc_now().isoformat(), payload=payload,
            )
            await self.runtime.bus.publish(event)
            finding.status, finding.resolution, finding.actor = "queued", decision, actor
            for transition in ("received", "accepted", "published", "replayed"):
                await self.runtime.store.record_event(EventLedgerEntry(
                    event_id=event.event_id, route_name=selected_route.name, transition=transition, source=origin,
                    target=selected_route.target, event_type=event.event_type, source_record_id=record_id,
                    detail=f"reconciliation:{decision}" if transition == "replayed" else "",
                ))
        finding.resolved_at = utc_now().isoformat()
        await self.put("reconciliation_finding", finding_id, finding)
        await self.audit("reconciliation_resolved", actor, finding_id, {"decision": decision})
        await self.publish("reconciliation.resolved", route=route.name, reference_id=finding_id, detail=decision)
        return finding

    async def save_session(self, **values: Any) -> BrowserSessionInfo:
        session = BrowserSessionInfo(session_id=values.pop("session_id", None) or str(uuid.uuid4()), **values)
        await self.put("browser_session", session.session_id, session)
        await self.audit("browser_session_saved", "system", session.session_id, {"platform": session.platform, "state": session.state})
        await self.publish("session.changed", platform=session.platform, reference_id=session.session_id, detail=session.state)
        return session

    async def transition_session(self, session_id: str, state: str, actor: str, detail: str = "") -> BrowserSessionInfo:
        session = await self.get("browser_session", session_id, BrowserSessionInfo)
        if session is None:
            raise ValueError("Unknown browser session")
        if state not in {"healthy", "expired", "quarantined", "revoked"}:
            raise ValueError("Invalid session state")
        if state == "revoked":
            self.sessions.revoke_local_state(session.storage_reference)
        session.state = state
        session.detail = detail[:1000]
        session.generation += 1
        session.last_probe_at = utc_now().isoformat()
        session.updated_at = utc_now().isoformat()
        await self.put("browser_session", session_id, session)
        await self.audit(f"browser_session_{state}", actor, session_id, {"generation": session.generation})
        await self.publish(f"session.{state}", platform=session.platform, reference_id=session_id)
        return session

    async def create_change(self, title: str, environment: str, configuration: dict[str, Any], actor: str) -> ChangeRequest:
        change = self.promotion.create(title, environment, configuration, actor)
        await self.put("change_request", change.change_id, change)
        await self.audit("change_validated", actor, change.change_id, {"environment": environment, "sha256": change.sha256})
        return change

    async def approve_change(self, change_id: str, actor: str) -> ChangeRequest:
        change = await self.get("change_request", change_id, ChangeRequest)
        if change is None:
            raise ValueError("Unknown change request")
        change = self.promotion.approve(change, actor)
        await self.put("change_request", change_id, change)
        await self.audit("change_approved", actor, change_id)
        await self.publish("change.approved", reference_id=change_id)
        return change

    async def activate_change(self, change_id: str, actor: str) -> ChangeRequest:
        change = await self.get("change_request", change_id, ChangeRequest)
        if change is None:
            raise ValueError("Unknown change request")
        if change.approved_by != actor:
            raise ValueError("The recorded approver must activate the change")
        change = await self.promotion.activate(change)
        await self.put("change_request", change_id, change)
        await self.audit("change_activated", actor, change_id, {"artifact_path": change.artifact_path, "git_commit": change.git_commit})
        await self.publish("change.activated", reference_id=change_id, detail="controlled restart required")
        return change

    async def register_document_review(self, *, trigger, event: BridgeEvent, result, result_path: Path) -> DocumentReview:
        return await super().register_document_review(
            trigger=trigger, event=event, result=result, result_path=result_path,
        )

    async def scan_documents(self) -> list[DocumentReview]:
        return await super().scan_documents()

    async def correct_document(
        self, review_id: str, actor: str, fields: dict[str, Any],
        aliases: dict[str, list[str]] | None = None,
    ) -> DocumentReview:
        return await super().correct_document(review_id, actor, fields, aliases)

    async def approve_document(self, review_id: str, actor: str, publish: bool = True) -> DocumentReview:
        return await super().approve_document(review_id, actor, publish)

    async def reject_document(self, review_id: str, actor: str, resolution: str) -> DocumentReview:
        return await super().reject_document(review_id, actor, resolution)

    async def suggest_selector(self, **values: Any) -> SelectorSuggestion:
        suggestion = SelectorSuggestion(suggestion_id=str(uuid.uuid4()), **values)
        if suggestion.confidence < 0.5:
            raise ValueError("Selector suggestions require at least 0.5 confidence")
        if not await self.runtime.store.get_workflow(suggestion.workflow_id):
            raise ValueError("Unknown workflow")
        await self.put("selector_suggestion", suggestion.suggestion_id, suggestion)
        await self.audit("selector_suggested", suggestion.actor, suggestion.suggestion_id, {"strategy": suggestion.strategy})
        await self.create_task(
            kind="selector", title="Review vision-assisted selector repair",
            workflow_id=suggestion.workflow_id, evidence={"suggestion_id": suggestion.suggestion_id},
            created_by=suggestion.actor,
        )
        return suggestion

    async def resolve_selector(self, suggestion_id: str, actor: str, decision: str) -> SelectorSuggestion:
        suggestion = await self.get("selector_suggestion", suggestion_id, SelectorSuggestion)
        if suggestion is None or suggestion.status != "proposed":
            raise ValueError("Selector suggestion is not open")
        if decision not in {"accepted", "rejected"}:
            raise ValueError("Selector decision must be accepted or rejected")
        if decision == "accepted":
            from .workflows import WorkflowService
            workflows = WorkflowService(self.runtime.config, self.runtime.store, self.runtime.targets)
            workflow = await workflows.get(suggestion.workflow_id)
            if workflow is None or suggestion.step_index >= len(workflow.steps):
                raise ValueError("Workflow step no longer exists")
            steps = [step.model_copy(deep=True) for step in workflow.steps]
            current = steps[suggestion.step_index].model_dump()
            steps[suggestion.step_index] = type(steps[suggestion.step_index]).model_validate({
                **current, **suggestion.proposed,
            })
            revision = await workflows.create_revision(
                suggestion.workflow_id, actor, steps=steps, verify=workflow.verify,
            )
            suggestion.evidence = {**suggestion.evidence, "revision_workflow_id": revision.workflow_id}
        suggestion.status = decision
        await self.put("selector_suggestion", suggestion_id, suggestion)
        await self.audit(f"selector_{decision}", actor, suggestion_id, suggestion.evidence)
        await self.publish("selector.reviewed", reference_id=suggestion_id, detail=decision)
        return suggestion
