from __future__ import annotations

import asyncio
import json
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from importlib.resources import files
from typing import Any

import asyncpg

from .config import CircuitBreakerConfig, RouteConfig, StoreConfig
from .models import (
    ApplyResult, BridgeEvent, Claim, EventLedgerEntry, Mapping, PlatformCircuit,
    PlatformPermit, RPAJob, Snapshot, utc_now,
)
from .workflow_models import RecordingSession, WorkflowDefinition, WorkflowStatus


class StateStore(ABC):
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def migrate(self) -> None: ...

    @abstractmethod
    async def claim(self, route: RouteConfig, event: BridgeEvent, lease_seconds: int) -> Claim: ...

    @abstractmethod
    async def claim_status(self, route_name: str, event_id: str) -> str | None: ...

    @abstractmethod
    async def mark_retry(
        self, route: RouteConfig, event: BridgeEvent, error: str, *, consume_attempt: bool = True
    ) -> None: ...

    @abstractmethod
    async def mark_completed(
        self, route: RouteConfig, event: BridgeEvent, result: ApplyResult | None = None
    ) -> None: ...

    @abstractmethod
    async def mark_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None: ...

    @abstractmethod
    async def replay_dead_letter(self, route_name: str, event_id: str) -> BridgeEvent | None: ...

    @abstractmethod
    async def list_dead_letters(
        self, route_name: str | None = None, limit: int = 100
    ) -> list[dict[str, str]]: ...

    @abstractmethod
    async def get_mapping(self, route: RouteConfig, source_record_id: str) -> Mapping | None: ...

    @abstractmethod
    async def record_mapping(self, route: RouteConfig, event: BridgeEvent, result: ApplyResult) -> None: ...

    @abstractmethod
    async def get_linked_record(
        self, source_system: str, source_record_id: str, target_system: str
    ) -> str | None: ...

    @abstractmethod
    async def delivery_in_flight(self, source_system: str, target_system: str, within_seconds: int = 120) -> bool:
        """True while a delivery from source_system to target_system is claimed and unfinished."""

    @abstractmethod
    async def get_snapshot(self, system: str, record_id: str) -> Snapshot | None: ...

    @abstractmethod
    async def record_snapshot(self, system: str, record_id: str, snapshot: Snapshot) -> None: ...

    @abstractmethod
    async def record_write(self, system: str, record_id: str, event: BridgeEvent) -> None: ...

    @abstractmethod
    async def consume_write_echo(
        self, system: str, record_id: str, fingerprint: str, max_age_minutes: int
    ) -> str | None: ...

    @abstractmethod
    async def audit(self, route: str, event_id: str | None, status: str, details: dict[str, Any]) -> None: ...

    @abstractmethod
    async def enqueue_rpa_job(self, job: RPAJob) -> RPAJob: ...

    @abstractmethod
    async def get_rpa_job(self, job_id: str) -> RPAJob | None: ...

    @abstractmethod
    async def claim_rpa_job(self, robot_id: str, target_system: str, lease_seconds: int) -> RPAJob | None: ...

    @abstractmethod
    async def complete_rpa_job(
        self, job_id: str, robot_id: str, status: str, result: dict[str, Any], error: str = ""
    ) -> RPAJob: ...

    @abstractmethod
    async def acquire_platform_permit(
        self, platform: str, config: CircuitBreakerConfig
    ) -> PlatformPermit: ...

    @abstractmethod
    async def finish_platform_call(
        self, platform: str, generation: int, successful: bool,
        config: CircuitBreakerConfig, error: str = "",
    ) -> PlatformCircuit: ...

    @abstractmethod
    async def get_platform_circuit(self, platform: str) -> PlatformCircuit: ...

    @abstractmethod
    async def reset_platform_circuit(self, platform: str) -> PlatformCircuit: ...

    @abstractmethod
    async def create_recording_session(self, session: RecordingSession) -> RecordingSession: ...

    @abstractmethod
    async def get_recording_session(self, session_id: str) -> RecordingSession | None: ...

    @abstractmethod
    async def save_recording_session(self, session: RecordingSession) -> RecordingSession: ...

    @abstractmethod
    async def complete_recording_session(self, session_id: str) -> WorkflowDefinition: ...

    @abstractmethod
    async def get_workflow(self, workflow_id: str) -> WorkflowDefinition | None: ...

    @abstractmethod
    async def list_workflows(
        self, platform: str | None = None, name: str | None = None
    ) -> list[WorkflowDefinition]: ...

    @abstractmethod
    async def get_active_workflow(self, platform: str, name: str) -> WorkflowDefinition | None: ...

    @abstractmethod
    async def record_workflow_replay(
        self, workflow_id: str, successful: bool, detail: str = ""
    ) -> WorkflowDefinition: ...

    @abstractmethod
    async def transition_workflow(
        self, workflow_id: str, new_status: WorkflowStatus, actor: str = ""
    ) -> WorkflowDefinition: ...

    @abstractmethod
    async def rollback_workflow(self, platform: str, name: str) -> WorkflowDefinition | None: ...

    @abstractmethod
    async def record_event(self, entry: EventLedgerEntry) -> None: ...

    @abstractmethod
    async def event_history(self, event_id: str) -> list[EventLedgerEntry]: ...

    @abstractmethod
    async def count_events(
        self, *, platform: str | None = None, route: str | None = None,
        transition: str | None = None, event_type: str | None = None,
        occurred_after: datetime | None = None, occurred_before: datetime | None = None,
    ) -> dict[str, int]: ...

    @abstractmethod
    async def close(self) -> None: ...


