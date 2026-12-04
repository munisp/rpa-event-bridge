from __future__ import annotations

import asyncio

import httpx

from legacy_bridge.observability import HealthServer, HealthState


async def test_health_metrics_and_readiness_reflect_listener_and_auth_state():
    state = HealthState(stale_after_seconds=0.5)
    server = HealthServer("127.0.0.1", 0, state)
    server.start()
    port = server.server.server_address[1]
    try:
        async with httpx.AsyncClient() as client:
            # Warm up the client and connection before starting the short freshness window.
            # Cold HTTP setup can otherwise exceed 0.5 seconds on constrained test hosts.
            await client.get(f"http://127.0.0.1:{port}/live")
            state.ready = True
            state.listener_success("custom_app")
            state.auth_status("custom_app", True)
            live = await client.get(f"http://127.0.0.1:{port}/live")
            ready = await client.get(f"http://127.0.0.1:{port}/ready")
            metrics = await client.get(f"http://127.0.0.1:{port}/metrics")
        assert live.status_code == 200
        assert ready.status_code == 200
        assert "legacy_bridge_listener_healthy" in metrics.text

        state.auth_status("custom_app", False, "session expired")
        async with httpx.AsyncClient() as client:
            unauthenticated = await client.get(f"http://127.0.0.1:{port}/ready")
        assert unauthenticated.status_code == 503
        assert unauthenticated.json()["unauthenticated_systems"] == ["custom_app"]

        state.auth_status("custom_app", True)
        await asyncio.sleep(0.55)
        async with httpx.AsyncClient() as client:
            stale = await client.get(f"http://127.0.0.1:{port}/ready")
        assert stale.status_code == 503
        assert stale.json()["stale_listeners"] == ["custom_app"]
    finally:
        server.close()


async def test_synthetic_transaction_traverses_real_route_worker():
    from legacy_bridge.adapters.simulated import SimulatedAdapter
    from legacy_bridge.bus import InMemoryEventBus
    from legacy_bridge.config import AvailabilityConfig, ProcessingConfig, RouteConfig
    from legacy_bridge.engine import SyncEngine
    from legacy_bridge.store import InMemoryStateStore
    from legacy_bridge.synthetic import SyntheticMonitor

    bus = InMemoryEventBus()
    store = InMemoryStateStore()
    target = SimulatedAdapter("salesforce")
    route = RouteConfig(
        name="synthetic_custom_to_salesforce", event_type="bridge.synthetic",
        source="custom_app", target="salesforce", operation="upsert",
    )
    engine = SyncEngine(store, bus, {"salesforce": target}, ProcessingConfig())
    stop = asyncio.Event()
    worker = asyncio.create_task(bus.serve(route, engine.process, stop))
    try:
        monitor = SyntheticMonitor(bus, store, AvailabilityConfig(synthetic_timeout_seconds=2))
        assert await monitor.check(route)
        assert target.public_record(f"synthetic-{route.name}")["synthetic_probe"] is True
    finally:
        stop.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
