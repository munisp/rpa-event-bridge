from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from reportlab.pdfgen import canvas

from legacy_bridge.control_models import ActionRule, ActionStep
from legacy_bridge.models import BridgeEvent
from test_training_actions import FakeClient, governed_runtime


class DecisionResponse:
    def __init__(self, status: int = 200, body: dict | str | None = None):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body if body is not None else {
            "decision": "allow", "days": 4, "rule_set_version": "hc-2026.11",
        })
        self.content = self.text.encode("utf-8")
        self.request = httpx.Request("POST", "https://actions.example.test/healthcare/days")

    def json(self):
        return json.loads(self.text)


def healthcare_pdf(path: Path, *, discharge: str | None = "2026-11-05") -> Path:
    writer = canvas.Canvas(str(path))
    text = writer.beginText(72, 720)
    lines = ["Patient Reference: HC-1001", "Admission Date: 2026-11-01"]
    if discharge is not None:
        lines.append(f"Discharge Date: {discharge}")
    for line in lines:
        text.textLine(line)
    writer.drawText(text)
    writer.showPage()
    writer.save()
    return path


async def healthcare_runtime(tmp_path: Path):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    schema = await control.save_document_schema("developer", **{
        "schema_id": "healthcare-stay", "name": "Healthcare inpatient stay", "document_type": "clinical_stay",
        "fields": [
            {"name": "patient_reference", "aliases": ["Patient Reference"], "required": True},
            {"name": "admission_date", "aliases": ["Admission Date"], "data_type": "date", "required": True},
            {"name": "discharge_date", "aliases": ["Discharge Date"], "data_type": "date", "required": True},
        ],
    })
    profile = await control.save_document_profile(
        "developer", profile_id="client-a-clinical-stay", client_id="client-a", document_type="clinical_stay",
        aliases={field.name: field.aliases for field in schema.fields},
        required_fields=[field.name for field in schema.fields],
    )
    await control.activate_document_schema(schema.schema_id, "approver")
    await control.activate_document_profile(profile.profile_id, "approver")
    return runtime


def healthcare_event(tmp_path: Path, *, discharge: str | None = "2026-11-05") -> BridgeEvent:
    input_dir = tmp_path / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    healthcare_pdf(input_dir / "stay.pdf", discharge=discharge)
    return BridgeEvent(
        event_id="healthcare-event-1", event_type="record.changed", origin="custom_app",
        source_record_id="HC-1001", source_version="7", correlation_id="episode-1001",
        payload={
            "client_id": "client-a", "document_type": "clinical_stay", "document_id": "stay-1001",
            "document_path": "stay.pdf", "schema_id": "healthcare-stay", "schema_version": 1,
            "profile_id": "client-a-clinical-stay", "profile_version": 1,
            "unlisted": "must-not-leave-the-allowlist",
        },
    )


def healthcare_steps(*, decision_payload: dict | None = None, decision_outputs: list[dict] | None = None) -> list[dict]:
    return [
        {
            "step_id": "extract", "name": "Extract inpatient stay", "kind": "document_analysis",
            "outputs": [
                {"source": "fields.patient_reference", "target": "payload.patient_reference"},
                {"source": "fields.admission_date", "target": "payload.clinical.admission_date", "data_type": "date"},
                {"source": "fields.discharge_date", "target": "payload.clinical.discharge_date", "data_type": "date"},
            ],
            "timeout_seconds": 30,
        },
        {
            "step_id": "calculate", "name": "Calculate authorized days", "kind": "decision_service",
            "destination": "https://actions.example.test/healthcare/days",
            "payload": decision_payload if decision_payload is not None else {
                "patient_reference": "{{ payload.patient_reference }}",
                "admission_date": "{{ payload.clinical.admission_date }}",
                "discharge_date": "{{ payload.clinical.discharge_date }}",
            },
            "outputs": decision_outputs if decision_outputs is not None else [
                {"source": "days", "target": "payload.authorized_days", "data_type": "integer", "minimum": 0, "maximum": 365},
                {"source": "rule_set_version", "target": "payload.decision.rule_set_version"},
            ],
            "max_attempts": 3, "retry_backoff_seconds": 0.001,
        },
        {"step_id": "rpa", "name": "Continue legacy RPA", "kind": "route", "target": "salesforce", "operation": "upsert", "max_attempts": 3, "retry_backoff_seconds": 0.001},
    ]


async def activate_healthcare_rule(runtime, *, steps: list[dict] | None = None):
    rule = await runtime.control_plane.save_action_rule("developer", **{
        "rule_id": "healthcare-stay-days", "name": "Healthcare stay authorization", "event_patterns": ["record.changed"],
        "payload_allowlist": [
            "client_id", "document_type", "document_id", "document_path", "schema_id",
            "schema_version", "profile_id", "profile_version",
        ],
        "execution_mode": "sequential", "stop_on_failure": True,
        "steps": steps or healthcare_steps(),
    })
    return await runtime.control_plane.activate_action_rule(rule.rule_id, "approver")


