from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from legacy_bridge.api import create_api
from legacy_bridge.bus import InMemoryEventBus
from legacy_bridge.config import AppConfig
from legacy_bridge.models import BridgeEvent, RPAJob
from legacy_bridge.store import InMemoryStateStore

API_KEY = "integration-test-key"


def api_config() -> AppConfig:
    return AppConfig.model_validate({
        "bus": {"mode": "memory"},
        "store": {"mode": "memory"},
        "api": {"enabled": True, "max_request_bytes": 1024},
        "routes": [{
            "name": "custom_to_salesforce", "event_type": "record.changed",
            "source": "custom_app", "target": "salesforce", "operation": "upsert",
            "fields": ["name", "status"],
        }],
        "sources": {
            "custom_app": {"mode": "simulated"},
            "salesforce": {"mode": "simulated"},
        },
        "targets": {
            "custom_app": {"mode": "simulated"},
            "salesforce": {"mode": "simulated"},
        },
    })


@pytest.fixture
async def api_client():
    config = api_config()
    runtime = SimpleNamespace(
        config=config, store=InMemoryStateStore(), bus=InMemoryEventBus(), orchestrator=None,
    )
    app = create_api(runtime, api_key=API_KEY)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://bridge.test",
        headers={"X-API-Key": API_KEY},
    ) as client:
        yield client, runtime


async def test_native_debezium_intake_is_deterministic_and_delete_aware():
    values = api_config().model_dump(mode="python")
    values["sources"]["custom_app"] = {
        "mode": "cdc", "event_type": "record.changed", "delete_event_type": "record.deleted",
    }
    values["routes"].append({
        "name": "delete_to_salesforce", "event_type": "record.deleted",
        "source": "custom_app", "target": "salesforce", "operation": "delete",
    })
    config = AppConfig.model_validate(values)
    runtime = SimpleNamespace(
        config=config, store=InMemoryStateStore(), bus=InMemoryEventBus(), orchestrator=None,
    )
    app = create_api(runtime, api_key=API_KEY)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bridge.test",
        headers={"X-API-Key": API_KEY},
    ) as client:
        update = {"payload": {
            "before": {"id": 41, "name": "Before"}, "after": {"id": 41, "name": "After", "status": "active"},
            "op": "u", "source": {"ts_ms": 1767225600000, "lsn": 90210},
        }}
        first = await client.post("/api/v1/cdc/custom_app", json=update)
        assert first.status_code == 202, first.text
        assert first.json()["routes"] == ["custom_to_salesforce"]
        repeated = await client.post("/api/v1/cdc/custom_app", json=update)
        assert repeated.json()["event_id"] == first.json()["event_id"]
        assert repeated.json()["status"] == "duplicate"
        status = await client.get(f"/api/v1/events/{first.json()['event_id']}")
        received = next(item for item in status.json()["history"] if item["transition"] == "received")
        assert "payload" not in received  # The authoritative ledger deliberately excludes event payloads.
        published = runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"].get_nowait()
        assert published.payload["name"] == "After"
        assert published.payload["status"] == "active"
        assert "before" not in published.payload

        deleted = await client.post("/api/v1/cdc/custom_app", json={"payload": {
            "before": {"id": 41}, "after": None, "op": "d", "source": {"ts_ms": 1767225601000},
        }})
        assert deleted.status_code == 202, deleted.text
        assert deleted.json()["operation"] == "d"
        assert deleted.json()["routes"] == ["delete_to_salesforce"]
        missing = await client.post("/api/v1/cdc/custom_app", json={"payload": {
            "after": {"name": "missing identity"}, "op": "c",
        }})
        assert missing.status_code == 422
        assert (await client.post("/api/v1/cdc/salesforce", json=update)).status_code == 404


async def test_debezium_delete_requires_explicit_route_semantics():
    values = api_config().model_dump(mode="python")
    values["sources"]["custom_app"] = {"mode": "cdc"}
    config = AppConfig.model_validate(values)
    runtime = SimpleNamespace(config=config, store=InMemoryStateStore(), bus=InMemoryEventBus(), orchestrator=None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_api(runtime, api_key=API_KEY)),
        base_url="http://bridge.test", headers={"X-API-Key": API_KEY},
    ) as client:
        response = await client.post("/api/v1/cdc/custom_app", json={"payload": {
            "before": {"id": 41}, "after": None, "op": "d",
        }})
        assert response.status_code == 422
        assert "delete_event_type" in response.json()["detail"]


