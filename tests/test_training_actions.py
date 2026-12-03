from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from reportlab.pdfgen import canvas

from legacy_bridge.config import AppConfig
from legacy_bridge.control_models import ActionRule
from legacy_bridge.models import BridgeEvent
from legacy_bridge.runtime import BridgeRuntime


def make_pdf(path: Path, number: str = "INV-1001", total: str = "1250.50", *, include_total: bool = True) -> Path:
    writer = canvas.Canvas(str(path))
    text = writer.beginText(72, 720)
    lines = [f"Invoice Number: {number}", "Customer Name: Acme Capital Ltd"]
    if include_total:
        lines.append(f"Amount Due: {total}")
    for line in lines:
        text.textLine(line)
    writer.drawText(text)
    writer.showPage()
    writer.save()
    return path


def config(tmp_path: Path, *, actions: bool = False) -> AppConfig:
    return AppConfig.model_validate({
        "bus": {"mode": "memory"}, "store": {"mode": "memory"}, "api": {"enabled": False},
        "documents": {
            "enabled": True, "triggers": [{"source": "custom_app"}],
            "input_dir": str(tmp_path / "input"), "output_dir": str(tmp_path / "output"),
            "repository_dir": str(tmp_path / "repository"), "min_text_chars": 10,
            "docling": {"enabled": False}, "paddleocr": {"enabled": False}, "vlm": {"mode": "disabled"},
        },
        "actions": {
            "enabled": actions, "dispatch_interval_seconds": 0.01,
            "allowed_hosts": ["actions.example.test", "auth.example.test"],
            "max_backoff_seconds": 0.02,
        },
        "routes": [{"name": "documents", "event_type": "document.analyzed", "source": "custom_app", "target": "salesforce", "operation": "upsert"}],
        "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
        "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
    })


async def governed_runtime(tmp_path: Path, *, actions: bool = False) -> BridgeRuntime:
    runtime = BridgeRuntime(config(tmp_path, actions=actions))
    control = runtime.control_plane
    schema = await control.save_document_schema("developer", **{
        "schema_id": "invoice-schema", "name": "Invoice", "document_type": "invoice",
        "fields": [
            {"name": "invoice_number", "aliases": ["Invoice Number"], "required": True},
            {"name": "customer_name", "aliases": ["Customer Name"], "required": True},
            {"name": "total", "aliases": ["Amount Due"], "data_type": "number", "required": True},
        ],
    })
    profile = await control.save_document_profile(
        "developer", profile_id="client-a-invoice", client_id="client-a", document_type="invoice",
        aliases={field.name: field.aliases for field in schema.fields}, required_fields=[field.name for field in schema.fields],
    )
    await control.activate_document_schema(schema.schema_id, "approver")
    await control.activate_document_profile(profile.profile_id, "approver")
    return runtime


async def test_training_annotation_revision_and_held_out_evaluation(tmp_path):
    runtime = await governed_runtime(tmp_path)
    control = runtime.control_plane
    training_path = make_pdf(tmp_path / "training.pdf")
    sample = await control.create_training_sample(
        "operator", content=training_path.read_bytes(), filename=training_path.name,
        client_id="client-a", document_type="invoice", schema_id="invoice-schema",
        schema_version=1, profile_id="client-a-invoice", profile_version=1,
    )
    assert sample.status == "ready"
    assert sample.extracted_fields["invoice_number"] == "INV-1001"
    annotated = await control.annotate_training_sample(
        sample.sample_id, "operator", expected_fields=sample.extracted_fields,
        accepted_aliases={"invoice_number": ["Document Reference"]},
        rejected_aliases={"customer_name": ["Account"]}, absent_fields=[],
    )
    revision = await control.build_training_revision(annotated.sample_id, "operator")
    draft = revision["profile"]
    assert draft.version == 2 and draft.status == "draft"
    assert "Document Reference" in draft.aliases["invoice_number"]
    assert draft.examples[-1].fields["invoice_number"] == "INV-1001"
    with pytest.raises(ValueError, match="different approver"):
        await control.activate_document_profile(draft.profile_id, "operator", draft.version)
    await control.activate_document_profile(draft.profile_id, "approver", draft.version)

    evaluation_path = make_pdf(tmp_path / "evaluation.pdf", "INV-2002", "900")
    held_out = await control.create_training_sample(
        "operator", content=evaluation_path.read_bytes(), filename=evaluation_path.name,
        client_id="client-a", document_type="invoice", schema_id="invoice-schema",
        schema_version=1, profile_id="client-a-invoice", profile_version=2, split="evaluation",
    )
    await control.annotate_training_sample(
        held_out.sample_id, "operator", expected_fields=held_out.extracted_fields,
    )
    evaluation = await control.evaluate_training_policy(
        "operator", name="Client A held-out invoices", schema_id="invoice-schema", schema_version=1,
        profile_id="client-a-invoice", profile_version=2, sample_ids=[held_out.sample_id],
    )
    assert evaluation.field_accuracy == 1
    assert evaluation.exact_match_rate == 1
    assert evaluation.required_completion_rate == 1
    assert evaluation.fields["total"].matched == 1
    assert not runtime.bus.queues  # Training and evaluation never publish business events.


