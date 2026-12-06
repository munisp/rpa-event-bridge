from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from legacy_bridge.api import create_api
from legacy_bridge.control_models import DocumentReview, LiveEvent
from legacy_bridge.control_store import InMemoryControlStore
from legacy_bridge.models import BridgeEvent
from legacy_bridge.runtime import BridgeRuntime
from legacy_bridge.workflows import WorkflowService


API_KEY = "control-test-key"


def configuration(tmp_path: Path | None = None) -> dict:
    return {
        "bus": {"mode": "memory"}, "store": {"mode": "memory"},
        "api": {"enabled": True, "allow_workflow_replay": False},
        "promotion": {
            "enabled": True, "artifact_dir": str((tmp_path or Path("artifacts")) / "promotions"),
        },
        "routes": [
            {"name": "custom_to_salesforce", "event_type": "record.changed", "source": "custom_app", "target": "salesforce", "operation": "upsert", "fields": ["name", "status"]},
            {"name": "salesforce_to_custom", "event_type": "record.changed", "source": "salesforce", "target": "custom_app", "operation": "upsert"},
        ],
        "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
        "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
    }


@pytest.fixture
async def control_client(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIDGE_API_KEY", API_KEY)
    runtime = BridgeRuntime(__import__("legacy_bridge.config", fromlist=["AppConfig"]).AppConfig.model_validate(configuration(tmp_path)))
    await runtime.start(enable_health=False)
    app = create_api(runtime, api_key=API_KEY)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bridge.test",
        headers={"X-API-Key": API_KEY},
    ) as client:
        yield client, runtime
    await runtime.close()


async def test_preflight_mapping_and_live_event_history(control_client):
    client, runtime = control_client
    preflight = await client.post("/api/v1/control/preflights", json={"online": False})
    assert preflight.status_code == 200, preflight.text
    assert preflight.json()["status"] == "passed"
    preview = await client.post("/api/v1/control/routes/preview", json={
        "payload": {"name": "  Ada  ", "active": "yes", "ignored": 1},
        "mappings": [
            {"source": "name", "target": "customer_name", "transform": "trim", "required": True},
            {"source": "active", "target": "enabled", "transform": "boolean"},
        ],
    })
    assert preview.json()["mapped"] == {"customer_name": "Ada", "enabled": True}
    assert preview.json()["unmapped_sources"] == ["ignored"]
    events = await client.get("/api/v1/control/events")
    assert any(item["event_type"] == "preflight.completed" for item in events.json()["items"])
    for index in range(3):
        await runtime.control_plane.store.append_event(LiveEvent(event_type=f"test.latest.{index}"))
    latest = (await client.get("/api/v1/control/events?latest=true&limit=2")).json()["items"]
    assert [item["event_type"] for item in latest] == ["test.latest.2", "test.latest.1"]
    assert latest[0]["sequence"] > latest[1]["sequence"]
    oldest = (await client.get("/api/v1/control/events?limit=1")).json()["items"]
    assert oldest[0]["sequence"] < latest[1]["sequence"]
    reports = await client.get("/api/v1/control/preflights")
    assert reports.json()["items"][0]["actor"] == "api-key"


async def test_human_tasks_and_reconciliation_decisions(control_client):
    client, runtime = control_client
    task = await runtime.control_plane.create_task(
        kind="business", title="Review failed customer upsert", platform="salesforce",
        route="custom_to_salesforce", created_by="test",
    )
    assigned = await client.post(f"/api/v1/control/tasks/{task.task_id}", json={"action": "assign", "actor": "alice"})
    assert assigned.json()["assignee"] == "alice"
    resolved = await client.post(f"/api/v1/control/tasks/{task.task_id}", json={
        "action": "resolve", "resolution": "Corrected and replayed", "actor": "alice",
    })
    assert resolved.json()["status"] == "resolved"

    runtime.sources["custom_app"].external_upsert("C-1", {"name": "Ada", "status": "new"}, "1")
    run = await client.post("/api/v1/control/reconciliation/runs", json={"route": "custom_to_salesforce", "actor": "auditor"})
    assert run.status_code == 200, run.text
    assert run.json()["findings"] == 1
    findings = await client.get("/api/v1/control/reconciliation/findings", params={"status": "open"})
    finding = findings.json()["items"][0]
    decision = await client.post(f"/api/v1/control/reconciliation/findings/{finding['finding_id']}", json={
        "decision": "source_wins", "actor": "auditor",
    })
    assert decision.json()["status"] == "queued"
    assert runtime.bus.queues["legacy.bridge.events.custom_app.record.changed"].qsize() == 1


