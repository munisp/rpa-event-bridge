from __future__ import annotations

import os
import uuid

import pytest

from legacy_bridge.config import StoreConfig
from legacy_bridge.control_models import LiveEvent
from legacy_bridge.control_store import PostgresControlStore
from legacy_bridge.store import PostgresStateStore

DSN = os.environ.get("BRIDGE_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not DSN, reason="Set BRIDGE_TEST_DATABASE_URL to run live PostgreSQL integration tests")
async def test_migrations_and_postgres_control_store_round_trip():
    config = StoreConfig(mode="postgres", dsn=DSN)
    state = PostgresStateStore(config)
    control = PostgresControlStore(config)
    await state.start()
    try:
        # Applying the complete migration chain twice proves idempotent upgrades.
        await state.migrate()
        await state.migrate()
    finally:
        await state.close()

    suffix = uuid.uuid4().hex
    record_id = f"task-{suffix}"
    await control.start()
    try:
        await control.put("human_task", record_id, {"task_id": record_id, "status": "open"}, insert_only=True)
        with pytest.raises(ValueError, match="already exists"):
            await control.put("human_task", record_id, {"task_id": record_id}, insert_only=True)
        await control.put("human_task", record_id, {"task_id": record_id, "status": "resolved"})
        assert (await control.get("human_task", record_id))["status"] == "resolved"
        assert any(item["task_id"] == record_id for item in await control.list("human_task"))

        first = await control.append_event(LiveEvent(event_type="event.applied", reference_id=record_id))
        second = await control.append_event(LiveEvent(event_type="event.retry", reference_id=record_id))
        assert second.sequence > first.sequence > 0
        events = await control.events(after=first.sequence)
        assert any(item.sequence == second.sequence and item.reference_id == record_id for item in events)
        await control.delete("human_task", record_id)
        assert await control.get("human_task", record_id) is None
    finally:
        await control.close()