async def test_absent_only_evaluation_metrics_and_policy_compatibility(tmp_path):
    runtime = await governed_runtime(tmp_path)
    control = runtime.control_plane

    async def held_out(path: Path, *, client_id: str = "client-a", document_type: str = "invoice",
                       schema_id: str = "invoice-schema", profile_id: str = "client-a-invoice"):
        return await control.create_training_sample(
            "operator", content=path.read_bytes(), filename=path.name,
            client_id=client_id, document_type=document_type, schema_id=schema_id,
            schema_version=1, profile_id=profile_id, profile_version=1, split="evaluation",
        )

    present = await held_out(make_pdf(tmp_path / "absent-present.pdf", "INV-3001", "100"))
    with pytest.raises(ValueError, match="both an expected value and an absent-field"):
        await control.annotate_training_sample(
            present.sample_id, "operator", expected_fields={"total": 100}, absent_fields=["total"],
        )
    await control.annotate_training_sample(present.sample_id, "operator", expected_fields={}, absent_fields=["total"])
    missing = await held_out(make_pdf(tmp_path / "absent-missing.pdf", "INV-3002", include_total=False))
    await control.annotate_training_sample(missing.sample_id, "operator", expected_fields={}, absent_fields=["total"])

    evaluation = await control.evaluate_training_policy(
        "operator", name="Absent-field regression", schema_id="invoice-schema", schema_version=1,
        profile_id="client-a-invoice", profile_version=1,
        sample_ids=[present.sample_id, missing.sample_id],
    )
    assert evaluation.exact_match_rate == 0.5
    assert evaluation.field_accuracy == 0.5
    assert evaluation.validation_pass_rate == 0.5
    assert evaluation.human_review_rate == 0.5
    assert evaluation.required_completion_rate == pytest.approx(5 / 6)
    assert evaluation.fields["total"].matched == 1
    assert evaluation.fields["total"].incorrect == 1
    with pytest.raises(ValueError, match="same schema and held-out sample set"):
        await control.evaluate_training_policy(
            "operator", name="Incompatible baseline", schema_id="invoice-schema", schema_version=1,
            profile_id="client-a-invoice", profile_version=1, sample_ids=[present.sample_id],
            baseline_evaluation_id=evaluation.evaluation_id,
        )

    await control.save_document_profile(
        "developer", profile_id="client-b-invoice", client_id="client-b", document_type="invoice",
        aliases={"invoice_number": ["Invoice Number"]}, required_fields=["invoice_number"],
    )
    other_client = await held_out(
        make_pdf(tmp_path / "other-client.pdf"), client_id="client-b", profile_id="client-b-invoice",
    )
    await control.annotate_training_sample(other_client.sample_id, "operator", expected_fields={}, absent_fields=["total"])
    with pytest.raises(ValueError, match="same client and document type"):
        await control.evaluate_training_policy(
            "operator", name="Wrong client", schema_id="invoice-schema", schema_version=1,
            profile_id="client-a-invoice", profile_version=1, sample_ids=[other_client.sample_id],
        )

    schema = await control.save_document_schema("developer", **{
        "schema_id": "receipt-schema", "name": "Receipt", "document_type": "receipt",
        "fields": [{"name": "total", "aliases": ["Amount Due"], "data_type": "number", "required": True}],
    })
    await control.save_document_profile(
        "developer", profile_id="client-a-receipt", client_id="client-a", document_type="receipt",
        aliases={"total": ["Amount Due"]}, required_fields=["total"],
    )
    other_type = await held_out(
        make_pdf(tmp_path / "receipt.pdf"), document_type="receipt", schema_id=schema.schema_id,
        profile_id="client-a-receipt",
    )
    await control.annotate_training_sample(other_type.sample_id, "operator", expected_fields={"total": 1250.5})
    with pytest.raises(ValueError, match="same client and document type"):
        await control.evaluate_training_policy(
            "operator", name="Wrong document type", schema_id="invoice-schema", schema_version=1,
            profile_id="client-a-invoice", profile_version=1, sample_ids=[other_type.sample_id],
        )
    assert not runtime.bus.queues


