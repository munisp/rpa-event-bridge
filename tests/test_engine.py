from __future__ import annotations

import asyncio

import pytest

from legacy_bridge.adapters.base import TargetAdapter
from legacy_bridge.adapters.simulated import SimulatedAdapter
from legacy_bridge.bus import InMemoryEventBus
from legacy_bridge.config import PlatformConfig, ProcessingConfig, RouteConfig
from legacy_bridge.engine import SourcePublisher, SyncEngine
from legacy_bridge.models import ApplyResult, BridgeEvent, Observation
from legacy_bridge.store import InMemoryStateStore


def route(**overrides) -> RouteConfig:
    values = dict(
        name="custom_to_salesforce", event_type="customer.changed", source="custom_app",
        target="salesforce", operation="upsert", fields=["name", "status"],
    )
    values.update(overrides)
    return RouteConfig(**values)


def event(**overrides) -> BridgeEvent:
    values = dict(
        event_id="event-1", event_type="customer.changed", origin="custom_app",
        source_record_id="C-1", source_version="2", payload={"name": "Example", "status": "new"},
    )
    values.update(overrides)
    return BridgeEvent(**values)


@pytest.fixture
def setup():
    store = InMemoryStateStore()
    bus = InMemoryEventBus()
    target = SimulatedAdapter("salesforce")
    processing = ProcessingConfig(max_attempts=3, retry_base_seconds=0.001)
    engine = SyncEngine(store, bus, {"salesforce": target}, processing)
    return store, bus, target, processing, engine


async def test_applies_and_deduplicates_event(setup):
    store, bus, target, _, engine = setup
    assert (await engine.process(route(), event())).action == "ack"
    assert (await engine.process(route(), event())).action == "ack"
    assert target.apply_calls == 1
    assert target.public_record("C-1") == {"name": "Example", "status": "new"}


async def test_stale_version_does_not_overwrite_newer_value(setup):
    store, bus, target, _, engine = setup
    await engine.process(route(), event())
    outcome = await engine.process(route(), event(
        event_id="event-old", source_version="1", payload={"name": "Old", "status": "old"},
    ))
    assert outcome.action == "ack"
    assert outcome.detail == "stale event ignored"
    assert target.public_record("C-1")["name"] == "Example"
    assert any(a["status"] == "stale_ignored" for a in store.audits)


async def test_same_version_with_different_payload_is_conflict(setup):
    store, bus, target, _, engine = setup
    await engine.process(route(), event())
    outcome = await engine.process(route(), event(
        event_id="event-conflict", payload={"name": "Different", "status": "new"},
    ))
    assert outcome.action == "dead_letter"
    assert "different payloads" in outcome.detail
    assert target.apply_calls == 1
    assert len(bus.dead_letters) == 1