async def test_document_correction_requires_context_and_publishes_deterministically(control_client):
    client, runtime = control_client
    event = BridgeEvent(
        event_id="upload-review", event_type="document.uploaded", origin="custom_app",
        source_record_id="C-2", source_version="1", payload={},
    )
    result = SimpleNamespace(
        document_id="DOC-2", sha256="abc123", page_count=2, engines=["docling", "vlm"],
        fields={"total": "250.0"}, confidence=0.42, summary="Invoice",
    )
    review = await runtime.control_plane.register_document_review(
        trigger=SimpleNamespace(result_event_type="document.analyzed"),
        event=event, result=result, result_path=Path("artifacts/documents/results/doc.json"),
    )
    corrected = await client.post(f"/api/v1/control/documents/{review.review_id}/correct", json={
        "fields": {"total": "250.00"}, "actor": "reviewer",
    })
    assert corrected.json()["status"] == "corrected"
    approved = await client.post(f"/api/v1/control/documents/{review.review_id}/approve", json={
        "publish": True, "actor": "approver",
    })
    assert approved.status_code == 200, approved.text
    published = runtime.bus.queues["legacy.bridge.events.custom_app.document.analyzed"].get_nowait()
    assert published.payload["fields"] == {"total": "250.00"}
    assert published.payload["human_reviewed"] is True
    assert published.event_id

    imported = DocumentReview(review_id="imported", document_id="imported")
    await runtime.control_plane.put("document_review", imported.review_id, imported)
    rejected = await client.post("/api/v1/control/documents/imported/approve", json={"publish": True, "actor": "approver"})
    assert rejected.status_code == 409


async def test_selector_acceptance_creates_unactivated_revision(control_client):
    client, runtime = control_client
    service = WorkflowService(runtime.config, runtime.store, runtime.targets)
    workflow = await service.import_playwright(
        "salesforce", "customer_update", "page.get_by_label('Name').fill('Ada')", "developer",
    )
    suggested = await client.post("/api/v1/control/selectors", json={
        "workflow_id": workflow.workflow_id, "step_index": 0,
        "current": {"label": "Name"}, "proposed": {"label": "Customer name", "selector": None},
        "strategy": "visual_anchor", "confidence": 0.91, "actor": "developer",
    })
    assert suggested.status_code == 200, suggested.text
    accepted = await client.post(f"/api/v1/control/selectors/{suggested.json()['suggestion_id']}", json={
        "decision": "accepted", "actor": "approver",
    })
    assert accepted.status_code == 200, accepted.text
    revision_id = accepted.json()["evidence"]["revision_workflow_id"]
    revision = await service.get(revision_id)
    assert revision.version == 2 and revision.status == "draft"
    assert revision.steps[0].label == "Customer name"
    debug = await client.get(f"/api/v1/control/workflows/{workflow.workflow_id}/debug")
    assert debug.json()["step_count"] == 1


async def test_change_promotion_is_digest_checked_and_approved(control_client):
    client, runtime = control_client
    created = await client.post("/api/v1/control/changes", json={
        "title": "Validated staging route configuration", "environment": "staging",
        "configuration": runtime.config.model_dump(mode="json"), "actor": "developer-a",
    })
    assert created.status_code == 200, created.text
    change_id = created.json()["change_id"]
    approved = await client.post(f"/api/v1/control/changes/{change_id}/approve")
    assert approved.status_code == 200, approved.text
    activated = await client.post(f"/api/v1/control/changes/{change_id}/activate")
    assert activated.status_code == 200, activated.text
    assert Path(activated.json()["artifact_path"]).is_file()
    assert activated.json()["status"] == "activated"