class FakeResponse:
    def __init__(self, status: int, body: str = '{"ok":true}'):
        self.status_code = status
        self.text = body
        self.request = httpx.Request("POST", "https://actions.example.test/hook")

    def json(self):
        return {"access_token": "token"}


class FakeClient:
    responses: list[FakeResponse] = []
    calls: list[dict] = []
    init_kwargs: list[dict] = []

    def __init__(self, **kwargs):
        self.init_kwargs.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)

    async def post(self, url, **kwargs):
        return await self.request("POST", url, **kwargs)


async def active_webhook_rule(runtime: BridgeRuntime, *, approval: bool = False) -> ActionRule:
    rule = await runtime.control_plane.save_action_rule("developer", **{
        "rule_id": "invoice-actions", "name": "Invoice automation", "event_patterns": ["document.approved"],
        "conditions": [{"path": "payload.client_id", "operator": "eq", "value": "client-a"}],
        "payload_allowlist": ["client_id", "invoice_number", "private_note"],
        "steps": [{
            "step_id": "notify", "name": "Notify ERP", "kind": "webhook",
            "destination": "https://actions.example.test/hook", "approval_required": approval,
            "payload": {"invoice": "{{ payload.invoice_number }}", "private": "{{ payload.private_note }}"},
            "retry_backoff_seconds": 0.001, "max_attempts": 3,
        }],
    })
    return await runtime.control_plane.activate_action_rule(rule.rule_id, "approver")


def action_event() -> BridgeEvent:
    return BridgeEvent(
        event_id="evt-action-1", event_type="document.approved", origin="custom_app",
        source_record_id="INV-1001", source_version="1",
        payload={"client_id": "client-a", "invoice_number": "INV-1001", "private_note": "bounded", "unlisted": "discard"},
    )


async def test_action_idempotency_retry_evidence_and_payload_allowlist(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    await active_webhook_rule(runtime)
    FakeClient.responses = [FakeResponse(500, "temporary"), FakeResponse(200)]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    first = await runtime.control_plane.observe_bridge_event(action_event())
    second = await runtime.control_plane.observe_bridge_event(action_event())
    assert first is None and second is None  # Observer deliberately isolates publisher failures.
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(action_event()))
    duplicate = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(action_event()))
    assert runs[0].run_id == duplicate[0].run_id
    assert len(await runtime.control_plane.list_action_runs()) == 1
    run = runs[0]
    assert "unlisted" not in run.event_context["payload"]
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(run.run_id)
    assert run.status == "retry_wait" and run.steps[0].attempts == 1
    await asyncio.sleep(0.01)
    await runtime.control_plane.dispatch_actions()
    run = await runtime.control_plane.get_action_run(run.run_id)
    assert run.status == "completed"
    assert [item.outcome for item in run.steps[0].evidence] == ["retry", "succeeded"]
    assert FakeClient.calls[0]["headers"]["Idempotency-Key"] == FakeClient.calls[1]["headers"]["Idempotency-Key"]
    assert FakeClient.calls[0]["json"] == {"invoice": "INV-1001", "private": "bounded"}