async def enqueue_and_dispatch(runtime, event: BridgeEvent):
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(event))
    assert len(runs) == 1
    await runtime.control_plane.dispatch_actions()
    return await runtime.control_plane.get_action_run(runs[0].run_id)


async def test_healthcare_pdf_rules_days_continue_rpa_with_customer_association(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [DecisionResponse(body={
        "decision": "allow", "days": 4, "rule_set_version": "hc-2026.11",
        "internal_notes": "not allowlisted", "access_token": "must-not-be-persisted",
    })]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)

    run = await enqueue_and_dispatch(runtime, healthcare_event(tmp_path))

    assert run.status == "completed", run.model_dump()
    assert [step.status for step in run.steps] == ["succeeded", "succeeded", "succeeded"]
    assert FakeClient.calls[0]["json"] == {
        "patient_reference": "HC-1001", "admission_date": "2026-11-01", "discharge_date": "2026-11-05",
    }
    assert run.event_context["source_record_id"] == "HC-1001"
    assert run.event_context["correlation_id"] == "episode-1001"
    assert run.event_context["payload"]["authorized_days"] == 4
    assert run.event_context["payload"]["decision"] == {"rule_set_version": "hc-2026.11"}
    assert "internal_notes" not in run.event_context["payload"]
    assert "access_token" not in json.dumps(run.event_context)
    assert "unlisted" not in run.event_context["payload"]
    record = runtime.targets["salesforce"].public_record("HC-1001")
    assert record["authorized_days"] == 4
    assert record["clinical"] == {"admission_date": "2026-11-01", "discharge_date": "2026-11-05"}
    assert runtime.targets["salesforce"].receipts
    assert not runtime.bus.queues  # Inline analysis never publishes a second document business event.
    await runtime.close()


async def test_review_required_document_blocks_rules_and_rpa(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = []
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)

    run = await enqueue_and_dispatch(runtime, healthcare_event(tmp_path, discharge=None))

    assert run.status == "dead_letter"
    assert run.steps[0].status == "dead_letter"
    assert "requires human review" in run.steps[0].detail
    assert [step.status for step in run.steps[1:]] == ["skipped", "skipped"]
    assert not FakeClient.calls
    assert runtime.targets["salesforce"].apply_calls == 0
    reviews = await runtime.control_plane.scan_documents()
    assert len(reviews) == 1 and reviews[0].status == "pending"
    assert reviews[0].source_record_id == "HC-1001"
    await runtime.close()


@pytest.mark.parametrize("decision", ["deny", "investigate"])
async def test_rejected_or_unknown_decision_permanently_stops_rpa(tmp_path, monkeypatch, decision):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [DecisionResponse(body={"decision": decision, "days": 4})]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)

    run = await enqueue_and_dispatch(runtime, healthcare_event(tmp_path))

    assert run.status == "dead_letter"
    assert run.steps[1].attempts == 1 and "not allowed" in run.steps[1].detail
    assert run.steps[2].status == "skipped"
    assert "authorized_days" not in run.event_context["payload"]
    assert runtime.targets["salesforce"].apply_calls == 0
    await runtime.close()


async def test_decision_requires_separate_approval_without_review_loop(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [
        DecisionResponse(body={"decision": "requires_review", "days": 4, "rule_set_version": "hc-2026.11"}),
        DecisionResponse(body={"decision": "requires_review", "days": 4, "rule_set_version": "hc-2026.11"}),
    ]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(healthcare_event(tmp_path)))
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(runs[0].run_id)

    assert run.status == "awaiting_approval"
    assert run.steps[1].status == "awaiting_approval" and run.steps[2].status == "pending"
    assert "authorized_days" not in run.event_context["payload"]
    with pytest.raises(ValueError, match="different approver"):
        await runtime.control_plane.approve_action_run(run.run_id, "developer")
    await runtime.control_plane.approve_action_run(run.run_id, "medical-approver")
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(run.run_id)

    assert run.status == "completed"
    assert run.steps[1].attempts == 2 and run.steps[1].approved_by == "medical-approver"
    assert run.event_context["payload"]["authorized_days"] == 4
    assert FakeClient.calls[0]["headers"]["Idempotency-Key"] == FakeClient.calls[1]["headers"]["Idempotency-Key"]
    assert runtime.targets["salesforce"].apply_calls == 1
    await runtime.close()


@pytest.mark.parametrize("body", [
    {"decision": "allow", "days": -1},
    {"decision": "allow", "days": 366},
    {"decision": "allow", "days": 2.5},
    {"decision": "allow", "days": "4"},
    {"decision": "allow"},
    {"decision": "allow", "days": True},
    "not-json",
])
async def test_invalid_days_or_response_never_reaches_rpa(tmp_path, monkeypatch, body):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    response_body = body if isinstance(body, str) else {**body, "rule_set_version": "hc-2026.11"}
    FakeClient.responses = [DecisionResponse(body=response_body)]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)

    run = await enqueue_and_dispatch(runtime, healthcare_event(tmp_path))

    assert run.status == "dead_letter"
    assert run.steps[1].status == "dead_letter"
    assert run.steps[2].status == "skipped"
    assert "authorized_days" not in run.event_context["payload"]
    assert runtime.targets["salesforce"].apply_calls == 0
    await runtime.close()


