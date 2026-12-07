from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .adapters.base import PermanentAdapterError, SourceAdapter, TargetAdapter
from .bus import EventBus
from .config import CircuitBreakerConfig, PlatformConfig, ProcessingConfig, RouteConfig
from .observability import (
    CIRCUIT_REJECTED,
    ECHOES,
    EVENT_RETRIES,
    EVENTS_APPLIED,
    EVENTS_DEAD,
    EVENTS_PUBLISHED,
    POLL_FAILURES,
    TARGET_LATENCY,
    HealthState,
    observe_circuit,
)
from .mapping import mapped_event
from .models import (
    ApplyResult,
    BridgeEvent,
    EventLedgerEntry,
    Outcome,
    Snapshot,
    SystemName,
)
from .store import StateStore
from .telemetry import duration, increment, trace_attributes, traced_async

log = logging.getLogger(__name__)


class ConflictError(PermanentAdapterError):
    pass


class PlatformCircuitOpen(RuntimeError):
    """Defer work without contacting a platform that is open or already probing."""

    def __init__(self, platform: str, state: str, retry_after_seconds: float):
        super().__init__(f"Platform {platform} circuit is {state}")
        self.platform = platform
        self.state = state
        self.retry_after_seconds = max(0.1, retry_after_seconds)


def _compare_versions(left: str, right: str) -> int | None:
    """Return -1/0/1, or None when two opaque versions cannot be compared safely."""
    if left == right:
        return 0
    try:
        left_number, right_number = Decimal(left), Decimal(right)
        return (left_number > right_number) - (left_number < right_number)
    except InvalidOperation:
        pass
    try:
        left_date = datetime.fromisoformat(left.replace("Z", "+00:00"))
        right_date = datetime.fromisoformat(right.replace("Z", "+00:00"))
        return (left_date > right_date) - (left_date < right_date)
    except ValueError:
        return None