async def test_action_sensitive_approval_replay_and_cross_dispatcher_lease(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    await active_webhook_rule(runtime, approval=True)
    FakeClient.responses = [FakeResponse(200)]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    runs = await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(action_event()))
    await asyncio.gather(runtime.control_plane.dispatch_actions(), runtime.control_plane.dispatch_actions())
    run = await runtime.control_plane.get_action_run(runs[0].run_id)
    assert run.status == "awaiting_approval" and not FakeClient.calls
    with pytest.raises(ValueError, match="different approver"):
        await runtime.control_plane.approve_action_run(run.run_id, "developer")
    await runtime.control_plane.approve_action_run(run.run_id, "approver")
    await asyncio.gather(runtime.control_plane.dispatch_actions(), runtime.control_plane.dispatch_actions())
    run = await runtime.control_plane.get_action_run(run.run_id)
    assert run.status == "completed" and len(FakeClient.calls) == 1
    with pytest.raises(ValueError, match="Only dead-lettered"):
        await runtime.control_plane.replay_action_run(run.run_id, "operator")
    second_event = action_event().model_copy(update={"event_id": "evt-action-2"})
    second = (await runtime.control_plane.enqueue_actions(runtime.control_plane._bridge_context(second_event)))[0]
    await runtime.control_plane.dispatch_actions()
    await runtime.control_plane.cancel_action_run(second.run_id, "operator")
    replay = await runtime.control_plane.replay_action_run(second.run_id, "operator")
    assert replay.status == "queued" and replay.run_id != second.run_id
    assert replay.idempotency_key != second.idempotency_key


async def test_route_action_uses_existing_adapter_without_event_loop(tmp_path):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "route-action", "name": "Update legacy application", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id", "invoice_number"],
        "steps": [{"step_id": "apply", "name": "Apply", "kind": "route", "target": "salesforce", "operation": "upsert"}],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    runs = await control.enqueue_actions(control._bridge_context(action_event()))
    await control.dispatch_actions()
    run = await control.get_action_run(runs[0].run_id)
    assert run.status == "completed"
    record = runtime.targets["salesforce"].public_record("INV-1001")
    assert record["invoice_number"] == "INV-1001"
    assert runtime.targets["salesforce"].records["INV-1001"]["_bridge_action_depth"] == 1
    assert runtime.targets["salesforce"].apply_calls == 1


