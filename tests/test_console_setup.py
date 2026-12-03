from __future__ import annotations

import yaml

from legacy_bridge.config import AppConfig
from legacy_bridge.config import BrowserStep
from legacy_bridge.workflow_models import RecordingSession
from test_api import api_client  # noqa: F401 - shared API fixture


async def test_capabilities_setup_preview_and_packaged_console(api_client):
    client, runtime = api_client
    capabilities = await client.get("/api/v1/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["console"] is True
    assert capabilities.json()["temporal"]["enabled"] is False

    # Configuration is validated without environment expansion or persistence.
    runtime.config.api.max_request_bytes = 1024 * 1024
    config = runtime.config.model_dump(mode="json")
    config["store"]["dsn"] = "${BRIDGE_DATABASE_URL}"
    response = await client.post("/api/v1/setup/preview", json={"config": config})
    assert response.status_code == 200
    assert response.json()["valid"] is True
    assert response.json()["restart_required"] is True
    rendered = yaml.safe_load(response.json()["yaml"])
    assert rendered["store"]["dsn"] == "${BRIDGE_DATABASE_URL}"
    assert len(rendered["routes"]) == 1

    invalid = await client.post("/api/v1/setup/preview", json={"config": {"routes": []}})
    assert invalid.status_code == 422

    console = await client.get("/console/", headers={"X-API-Key": ""})
    assert console.status_code == 200
    assert "Bridge Control" in console.text
    manifest = await client.get("/console/manifest.webmanifest", headers={"X-API-Key": ""})
    assert manifest.status_code == 200
    assert manifest.json()["display"] == "standalone"


async def test_dead_letter_listing_supports_console_filters(api_client):
    from legacy_bridge.models import BridgeEvent

    client, runtime = api_client
    route = runtime.config.routes[0]
    event = BridgeEvent(
        event_id="console-dead-1", event_type="record.changed", origin="custom_app",
        source_record_id="C-1", source_version="1", payload={},
    )
    await runtime.store.claim(route, event, 30)
    await runtime.store.mark_dead_letter(route, event, "offline")
    response = await client.get("/api/v1/dead-letters", params={"route": route.name, "limit": 10})
    assert response.status_code == 200
    assert response.json()["items"] == [{"route": route.name, "event_id": event.event_id}]
    assert (await client.get("/api/v1/dead-letters", params={"route": "missing"})).status_code == 404
    assert (await client.get("/api/v1/dead-letters", params={"limit": 501})).status_code == 422


async def test_temporal_rollout_api_uses_configured_orchestrator(api_client):
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from legacy_bridge.orchestration import RolloutRequest, RolloutStatus

    client, runtime = api_client
    workflow = await runtime.store.create_recording_session(RecordingSession(
        platform="salesforce", name="upsert", created_by="recorder",
        steps=[BrowserStep(action="goto", url="https://legacy.example.test")],
        verify=[BrowserStep(action="assert_text", text="Saved")], required_successful_replays=1,
    ))
    # Complete the recording through the store to create a draft.
    session = await runtime.store.get_recording_session(workflow.session_id)
    definition = await runtime.store.complete_recording_session(session.session_id)
    orchestrator = SimpleNamespace(
        start_rollout=AsyncMock(return_value=RolloutStatus(
            execution_id=f"bridge-rollout-{definition.workflow_id}",
            workflow_id=definition.workflow_id, status="running",
        )),
        rollout_status=AsyncMock(return_value=RolloutStatus(
            execution_id=f"bridge-rollout-{definition.workflow_id}",
            workflow_id=definition.workflow_id, status="running",
        )),
    )
    runtime.orchestrator = orchestrator
    request = RolloutRequest(workflow_id=definition.workflow_id, actor="release-manager")
    response = await client.post("/api/v1/orchestrations/rollouts", json=request.model_dump())
    assert response.status_code == 202
    assert response.json()["status"] == "running"
    orchestrator.start_rollout.assert_awaited_once()
    status = await client.get(f"/api/v1/orchestrations/rollouts/{definition.workflow_id}")
    assert status.status_code == 200
    assert status.json()["execution_id"].endswith(definition.workflow_id)