async def test_decision_retry_is_stable_and_reuses_completed_document_output(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [DecisionResponse(503, "temporary"), DecisionResponse()]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    worker = runtime.document_worker
    original_analyze = worker.pipeline.analyze
    calls = 0

    async def counted_analyze(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original_analyze(*args, **kwargs)

    monkeypatch.setattr(worker.pipeline, "analyze", counted_analyze)
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(healthcare_event(tmp_path)))
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(runs[0].run_id)
    assert run.status == "retry_wait"
    assert run.steps[0].status == "succeeded" and run.steps[1].status == "retry_wait"
    assert run.event_context["payload"]["clinical"]["admission_date"] == "2026-11-01"
    await asyncio.sleep(0.01)
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(run.run_id)

    assert run.status == "completed"
    assert calls == 1
    assert len(FakeClient.calls) == 2
    assert FakeClient.calls[0]["headers"]["Idempotency-Key"] == FakeClient.calls[1]["headers"]["Idempotency-Key"]
    assert run.steps[0].attempts == 1 and run.steps[1].attempts == 2
    assert run.event_context["payload"]["authorized_days"] == 4
    await runtime.close()


async def test_rpa_retry_reuses_successful_document_and_decision_outputs(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [DecisionResponse()]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    target = runtime.targets["salesforce"]
    original_apply = target.apply
    rpa_calls = 0

    async def flaky_apply(*args, **kwargs):
        nonlocal rpa_calls
        rpa_calls += 1
        if rpa_calls == 1:
            raise httpx.TimeoutException("Legacy UI timed out")
        return await original_apply(*args, **kwargs)

    monkeypatch.setattr(target, "apply", flaky_apply)
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(healthcare_event(tmp_path)))
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(runs[0].run_id)
    assert run.status == "retry_wait"
    assert [step.status for step in run.steps] == ["succeeded", "succeeded", "retry_wait"]
    assert run.event_context["payload"]["authorized_days"] == 4
    await asyncio.sleep(0.01)
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(run.run_id)
    assert run.status == "completed"
    assert [step.attempts for step in run.steps] == [1, 1, 2]
    assert len(FakeClient.calls) == 1
    assert rpa_calls == 2
    assert target.public_record("HC-1001")["authorized_days"] == 4
    await runtime.close()


async def test_state_activity_model_rejects_parallel_unsafe_and_ambiguous_outputs():
    with pytest.raises(ValueError, match="sequential"):
        ActionRule.model_validate({
            "rule_id": "unsafe", "name": "Unsafe", "event_patterns": ["record.changed"],
            "execution_mode": "parallel", "steps": healthcare_steps(),
        })
    with pytest.raises(ValueError, match="operational"):
        ActionStep.model_validate({
            "step_id": "extract", "name": "Extract", "kind": "document_analysis",
            "outputs": [{"source": "fields.days", "target": "payload._bridge_action_depth"}],
        })
    with pytest.raises(ValueError, match="secret-like"):
        ActionStep.model_validate({
            "step_id": "calculate", "name": "Calculate", "kind": "decision_service",
            "destination": "https://actions.example.test/healthcare/days", "payload": {"reference": "x"},
            "outputs": [{"source": "token", "target": "payload.access_token"}],
        })
    with pytest.raises(ValueError, match="explicit payload"):
        ActionStep.model_validate({
            "step_id": "calculate", "name": "Calculate", "kind": "decision_service",
            "destination": "https://actions.example.test/healthcare/days",
        })
    with pytest.raises(ValueError, match="both allowed and review"):
        ActionStep.model_validate({
            "step_id": "calculate", "name": "Calculate", "kind": "decision_service",
            "destination": "https://actions.example.test/healthcare/days", "payload": {"reference": "x"},
            "allowed_decisions": ["requires_review"], "review_decisions": ["requires_review"],
        })


async def test_oversized_decision_response_is_rejected(tmp_path, monkeypatch):
    runtime = await healthcare_runtime(tmp_path)
    runtime.config.actions.max_response_bytes = 1024
    await activate_healthcare_rule(runtime)
    FakeClient.responses = [DecisionResponse(body={
        "decision": "allow", "days": 4, "rule_set_version": "x" * 2000,
    })]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    run = await enqueue_and_dispatch(runtime, healthcare_event(tmp_path))
    assert run.status == "dead_letter"
    assert "size limit" in run.steps[1].detail
    assert runtime.targets["salesforce"].apply_calls == 0
    await runtime.close()
