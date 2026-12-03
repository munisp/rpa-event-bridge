from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Stable, bounded identifiers are safe for database values, API paths, and NATS subjects.
# Existing installations keep custom_app/salesforce; new deployments can register any
# number of legacy platforms without changing the event model.
SystemName = Annotated[
    str,
    Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]+$"),
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


class BridgeEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: str
    origin: SystemName
    source_record_id: str
    source_version: str
    correlation_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    occurred_at: datetime = Field(default_factory=utc_now)
    payload: dict[str, Any]

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value

    @property
    def fingerprint(self) -> str:
        return payload_fingerprint(self.payload)

    def filtered(self, fields: list[str]) -> "BridgeEvent":
        if not fields:
            return self
        return self.model_copy(update={"payload": {k: v for k, v in self.payload.items() if k in fields}})

    def to_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")

    @classmethod
    def from_bytes(cls, raw: bytes) -> "BridgeEvent":
        return cls.model_validate_json(raw)


class Observation(BaseModel):
    """A change observed at a source, before it enters the event bus."""

    system: SystemName
    record_id: str
    version: str
    event_type: str
    payload: dict[str, Any]
    event_id: str | None = None
    occurred_at: datetime = Field(default_factory=utc_now)

    @property
    def fingerprint(self) -> str:
        return payload_fingerprint(self.payload)

    def to_event(self) -> BridgeEvent:
        event_id = self.event_id or str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"legacy-bridge:{self.system}:{self.record_id}:{self.version}:{self.event_type}:{self.fingerprint}",
            )
        )
        return BridgeEvent(
            event_id=event_id,
            event_type=self.event_type,
            origin=self.system,
            source_record_id=self.record_id,
            source_version=self.version,
            occurred_at=self.occurred_at,
            payload=self.payload,
        )


class ApplyResult(BaseModel):
    target_record_id: str
    target_version: str
    receipt: dict[str, Any] = Field(default_factory=dict)


class Claim(BaseModel):
    acquired: bool
    attempts: int = 0
    reason: str = ""


class Snapshot(BaseModel):
    version: str
    fingerprint: str
    event_id: str


class Mapping(BaseModel):
    target_record_id: str
    last_source_version: str
    last_fingerprint: str
    last_correlation_id: str


class RPAJob(BaseModel):
    """A durable unit of UI automation claimed by an authenticated robot."""

    job_id: str
    event: BridgeEvent
    target_system: SystemName
    operation: str
    adapter: str = "openrpa"
    mapped_record_id: str | None = None
    status: Literal["queued", "processing", "successful", "retry", "failed"] = "queued"
    robot_id: str | None = None
    attempts: int = 0
    lease_until: datetime | None = None
    result: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PlatformCircuit(BaseModel):
    platform: SystemName
    state: Literal["closed", "open", "half_open"] = "closed"
    failure_count: int = 0
    generation: int = 0
    half_open_inflight: bool = False
    opened_until: datetime | None = None
    last_error: str = Field(default="", max_length=4000)
    updated_at: datetime = Field(default_factory=utc_now)


class PlatformPermit(BaseModel):
    allowed: bool
    platform: SystemName
    state: Literal["closed", "open", "half_open"]
    generation: int
    retry_after_seconds: float = 0


EventTransition = Literal[
    "received", "accepted", "duplicate", "published", "processing", "retry",
    "completed", "dead_letter", "replayed", "ignored", "echo_suppressed", "stale_ignored",
]


class EventLedgerEntry(BaseModel):
    """One authoritative lifecycle fact; event payloads are deliberately excluded."""

    event_id: str = Field(min_length=1, max_length=200)
    route_name: str = Field(default="", max_length=200)
    transition: EventTransition
    source: SystemName
    target: SystemName | None = None
    event_type: str = Field(min_length=1, max_length=200)
    source_record_id: str = Field(min_length=1, max_length=500)
    attempt: int = Field(default=0, ge=0)
    occurred_at: datetime = Field(default_factory=utc_now)
    target_record_id: str | None = Field(default=None, max_length=500)
    workflow_id: str | None = Field(default=None, max_length=200)
    workflow_version: int | None = Field(default=None, ge=1)
    robot_id: str | None = Field(default=None, max_length=200)
    detail: str = Field(default="", max_length=4000)

    @classmethod
    def for_route(
        cls, route: Any, event: BridgeEvent, transition: EventTransition, *,
        attempt: int = 0, result: ApplyResult | None = None, detail: str = "",
    ) -> "EventLedgerEntry":
        receipt = result.receipt if result else {}
        workflow_version = receipt.get("workflow_version")
        return cls(
            event_id=event.event_id,
            route_name=getattr(route, "name", "") or "",
            transition=transition,
            source=event.origin,
            target=getattr(route, "target", None),
            event_type=event.event_type,
            source_record_id=event.source_record_id,
            attempt=attempt,
            target_record_id=result.target_record_id if result else None,
            workflow_id=receipt.get("workflow_id"),
            workflow_version=int(workflow_version) if workflow_version is not None else None,
            robot_id=receipt.get("robot_id"),
            detail=detail[:4000],
        )


class Outcome(BaseModel):
    action: Literal["ack", "retry", "dead_letter"]
    retry_delay_seconds: float = 0
    detail: str = ""