async def test_sequential_transient_retry_preserves_downstream_step(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "sequential-retry", "name": "Sequential retry", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id", "invoice_number"], "execution_mode": "sequential", "stop_on_failure": True,
        "steps": [
            {"step_id": "first", "name": "First", "kind": "webhook", "destination": "https://actions.example.test/first",
             "max_attempts": 3, "retry_backoff_seconds": 0.001},
            {"step_id": "second", "name": "Second", "kind": "webhook", "destination": "https://actions.example.test/second",
             "max_attempts": 2, "retry_backoff_seconds": 0.001},
        ],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    FakeClient.responses = [FakeResponse(500, "temporary"), FakeResponse(200), FakeResponse(200)]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "retry_wait"
    assert [step.status for step in current.steps] == ["retry_wait", "pending"]
    assert len(FakeClient.calls) == 1
    await asyncio.sleep(0.01)
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    assert [step.status for step in current.steps] == ["succeeded", "succeeded"]
    assert [call["url"] for call in FakeClient.calls] == [
        "https://actions.example.test/first", "https://actions.example.test/first",
        "https://actions.example.test/second",
    ]


async def test_parallel_actions_execute_concurrently(tmp_path, monkeypatch):
    class ParallelClient(FakeClient):
        active = 0
        maximum_active = 0

        async def request(self, method, url, **kwargs):
            type(self).active += 1
            type(self).maximum_active = max(type(self).maximum_active, type(self).active)
            type(self).calls.append({"method": method, "url": url, **kwargs})
            await asyncio.sleep(0.02)
            type(self).active -= 1
            return FakeResponse(200)

    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "parallel-actions", "name": "Parallel actions", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id"], "execution_mode": "parallel", "stop_on_failure": True,
        "steps": [
            {"step_id": "one", "name": "One", "kind": "webhook", "destination": "https://actions.example.test/one"},
            {"step_id": "two", "name": "Two", "kind": "webhook", "destination": "https://actions.example.test/two"},
        ],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    ParallelClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", ParallelClient)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    assert [step.status for step in current.steps] == ["succeeded", "succeeded"]
    assert ParallelClient.maximum_active == 2


async def test_permanent_failure_dead_letters_and_skips_sequential_chain(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "permanent-failure", "name": "Permanent failure", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id"], "execution_mode": "sequential", "stop_on_failure": True,
        "steps": [
            {"step_id": "invalid", "name": "Invalid request", "kind": "webhook",
             "destination": "https://actions.example.test/invalid", "max_attempts": 5},
            {"step_id": "later", "name": "Later", "kind": "webhook",
             "destination": "https://actions.example.test/later"},
        ],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    FakeClient.responses = [FakeResponse(422, "validation failed")]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "dead_letter"
    assert [step.status for step in current.steps] == ["dead_letter", "skipped"]
    assert current.steps[0].attempts == 1
    assert current.steps[0].evidence[0].response_status == 422
    assert len(FakeClient.calls) == 1
    replay = await control.replay_action_run(run.run_id, "operator")
    assert replay.idempotency_key != current.idempotency_key


async def test_oauth2_action_uses_execution_time_credentials(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "oauth-action", "name": "OAuth API", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id", "invoice_number"],
        "steps": [{
            "step_id": "erp", "name": "ERP", "kind": "oauth2_api",
            "destination": "https://actions.example.test/erp", "token_url": "https://auth.example.test/token",
            "client_id_env": "TEST_OAUTH_CLIENT_ID", "client_secret_env": "TEST_OAUTH_CLIENT_SECRET",
            "headers": {"X-Bridge-Secret": "env:TEST_ACTION_HEADER"},
            "payload": {"invoice": "{{ payload.invoice_number }}"}, "scope": "payables.write",
        }],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    monkeypatch.setenv("TEST_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("TEST_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("TEST_ACTION_HEADER", "header-secret")
    FakeClient.responses = [FakeResponse(200), FakeResponse(201, '{"id":"PAY-1"}')]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    token_call, destination_call = FakeClient.calls
    assert token_call["url"] == "https://auth.example.test/token"
    assert token_call["data"] == {"grant_type": "client_credentials", "scope": "payables.write"}
    assert token_call["auth"] == ("client-id", "client-secret")
    assert destination_call["headers"]["Authorization"] == "Bearer token"
    assert destination_call["headers"]["X-Bridge-Secret"] == "header-secret"
    serialized = current.model_dump_json()
    assert "client-secret" not in serialized and "header-secret" not in serialized
    assert "Bearer token" not in serialized


async def test_email_action_renders_allowlisted_context(tmp_path, monkeypatch):
    class FakeSMTP:
        instances = []

        def __init__(self, host, port, timeout):
            self.host, self.port, self.timeout = host, port, timeout
            self.started = False
            self.credentials = None
            self.message = None
            type(self).instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def starttls(self, context):
            self.started = True

        def login(self, username, password):
            self.credentials = (username, password)

        def send_message(self, message):
            self.message = message

    runtime = await governed_runtime(tmp_path, actions=True)
    runtime.config.notifications.smtp_host = "smtp.example.test"
    runtime.config.notifications.smtp_port = 587
    runtime.config.notifications.from_address = "bridge@example.test"
    control = runtime.control_plane
    rule = await control.save_action_rule("developer", **{
        "rule_id": "email-action", "name": "Email finance", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id", "invoice_number", "unlisted"],
        "steps": [{
            "step_id": "email", "name": "Email", "kind": "email", "destination": "finance@example.test,audit@example.test",
            "subject": "Invoice {{ payload.invoice_number }}", "body": "Client {{ payload.client_id }}; hidden={{ payload.unlisted }}",
        }],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    monkeypatch.setenv("BRIDGE_SMTP_USERNAME", "smtp-user")
    monkeypatch.setenv("BRIDGE_SMTP_PASSWORD", "smtp-password")
    monkeypatch.setattr("legacy_bridge.actions.smtplib.SMTP", FakeSMTP)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    server = FakeSMTP.instances[0]
    assert server.started and server.credentials == ("smtp-user", "smtp-password")
    assert server.message["To"] == "finance@example.test, audit@example.test"
    assert server.message["Subject"] == "Invoice INV-1001"
    assert "Client client-a" in server.message.get_content()
    assert "hidden=" in server.message.get_content()


async def test_stale_action_lease_is_recovered(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    await active_webhook_rule(runtime)
    FakeClient.responses = [FakeResponse(200)]
    FakeClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    control = runtime.control_plane
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    run.status = "running"
    run.lease_owner = "failed-worker"
    run.lease_until = "2000-01-01T00:00:00+00:00"
    await control._save_action_run(run)
    await control.dispatch_actions()
    recovered = await control.get_action_run(run.run_id)
    assert recovered.status == "completed"
    assert recovered.steps[0].status == "succeeded"
    assert recovered.lease_owner == "" and not recovered.lease_until
    assert len(FakeClient.calls) == 1


async def test_action_outbound_security_and_nested_payload_filtering(tmp_path, monkeypatch):
    runtime = await governed_runtime(tmp_path, actions=True)
    control = runtime.control_plane
    with pytest.raises(ValueError, match="require HTTPS"):
        control._action_url("http://actions.example.test/hook")
    with pytest.raises(ValueError, match="URL credentials"):
        control._action_url("https://user:password@actions.example.test/hook")
    with pytest.raises(ValueError, match="not allowlisted"):
        control._action_url("https://actions.example.test.attacker.invalid/hook")
    assert control._action_url("https://actions.example.test/hook").endswith("/hook")

    context = control._bridge_context(action_event())
    context["payload"].update({
        "password": "remove", "access_token": "remove",
        "fields": {"total": 5, "client_secret": "remove", "nested": {"refresh_token": "remove", "safe": "kept"}},
    })
    safe = control._allowed_context(context, ["client_id", "password", "access_token", "fields"])
    assert "password" not in safe["payload"] and "access_token" not in safe["payload"]
    assert safe["payload"]["fields"] == {"total": 5, "nested": {"safe": "kept"}}

    rule = await control.save_action_rule("developer", **{
        "rule_id": "secret-destination", "name": "Secret destination", "event_patterns": ["document.approved"],
        "payload_allowlist": ["client_id"],
        "steps": [{"step_id": "slack", "name": "Slack", "kind": "slack", "secret_env": "TEST_ACTION_DESTINATION",
                   "body": "Invoice received"}],
    })
    await control.activate_action_rule(rule.rule_id, "approver")
    monkeypatch.setenv("TEST_ACTION_DESTINATION", "https://actions.example.test/slack-secret")
    FakeClient.responses = [FakeResponse(200)]
    FakeClient.calls = []
    FakeClient.init_kwargs = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", FakeClient)
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    assert FakeClient.calls[0]["url"] == "https://actions.example.test/slack-secret"
    assert "slack-secret" not in current.model_dump_json()
    stored_rule = await control.get_action_rule(rule.rule_id, rule.version)
    assert stored_rule.steps[0].destination == "" and stored_rule.steps[0].secret_env == "TEST_ACTION_DESTINATION"
    assert FakeClient.init_kwargs and all(item["follow_redirects"] is False for item in FakeClient.init_kwargs)


async def test_network_timeout_is_retried_with_stable_idempotency(tmp_path, monkeypatch):
    class TimeoutClient(FakeClient):
        async def request(self, method, url, **kwargs):
            self.calls.append({"method": method, "url": url, **kwargs})
            if len(self.calls) == 1:
                raise httpx.ReadTimeout("slow endpoint", request=httpx.Request(method, url))
            return FakeResponse(200)

    runtime = await governed_runtime(tmp_path, actions=True)
    await active_webhook_rule(runtime)
    TimeoutClient.calls = []
    monkeypatch.setattr("legacy_bridge.actions.httpx.AsyncClient", TimeoutClient)
    control = runtime.control_plane
    run = (await control.enqueue_actions(control._bridge_context(action_event())))[0]
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "retry_wait" and current.steps[0].evidence[0].outcome == "retry"
    await asyncio.sleep(0.01)
    await control.dispatch_actions()
    current = await control.get_action_run(run.run_id)
    assert current.status == "completed"
    assert [item.outcome for item in current.steps[0].evidence] == ["retry", "succeeded"]
    assert TimeoutClient.calls[0]["headers"]["Idempotency-Key"] == TimeoutClient.calls[1]["headers"]["Idempotency-Key"]


async def test_background_action_dispatch_has_an_isolated_workload(tmp_path):
    started = []

    def fake_actions(stop):
        started.append("actions")
        stop.set()
        async def completed():
            return None
        return completed()

    listeners = await governed_runtime(tmp_path / "listeners", actions=True)
    listeners.config.availability.enabled = False
    listeners._actions = fake_actions
    listener_stop = asyncio.Event()
    listener_stop.set()
    await listeners.run(listener_stop, workload="listeners")
    assert started == []

    workers = await governed_runtime(tmp_path / "actions", actions=True)
    workers.config.availability.enabled = False
    workers._actions = fake_actions
    await workers.run(asyncio.Event(), workload="actions")
    assert started == ["actions"]

    disabled = await governed_runtime(tmp_path / "disabled", actions=False)
    disabled.config.availability.enabled = False
    with pytest.raises(ValueError, match="requires actions.enabled"):
        await disabled.run(asyncio.Event(), workload="actions")