def event_body(**overrides):
    body = {
        "source": "custom_app", "event_type": "record.changed", "record_id": "C-1",
        "version": "7", "payload": {"name": "Ada", "status": "new", "private": "hidden"},
    }
    body.update(overrides)
    return body


async def test_api_key_is_required_and_route_discovery_is_authenticated(api_client):
    client, _ = api_client
    assert (await client.get("/api/v1/routes", headers={"X-API-Key": "wrong"})).status_code == 401
    assert (await client.get("/api/v1/routes", headers={"X-API-Key": ""})).status_code == 401
    response = await client.get("/api/v1/routes")
    assert response.status_code == 200
    assert response.json()["routes"] == [{
        "name": "custom_to_salesforce", "event_type": "record.changed",
        "source": "custom_app", "target": "salesforce", "operation": "upsert",
        "fields": ["name", "status"],
    }]
    assert response.headers["x-request-id"]
    platforms = await client.get("/api/v1/platforms")
    assert platforms.status_code == 200
    registry = {item["name"]: item for item in platforms.json()["platforms"]}
    assert set(registry) == {"custom_app", "salesforce"}
    assert registry["salesforce"]["target_connector"] == "simulated"
    assert registry["custom_app"]["route_count"] == 1


async def test_platform_circuit_status_and_operator_reset(api_client):
    client, runtime = api_client
    config = runtime.config.platforms["salesforce"].circuit_breaker
    permit = await runtime.store.acquire_platform_permit("salesforce", config)
    await runtime.store.finish_platform_call(
        "salesforce", permit.generation, False, config, "source unavailable",
    )
    # The default threshold is five, so force the threshold boundary deterministically.
    config = config.model_copy(update={"failure_threshold": 1})
    permit = await runtime.store.acquire_platform_permit("salesforce", config)
    await runtime.store.finish_platform_call(
        "salesforce", permit.generation, False, config, "source unavailable",
    )
    response = await client.get("/api/v1/platforms/salesforce/circuit")
    assert response.status_code == 200
    assert response.json()["state"] == "open"
    reset = await client.post(
        "/api/v1/platforms/salesforce/circuit/reset", json={"actor": "operator"},
    )
    assert reset.status_code == 200
    assert reset.json()["state"] == "closed"
    assert reset.json()["failure_count"] == 0
    assert (await client.get("/api/v1/platforms/missing/circuit")).status_code == 404


async def test_event_publication_filters_fields_and_idempotency_is_durable(api_client):
    client, runtime = api_client
    first = await client.post(
        "/api/v1/events", json=event_body(correlation_id="corr-7"),
        headers={"Idempotency-Key": "request-7", "X-Request-ID": "gateway-request-7"},
    )
    assert first.status_code == 202
    assert first.headers["x-request-id"] == "gateway-request-7"
    assert first.json()["status"] == "accepted"
    assert first.json()["correlation_id"] == "corr-7"
    second = await client.post(
        "/api/v1/events", json=event_body(), headers={"Idempotency-Key": "request-7"},
    )
    assert second.status_code == 202
    assert second.json()["status"] == "duplicate"
    assert second.json()["event_id"] == first.json()["event_id"]
    queue = runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"]
    assert queue.qsize() == 1
    published = queue.get_nowait()
    assert published.payload == {"name": "Ada", "status": "new"}
    assert published.correlation_id == "corr-7"


async def test_exact_event_counts_and_history(api_client):
    client, runtime = api_client
    accepted = await client.post("/api/v1/events", json=event_body(event_id="ledger-api-1"))
    assert accepted.status_code == 202
    duplicate = await client.post("/api/v1/events", json=event_body(event_id="ledger-api-1"))
    assert duplicate.json()["status"] == "duplicate"

    counts = await client.get("/api/v1/event-counts", params={
        "platform": "salesforce", "route": "custom_to_salesforce",
        "event_type": "record.changed",
    })
    assert counts.status_code == 200
    assert counts.json()["event_count"] == 1
    assert counts.json()["transition_count"] == 4
    accepted_only = await client.get("/api/v1/event-counts", params={"transition": "accepted"})
    assert accepted_only.json() == {
        "event_count": 1, "transition_count": 1,
        "filters": {
            "platform": None, "route": None, "transition": "accepted",
            "event_type": None, "occurred_after": None, "occurred_before": None,
        },
    }
    history = await client.get("/api/v1/events/ledger-api-1")
    assert [item["transition"] for item in history.json()["history"]] == [
        "received", "accepted", "published", "duplicate",
    ]
    naive_time = await client.get(
        "/api/v1/event-counts", params={"occurred_after": "2026-01-01T00:00:00"},
    )
    assert naive_time.status_code == 422
    assert not runtime.store.event_ledger["ledger-api-1", "custom_to_salesforce", "accepted", 0].detail


