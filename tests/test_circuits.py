from __future__ import annotations

import asyncio

import pytest

from legacy_bridge.adapters.base import PermanentAdapterError, SourceAdapter, TargetAdapter
from legacy_bridge.bus import InMemoryEventBus
from legacy_bridge.config import CircuitBreakerConfig, PlatformConfig, ProcessingConfig, RouteConfig
from legacy_bridge.engine import PlatformCircuitOpen, SourcePublisher, SyncEngine
from legacy_bridge.models import ApplyResult, BridgeEvent
from legacy_bridge.store import InMemoryStateStore


def route() -> RouteConfig:
    return RouteConfig(
        name="custom_to_salesforce", event_type="customer.changed", source="custom_app",
        target="salesforce", operation="upsert",
    )


def event() -> BridgeEvent:
    return BridgeEvent(
        event_id="event-circuit", event_type="customer.changed", origin="custom_app",
        source_record_id="C-1", source_version="1", payload={"name": "Ada"},
    )


def policy(recovery_timeout_seconds: float = 0.02) -> PlatformConfig:
    return PlatformConfig(circuit_breaker=CircuitBreakerConfig(
        failure_threshold=1, recovery_timeout_seconds=recovery_timeout_seconds,
    ))


class RecoveringTarget(TargetAdapter):
    def __init__(self):
        self.calls = 0

    async def apply(self, operation, item, mapped_record_id=None):
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("legacy platform unavailable")
        return ApplyResult(target_record_id="SF-1", target_version="2")


async def test_target_opens_defers_without_consuming_attempts_then_recovers():
    store = InMemoryStateStore()
    target = RecoveringTarget()
    engine = SyncEngine(
        store, InMemoryEventBus(), {"salesforce": target},
        ProcessingConfig(max_attempts=3, retry_base_seconds=0.001),
        platforms={"salesforce": policy(recovery_timeout_seconds=60)},
    )

    first = await engine.process(route(), event())
    assert first.action == "retry"
    assert first.retry_delay_seconds >= 0.01
    assert (await store.get_platform_circuit("salesforce")).state == "open"
    assert store.claims[(route().name, event().event_id)]["attempts"] == 1

    deferred = await engine.process(route(), event())
    assert deferred.action == "retry"
    assert "circuit is open" in deferred.detail
    assert target.calls == 1
    # A rejected delivery returns its claim attempt to the normal retry budget.
    assert store.claims[(route().name, event().event_id)]["attempts"] == 1

    # Move the recovery deadline explicitly instead of relying on scheduler timing.
    circuit = await store.get_platform_circuit("salesforce")
    circuit.opened_until = circuit.opened_until.replace(year=circuit.opened_until.year - 1)
    store.platform_circuits["salesforce"] = circuit
    recovered = await engine.process(route(), event())
    assert recovered.action == "ack"
    assert target.calls == 2
    circuit = await store.get_platform_circuit("salesforce")
    assert circuit.state == "closed"
    assert circuit.failure_count == 0
    assert circuit.half_open_inflight is False


async def test_permanent_target_response_does_not_count_as_platform_outage():
    class BusinessFailure(TargetAdapter):
        async def apply(self, operation, item, mapped_record_id=None):
            raise PermanentAdapterError("No matching record")

    store = InMemoryStateStore()
    engine = SyncEngine(
        store, InMemoryEventBus(), {"salesforce": BusinessFailure()},
        ProcessingConfig(max_attempts=3), platforms={"salesforce": policy()},
    )
    outcome = await engine.process(route(), event())
    assert outcome.action == "dead_letter"
    circuit = await store.get_platform_circuit("salesforce")
    assert circuit.state == "closed"
    assert circuit.failure_count == 0


async def test_half_open_allows_only_one_probe_and_stale_results_are_ignored():
    store = InMemoryStateStore()
    config = policy(60).circuit_breaker
    first = await store.acquire_platform_permit("salesforce", config)
    await store.finish_platform_call("salesforce", first.generation, False, config, "offline")
    denied = await store.acquire_platform_permit("salesforce", config)
    assert denied.allowed is False

    reset = await store.reset_platform_circuit("salesforce")
    assert reset.generation == first.generation + 2
    stale = await store.finish_platform_call(
        "salesforce", first.generation, False, config, "stale failure",
    )
    assert stale.state == "closed"
    assert stale.failure_count == 0

    opened = await store.acquire_platform_permit("salesforce", config)
    circuit = await store.finish_platform_call("salesforce", opened.generation, False, config, "offline")
    circuit.opened_until = circuit.opened_until.replace(year=circuit.opened_until.year - 1)
    store.platform_circuits["salesforce"] = circuit
    probe = await store.acquire_platform_permit("salesforce", config)
    assert probe.allowed and probe.state == "half_open"
    competing = await store.acquire_platform_permit("salesforce", config)
    assert competing.allowed is False
    assert competing.retry_after_seconds == 1


class RecoveringSource(SourceAdapter):
    def __init__(self):
        self.calls = 0

    async def fetch(self):
        self.calls += 1
        if self.calls == 1:
            raise ConnectionError("source unreachable")
        return []

    async def acknowledge(self, observation):
        return None


async def test_source_uses_shared_circuit_and_recovery_probe():
    store = InMemoryStateStore()
    source = RecoveringSource()
    publisher = SourcePublisher(
        {"custom_app": source}, [], store, InMemoryEventBus(), ProcessingConfig(),
        platforms={"custom_app": policy()},
    )
    with pytest.raises(ConnectionError, match="unreachable"):
        await publisher.poll_once("custom_app")
    with pytest.raises(PlatformCircuitOpen):
        await publisher.poll_once("custom_app")
    assert source.calls == 1
    await asyncio.sleep(0.025)
    assert await publisher.poll_once("custom_app") == 0
    assert source.calls == 2
    assert (await store.get_platform_circuit("custom_app")).state == "closed"
