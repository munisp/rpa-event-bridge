from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from typing import Any

import asyncpg

from .config import StoreConfig
from .control_models import LiveEvent


class ControlStore(ABC):
    @abstractmethod
    async def start(self) -> None: ...
    @abstractmethod
    async def close(self) -> None: ...
    @abstractmethod
    async def put(
        self, kind: str, record_id: str, value: dict[str, Any], *, insert_only: bool = False,
        expected_revision: int | None = None,
    ) -> None: ...
    @abstractmethod
    async def get(self, kind: str, record_id: str) -> dict[str, Any] | None: ...
    @abstractmethod
    async def list(self, kind: str, limit: int = 500) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def delete(self, kind: str, record_id: str) -> None: ...
    @abstractmethod
    async def append_event(self, event: LiveEvent) -> LiveEvent: ...
    @abstractmethod
    async def events(self, after: int = 0, limit: int = 200) -> list[LiveEvent]: ...
    @abstractmethod
    async def latest_events(self, limit: int = 200) -> list[LiveEvent]: ...


class InMemoryControlStore(ControlStore):
    def __init__(self):
        self.records: dict[tuple[str, str], dict[str, Any]] = {}
        self.live_events: list[LiveEvent] = []
        self.lock = asyncio.Lock()

    async def start(self) -> None: return None
    async def close(self) -> None: return None

    async def put(
        self, kind: str, record_id: str, value: dict[str, Any], *, insert_only: bool = False,
        expected_revision: int | None = None,
    ) -> None:
        async with self.lock:
            key = (kind, record_id)
            if insert_only and key in self.records:
                raise ValueError("Record already exists")
            if expected_revision is not None:
                current = self.records.get(key)
                if current is None or int(current.get("revision", -1)) != expected_revision:
                    raise ValueError("Record revision conflict")
            self.records[key] = json.loads(json.dumps(value))

    async def get(self, kind: str, record_id: str) -> dict[str, Any] | None:
        value = self.records.get((kind, record_id))
        return json.loads(json.dumps(value)) if value is not None else None

    async def list(self, kind: str, limit: int = 500) -> list[dict[str, Any]]:
        values = [value for (item_kind, _), value in self.records.items() if item_kind == kind]
        return json.loads(json.dumps(values[-limit:]))

    async def delete(self, kind: str, record_id: str) -> None:
        async with self.lock:
            self.records.pop((kind, record_id), None)

    async def append_event(self, event: LiveEvent) -> LiveEvent:
        async with self.lock:
            event = event.model_copy(update={"sequence": len(self.live_events) + 1})
            self.live_events.append(event)
            if len(self.live_events) > 10000:
                self.live_events = self.live_events[-10000:]
            return event.model_copy(deep=True)

    async def events(self, after: int = 0, limit: int = 200) -> list[LiveEvent]:
        return [item.model_copy(deep=True) for item in self.live_events if item.sequence > after][:limit]

    async def latest_events(self, limit: int = 200) -> list[LiveEvent]:
        return [item.model_copy(deep=True) for item in reversed(self.live_events[-limit:])] if limit > 0 else []


class PostgresControlStore(ControlStore):
    """Shared control records and a cross-replica ordered live stream."""

    def __init__(self, config: StoreConfig):
        self.config = config
        self.pool: asyncpg.Pool | None = None

    async def start(self) -> None:
        if self.pool is None:
            self.pool = await asyncpg.create_pool(self.config.dsn, min_size=1, max_size=5)

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    def _pool(self) -> asyncpg.Pool:
        assert self.pool is not None
        return self.pool

    async def put(
        self, kind: str, record_id: str, value: dict[str, Any], *, insert_only: bool = False,
        expected_revision: int | None = None,
    ) -> None:
        if expected_revision is None:
            query = (
                "INSERT INTO bridge_control_records(kind,id,payload) VALUES($1,$2,$3::jsonb)"
                if insert_only else
                """INSERT INTO bridge_control_records(kind,id,payload) VALUES($1,$2,$3::jsonb)
                   ON CONFLICT(kind,id) DO UPDATE SET payload=EXCLUDED.payload,updated_at=now()"""
            )
            try:
                await self._pool().execute(query, kind, record_id, json.dumps(value))
            except asyncpg.UniqueViolationError as exc:
                raise ValueError("Record already exists") from exc
            return
        result = await self._pool().execute(
            """UPDATE bridge_control_records SET payload=$3::jsonb,updated_at=now()
               WHERE kind=$1 AND id=$2 AND (payload->>'revision')::int=$4""",
            kind, record_id, json.dumps(value), expected_revision,
        )
        if result != "UPDATE 1":
            raise ValueError("Record revision conflict")

    @staticmethod
    def _decode(row: Any) -> dict[str, Any]:
        value = row["payload"]
        return json.loads(value) if isinstance(value, str) else dict(value)

    async def get(self, kind: str, record_id: str) -> dict[str, Any] | None:
        row = await self._pool().fetchrow(
            "SELECT payload FROM bridge_control_records WHERE kind=$1 AND id=$2", kind, record_id,
        )
        return self._decode(row) if row else None

    async def list(self, kind: str, limit: int = 500) -> list[dict[str, Any]]:
        rows = await self._pool().fetch(
            """SELECT payload FROM bridge_control_records WHERE kind=$1
               ORDER BY updated_at DESC LIMIT $2""", kind, limit,
        )
        return [self._decode(row) for row in rows]

    async def delete(self, kind: str, record_id: str) -> None:
        await self._pool().execute(
            "DELETE FROM bridge_control_records WHERE kind=$1 AND id=$2", kind, record_id,
        )

    async def append_event(self, event: LiveEvent) -> LiveEvent:
        row = await self._pool().fetchrow(
            """INSERT INTO bridge_control_events(event_type,payload) VALUES($1,$2::jsonb)
               RETURNING sequence,created_at""",
            event.event_type, event.model_dump_json(exclude={"sequence"}),
        )
        return event.model_copy(update={
            "sequence": row["sequence"], "occurred_at": row["created_at"].isoformat(),
        })

    async def events(self, after: int = 0, limit: int = 200) -> list[LiveEvent]:
        rows = await self._pool().fetch(
            """SELECT sequence,event_type,payload,created_at FROM bridge_control_events
               WHERE sequence>$1 ORDER BY sequence LIMIT $2""", after, limit,
        )
        return self._live_events(rows)

    async def latest_events(self, limit: int = 200) -> list[LiveEvent]:
        """The newest events, newest first: what an operator opening the live view needs to see."""
        rows = await self._pool().fetch(
            """SELECT sequence,event_type,payload,created_at FROM bridge_control_events
               ORDER BY sequence DESC LIMIT $1""", limit,
        )
        return self._live_events(rows)

    @staticmethod
    def _live_events(rows) -> list[LiveEvent]:
        result = []
        for row in rows:
            payload = row["payload"]
            values = json.loads(payload) if isinstance(payload, str) else dict(payload)
            values.pop("event_type", None)
            result.append(LiveEvent.model_validate({
                **values, "sequence": row["sequence"], "event_type": row["event_type"],
                "occurred_at": row["created_at"].isoformat(),
            }))
        return result