class InMemoryStateStore(StateStore):
    def __init__(self):
        self.lock = asyncio.Lock()
        self.claims: dict[tuple[str, str], dict[str, Any]] = {}
        self.mappings: dict[tuple[str, str], Mapping] = {}
        self.links: dict[tuple[str, str], tuple[str, str]] = {}
        self.snapshots: dict[tuple[str, str], Snapshot] = {}
        self.writes: list[dict[str, Any]] = []
        self.dead_letters: list[dict[str, Any]] = []
        self.audits: list[dict[str, Any]] = []
        self.rpa_jobs: dict[str, RPAJob] = {}
        self.recording_sessions: dict[str, RecordingSession] = {}
        self.workflows: dict[str, WorkflowDefinition] = {}
        self.platform_circuits: dict[str, PlatformCircuit] = {}
        self.event_ledger: dict[tuple[str, str, str, int], EventLedgerEntry] = {}
        self.owner = str(uuid.uuid4())

    async def start(self) -> None:
        return None

    async def migrate(self) -> None:
        return None

    def _record_event_unlocked(self, entry: EventLedgerEntry) -> None:
        key = (entry.event_id, entry.route_name, entry.transition, entry.attempt)
        self.event_ledger.setdefault(key, entry.model_copy(deep=True))

    async def claim(self, route: RouteConfig, event: BridgeEvent, lease_seconds: int) -> Claim:
        key = (route.name, event.event_id)
        now = utc_now()
        async with self.lock:
            current = self.claims.get(key)
            if current is None:
                self.claims[key] = {
                    "status": "processing", "attempts": 1,
                    "lease_until": now + timedelta(seconds=lease_seconds), "owner": self.owner,
                }
                self._record_event_unlocked(EventLedgerEntry.for_route(
                    route, event, "processing", attempt=1,
                ))
                return Claim(acquired=True, attempts=1)
            reusable = current["status"] == "retry" or (
                current["status"] == "processing" and current["lease_until"] <= now
            )
            if not reusable:
                return Claim(acquired=False, attempts=current["attempts"], reason=current["status"])
            current.update(
                status="processing", attempts=current["attempts"] + 1,
                lease_until=now + timedelta(seconds=lease_seconds), owner=self.owner,
            )
            self._record_event_unlocked(EventLedgerEntry.for_route(
                route, event, "processing", attempt=current["attempts"],
            ))
            return Claim(acquired=True, attempts=current["attempts"])

    async def claim_status(self, route_name: str, event_id: str) -> str | None:
        current = self.claims.get((route_name, event_id))
        return current["status"] if current else None

    async def mark_retry(
        self, route: RouteConfig, event: BridgeEvent, error: str, *, consume_attempt: bool = True
    ) -> None:
        async with self.lock:
            current = self.claims[(route.name, event.event_id)]
            if not consume_attempt:
                current["attempts"] = max(0, current["attempts"] - 1)
            current.update(status="retry", lease_until=now_epoch(), last_error=error)
            if consume_attempt:
                self._record_event_unlocked(EventLedgerEntry.for_route(
                    route, event, "retry", attempt=current["attempts"], detail=error,
                ))

    async def mark_completed(
        self, route: RouteConfig, event: BridgeEvent, result: ApplyResult | None = None
    ) -> None:
        async with self.lock:
            current = self.claims[(route.name, event.event_id)]
            current.update(status="completed", completed_at=utc_now(), lease_until=now_epoch())
            self._record_event_unlocked(EventLedgerEntry.for_route(
                route, event, "completed", attempt=current["attempts"], result=result,
            ))

    async def mark_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None:
        async with self.lock:
            current = self.claims[(route.name, event.event_id)]
            current.update(status="dead_letter", last_error=error, lease_until=now_epoch())
            self.dead_letters.append({"route": route.name, "event": event, "error": error})
            self._record_event_unlocked(EventLedgerEntry.for_route(
                route, event, "dead_letter", attempt=current["attempts"], detail=error,
            ))

    async def replay_dead_letter(self, route_name: str, event_id: str) -> BridgeEvent | None:
        async with self.lock:
            current = self.claims.get((route_name, event_id))
            if not current or current["status"] != "dead_letter":
                return None
            current.update(status="retry", lease_until=now_epoch(), last_error=None)
            for item in self.dead_letters:
                if item["route"] == route_name and item["event"].event_id == event_id:
                    item["resolved_at"] = utc_now()
                    replayed_event = item["event"]
                    self._record_event_unlocked(EventLedgerEntry(
                        event_id=event_id, route_name=route_name, transition="replayed",
                        source=replayed_event.origin, event_type=replayed_event.event_type,
                        source_record_id=replayed_event.source_record_id,
                        attempt=current["attempts"],
                    ))
                    return item["event"]
        return None

    async def list_dead_letters(
        self, route_name: str | None = None, limit: int = 100
    ) -> list[dict[str, str]]:
        return [
            {"route": item["route"], "event_id": item["event"].event_id}
            for item in self.dead_letters
            if item.get("resolved_at") is None
            and (route_name is None or item["route"] == route_name)
        ][:limit]

    async def get_mapping(self, route: RouteConfig, source_record_id: str) -> Mapping | None:
        return self.mappings.get((route.name, source_record_id))

    async def record_mapping(self, route: RouteConfig, event: BridgeEvent, result: ApplyResult) -> None:
        self.mappings[(route.name, event.source_record_id)] = Mapping(
            target_record_id=result.target_record_id,
            last_source_version=event.source_version,
            last_fingerprint=event.fingerprint,
            last_correlation_id=event.correlation_id,
        )
        self.links[(route.source, event.source_record_id)] = (route.target, result.target_record_id)
        self.links[(route.target, result.target_record_id)] = (route.source, event.source_record_id)

    async def get_linked_record(
        self, source_system: str, source_record_id: str, target_system: str
    ) -> str | None:
        linked = self.links.get((source_system, source_record_id))
        return linked[1] if linked and linked[0] == target_system else None

    async def delivery_in_flight(self, source_system: str, target_system: str, within_seconds: int = 120) -> bool:
        now = utc_now()
        since = now - timedelta(seconds=within_seconds)
        async with self.lock:
            for entry in self.event_ledger.values():
                if (entry.transition != "processing" or entry.source != source_system
                        or entry.target != target_system or entry.occurred_at < since):
                    continue
                claim = self.claims.get((entry.route_name, entry.event_id))
                if claim and claim["status"] == "processing" and claim["lease_until"] > now:
                    return True
        return False

    async def get_snapshot(self, system: str, record_id: str) -> Snapshot | None:
        return self.snapshots.get((system, record_id))

    async def record_snapshot(self, system: str, record_id: str, snapshot: Snapshot) -> None:
        self.snapshots[(system, record_id)] = snapshot

    async def record_write(self, system: str, record_id: str, event: BridgeEvent) -> None:
        self.writes.append({
            "system": system, "record_id": record_id, "fingerprint": event.fingerprint,
            "event_id": event.event_id, "created_at": utc_now(),
        })

    async def consume_write_echo(
        self, system: str, record_id: str, fingerprint: str, max_age_minutes: int
    ) -> str | None:
        cutoff = utc_now() - timedelta(minutes=max_age_minutes)
        async with self.lock:
            for index in range(len(self.writes) - 1, -1, -1):
                write = self.writes[index]
                if (
                    write["system"] == system and write["record_id"] == record_id
                    and write["fingerprint"] == fingerprint and write["created_at"] >= cutoff
                ):
                    self.writes.pop(index)
                    return write["event_id"]
        return None

    async def audit(self, route: str, event_id: str | None, status: str, details: dict[str, Any]) -> None:
        self.audits.append({
            "route": route, "event_id": event_id, "status": status,
            "details": details, "created_at": utc_now(),
        })

    async def enqueue_rpa_job(self, job: RPAJob) -> RPAJob:
        async with self.lock:
            current = self.rpa_jobs.get(job.job_id)
            if current is None:
                self.rpa_jobs[job.job_id] = job.model_copy(deep=True)
                return job
            if current.status == "retry":
                current.status = "queued"
                current.robot_id = None
                current.lease_until = None
                current.error = ""
                current.updated_at = utc_now()
            return current.model_copy(deep=True)

    async def get_rpa_job(self, job_id: str) -> RPAJob | None:
        job = self.rpa_jobs.get(job_id)
        return job.model_copy(deep=True) if job else None

    async def claim_rpa_job(self, robot_id: str, target_system: str, lease_seconds: int) -> RPAJob | None:
        async with self.lock:
            now = utc_now()
            candidates = sorted(self.rpa_jobs.values(), key=lambda item: item.created_at)
            for job in candidates:
                claimable = job.status == "queued" or (
                    job.status == "processing" and job.lease_until is not None and job.lease_until <= now
                )
                if job.target_system != target_system or not claimable:
                    continue
                job.status = "processing"
                job.robot_id = robot_id
                job.attempts += 1
                job.lease_until = now + timedelta(seconds=lease_seconds)
                job.updated_at = now
                return job.model_copy(deep=True)
        return None

    async def complete_rpa_job(
        self, job_id: str, robot_id: str, status: str, result: dict[str, Any], error: str = ""
    ) -> RPAJob:
        async with self.lock:
            job = self.rpa_jobs.get(job_id)
            if not job or job.status != "processing" or job.robot_id != robot_id:
                raise ValueError("RPA job is not owned by this robot or is no longer processing")
            job.status = status
            job.result = result
            job.error = error
            job.lease_until = None
            job.updated_at = utc_now()
            return job.model_copy(deep=True)

    async def acquire_platform_permit(
        self, platform: str, config: CircuitBreakerConfig
    ) -> PlatformPermit:
        async with self.lock:
            circuit = self.platform_circuits.setdefault(platform, PlatformCircuit(platform=platform))
            if not config.enabled:
                return PlatformPermit(
                    allowed=True, platform=platform, state=circuit.state, generation=circuit.generation,
                )
            now = utc_now()
            if circuit.state == "open":
                retry_after = max(0, (circuit.opened_until - now).total_seconds()) if circuit.opened_until else 0
                if retry_after > 0:
                    return PlatformPermit(
                        allowed=False, platform=platform, state="open",
                        generation=circuit.generation, retry_after_seconds=retry_after,
                    )
                circuit.state = "half_open"
                circuit.half_open_inflight = True
                circuit.generation += 1
                circuit.updated_at = now
            elif circuit.state == "half_open":
                if circuit.half_open_inflight:
                    return PlatformPermit(
                        allowed=False, platform=platform, state="half_open",
                        generation=circuit.generation, retry_after_seconds=1,
                    )
                circuit.half_open_inflight = True
                circuit.updated_at = now
            return PlatformPermit(
                allowed=True, platform=platform, state=circuit.state, generation=circuit.generation,
            )

    async def finish_platform_call(
        self, platform: str, generation: int, successful: bool,
        config: CircuitBreakerConfig, error: str = "",
    ) -> PlatformCircuit:
        async with self.lock:
            circuit = self.platform_circuits.setdefault(platform, PlatformCircuit(platform=platform))
            if not config.enabled or generation != circuit.generation:
                return circuit.model_copy(deep=True)
            now = utc_now()
            if successful:
                circuit.state = "closed"
                circuit.failure_count = 0
                circuit.half_open_inflight = False
                circuit.opened_until = None
                circuit.last_error = ""
            else:
                circuit.failure_count += 1
                circuit.last_error = error[:4000]
                circuit.half_open_inflight = False
                if circuit.state == "half_open" or circuit.failure_count >= config.failure_threshold:
                    circuit.state = "open"
                    circuit.opened_until = now + timedelta(seconds=config.recovery_timeout_seconds)
                    circuit.generation += 1
            circuit.updated_at = now
            return circuit.model_copy(deep=True)

    async def get_platform_circuit(self, platform: str) -> PlatformCircuit:
        circuit = self.platform_circuits.get(platform, PlatformCircuit(platform=platform))
        return circuit.model_copy(deep=True)

    async def reset_platform_circuit(self, platform: str) -> PlatformCircuit:
        async with self.lock:
            circuit = PlatformCircuit(platform=platform, generation=(
                self.platform_circuits[platform].generation + 1 if platform in self.platform_circuits else 0
            ))
            self.platform_circuits[platform] = circuit
            return circuit.model_copy(deep=True)

    async def create_recording_session(self, session: RecordingSession) -> RecordingSession:
        async with self.lock:
            if session.session_id in self.recording_sessions:
                raise ValueError("Recording session already exists")
            self.recording_sessions[session.session_id] = session.model_copy(deep=True)
            return session.model_copy(deep=True)

    async def get_recording_session(self, session_id: str) -> RecordingSession | None:
        session = self.recording_sessions.get(session_id)
        return session.model_copy(deep=True) if session else None

    async def save_recording_session(self, session: RecordingSession) -> RecordingSession:
        async with self.lock:
            current = self.recording_sessions.get(session.session_id)
            if current is None or current.status != "recording" or session.status != "recording":
                raise ValueError("Recording session is not active")
            session.updated_at = utc_now()
            self.recording_sessions[session.session_id] = session.model_copy(deep=True)
            return session.model_copy(deep=True)

    async def complete_recording_session(self, session_id: str) -> WorkflowDefinition:
        async with self.lock:
            session = self.recording_sessions.get(session_id)
            if session is None or session.status != "recording":
                raise ValueError("Recording session is not active")
            if not session.steps:
                raise ValueError("A recording requires at least one browser step")
            version = 1 + max((
                item.version for item in self.workflows.values()
                if item.platform == session.platform and item.name == session.name
            ), default=0)
            workflow = WorkflowDefinition(
                platform=session.platform, name=session.name, version=version,
                target_record_id=session.target_record_id,
                target_id_from_url_regex=session.target_id_from_url_regex,
                target_id_selector=session.target_id_selector,
                target_id_selector_candidates=session.target_id_selector_candidates,
                target_id_attribute=session.target_id_attribute,
                steps=session.steps, verify=session.verify,
                required_successful_replays=session.required_successful_replays,
                created_by=session.created_by,
            )
            self.workflows[workflow.workflow_id] = workflow.model_copy(deep=True)
            session.status = "completed"
            session.workflow_id = workflow.workflow_id
            session.updated_at = utc_now()
            return workflow.model_copy(deep=True)

    async def get_workflow(self, workflow_id: str) -> WorkflowDefinition | None:
        workflow = self.workflows.get(workflow_id)
        return workflow.model_copy(deep=True) if workflow else None

    async def list_workflows(
        self, platform: str | None = None, name: str | None = None
    ) -> list[WorkflowDefinition]:
        workflows = [
            item for item in self.workflows.values()
            if (platform is None or item.platform == platform) and (name is None or item.name == name)
        ]
        return [item.model_copy(deep=True) for item in sorted(
            workflows, key=lambda item: (item.platform, item.name, item.version)
        )]

    async def get_active_workflow(self, platform: str, name: str) -> WorkflowDefinition | None:
        return next((item.model_copy(deep=True) for item in self.workflows.values() if (
            item.platform == platform and item.name == name and item.status == "active"
        )), None)

    async def record_workflow_replay(
        self, workflow_id: str, successful: bool, detail: str = ""
    ) -> WorkflowDefinition:
        async with self.lock:
            workflow = self.workflows.get(workflow_id)
            if workflow is None or workflow.status not in {"draft", "validated", "approved"}:
                raise ValueError("Only draft, validated, or approved workflows accept replay evidence")
            if not workflow.verify:
                raise ValueError("Workflow validation requires at least one verification step")
            workflow.last_replay_at = utc_now()
            workflow.updated_at = utc_now()
            if successful:
                workflow.successful_replays += 1
                workflow.last_replay_error = ""
                if workflow.status == "draft" and workflow.successful_replays >= workflow.required_successful_replays:
                    workflow.status = "validated"
            else:
                workflow.replay_failures += 1
                workflow.successful_replays = 0
                workflow.last_replay_error = detail[:4000] or "Replay failed"
                workflow.status = "draft"
                workflow.approved_by = None
                workflow.approved_at = None
            return workflow.model_copy(deep=True)

    async def transition_workflow(
        self, workflow_id: str, new_status: WorkflowStatus, actor: str = ""
    ) -> WorkflowDefinition:
        async with self.lock:
            workflow = self.workflows.get(workflow_id)
            if workflow is None:
                raise ValueError("Unknown workflow")
            allowed = {
                "approved": {"validated"}, "canary": {"approved"},
                "active": {"approved", "canary"}, "retired": {"canary", "active"},
                "draft": set(), "validated": set(),
            }
            if workflow.status not in allowed[new_status]:
                raise ValueError(f"Cannot transition workflow from {workflow.status} to {new_status}")
            if new_status in {"canary", "active"}:
                statuses = {"canary", "active"} if new_status == "active" else {"canary"}
                for other in self.workflows.values():
                    if (other.workflow_id != workflow_id and other.platform == workflow.platform
                            and other.name == workflow.name and other.status in statuses):
                        other.status = "retired"
                        other.updated_at = utc_now()
            workflow.status = new_status
            workflow.updated_at = utc_now()
            if new_status == "approved":
                if not actor:
                    raise ValueError("Workflow approval requires an actor")
                workflow.approved_by = actor
                workflow.approved_at = utc_now()
            if new_status in {"canary", "active"}:
                workflow.promoted_at = utc_now()
            return workflow.model_copy(deep=True)

    async def rollback_workflow(self, platform: str, name: str) -> WorkflowDefinition | None:
        async with self.lock:
            current = next((item for item in self.workflows.values() if (
                item.platform == platform and item.name == name and item.status == "active"
            )), None)
            if current is None:
                return None
            candidates = [item for item in self.workflows.values() if (
                item.platform == platform and item.name == name and item.status == "retired"
                and item.version < current.version and item.successful_replays >= item.required_successful_replays
            )]
            if not candidates:
                return None
            previous = max(candidates, key=lambda item: item.version)
            current.status = "retired"
            current.updated_at = utc_now()
            for item in self.workflows.values():
                if (item.platform == platform and item.name == name and item.status == "canary"):
                    item.status = "retired"
                    item.updated_at = utc_now()
            previous.status = "active"
            previous.promoted_at = utc_now()
            previous.updated_at = utc_now()
            return previous.model_copy(deep=True)

    async def record_event(self, entry: EventLedgerEntry) -> None:
        async with self.lock:
            self._record_event_unlocked(entry)

    async def event_history(self, event_id: str) -> list[EventLedgerEntry]:
        return [item.model_copy(deep=True) for item in sorted(
            (entry for entry in self.event_ledger.values() if entry.event_id == event_id),
            key=lambda entry: (entry.occurred_at, entry.route_name, entry.attempt, entry.transition),
        )]

    async def count_events(
        self, *, platform: str | None = None, route: str | None = None,
        transition: str | None = None, event_type: str | None = None,
        occurred_after: datetime | None = None, occurred_before: datetime | None = None,
    ) -> dict[str, int]:
        entries = [entry for entry in self.event_ledger.values() if (
            (platform is None or platform in {entry.source, entry.target})
            and (route is None or entry.route_name == route)
            and (transition is None or entry.transition == transition)
            and (event_type is None or entry.event_type == event_type)
            and (occurred_after is None or entry.occurred_at >= occurred_after)
            and (occurred_before is None or entry.occurred_at < occurred_before)
        )]
        return {
            "event_count": len({entry.event_id for entry in entries}),
            "transition_count": len(entries),
        }

    async def close(self) -> None:
        return None


