from __future__ import annotations

import base64

import httpx

from legacy_bridge.api import create_api
from legacy_bridge.models import BridgeEvent
from test_training_actions import action_event, governed_runtime, make_pdf
from test_workflow_activities import healthcare_steps

API_KEY = "training-action-api-key"


async def api_client(runtime):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_api(runtime, api_key=API_KEY)),
        base_url="https://bridge.example.test", headers={"X-API-Key": API_KEY},
    )


def sample_body(path, *, split="training", content=None):
    return {
        "content_base64": base64.b64encode(path.read_bytes() if content is None else content).decode("ascii"),
        "filename": path.name, "client_id": "client-a", "document_type": "invoice",
        "schema_id": "invoice-schema", "schema_version": 1,
        "profile_id": "client-a-invoice", "profile_version": 1, "split": split,
    }


async def test_training_endpoints_cover_upload_annotation_revision_evaluation_and_content(tmp_path):
    runtime = await governed_runtime(tmp_path)
    try:
        async with await api_client(runtime) as client:
            capabilities = await client.get("/api/v1/capabilities")
            assert capabilities.json()["document_training"] is True
            training_path = make_pdf(tmp_path / "api-training.pdf")
            created = await client.post("/api/v1/control/documents/training/samples", json=sample_body(training_path))
            assert created.status_code == 200, created.text
            sample = created.json()
            assert sample["status"] == "ready" and sample["split"] == "training"
            listed = await client.get("/api/v1/control/documents/training/samples")
            assert [item["sample_id"] for item in listed.json()["items"]] == [sample["sample_id"]]
            content = await client.get(f"/api/v1/control/documents/training/samples/{sample['sample_id']}/content")
            assert content.status_code == 200 and content.content == training_path.read_bytes()
            assert content.headers["cache-control"] == "no-store"
            assert content.headers["x-content-type-options"] == "nosniff"
            assert content.headers["content-type"].startswith("application/pdf")
            assert (await client.get("/api/v1/control/documents/training/samples/unknown/content")).status_code == 404

            annotated = await client.post(
                f"/api/v1/control/documents/training/samples/{sample['sample_id']}/annotate",
                json={"expected_fields": sample["extracted_fields"], "accepted_aliases": {"total": ["Balance payable"]},
                      "rejected_aliases": {}, "absent_fields": [], "actor": "operator"},
            )
            assert annotated.status_code == 200, annotated.text
            assert annotated.json()["accepted_aliases"]["total"] == ["Balance payable"]
            revision = await client.post(
                f"/api/v1/control/documents/training/samples/{sample['sample_id']}/revision", json={"actor": "operator"},
            )
            assert revision.status_code == 200, revision.text
            assert revision.json()["profile"]["version"] == 2
            assert revision.json()["profile"]["status"] == "draft"

            held_out_path = make_pdf(tmp_path / "api-held-out.pdf", "INV-2002", "900")
            held_out = await client.post(
                "/api/v1/control/documents/training/samples", json=sample_body(held_out_path, split="evaluation"),
            )
            held_out_sample = held_out.json()
            await client.post(
                f"/api/v1/control/documents/training/samples/{held_out_sample['sample_id']}/annotate",
                json={"expected_fields": held_out_sample["extracted_fields"], "absent_fields": [], "actor": "operator"},
            )
            evaluation = await client.post("/api/v1/control/documents/training/evaluations", json={
                "name": "API held-out evaluation", "schema_id": "invoice-schema", "schema_version": 1,
                "profile_id": "client-a-invoice", "profile_version": 1,
                "sample_ids": [held_out_sample["sample_id"]], "actor": "operator",
            })
            assert evaluation.status_code == 200, evaluation.text
            assert evaluation.json()["field_accuracy"] == 1
            assert "validation_pass_rate" in evaluation.json() and "human_review_rate" in evaluation.json()
            evaluations = await client.get("/api/v1/control/documents/training/evaluations")
            assert evaluations.json()["items"][0]["evaluation_id"] == evaluation.json()["evaluation_id"]

            invalid = sample_body(training_path)
            invalid["content_base64"] = "not!base64"
            assert (await client.post("/api/v1/control/documents/training/samples", json=invalid)).status_code == 422
    finally:
        await runtime.close()


