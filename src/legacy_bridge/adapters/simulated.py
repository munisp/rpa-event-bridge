from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from ..models import ApplyResult, BridgeEvent, Observation, SystemName
from .base import SourceAdapter, TargetAdapter


class SimulatedAdapter(SourceAdapter, TargetAdapter):
    """A stateful in-memory system used by tests and the end-to-end demo."""

    def __init__(self, system: SystemName, event_type: str = "record.changed"):
        self.system = system
        self.event_type = event_type
        self.records: dict[str, dict[str, Any]] = {}
        self.receipts: dict[str, ApplyResult] = {}
        self.apply_calls = 0

    def external_upsert(self, record_id: str, payload: dict[str, Any], version: str | None = None) -> None:
        current = self.records.get(record_id, {})
        next_version = version or f"v{int(current.get('_sequence', 0)) + 1}"
        self.records[record_id] = {
            **current,
            **copy.deepcopy(payload),
            "_sequence": int(current.get("_sequence", 0)) + 1,
            "_version": next_version,
        }

    async def fetch(self) -> list[Observation]:
        observations = []
        for record_id, record in self.records.items():
            payload = {k: copy.deepcopy(v) for k, v in record.items() if not k.startswith("_")}
            observations.append(Observation(
                system=self.system,
                record_id=record_id,
                version=str(record["_version"]),
                event_type=self.event_type,
                payload=payload,
            ))
        return observations

    async def acknowledge(self, observation: Observation) -> None:
        return None

    async def apply(
        self, operation: str, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult:
        if operation != "upsert":
            raise ValueError(f"Unsupported simulated operation: {operation}")
        if event.event_id in self.receipts:
            return self.receipts[event.event_id]
        self.apply_calls += 1
        record_id = mapped_record_id or event.source_record_id
        current = self.records.get(record_id, {})
        sequence = int(current.get("_sequence", 0)) + 1
        self.records[record_id] = {
            **current,
            **copy.deepcopy(event.payload),
            "_sequence": sequence,
            "_version": f"v{sequence}",
            "_integration_event_id": event.event_id,
        }
        result = ApplyResult(
            target_record_id=record_id,
            target_version=f"v{sequence}",
            receipt={"operation": operation, "applied_at": datetime.now(timezone.utc).isoformat()},
        )
        self.receipts[event.event_id] = result
        return result

    def public_record(self, record_id: str) -> dict[str, Any] | None:
        record = self.records.get(record_id)
        if record is None:
            return None
        return {k: copy.deepcopy(v) for k, v in record.items() if not k.startswith("_")}