async def test_unknown_event_is_rejected_without_publication(api_client):
    client, runtime = api_client
    response = await client.post("/api/v1/events", json=event_body(event_type="unknown"))
    assert response.status_code == 422
    assert "No route" in response.json()["detail"]
    assert not runtime.bus.queues


async def test_event_status_reports_processing_and_completion(api_client):
    client, runtime = api_client
    response = await client.post("/api/v1/events", json=event_body())
    event_id = response.json()["event_id"]
    assert (await client.get(f"/api/v1/events/{event_id}")).json()["state"] == "queued"
    event = runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"].get_nowait()
    route = runtime.config.routes[0]
    assert (await runtime.store.claim(route, event, 30)).acquired
    assert (await client.get(f"/api/v1/events/{event_id}")).json()["state"] == "processing"
    await runtime.store.mark_completed(route, event)
    status = (await client.get(f"/api/v1/events/{event_id}")).json()
    assert status["state"] == "completed"
    assert status["routes"] == [{"route": route.name, "status": "completed"}]


async def test_dead_letter_replay_republishes_and_resolves_once(api_client):
    client, runtime = api_client
    route = runtime.config.routes[0]
    event = BridgeEvent(
        event_id="dead-1", event_type="record.changed", origin="custom_app",
        source_record_id="C-1", source_version="8", payload={"name": "Dead"},
    )
    await runtime.store.claim(route, event, 30)
    await runtime.store.mark_dead_letter(route, event, "target unavailable")
    response = await client.post(f"/api/v1/dead-letters/{route.name}/{event.event_id}/replay")
    assert response.status_code == 202
    assert response.json()["replayed"] is True
    assert runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"].get_nowait() == event
    repeated = await client.post(f"/api/v1/dead-letters/{route.name}/{event.event_id}/replay")
    assert repeated.status_code == 404
    assert (await client.post("/api/v1/dead-letters/missing/dead-1/replay")).status_code == 404


async def test_bulk_dead_letter_replay_is_bounded_and_rate_limited(api_client):
    client, runtime = api_client
    route = runtime.config.routes[0]
    for index in range(2):
        event = BridgeEvent(
            event_id=f"bulk-{index}", event_type="record.changed", origin="custom_app",
            source_record_id=f"C-{index}", source_version="1", payload={},
        )
        await runtime.store.claim(route, event, 30)
        await runtime.store.mark_dead_letter(route, event, "offline")
    response = await client.post("/api/v1/dead-letters/replay", json={
        "route": route.name, "limit": 2, "rate_per_second": 100, "actor": "operator",
    })
    assert response.status_code == 202
    assert response.json()["replayed"] == 2
    assert response.json()["errors"] == []
    assert response.json()["rate_per_second"] == 100
    assert runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"].qsize() == 2
    assert await runtime.store.list_dead_letters(route.name) == []
    repeated = await client.post("/api/v1/dead-letters/replay", json={"limit": 1})
    assert repeated.json()["requested"] == 0
    unknown = await client.post("/api/v1/dead-letters/replay", json={"route": "missing"})
    assert unknown.status_code == 404
    too_many = await client.post("/api/v1/dead-letters/replay", json={"limit": 501})
    assert too_many.status_code == 422


async def test_request_size_limit_is_enforced_before_authentication(api_client):
    client, _ = api_client
    response = await client.post(
        "/api/v1/events", content=b"x" * 1025,
        headers={"Content-Type": "application/json", "Content-Length": "1025"},
    )
    assert response.status_code == 413