class SyncEngine:
    def __init__(
        self,
        store: StateStore,
        bus: EventBus,
        targets: dict[SystemName, TargetAdapter],
        processing: ProcessingConfig,
        platforms: dict[SystemName, PlatformConfig] | None = None,
        live=None,
    ):
        self.store = store
        self.bus = bus
        self.targets = targets
        self.processing = processing
        self.platforms = platforms or {}
        self.live = live
        self.target_semaphores = {
            system: asyncio.Semaphore(platform.max_concurrency)
            for system, platform in self.platforms.items()
        }

    async def _emit(self, event_type: str, route: RouteConfig, event: BridgeEvent, detail: str = "") -> None:
        if self.live is not None:
            await self.live.publish(
                event_type, platform=route.target, route=route.name,
                reference_id=event.event_id, detail=detail,
            )

    @staticmethod
    def _observe_result(platform: str, permit_generation: int, permit_state: str, circuit) -> None:
        observe_circuit(
            platform, circuit.state,
            transitioned=(circuit.generation != permit_generation or circuit.state != permit_state),
        )

    async def _apply_with_circuit(
        self, route: RouteConfig, event: BridgeEvent, mapped_record_id: str | None,
        config: CircuitBreakerConfig,
    ) -> ApplyResult:
        permit = await self.store.acquire_platform_permit(route.target, config)
        observe_circuit(route.target, permit.state)
        if not permit.allowed:
            CIRCUIT_REJECTED.labels(route.target, "target").inc()
            increment("legacy_bridge_platform_circuit_rejected_total", {
                "platform": route.target, "role": "target",
            })
            raise PlatformCircuitOpen(route.target, permit.state, permit.retry_after_seconds)
        try:
            result = await self.targets[route.target].apply(route.operation, event, mapped_record_id)
        except PermanentAdapterError:
            # The UI returned a definitive business/selector response, proving reachability.
            circuit = await self.store.finish_platform_call(
                route.target, permit.generation, True, config,
            )
            self._observe_result(route.target, permit.generation, permit.state, circuit)
            raise
        except Exception as exc:
            circuit = await self.store.finish_platform_call(
                route.target, permit.generation, False, config, str(exc),
            )
            self._observe_result(route.target, permit.generation, permit.state, circuit)
            raise
        circuit = await self.store.finish_platform_call(
            route.target, permit.generation, True, config,
        )
        self._observe_result(route.target, permit.generation, permit.state, circuit)
        return result

    async def _apply_target(
        self, route: RouteConfig, event: BridgeEvent, mapped_record_id: str | None
    ) -> ApplyResult:
        platform = self.platforms.get(route.target)
        semaphore = self.target_semaphores.get(route.target)
        if semaphore is None:
            if platform is None:
                return await self.targets[route.target].apply(route.operation, event, mapped_record_id)
            return await self._apply_with_circuit(
                route, event, mapped_record_id, platform.circuit_breaker,
            )
        async with semaphore:
            if platform is None:
                return await self.targets[route.target].apply(route.operation, event, mapped_record_id)
            return await self._apply_with_circuit(
                route, event, mapped_record_id, platform.circuit_breaker,
            )

    @traced_async("bridge.route.process", "route-worker")
    async def process(self, route: RouteConfig, original_event: BridgeEvent) -> Outcome:
        trace_attributes(
            bridge_route=route.name, bridge_event_id=original_event.event_id,
            bridge_event_type=original_event.event_type, bridge_source=route.source, bridge_target=route.target,
        )
        claim = await self.store.claim(route, original_event, self.processing.claim_lease_seconds)
        if not claim.acquired:
            await self.store.audit(route.name, original_event.event_id, "duplicate_or_inflight", {"reason": claim.reason})
            return Outcome(action="ack", detail=claim.reason)

        try:
            if original_event.origin != route.source or original_event.event_type != route.event_type:
                raise PermanentAdapterError("Event does not match route source and event type")
            event = original_event.filtered(route.fields)
            if route.mappings:
                event = mapped_event(event, route.mappings)
            previous = await self.store.get_mapping(route, event.source_record_id)
            if previous and not route.allow_stale:
                comparison = _compare_versions(event.source_version, previous.last_source_version)
                if comparison is not None and comparison < 0:
                    await self.store.mark_completed(route, original_event)
                    await self.store.record_event(EventLedgerEntry.for_route(
                        route, original_event, "stale_ignored", attempt=claim.attempts,
                    ))
                    await self.store.audit(route.name, event.event_id, "stale_ignored", {
                        "incoming": event.source_version, "last_applied": previous.last_source_version,
                    })
                    return Outcome(action="ack", detail="stale event ignored")
                if comparison == 0:
                    if event.fingerprint == previous.last_fingerprint:
                        await self.store.mark_completed(route, original_event)
                        return Outcome(action="ack", detail="same version and payload already applied")
                    raise ConflictError(
                        f"Record {event.source_record_id} has different payloads at source version {event.source_version}"
                    )

            mapped_record_id = previous.target_record_id if previous else await self.store.get_linked_record(
                route.source, event.source_record_id, route.target
            )
            if mapped_record_id is None and await self.store.delivery_in_flight(route.target, route.source):
                # A delivery the other way between these two apps is still running. This record may be
                # the one it just created, and its link is not saved yet: wait instead of making a copy.
                raise PlatformCircuitOpen(route.target, "busy with a reverse delivery", 2.0 + random.random() * 2)
            started = time.monotonic()
            with TARGET_LATENCY.labels(route.name).time():
                result = await self._apply_target(route, event, mapped_record_id)
            duration("legacy_bridge_target_apply_seconds", time.monotonic() - started, {"route": route.name})
            await self._complete(route, original_event, event, result)
            EVENTS_APPLIED.labels(route.name).inc()
            increment("legacy_bridge_events_applied_total", {"route": route.name})
            await self._emit("event.applied", route, original_event, result.target_record_id or "applied")
            return Outcome(action="ack", detail="applied")

        except PlatformCircuitOpen as exc:
            # No legacy call occurred, so this delivery does not consume max_attempts.
            detail = str(exc)
            await self.store.mark_retry(
                route, original_event, detail, consume_attempt=False,
            )
            await self.store.audit(route.name, original_event.event_id, "circuit_deferred", {
                "platform": exc.platform, "state": exc.state,
                "delay_seconds": exc.retry_after_seconds,
            })
            await self._emit("event.deferred", route, original_event, detail)
            return Outcome(
                action="retry", retry_delay_seconds=exc.retry_after_seconds, detail=detail,
            )
        except PermanentAdapterError as exc:
            return await self._dead_letter(route, original_event, str(exc))
        except Exception as exc:
            log.exception("Target apply failed", extra={"route": route.name, "event_id": original_event.event_id})
            if claim.attempts >= self.processing.max_attempts:
                return await self._dead_letter(route, original_event, str(exc))
            await self.store.mark_retry(route, original_event, str(exc))
            EVENT_RETRIES.labels(route.name).inc()
            increment("legacy_bridge_event_retries_total", {"route": route.name})
            delay = min(
                self.processing.retry_base_seconds * (2 ** max(0, claim.attempts - 1)),
                self.processing.retry_max_seconds,
            )
            platform = self.platforms.get(route.target)
            if platform and platform.circuit_breaker.enabled:
                circuit = await self.store.get_platform_circuit(route.target)
                if circuit.state == "open" and circuit.opened_until:
                    retry_after = max(0.1, (circuit.opened_until - datetime.now(circuit.opened_until.tzinfo)).total_seconds())
                    delay = max(delay, retry_after)
            await self.store.audit(route.name, original_event.event_id, "retry", {
                "attempt": claim.attempts, "error": str(exc), "delay_seconds": delay,
            })
            await self._emit("event.retry", route, original_event, str(exc))
            return Outcome(action="retry", retry_delay_seconds=delay, detail=str(exc))

    async def _complete(
        self, route: RouteConfig, original_event: BridgeEvent, filtered_event: BridgeEvent, result: ApplyResult
    ) -> None:
        await self.store.record_mapping(route, filtered_event, result)
        await self.store.record_write(route.target, result.target_record_id, filtered_event)
        await self.store.mark_completed(route, original_event, result)
        await self.store.audit(route.name, original_event.event_id, "completed", {
            "target": route.target,
            "target_record_id": result.target_record_id,
            "target_version": result.target_version,
            "correlation_id": original_event.correlation_id,
        })

    async def _dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> Outcome:
        EVENTS_DEAD.labels(route.name).inc()
        increment("legacy_bridge_dead_letters_total", {"route": route.name})
        await self.store.mark_dead_letter(route, event, error)
        await self.store.audit(route.name, event.event_id, "dead_letter", {"error": error})
        await self.bus.publish_dead_letter(route, event, error)
        if self.live is not None:
            await self._emit("event.dead_letter", route, event, error)
            lowered = error.lower()
            kind = (
                "authentication" if any(word in lowered for word in ("login", "authentication", "captcha", "mfa")) else
                "selector" if "selector" in lowered or "locator" in lowered else
                "conflict" if isinstance(error, ConflictError) or "conflict" in lowered else
                "business"
            )
            try:
                await self.live.create_task(
                    kind=kind, title=f"Recovery required for {route.name}", platform=route.target,
                    route=route.name, event_id=event.event_id,
                    evidence={"error": error[:2000]}, created_by="bridge-runtime",
                )
            except Exception:
                log.warning("Human recovery task creation failed", exc_info=True)
        return Outcome(action="dead_letter", detail=error)


