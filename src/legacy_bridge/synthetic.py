from __future__ import annotations

import asyncio
import logging
import time
import uuid

from .bus import EventBus
from .config import AvailabilityConfig, RouteConfig
from .models import BridgeEvent, utc_now
from .observability import SYNTHETIC_FAILURE, SYNTHETIC_LATENCY, SYNTHETIC_SUCCESS
from .store import StateStore
from .telemetry import duration, increment, trace_attributes, traced_async

log = logging.getLogger(__name__)


class SyntheticMonitor:
    """Executes real configured target workflows using non-revenue canary records."""

    def __init__(self, bus: EventBus, store: StateStore, config: AvailabilityConfig):
        self.bus = bus
        self.store = store
        self.config = config

    @traced_async("bridge.synthetic.check", "synthetic-monitor")
    async def check(self, route: RouteConfig) -> bool:
        trace_attributes(bridge_route=route.name)
        started = time.monotonic()
        event = BridgeEvent(
            event_type=route.event_type,
            origin=route.source,
            source_record_id=f"synthetic-{route.name}",
            source_version=utc_now().isoformat(),
            payload={"synthetic_probe": True, "requested_at": utc_now().isoformat()},
        )
        await self.bus.publish(event)
        deadline = started + self.config.synthetic_timeout_seconds
        status = None
        while time.monotonic() < deadline:
            status = await self.store.claim_status(route.name, event.event_id)
            if status in {"completed", "dead_letter"}:
                break
            await asyncio.sleep(0.25)
        elapsed = time.monotonic() - started
        SYNTHETIC_LATENCY.labels(route.name).observe(elapsed)
        duration("legacy_bridge_synthetic_seconds", elapsed, {"route": route.name})
        success = status == "completed"
        if success:
            SYNTHETIC_SUCCESS.labels(route.name).inc()
        else:
            SYNTHETIC_FAILURE.labels(route.name).inc()
            log.error("Synthetic transaction failed", extra={"route": route.name, "status": status})
        increment("legacy_bridge_synthetic_checks_total", {"route": route.name, "result": "success" if success else "failure"})
        await self.store.audit("synthetic", event.event_id, "completed" if success else "failed", {
            "route": route.name, "claim_status": status, "elapsed_seconds": elapsed,
        })
        return success

    async def run(self, routes: list[RouteConfig], stop: asyncio.Event) -> None:
        while not stop.is_set():
            for route in routes:
                if stop.is_set():
                    break
                try:
                    await self.check(route)
                except Exception:
                    SYNTHETIC_FAILURE.labels(route.name).inc()
                    log.exception("Synthetic check error", extra={"route": route.name})
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.config.synthetic_interval_seconds)
            except asyncio.TimeoutError:
                pass