async def test_action_endpoints_cover_governance_preview_execution_and_recovery(tmp_path):
    runtime = await governed_runtime(tmp_path, actions=True)
    try:
        async with await api_client(runtime) as client:
            capabilities = await client.get("/api/v1/capabilities")
            assert capabilities.json()["event_actions"] is True
            rule_body = {
                "rule_id": "api-route-actions", "name": "API route actions", "event_patterns": ["document.approved"],
                "conditions": [{"path": "payload.client_id", "operator": "eq", "value": "client-a"}],
                "payload_allowlist": ["client_id", "invoice_number"], "execution_mode": "sequential",
                "stop_on_failure": True, "created_by": "developer",
                "steps": [{"step_id": "apply", "name": "Apply", "kind": "route", "target": "salesforce",
                           "operation": "upsert", "approval_required": True}],
            }
            saved = await client.post("/api/v1/control/actions/rules", json=rule_body)
            assert saved.status_code == 200, saved.text
            assert saved.json()["status"] == "draft" and saved.json()["created_by"] == "developer"
            activated = await client.post(
                "/api/v1/control/actions/rules/api-route-actions/activate", json={"version": 1, "actor": "approver"},
            )
            assert activated.status_code == 200 and activated.json()["status"] == "active"
            rules = await client.get("/api/v1/control/actions/rules")
            assert rules.json()["items"][0]["approved_by"] == "approver"
            preview = await client.post("/api/v1/control/actions/preview", json={
                "event_type": "document.approved", "payload": {"client_id": "client-a", "invoice_number": "INV-1001"},
            })
            assert preview.json()["matched"] == 1
            assert preview.json()["rules"][0]["context"]["payload"] == {
                "client_id": "client-a", "invoice_number": "INV-1001",
            }

            run = (await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(action_event())))[0]
            dispatched = await client.post("/api/v1/control/actions/dispatch", json={})
            assert dispatched.status_code == 200 and dispatched.json()["items"] == [run.run_id]
            current = await client.get(f"/api/v1/control/actions/runs/{run.run_id}")
            assert current.json()["status"] == "awaiting_approval"
            denied = await client.post(
                f"/api/v1/control/actions/runs/{run.run_id}/approve", json={"actor": "developer"},
            )
            assert denied.status_code == 409
            approved = await client.post(
                f"/api/v1/control/actions/runs/{run.run_id}/approve", json={"actor": "approver"},
            )
            assert approved.status_code == 200 and approved.json()["status"] == "queued"
            queued = await client.get("/api/v1/control/actions/runs", params={"status": "queued"})
            assert [item["run_id"] for item in queued.json()["items"]] == [run.run_id]
            await client.post("/api/v1/control/actions/dispatch", json={})
            completed = await client.get(f"/api/v1/control/actions/runs/{run.run_id}")
            assert completed.json()["status"] == "completed"
            assert runtime.targets["salesforce"].apply_calls == 1

            second_event = action_event().model_copy(update={"event_id": "evt-action-api-2", "source_record_id": "INV-1002"})
            second = (await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(second_event)))[0]
            await client.post("/api/v1/control/actions/dispatch", json={})
            cancelled = await client.post(
                f"/api/v1/control/actions/runs/{second.run_id}/cancel", json={"actor": "operator"},
            )
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            replayed = await client.post(
                f"/api/v1/control/actions/runs/{second.run_id}/replay", json={"actor": "operator"},
            )
            assert replayed.status_code == 200 and replayed.json()["status"] == "queued"
            assert replayed.json()["idempotency_key"] != second.idempotency_key
            assert (await client.get("/api/v1/control/actions/runs/unknown")).status_code == 404
    finally:
        await runtime.close()


async def test_action_api_round_trips_document_and_decision_output_contract(tmp_path):
    runtime = await governed_runtime(tmp_path, actions=True)
    try:
        async with await api_client(runtime) as client:
            response = await client.post("/api/v1/control/actions/rules", json={
                "rule_id": "api-healthcare-chain", "name": "API healthcare decision chain",
                "event_patterns": ["record.changed"], "execution_mode": "sequential",
                "payload_allowlist": ["client_id", "document_path", "document_type"],
                "created_by": "developer", "steps": healthcare_steps(),
            })
            assert response.status_code == 200, response.text
            saved = response.json()
            assert saved["steps"][0]["kind"] == "document_analysis"
            assert saved["steps"][0]["outputs"][1] == {
                "source": "fields.admission_date", "target": "payload.clinical.admission_date",
                "data_type": "date", "required": True, "minimum": None, "maximum": None,
            }
            assert saved["steps"][1]["decision_path"] == "decision"
            assert saved["steps"][1]["allowed_decisions"] == ["allow"]
            assert saved["steps"][1]["review_decisions"] == ["requires_review"]
            assert saved["steps"][1]["outputs"][0]["minimum"] == 0
            assert saved["steps"][1]["outputs"][0]["maximum"] == 365
            rules = await client.get("/api/v1/control/actions/rules")
            stored = next(item for item in rules.json()["items"] if item["rule_id"] == "api-healthcare-chain")
            assert stored["steps"][1]["outputs"][0]["target"] == "payload.authorized_days"
    finally:
        await runtime.close()