def now_epoch():
    """Expired lease sentinel; named to make in-memory state updates readable."""
    from datetime import datetime, timezone
    return datetime(1970, 1, 1, tzinfo=timezone.utc)


class PostgresStateStore(StateStore):
    def __init__(self, config: StoreConfig):
        self.config = config
        self.pool: asyncpg.Pool | None = None
        self.owner = str(uuid.uuid4())

    async def start(self) -> None:
        self.pool = await asyncpg.create_pool(self.config.dsn, min_size=1, max_size=10)

    async def migrate(self) -> None:
        if self.pool is None:
            await self.start()
        assert self.pool is not None
        migrations = sorted(
            (item for item in files("legacy_bridge.migrations").iterdir() if item.name.endswith(".sql")),
            key=lambda item: item.name,
        )
        async with self.pool.acquire() as connection:
            for migration in migrations:
                await connection.execute(migration.read_text(encoding="utf-8"))

    @staticmethod
    async def _insert_event(connection: Any, entry: EventLedgerEntry) -> None:
        await connection.execute(
            """INSERT INTO bridge_event_ledger
               (event_id,route_name,transition,source,target,event_type,source_record_id,
                attempt,occurred_at,target_record_id,workflow_id,workflow_version,robot_id,detail)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
               ON CONFLICT(event_id,route_name,transition,attempt) DO NOTHING""",
            entry.event_id, entry.route_name, entry.transition, entry.source, entry.target,
            entry.event_type, entry.source_record_id, entry.attempt, entry.occurred_at,
            entry.target_record_id, entry.workflow_id, entry.workflow_version,
            entry.robot_id, entry.detail,
        )

    async def claim(self, route: RouteConfig, event: BridgeEvent, lease_seconds: int) -> Claim:
        assert self.pool is not None
        lease_until = utc_now() + timedelta(seconds=lease_seconds)
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """INSERT INTO bridge_claims
                   (route_name, event_id, status, attempts, lease_owner, lease_until)
                   VALUES ($1,$2,'processing',1,$3,$4)
                   ON CONFLICT (route_name,event_id) DO NOTHING RETURNING attempts""",
                route.name, event.event_id, self.owner, lease_until,
            )
            if row:
                await self._insert_event(connection, EventLedgerEntry.for_route(
                    route, event, "processing", attempt=row["attempts"],
                ))
                return Claim(acquired=True, attempts=row["attempts"])
            row = await connection.fetchrow(
                """UPDATE bridge_claims SET status='processing', attempts=attempts+1,
                   lease_owner=$3, lease_until=$4
                   WHERE route_name=$1 AND event_id=$2 AND
                     (status='retry' OR (status='processing' AND lease_until <= now()))
                   RETURNING attempts""",
                route.name, event.event_id, self.owner, lease_until,
            )
            if row:
                await self._insert_event(connection, EventLedgerEntry.for_route(
                    route, event, "processing", attempt=row["attempts"],
                ))
                return Claim(acquired=True, attempts=row["attempts"])
            current = await connection.fetchrow(
                "SELECT status,attempts FROM bridge_claims WHERE route_name=$1 AND event_id=$2",
                route.name, event.event_id,
            )
            return Claim(
                acquired=False,
                attempts=current["attempts"] if current else 0,
                reason=current["status"] if current else "not_claimable",
            )

    async def claim_status(self, route_name: str, event_id: str) -> str | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT status FROM bridge_claims WHERE route_name=$1 AND event_id=$2",
            route_name, event_id,
        )
        return row["status"] if row else None

    async def mark_retry(
        self, route: RouteConfig, event: BridgeEvent, error: str, *, consume_attempt: bool = True
    ) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """UPDATE bridge_claims SET status='retry',lease_until=NULL,last_error=$3,
                     attempts=CASE WHEN $4 THEN attempts ELSE GREATEST(0,attempts-1) END
                   WHERE route_name=$1 AND event_id=$2 RETURNING attempts""",
                route.name, event.event_id, error, consume_attempt,
            )
            if row and consume_attempt:
                await self._insert_event(connection, EventLedgerEntry.for_route(
                    route, event, "retry", attempt=row["attempts"], detail=error,
                ))

    async def mark_completed(
        self, route: RouteConfig, event: BridgeEvent, result: ApplyResult | None = None
    ) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """UPDATE bridge_claims SET status='completed',lease_until=NULL,completed_at=now()
                   WHERE route_name=$1 AND event_id=$2 RETURNING attempts""",
                route.name, event.event_id,
            )
            if row:
                await self._insert_event(connection, EventLedgerEntry.for_route(
                    route, event, "completed", attempt=row["attempts"], result=result,
                ))

    async def mark_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            claim = await connection.fetchrow(
                """UPDATE bridge_claims SET status='dead_letter',lease_until=NULL,last_error=$3
                   WHERE route_name=$1 AND event_id=$2 RETURNING attempts""",
                route.name, event.event_id, error,
            )
            await connection.execute(
                """INSERT INTO bridge_dead_letters(route_name,event_id,event_json,error)
                   VALUES($1,$2,$3::jsonb,$4)
                   ON CONFLICT(route_name,event_id) DO UPDATE SET error=EXCLUDED.error,created_at=now()""",
                route.name, event.event_id, event.model_dump_json(), error,
            )
            if claim:
                await self._insert_event(connection, EventLedgerEntry.for_route(
                    route, event, "dead_letter", attempt=claim["attempts"], detail=error,
                ))

    async def replay_dead_letter(self, route_name: str, event_id: str) -> BridgeEvent | None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                "SELECT event_json FROM bridge_dead_letters WHERE route_name=$1 AND event_id=$2 AND resolved_at IS NULL FOR UPDATE",
                route_name, event_id,
            )
            if not row:
                return None
            changed = await connection.fetchrow(
                """UPDATE bridge_claims SET status='retry',lease_until=NULL,last_error=NULL
                   WHERE route_name=$1 AND event_id=$2 AND status='dead_letter' RETURNING attempts""",
                route_name, event_id,
            )
            if changed is None:
                return None
            await connection.execute(
                "UPDATE bridge_dead_letters SET resolved_at=now() WHERE route_name=$1 AND event_id=$2",
                route_name, event_id,
            )
            raw = row["event_json"]
            event = BridgeEvent.model_validate(json.loads(raw) if isinstance(raw, str) else raw)
            await self._insert_event(connection, EventLedgerEntry(
                event_id=event_id, route_name=route_name, transition="replayed",
                source=event.origin, event_type=event.event_type,
                source_record_id=event.source_record_id, attempt=changed["attempts"],
            ))
            return event

    async def list_dead_letters(
        self, route_name: str | None = None, limit: int = 100
    ) -> list[dict[str, str]]:
        assert self.pool is not None
        rows = await self.pool.fetch(
            """SELECT route_name,event_id FROM bridge_dead_letters
               WHERE resolved_at IS NULL AND ($1::text IS NULL OR route_name=$1)
               ORDER BY created_at,route_name,event_id LIMIT $2""",
            route_name, limit,
        )
        return [{"route": row["route_name"], "event_id": row["event_id"]} for row in rows]

    async def get_mapping(self, route: RouteConfig, source_record_id: str) -> Mapping | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT * FROM bridge_mappings WHERE route_name=$1 AND source_record_id=$2",
            route.name, source_record_id,
        )
        return Mapping(**dict(row)) if row else None

    async def record_mapping(self, route: RouteConfig, event: BridgeEvent, result: ApplyResult) -> None:
        assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO bridge_mappings
               (route_name,source_system,target_system,source_record_id,target_record_id,last_source_version,last_fingerprint,last_correlation_id)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8)
               ON CONFLICT(route_name,source_record_id) DO UPDATE SET
                 target_record_id=EXCLUDED.target_record_id,
                 last_source_version=EXCLUDED.last_source_version,
                 last_fingerprint=EXCLUDED.last_fingerprint,
                 last_correlation_id=EXCLUDED.last_correlation_id,updated_at=now()""",
            route.name, route.source, route.target, event.source_record_id, result.target_record_id,
            event.source_version, event.fingerprint, event.correlation_id,
        )

    async def get_linked_record(
        self, source_system: str, source_record_id: str, target_system: str
    ) -> str | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """SELECT CASE WHEN source_system=$1 AND source_record_id=$2 AND target_system=$3
                          THEN target_record_id ELSE source_record_id END AS linked_id
               FROM bridge_mappings
               WHERE (source_system=$1 AND source_record_id=$2 AND target_system=$3)
                  OR (target_system=$1 AND target_record_id=$2 AND source_system=$3)
               ORDER BY updated_at DESC LIMIT 1""",
            source_system, source_record_id, target_system,
        )
        return row["linked_id"] if row else None

    async def delivery_in_flight(self, source_system: str, target_system: str, within_seconds: int = 120) -> bool:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """SELECT 1 FROM bridge_event_ledger l
               JOIN bridge_claims c ON c.route_name=l.route_name AND c.event_id=l.event_id
               WHERE l.source=$1 AND l.target=$2 AND l.transition='processing'
                 AND l.occurred_at > now() - make_interval(secs => $3)
                 AND c.status='processing' AND c.lease_until > now()
               LIMIT 1""",
            source_system, target_system, float(within_seconds),
        )
        return row is not None

    async def get_snapshot(self, system: str, record_id: str) -> Snapshot | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT version,fingerprint,event_id FROM bridge_snapshots WHERE system=$1 AND record_id=$2",
            system, record_id,
        )
        return Snapshot(**dict(row)) if row else None

    async def record_snapshot(self, system: str, record_id: str, snapshot: Snapshot) -> None:
        assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO bridge_snapshots(system,record_id,version,fingerprint,event_id)
               VALUES($1,$2,$3,$4,$5)
               ON CONFLICT(system,record_id) DO UPDATE SET version=EXCLUDED.version,
                 fingerprint=EXCLUDED.fingerprint,event_id=EXCLUDED.event_id,updated_at=now()""",
            system, record_id, snapshot.version, snapshot.fingerprint, snapshot.event_id,
        )

    async def record_write(self, system: str, record_id: str, event: BridgeEvent) -> None:
        assert self.pool is not None
        await self.pool.execute(
            "INSERT INTO bridge_writes(system,record_id,fingerprint,event_id) VALUES($1,$2,$3,$4)",
            system, record_id, event.fingerprint, event.event_id,
        )

    async def consume_write_echo(
        self, system: str, record_id: str, fingerprint: str, max_age_minutes: int
    ) -> str | None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """DELETE FROM bridge_writes WHERE id=(
                     SELECT id FROM bridge_writes
                     WHERE system=$1 AND record_id=$2 AND fingerprint=$3
                       AND created_at >= now()-make_interval(mins=>$4)
                     ORDER BY created_at DESC LIMIT 1 FOR UPDATE SKIP LOCKED
                   ) RETURNING event_id""",
                system, record_id, fingerprint, max_age_minutes,
            )
            return row["event_id"] if row else None

    async def audit(self, route: str, event_id: str | None, status: str, details: dict[str, Any]) -> None:
        assert self.pool is not None
        await self.pool.execute(
            "INSERT INTO bridge_audit(route_name,event_id,status,details) VALUES($1,$2,$3,$4::jsonb)",
            route, event_id, status, json.dumps(details),
        )

    @staticmethod
    def _rpa_job(row: Any) -> RPAJob:
        data = dict(row)
        raw_event = data.pop("event_json")
        data["event"] = BridgeEvent.model_validate(json.loads(raw_event) if isinstance(raw_event, str) else raw_event)
        raw_result = data.get("result_json") or {}
        data["result"] = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
        data.pop("result_json", None)
        return RPAJob.model_validate(data)

    async def enqueue_rpa_job(self, job: RPAJob) -> RPAJob:
        assert self.pool is not None
        values = (
            job.job_id, job.event.event_id, job.event.model_dump_json(), job.target_system,
            job.operation, job.adapter, job.mapped_record_id, job.created_at, job.updated_at,
        )
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """INSERT INTO bridge_rpa_jobs
                   (job_id,event_id,event_json,target_system,operation,adapter,mapped_record_id,created_at,updated_at)
                   VALUES($1,$2,$3::jsonb,$4,$5,$6,$7,$8,$9)
                   ON CONFLICT(job_id) DO UPDATE SET status='queued',robot_id=NULL,lease_until=NULL,
                     error='',updated_at=now() WHERE bridge_rpa_jobs.status='retry'
                   RETURNING *""",
                *values,
            )
            if row is None:
                row = await connection.fetchrow("SELECT * FROM bridge_rpa_jobs WHERE job_id=$1", job.job_id)
        return self._rpa_job(row)

    @staticmethod
    def _recording_session(row: Any) -> RecordingSession:
        data = dict(row)
        raw = data.pop("session_json")
        session = RecordingSession.model_validate(json.loads(raw) if isinstance(raw, str) else raw)
        return session.model_copy(update={
            "status": data["status"], "updated_at": data["updated_at"],
            "workflow_id": data["workflow_id"],
        })

    @staticmethod
    def _workflow(row: Any) -> WorkflowDefinition:
        data = dict(row)
        raw = data.pop("workflow_json")
        workflow = WorkflowDefinition.model_validate(json.loads(raw) if isinstance(raw, str) else raw)
        return workflow.model_copy(update={
            "status": data["status"], "successful_replays": data["successful_replays"],
            "replay_failures": data["replay_failures"], "last_replay_error": data["last_replay_error"],
            "last_replay_at": data["last_replay_at"], "updated_at": data["updated_at"],
            "approved_by": data["approved_by"], "approved_at": data["approved_at"],
            "promoted_at": data["promoted_at"],
        })

    @staticmethod
    async def _write_workflow(connection: Any, workflow: WorkflowDefinition) -> None:
        await connection.execute(
            """UPDATE bridge_workflows SET status=$2,workflow_json=$3::jsonb,
                 successful_replays=$4,replay_failures=$5,last_replay_error=$6,last_replay_at=$7,
                 updated_at=$8,approved_by=$9,approved_at=$10,promoted_at=$11
               WHERE workflow_id=$1""",
            workflow.workflow_id, workflow.status, workflow.model_dump_json(),
            workflow.successful_replays, workflow.replay_failures, workflow.last_replay_error,
            workflow.last_replay_at, workflow.updated_at, workflow.approved_by,
            workflow.approved_at, workflow.promoted_at,
        )

    async def get_rpa_job(self, job_id: str) -> RPAJob | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM bridge_rpa_jobs WHERE job_id=$1", job_id)
        return self._rpa_job(row) if row else None

    async def claim_rpa_job(self, robot_id: str, target_system: str, lease_seconds: int) -> RPAJob | None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                """WITH candidate AS (
                     SELECT job_id FROM bridge_rpa_jobs
                     WHERE target_system=$2 AND (status='queued' OR
                       (status='processing' AND lease_until <= now()))
                     ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED
                   )
                   UPDATE bridge_rpa_jobs AS job SET status='processing',robot_id=$1,
                     attempts=job.attempts+1,lease_until=now()+make_interval(secs=>$3),updated_at=now()
                   FROM candidate WHERE job.job_id=candidate.job_id RETURNING job.*""",
                robot_id, target_system, lease_seconds,
            )
        return self._rpa_job(row) if row else None

    async def complete_rpa_job(
        self, job_id: str, robot_id: str, status: str, result: dict[str, Any], error: str = ""
    ) -> RPAJob:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """UPDATE bridge_rpa_jobs SET status=$3,result_json=$4::jsonb,error=$5,
                 lease_until=NULL,updated_at=now()
               WHERE job_id=$1 AND robot_id=$2 AND status='processing' RETURNING *""",
            job_id, robot_id, status, json.dumps(result), error,
        )
        if row is None:
            raise ValueError("RPA job is not owned by this robot or is no longer processing")
        return self._rpa_job(row)

    @staticmethod
    async def _write_circuit(connection: Any, circuit: PlatformCircuit) -> None:
        await connection.execute(
            """UPDATE bridge_platform_circuits SET state=$2,failure_count=$3,generation=$4,
                 half_open_inflight=$5,opened_until=$6,last_error=$7,updated_at=$8
               WHERE platform=$1""",
            circuit.platform, circuit.state, circuit.failure_count, circuit.generation,
            circuit.half_open_inflight, circuit.opened_until, circuit.last_error, circuit.updated_at,
        )

    async def acquire_platform_permit(
        self, platform: str, config: CircuitBreakerConfig
    ) -> PlatformPermit:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute(
                "INSERT INTO bridge_platform_circuits(platform) VALUES($1) ON CONFLICT(platform) DO NOTHING",
                platform,
            )
            row = await connection.fetchrow(
                "SELECT * FROM bridge_platform_circuits WHERE platform=$1 FOR UPDATE", platform,
            )
            circuit = PlatformCircuit.model_validate(dict(row))
            if not config.enabled:
                return PlatformPermit(
                    allowed=True, platform=platform, state=circuit.state, generation=circuit.generation,
                )
            now = utc_now()
            if circuit.state == "open":
                retry_after = max(0, (circuit.opened_until - now).total_seconds()) if circuit.opened_until else 0
                if retry_after > 0:
                    return PlatformPermit(
                        allowed=False, platform=platform, state="open",
                        generation=circuit.generation, retry_after_seconds=retry_after,
                    )
                circuit.state = "half_open"
                circuit.half_open_inflight = True
                circuit.generation += 1
            elif circuit.state == "half_open":
                if circuit.half_open_inflight:
                    return PlatformPermit(
                        allowed=False, platform=platform, state="half_open",
                        generation=circuit.generation, retry_after_seconds=1,
                    )
                circuit.half_open_inflight = True
            circuit.updated_at = now
            await self._write_circuit(connection, circuit)
            return PlatformPermit(
                allowed=True, platform=platform, state=circuit.state, generation=circuit.generation,
            )

    async def finish_platform_call(
        self, platform: str, generation: int, successful: bool,
        config: CircuitBreakerConfig, error: str = "",
    ) -> PlatformCircuit:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute(
                "INSERT INTO bridge_platform_circuits(platform) VALUES($1) ON CONFLICT(platform) DO NOTHING",
                platform,
            )
            row = await connection.fetchrow(
                "SELECT * FROM bridge_platform_circuits WHERE platform=$1 FOR UPDATE", platform,
            )
            circuit = PlatformCircuit.model_validate(dict(row))
            if not config.enabled or generation != circuit.generation:
                return circuit
            now = utc_now()
            if successful:
                circuit.state = "closed"
                circuit.failure_count = 0
                circuit.half_open_inflight = False
                circuit.opened_until = None
                circuit.last_error = ""
            else:
                circuit.failure_count += 1
                circuit.last_error = error[:4000]
                circuit.half_open_inflight = False
                if circuit.state == "half_open" or circuit.failure_count >= config.failure_threshold:
                    circuit.state = "open"
                    circuit.opened_until = now + timedelta(seconds=config.recovery_timeout_seconds)
                    circuit.generation += 1
            circuit.updated_at = now
            await self._write_circuit(connection, circuit)
            return circuit

    async def get_platform_circuit(self, platform: str) -> PlatformCircuit:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT * FROM bridge_platform_circuits WHERE platform=$1", platform,
        )
        return PlatformCircuit.model_validate(dict(row)) if row else PlatformCircuit(platform=platform)

    async def reset_platform_circuit(self, platform: str) -> PlatformCircuit:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """INSERT INTO bridge_platform_circuits(platform) VALUES($1)
               ON CONFLICT(platform) DO UPDATE SET state='closed',failure_count=0,
                 generation=bridge_platform_circuits.generation+1,half_open_inflight=false,
                 opened_until=NULL,last_error='',updated_at=now() RETURNING *""",
            platform,
        )
        return PlatformCircuit.model_validate(dict(row))

    async def create_recording_session(self, session: RecordingSession) -> RecordingSession:
        assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO bridge_recording_sessions
               (session_id,platform,name,status,session_json,workflow_id,created_at,updated_at)
               VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8)""",
            session.session_id, session.platform, session.name, session.status,
            session.model_dump_json(), session.workflow_id, session.created_at, session.updated_at,
        )
        return session

    async def get_recording_session(self, session_id: str) -> RecordingSession | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT * FROM bridge_recording_sessions WHERE session_id=$1", session_id,
        )
        return self._recording_session(row) if row else None

    async def save_recording_session(self, session: RecordingSession) -> RecordingSession:
        assert self.pool is not None
        session.updated_at = utc_now()
        row = await self.pool.fetchrow(
            """UPDATE bridge_recording_sessions SET session_json=$2::jsonb,updated_at=$3
               WHERE session_id=$1 AND status='recording' RETURNING *""",
            session.session_id, session.model_dump_json(), session.updated_at,
        )
        if row is None:
            raise ValueError("Recording session is not active")
        return self._recording_session(row)

    async def complete_recording_session(self, session_id: str) -> WorkflowDefinition:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                "SELECT * FROM bridge_recording_sessions WHERE session_id=$1 FOR UPDATE", session_id,
            )
            if row is None:
                raise ValueError("Recording session is not active")
            session = self._recording_session(row)
            if session.status != "recording":
                raise ValueError("Recording session is not active")
            if not session.steps:
                raise ValueError("A recording requires at least one browser step")
            version = await connection.fetchval(
                "SELECT COALESCE(MAX(version),0)+1 FROM bridge_workflows WHERE platform=$1 AND name=$2",
                session.platform, session.name,
            )
            workflow = WorkflowDefinition(
                platform=session.platform, name=session.name, version=version,
                target_record_id=session.target_record_id,
                target_id_from_url_regex=session.target_id_from_url_regex,
                target_id_selector=session.target_id_selector,
                target_id_selector_candidates=session.target_id_selector_candidates,
                target_id_attribute=session.target_id_attribute,
                steps=session.steps, verify=session.verify,
                required_successful_replays=session.required_successful_replays,
                created_by=session.created_by,
            )
            await connection.execute(
                """INSERT INTO bridge_workflows
                   (workflow_id,platform,name,version,status,workflow_json,successful_replays,
                    replay_failures,last_replay_error,last_replay_at,created_at,updated_at,
                    approved_by,approved_at,promoted_at)
                   VALUES($1,$2,$3,$4,$5,$6::jsonb,0,0,'',NULL,$7,$8,NULL,NULL,NULL)""",
                workflow.workflow_id, workflow.platform, workflow.name, workflow.version,
                workflow.status, workflow.model_dump_json(), workflow.created_at, workflow.updated_at,
            )
            session.status = "completed"
            session.workflow_id = workflow.workflow_id
            session.updated_at = utc_now()
            await connection.execute(
                """UPDATE bridge_recording_sessions SET status='completed',session_json=$2::jsonb,
                     workflow_id=$3,updated_at=$4 WHERE session_id=$1""",
                session_id, session.model_dump_json(), workflow.workflow_id, session.updated_at,
            )
            return workflow

    async def get_workflow(self, workflow_id: str) -> WorkflowDefinition | None:
        assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM bridge_workflows WHERE workflow_id=$1", workflow_id)
        return self._workflow(row) if row else None

    async def list_workflows(
        self, platform: str | None = None, name: str | None = None
    ) -> list[WorkflowDefinition]:
        assert self.pool is not None
        rows = await self.pool.fetch(
            """SELECT * FROM bridge_workflows
               WHERE ($1::text IS NULL OR platform=$1) AND ($2::text IS NULL OR name=$2)
               ORDER BY platform,name,version""",
            platform, name,
        )
        return [self._workflow(row) for row in rows]

    async def get_active_workflow(self, platform: str, name: str) -> WorkflowDefinition | None:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT * FROM bridge_workflows WHERE platform=$1 AND name=$2 AND status='active'",
            platform, name,
        )
        return self._workflow(row) if row else None

    async def record_workflow_replay(
        self, workflow_id: str, successful: bool, detail: str = ""
    ) -> WorkflowDefinition:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                "SELECT * FROM bridge_workflows WHERE workflow_id=$1 FOR UPDATE", workflow_id,
            )
            if row is None:
                raise ValueError("Unknown workflow")
            workflow = self._workflow(row)
            if workflow.status not in {"draft", "validated", "approved"}:
                raise ValueError("Only draft, validated, or approved workflows accept replay evidence")
            if not workflow.verify:
                raise ValueError("Workflow validation requires at least one verification step")
            workflow.last_replay_at = utc_now()
            workflow.updated_at = utc_now()
            if successful:
                workflow.successful_replays += 1
                workflow.last_replay_error = ""
                if workflow.status == "draft" and workflow.successful_replays >= workflow.required_successful_replays:
                    workflow.status = "validated"
            else:
                workflow.replay_failures += 1
                workflow.successful_replays = 0
                workflow.last_replay_error = detail[:4000] or "Replay failed"
                workflow.status = "draft"
                workflow.approved_by = None
                workflow.approved_at = None
            await self._write_workflow(connection, workflow)
            return workflow

    async def transition_workflow(
        self, workflow_id: str, new_status: WorkflowStatus, actor: str = ""
    ) -> WorkflowDefinition:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            row = await connection.fetchrow(
                "SELECT * FROM bridge_workflows WHERE workflow_id=$1 FOR UPDATE", workflow_id,
            )
            if row is None:
                raise ValueError("Unknown workflow")
            workflow = self._workflow(row)
            allowed = {
                "approved": {"validated"}, "canary": {"approved"},
                "active": {"approved", "canary"}, "retired": {"canary", "active"},
                "draft": set(), "validated": set(),
            }
            if workflow.status not in allowed[new_status]:
                raise ValueError(f"Cannot transition workflow from {workflow.status} to {new_status}")
            if new_status in {"canary", "active"}:
                statuses = ("canary", "active") if new_status == "active" else ("canary",)
                others = await connection.fetch(
                    f"""SELECT * FROM bridge_workflows WHERE platform=$1 AND name=$2
                        AND status=ANY($3::text[]) AND workflow_id<>$4 FOR UPDATE""",
                    workflow.platform, workflow.name, list(statuses), workflow_id,
                )
                for other_row in others:
                    other = self._workflow(other_row)
                    other.status = "retired"
                    other.updated_at = utc_now()
                    await self._write_workflow(connection, other)
            workflow.status = new_status
            workflow.updated_at = utc_now()
            if new_status == "approved":
                if not actor:
                    raise ValueError("Workflow approval requires an actor")
                workflow.approved_by = actor
                workflow.approved_at = utc_now()
            if new_status in {"canary", "active"}:
                workflow.promoted_at = utc_now()
            await self._write_workflow(connection, workflow)
            return workflow

    async def rollback_workflow(self, platform: str, name: str) -> WorkflowDefinition | None:
        assert self.pool is not None
        async with self.pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(
                "SELECT * FROM bridge_workflows WHERE platform=$1 AND name=$2 FOR UPDATE",
                platform, name,
            )
            workflows = [self._workflow(row) for row in rows]
            current = next((item for item in workflows if item.status == "active"), None)
            if current is None:
                return None
            candidates = [item for item in workflows if (
                item.status == "retired" and item.version < current.version
                and item.successful_replays >= item.required_successful_replays
            )]
            if not candidates:
                return None
            previous = max(candidates, key=lambda item: item.version)
            for item in workflows:
                if item.workflow_id == current.workflow_id or item.status == "canary":
                    item.status = "retired"
                    item.updated_at = utc_now()
                    await self._write_workflow(connection, item)
            previous.status = "active"
            previous.promoted_at = utc_now()
            previous.updated_at = utc_now()
            await self._write_workflow(connection, previous)
            return previous

    async def record_event(self, entry: EventLedgerEntry) -> None:
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await self._insert_event(connection, entry)

    async def event_history(self, event_id: str) -> list[EventLedgerEntry]:
        assert self.pool is not None
        rows = await self.pool.fetch(
            """SELECT * FROM bridge_event_ledger WHERE event_id=$1
               ORDER BY occurred_at,route_name,attempt,transition""", event_id,
        )
        return [EventLedgerEntry.model_validate(dict(row)) for row in rows]

    async def count_events(
        self, *, platform: str | None = None, route: str | None = None,
        transition: str | None = None, event_type: str | None = None,
        occurred_after: datetime | None = None, occurred_before: datetime | None = None,
    ) -> dict[str, int]:
        assert self.pool is not None
        row = await self.pool.fetchrow(
            """SELECT COUNT(DISTINCT event_id)::bigint AS event_count,
                      COUNT(*)::bigint AS transition_count
               FROM bridge_event_ledger
               WHERE ($1::text IS NULL OR source=$1 OR target=$1)
                 AND ($2::text IS NULL OR route_name=$2)
                 AND ($3::text IS NULL OR transition=$3)
                 AND ($4::text IS NULL OR event_type=$4)
                 AND ($5::timestamptz IS NULL OR occurred_at >= $5)
                 AND ($6::timestamptz IS NULL OR occurred_at < $6)""",
            platform, route, transition, event_type, occurred_after, occurred_before,
        )
        return {"event_count": row["event_count"], "transition_count": row["transition_count"]}

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
