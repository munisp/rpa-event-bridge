from __future__ import annotations

from datetime import timedelta

from legacy_bridge.adapters.base import TargetAdapter
from legacy_bridge.adapters.simulated import SimulatedAdapter
from legacy_bridge.bus import InMemoryEventBus
from legacy_bridge.config import ProcessingConfig, RouteConfig
from legacy_bridge.engine import SourcePublisher, SyncEngine
from legacy_bridge.models import BridgeEvent, EventLedgerEntry, utc_now
from legacy_bridge.store import InMemoryStateStore


def route() -> RouteConfig:
    return RouteConfig(
        name="custom_to_salesforce", event_type="record.changed", source="custom_app",
        target="salesforce", operation="upsert",
    )


async def test_complete_lifecycle_is_countable_without_payloads():
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    source, target = SimulatedAdapter("custom_app"), SimulatedAdapter("salesforce")
    publisher = SourcePublisher(
        {"custom_app": source}, [route()], store, bus, ProcessingConfig(),
    )
    engine = SyncEngine(store, bus, {"salesforce": target}, ProcessingConfig())
    source.external_upsert("C-1", {"name": "Ada", "private": "not-ledgered"}, "1")
    assert await publisher.poll_once("custom_app") == 1
    published = bus.queues["legacy.bridge.events.custom_app.record.changed"].get_nowait()
    assert (await engine.process(route(), published)).action == "ack"

    history = await store.event_history(published.event_id)
    assert [entry.transition for entry in history] == [
        "received", "accepted", "published", "processing", "completed",
    ]
    completed = history[-1]
    assert completed.target_record_id == "C-1"
    assert completed.source == "custom_app"
    assert completed.target == "salesforce"
    assert "private" not in completed.model_dump_json()

    assert await store.count_events(platform="salesforce") == {
        "event_count": 1, "transition_count": 5,
    }
    assert await store.count_events(route=route().name, transition="completed") == {
        "event_count": 1, "transition_count": 1,
    }
    assert await store.count_events(event_type="other") == {
        "event_count": 0, "transition_count": 0,
    }


async def test_duplicate_source_observation_is_idempotent_in_ledger():
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    source = SimulatedAdapter("custom_app")
    publisher = SourcePublisher(
        {"custom_app": source}, [route()], store, bus, ProcessingConfig(),
    )
    source.external_upsert("C-1", {"name": "Ada"}, "1")
    await publisher.poll_once("custom_app")
    event = bus.queues["legacy.bridge.events.custom_app.record.changed"].get_nowait()
    # Recording the same fact repeatedly is safe under the ledger's idempotency key.
    entry = EventLedgerEntry.for_route(route(), event, "published")
    await store.record_event(entry)
    await store.record_event(entry)
    assert (await store.count_events(transition="published"))["transition_count"] == 1

    duplicate = EventLedgerEntry.for_route(route(), event, "duplicate")
    await store.record_event(duplicate)
    await store.record_event(duplicate)
    counts = await store.count_events(transition="duplicate")
    assert counts == {"event_count": 1, "transition_count": 1}


async def test_attempts_dead_letter_replay_and_time_filters_are_exact():
    class OfflineTarget(TargetAdapter):
        async def apply(self, operation, item, mapped_record_id=None):
            raise TimeoutError("offline")

    store, bus = InMemoryStateStore(), InMemoryEventBus()
    engine = SyncEngine(
        store, bus, {"salesforce": OfflineTarget()},
        ProcessingConfig(max_attempts=2, retry_base_seconds=0.001),
    )
    event = BridgeEvent(
        event_id="event-ledger-retry", event_type="record.changed", origin="custom_app",
        source_record_id="C-2", source_version="1", payload={},
    )
    assert (await engine.process(route(), event)).action == "retry"
    assert (await engine.process(route(), event)).action == "dead_letter"
    replayed = await store.replay_dead_letter(route().name, event.event_id)
    assert replayed is not None

    history = await store.event_history(event.event_id)
    processing = [entry for entry in history if entry.transition == "processing"]
    assert [entry.attempt for entry in processing] == [1, 2]
    assert [entry.attempt for entry in history if entry.transition == "retry"] == [1]
    assert [entry.attempt for entry in history if entry.transition == "dead_letter"] == [2]
    assert len([entry for entry in history if entry.transition == "replayed"]) == 1

    earliest = min(entry.occurred_at for entry in history)
    latest = max(entry.occurred_at for entry in history)
    assert (await store.count_events(occurred_before=earliest))["transition_count"] == 0
    assert (await store.count_events(occurred_after=latest + timedelta(seconds=1)))["event_count"] == 0
    assert (await store.count_events(
        occurred_after=earliest - timedelta(seconds=1),
        occurred_before=latest + timedelta(seconds=1),
    ))["event_count"] == 1