class SourcePublisher:
    def __init__(
        self,
        sources: dict[SystemName, SourceAdapter],
        routes: list[RouteConfig],
        store: StateStore,
        bus: EventBus,
        processing: ProcessingConfig,
        health: HealthState | None = None,
        accepted_events: set[tuple[SystemName, str]] | None = None,
        platforms: dict[SystemName, PlatformConfig] | None = None,
        ledger_routes: list[RouteConfig] | None = None,
        live=None,
    ):
        self.sources = sources
        self.routes = routes
        self.store = store
        self.bus = bus
        self.processing = processing
        self.health = health
        self.accepted_events = accepted_events or set()
        self.platforms = platforms or {}
        self.ledger_routes = self.routes if ledger_routes is None else ledger_routes
        self.live = live
        self.empty_polls: dict[str, int] = {}
        self.failed_polls: dict[str, int] = {}

    async def _emit(self, event_type: str, system: str, detail: str = "", reference_id: str = "") -> None:
        if self.live is not None:
            await self.live.publish(
                event_type, platform=system, reference_id=reference_id, detail=detail,
            )

    def _matching_routes(self, observation) -> list[RouteConfig]:
        return [
            route for route in self.routes
            if route.source == observation.system and route.event_type == observation.event_type
        ]

    def _ledger_routes(self, observation) -> list[RouteConfig]:
        return [
            route for route in self.ledger_routes
            if route.source == observation.system and route.event_type == observation.event_type
        ]

    async def _record(self, route: RouteConfig, event: BridgeEvent, transition: str) -> None:
        await self.store.record_event(EventLedgerEntry.for_route(route, event, transition))

    @traced_async("bridge.source.poll", "source-listener")
    async def poll_once(self, system: SystemName) -> int:
        trace_attributes(bridge_source=system)
        published = 0
        adapter = self.sources[system]
        platform = self.platforms.get(system)
        if platform is None:
            observations = await adapter.fetch()
        else:
            config = platform.circuit_breaker
            permit = await self.store.acquire_platform_permit(system, config)
            observe_circuit(system, permit.state)
            if not permit.allowed:
                CIRCUIT_REJECTED.labels(system, "source").inc()
                increment("legacy_bridge_platform_circuit_rejected_total", {
                    "platform": system, "role": "source",
                })
                raise PlatformCircuitOpen(system, permit.state, permit.retry_after_seconds)
            try:
                observations = await adapter.fetch()
            except PermanentAdapterError:
                circuit = await self.store.finish_platform_call(
                    system, permit.generation, True, config,
                )
                SyncEngine._observe_result(system, permit.generation, permit.state, circuit)
                raise
            except Exception as exc:
                circuit = await self.store.finish_platform_call(
                    system, permit.generation, False, config, str(exc),
                )
                SyncEngine._observe_result(system, permit.generation, permit.state, circuit)
                raise
            circuit = await self.store.finish_platform_call(
                system, permit.generation, True, config,
            )
            SyncEngine._observe_result(system, permit.generation, permit.state, circuit)
        for observation in observations:
            matching_routes = self._matching_routes(observation)
            ledger_routes = self._ledger_routes(observation)
            if not matching_routes and (observation.system, observation.event_type) not in self.accepted_events:
                ignored = observation.to_event()
                await self.store.record_event(EventLedgerEntry(
                    event_id=ignored.event_id, transition="ignored", source=system,
                    event_type=ignored.event_type, source_record_id=ignored.source_record_id,
                    detail="No route or document trigger accepts this event",
                ))
                await adapter.acknowledge(observation)
                await self.store.audit("source", observation.event_id, "ignored_no_route", {
                    "system": system, "event_type": observation.event_type,
                })
                continue
            event = observation.to_event()
            # Fingerprint only fields owned by the configured routes. This prevents
            # unrelated UI changes from breaking echo suppression or causing updates.
            if all(route.fields for route in matching_routes):
                owned_fields = sorted({field for route in matching_routes for field in route.fields})
                event = event.filtered(owned_fields)
            previous = await self.store.get_snapshot(system, observation.record_id)
            if previous and previous.version == event.source_version and previous.fingerprint == event.fingerprint:
                # The record is unchanged. If a bridge write of these same values is still
                # waiting for its echo, that echo will never come (the write changed nothing),
                # so clear it now; otherwise a person later setting these values would be
                # taken for the echo and dropped (B8).
                await self.store.consume_write_echo(
                    system, observation.record_id, event.fingerprint, self.processing.echo_suppression_minutes
                )
                for ledger_route in ledger_routes:
                    await self._record(ledger_route, event, "duplicate")
                await adapter.acknowledge(observation)
                continue
            echo_event_id = await self.store.consume_write_echo(
                system, observation.record_id, event.fingerprint, self.processing.echo_suppression_minutes
            )
            if echo_event_id:
                await self.store.record_snapshot(system, observation.record_id, Snapshot(
                    version=event.source_version, fingerprint=event.fingerprint, event_id=event.event_id,
                ))
                for ledger_route in ledger_routes:
                    await self._record(ledger_route, event, "echo_suppressed")
                await adapter.acknowledge(observation)
                await self.store.audit("source", event.event_id, "echo_suppressed", {
                    "system": system, "record_id": observation.record_id, "write_event_id": echo_event_id,
                })
                ECHOES.labels(system).inc()
                increment("legacy_bridge_echoes_suppressed_total", {"system": system})
                continue
            for ledger_route in ledger_routes:
                await self._record(ledger_route, event, "received")
                await self._record(ledger_route, event, "accepted")
            await self.bus.publish(event)
            for ledger_route in ledger_routes:
                await self._record(ledger_route, event, "published")
            EVENTS_PUBLISHED.labels(system, event.event_type).inc()
            increment("legacy_bridge_events_published_total", {"system": system, "event_type": event.event_type})
            await self.store.record_snapshot(system, observation.record_id, Snapshot(
                version=event.source_version, fingerprint=event.fingerprint, event_id=event.event_id,
            ))
            await adapter.acknowledge(observation)
            await self.store.audit("source", event.event_id, "published", {
                "system": system, "record_id": observation.record_id, "version": event.source_version,
            })
            published += 1
            await self._emit("event.published", system, event.event_type, event.event_id)
        return published

    async def run(self, system: SystemName, stop: asyncio.Event) -> None:
        while not stop.is_set():
            platform = self.platforms.get(system)
            base_delay = (
                platform.poll_interval_seconds
                if platform and platform.poll_interval_seconds is not None
                else self.processing.poll_interval_seconds
            )
            delay = base_delay
            try:
                published = await self.poll_once(system)
                self.failed_polls[system] = 0
                if published:
                    self.empty_polls[system] = 0
                elif platform and platform.adaptive_polling:
                    self.empty_polls[system] = self.empty_polls.get(system, 0) + 1
                    delay = min(
                        platform.max_poll_interval_seconds,
                        base_delay * (2 ** min(self.empty_polls[system] - 1, 10)),
                    )
                if self.health:
                    self.health.listener_success(system)
            except PlatformCircuitOpen as exc:
                delay = exc.retry_after_seconds
                if self.health:
                    self.health.listener_failure(system, str(exc))
                log.warning("Source polling deferred by circuit", extra={
                    "system": system, "state": exc.state, "delay_seconds": delay,
                })
                await self._emit("listener.deferred", system, str(exc))
            except Exception as exc:
                POLL_FAILURES.labels(system).inc()
                increment("legacy_bridge_poll_failures_total", {"system": system})
                if self.health:
                    self.health.listener_failure(system, str(exc))
                log.exception("Source polling failed", extra={"system": system})
                await self._emit("listener.failed", system, str(exc))
                if platform and platform.adaptive_polling:
                    self.failed_polls[system] = self.failed_polls.get(system, 0) + 1
                    delay = min(
                        platform.max_poll_interval_seconds,
                        base_delay * (2 ** min(self.failed_polls[system] - 1, 10)),
                    )
            if platform and platform.polling_jitter_seconds:
                delay += random.uniform(0, platform.polling_jitter_seconds)
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