async def test_openrpa_claim_completion_and_ownership_conflict(api_client):
    client, runtime = api_client
    empty = await client.post("/api/v1/openrpa/jobs/claim", json={
        "robot_id": "robot-a", "target_system": "salesforce",
    })
    assert empty.json() == {"job": None}
    event = BridgeEvent(
        event_id="event-rpa", event_type="record.changed", origin="custom_app",
        source_record_id="C-1", source_version="9", payload={"name": "Robot"},
    )
    await runtime.store.enqueue_rpa_job(RPAJob(
        job_id="job-rpa", event=event, target_system="salesforce", operation="upsert",
    ))
    claimed = await client.post("/api/v1/openrpa/jobs/claim", json={
        "robot_id": "robot-a", "target_system": "salesforce", "lease_seconds": 60,
    })
    assert claimed.status_code == 200
    assert claimed.json()["job"]["status"] == "processing"
    assert claimed.json()["job"]["attempts"] == 1
    conflict = await client.post("/api/v1/openrpa/jobs/job-rpa/complete", json={
        "robot_id": "robot-b", "status": "successful", "target_record_id": "SF-1",
    })
    assert conflict.status_code == 409
    missing_id = await client.post("/api/v1/openrpa/jobs/job-rpa/complete", json={
        "robot_id": "robot-a", "status": "successful",
    })
    assert missing_id.status_code == 422
    completed = await client.post("/api/v1/openrpa/jobs/job-rpa/complete", json={
        "robot_id": "robot-a", "status": "successful", "target_record_id": "SF-1",
        "target_version": "10", "receipt": {"url": "https://example.test/SF-1"},
    })
    assert completed.status_code == 200
    assert completed.json()["status"] == "successful"
    job = await runtime.store.get_rpa_job("job-rpa")
    assert job.result["target_record_id"] == "SF-1"
    assert job.robot_id == "robot-a"


async def test_openrpa_retry_requires_error_and_can_be_requeued(api_client):
    client, runtime = api_client
    event = BridgeEvent(
        event_id="event-retry", event_type="record.changed", origin="custom_app",
        source_record_id="C-2", source_version="1", payload={},
    )
    job = RPAJob(job_id="job-retry", event=event, target_system="salesforce", operation="upsert")
    await runtime.store.enqueue_rpa_job(job)
    await runtime.store.claim_rpa_job("robot-a", "salesforce", 30)
    invalid = await client.post("/api/v1/openrpa/jobs/job-retry/complete", json={
        "robot_id": "robot-a", "status": "retry",
    })
    assert invalid.status_code == 422
    response = await client.post("/api/v1/openrpa/jobs/job-retry/complete", json={
        "robot_id": "robot-a", "status": "retry", "error": "browser timed out",
    })
    assert response.json()["status"] == "retry"
    await runtime.store.enqueue_rpa_job(job)
    reclaimed = await runtime.store.claim_rpa_job("robot-b", "salesforce", 30)
    assert reclaimed.status == "processing"
    assert reclaimed.attempts == 2
    assert reclaimed.error == ""


async def test_workflow_recording_import_and_governed_rollout(api_client):
    client, _ = api_client
    imported = await client.post("/api/v1/workflows/import/playwright", json={
        "platform": "salesforce", "name": "customer_update", "created_by": "tester",
        "required_successful_replays": 2,
        "source": """
            page.goto('https://legacy.example.test/form')
            page.get_by_label('Name').fill('Ada')
            page.get_by_role('button', name='Save').click()
            expect(page.get_by_text('Saved')).to_be_visible()
        """,
    })
    assert imported.status_code == 201, imported.text
    workflow = imported.json()
    assert workflow["status"] == "draft"
    assert workflow["steps"][1]["label"] == "Name"
    workflow_id = workflow["workflow_id"]
    for expected in ("draft", "validated"):
        replay = await client.post(f"/api/v1/workflows/{workflow_id}/replay-evidence", json={
            "successful": True, "detail": "staging replay verified",
        })
        assert replay.status_code == 200
        assert replay.json()["status"] == expected
    assert (await client.post(
        f"/api/v1/workflows/{workflow_id}/approve", json={"actor": "approver"},
    )).json()["status"] == "approved"
    assert (await client.post(
        f"/api/v1/workflows/{workflow_id}/canary", json={"actor": "release-manager"},
    )).json()["status"] == "canary"
    active = await client.post(
        f"/api/v1/workflows/{workflow_id}/activate", json={"actor": "release-manager"},
    )
    assert active.json()["status"] == "active"
    listed = await client.get("/api/v1/workflows", params={"platform": "salesforce"})
    assert listed.json()["workflows"][0]["version"] == 1


def test_api_requires_a_nonempty_configured_key(monkeypatch):
    monkeypatch.delenv("BRIDGE_API_KEY", raising=False)
    runtime = SimpleNamespace(
        config=api_config(), store=InMemoryStateStore(), bus=InMemoryEventBus(),
    )
    with pytest.raises(RuntimeError, match="BRIDGE_API_KEY"):
        create_api(runtime)