class FlakyTarget(TargetAdapter):
    def __init__(self):
        self.calls = 0

    async def apply(
        self, operation: str, item: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult:
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("browser timed out")
        return ApplyResult(target_record_id=item.source_record_id, target_version="v2")


async def test_transient_failure_retries_then_completes():
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    target = FlakyTarget()
    engine = SyncEngine(store, bus, {"salesforce": target}, ProcessingConfig(max_attempts=3))
    first = await engine.process(route(), event())
    second = await engine.process(route(), event())
    assert first.action == "retry"
    assert first.retry_delay_seconds > 0
    assert second.action == "ack"
    assert target.calls == 2


async def test_retry_budget_ends_in_dead_letter():
    store, bus = InMemoryStateStore(), InMemoryEventBus()

    class AlwaysFails(TargetAdapter):
        async def apply(self, operation, item, mapped_record_id=None):
            raise TimeoutError("unavailable")

    engine = SyncEngine(store, bus, {"salesforce": AlwaysFails()}, ProcessingConfig(max_attempts=1))
    outcome = await engine.process(route(), event())
    assert outcome.action == "dead_letter"
    assert len(store.dead_letters) == 1
    assert len(bus.dead_letters) == 1


async def test_bidirectional_echo_suppression_and_field_filtering():
    routes = [
        route(),
        route(name="salesforce_to_custom", source="salesforce", target="custom_app"),
    ]
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    custom, salesforce = SimulatedAdapter("custom_app", "customer.changed"), SimulatedAdapter("salesforce", "customer.changed")
    processing = ProcessingConfig()
    publisher = SourcePublisher(
        {"custom_app": custom, "salesforce": salesforce}, routes, store, bus, processing,
    )
    engine = SyncEngine(store, bus, {"custom_app": custom, "salesforce": salesforce}, processing)
    custom.external_upsert("C-1", {"name": "Example", "status": "new", "private": "do-not-sync"}, "1")
    assert await publisher.poll_once("custom_app") == 1
    published = bus.queues["legacy.bridge.events.custom_app.customer.changed"].get_nowait()
    assert "private" not in published.payload
    await engine.process(routes[0], published)

    # The Salesforce writer changes only its version. Its own reflection is suppressed.
    salesforce_observation = (await salesforce.fetch())[0]
    assert await publisher.poll_once("salesforce") == 0
    assert salesforce_observation.payload["name"] == "Example"

    salesforce.external_upsert("C-1", {"name": "Example", "status": "qualified"}, "2")
    assert await publisher.poll_once("salesforce") == 1
    reverse = bus.queues["legacy.bridge.events.salesforce.customer.changed"].get_nowait()
    await engine.process(routes[1], reverse)
    assert custom.public_record("C-1")["status"] == "qualified"
    assert await publisher.poll_once("custom_app") == 0
    assert custom.apply_calls == 1
    assert salesforce.apply_calls == 1


async def test_reverse_route_reuses_cross_system_record_link():
    forward = route()
    reverse = route(name="salesforce_to_custom", source="salesforce", target="custom_app")
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    custom = SimulatedAdapter("custom_app")
    custom.external_upsert("C-1", {"name": "Example", "status": "new"}, "1")
    await store.record_mapping(forward, event(), ApplyResult(
        target_record_id="003000000000001", target_version="v1",
    ))
    engine = SyncEngine(store, bus, {"custom_app": custom}, ProcessingConfig())
    reverse_event = event(
        event_id="salesforce-change", origin="salesforce", source_record_id="003000000000001",
        payload={"name": "Example", "status": "qualified"},
    )
    outcome = await engine.process(reverse, reverse_event)
    assert outcome.action == "ack"
    assert custom.public_record("C-1")["status"] == "qualified"
    assert custom.public_record("003000000000001") is None


async def test_dead_letter_can_be_replayed_once(setup):
    store, bus, target, _, engine = setup

    class FailingBusTarget(TargetAdapter):
        async def apply(self, operation, item, mapped_record_id=None):
            raise TimeoutError("offline")

    failing_engine = SyncEngine(
        store, bus, {"salesforce": FailingBusTarget()}, ProcessingConfig(max_attempts=1),
    )
    await failing_engine.process(route(), event())
    replayed = await store.replay_dead_letter(route().name, "event-1")
    assert replayed is not None and replayed.event_id == "event-1"
    assert replayed.payload == event().payload
    assert await store.replay_dead_letter(route().name, "event-1") is None


async def test_platform_concurrency_limit_is_enforced():
    class ConcurrencyProbe(TargetAdapter):
        def __init__(self):
            self.active = 0
            self.maximum = 0

        async def apply(self, operation, item, mapped_record_id=None):
            self.active += 1
            self.maximum = max(self.maximum, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return ApplyResult(target_record_id="SF-1", target_version="1")

    target = ConcurrencyProbe()
    engine = SyncEngine(
        InMemoryStateStore(), InMemoryEventBus(), {"salesforce": target}, ProcessingConfig(),
        platforms={"salesforce": PlatformConfig(max_concurrency=2)},
    )
    await asyncio.gather(*[
        engine._apply_target(route(), event(), None) for _ in range(7)
    ])
    assert target.maximum == 2


class _NoChangeOnSameValues(SimulatedAdapter):
    """Like EspoCRM: saving the values a record already has changes nothing, not even its version."""

    async def apply(self, operation, event, mapped_record_id=None):
        record_id = mapped_record_id or event.source_record_id
        current = self.records.get(record_id)
        if current and all(current.get(k) == v for k, v in event.payload.items()):
            self.apply_calls += 1
            return ApplyResult(target_record_id=record_id, target_version=str(current["_version"]), receipt={})
        return await super().apply(operation, event, mapped_record_id)


async def test_unchanged_write_does_not_swallow_a_later_real_edit():
    """B8: a write that changed nothing leaves no echo; a person later setting the
    same values in the target must still be synced back."""
    routes = [
        route(),
        route(name="salesforce_to_custom", source="salesforce", target="custom_app"),
    ]
    store, bus = InMemoryStateStore(), InMemoryEventBus()
    custom = SimulatedAdapter("custom_app", "customer.changed")
    salesforce = _NoChangeOnSameValues("salesforce", "customer.changed")
    processing = ProcessingConfig()
    adapters = {"custom_app": custom, "salesforce": salesforce}
    publisher = SourcePublisher(adapters, routes, store, bus, processing)
    engine = SyncEngine(store, bus, adapters, processing)
    forward = "legacy.bridge.events.custom_app.customer.changed"
    reverse = "legacy.bridge.events.salesforce.customer.changed"

    custom.external_upsert("C-1", {"name": "Example", "status": "new"}, "1")
    assert await publisher.poll_once("custom_app") == 1
    await engine.process(routes[0], bus.queues[forward].get_nowait())
    assert await publisher.poll_once("salesforce") == 0          # its own echo

    # The source saves again with the same synced values: the target write changes nothing.
    custom.external_upsert("C-1", {"name": "Example", "status": "new", "note": "x"}, "2")
    assert await publisher.poll_once("custom_app") == 1
    await engine.process(routes[0], bus.queues[forward].get_nowait())
    assert await publisher.poll_once("salesforce") == 0          # nothing changed there

    # A person edits the target, it syncs back, then they set it back by hand.
    salesforce.external_upsert("C-1", {"name": "Example", "status": "qualified"}, "s2")
    assert await publisher.poll_once("salesforce") == 1
    await engine.process(routes[1], bus.queues[reverse].get_nowait())
    assert custom.public_record("C-1")["status"] == "qualified"
    assert await publisher.poll_once("custom_app") == 0          # echo of that write

    salesforce.external_upsert("C-1", {"name": "Example", "status": "new"}, "s3")
    assert await publisher.poll_once("salesforce") == 1          # B8: was 0 (taken for an echo)
    await engine.process(routes[1], bus.queues[reverse].get_nowait())
    assert custom.public_record("C-1")["status"] == "new"


async def test_waits_for_reverse_delivery_before_creating_a_copy():
    """B13: the back-route must not create a duplicate while the forward create is still saving its link."""
    store = InMemoryStateStore()
    bus = InMemoryEventBus()
    custom = SimulatedAdapter("custom_app")
    salesforce = SimulatedAdapter("salesforce")
    engine = SyncEngine(store, bus, {"custom_app": custom, "salesforce": salesforce},
                        ProcessingConfig(max_attempts=3, retry_base_seconds=0.001))
    forward = route()
    back = route(name="salesforce_to_custom", source="salesforce", target="custom_app", event_type="customer.changed")
    # The forward delivery is claimed (creating the Salesforce record) but has not finished yet.
    assert (await store.claim(forward, event(), 60)).acquired
    echo = event(event_id="sf-1", origin="salesforce", source_record_id="SF-9")
    outcome = await engine.process(back, echo)
    assert outcome.action == "retry"
    assert custom.apply_calls == 0
    assert (await store.claim_status(back.name, "sf-1")) == "retry"
    # Once the forward delivery is done and linked, the back-route updates the original record instead.
    await store.record_mapping(forward, event(), ApplyResult(target_record_id="SF-9", target_version="1"))
    await store.mark_completed(forward, event())
    outcome = await engine.process(back, echo)
    assert outcome.action == "ack"
    assert custom.apply_calls == 1
    assert "C-1" in custom.records and len(custom.records) == 1
