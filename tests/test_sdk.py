from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import httpx
import pytest

from legacy_bridge.sdk import AsyncLegacyBridgeClient, BridgeAPIError, LegacyBridgeClient

API_KEY = "sdk-test-key"


def mock_server(requests: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("X-API-Key") != API_KEY:
            return httpx.Response(401, json={"detail": "Invalid API key"})
        path = request.url.path
        if request.method == "GET" and path == "/api/v1/routes":
            return httpx.Response(200, json={"routes": [{"name": "route-a"}]})
        if request.method == "GET" and path == "/api/v1/platforms/salesforce/circuit":
            return httpx.Response(200, json={"platform": "salesforce", "state": "open"})
        if request.method == "POST" and path == "/api/v1/platforms/salesforce/circuit/reset":
            return httpx.Response(200, json={"platform": "salesforce", "state": "closed"})
        if request.method == "POST" and path == "/api/v1/events":
            return httpx.Response(202, json={"event_id": "event-sdk", "status": "accepted"})
        if request.method == "GET" and path == "/api/v1/events/event-sdk":
            return httpx.Response(200, json={"event_id": "event-sdk", "state": "queued"})
        if request.method == "GET" and path == "/api/v1/event-counts":
            return httpx.Response(200, json={"event_count": 7, "transition_count": 9})
        if request.method == "POST" and path == "/api/v1/dead-letters/route-a/event-sdk/replay":
            return httpx.Response(202, json={"replayed": True})
        if request.method == "POST" and path == "/api/v1/openrpa/jobs/claim":
            return httpx.Response(200, json={"job": {"job_id": "job-sdk"}})
        if request.method == "POST" and path == "/api/v1/openrpa/jobs/job-sdk/complete":
            return httpx.Response(200, json={"job_id": "job-sdk", "status": "successful"})
        return httpx.Response(404, json={"detail": "Not found"})
    return handler


def test_synchronous_sdk_covers_integration_contract_and_errors():
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(mock_server(requests))
    sdk = LegacyBridgeClient("https://bridge.example/", API_KEY)
    sdk.client.close()
    sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=transport, headers={"X-API-Key": API_KEY},
    )
    with sdk:
        assert sdk.list_routes()["routes"][0]["name"] == "route-a"
        assert sdk.platform_circuit("salesforce")["state"] == "open"
        assert sdk.reset_platform_circuit("salesforce", actor="operator")["state"] == "closed"
        occurred_at = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
        published = sdk.publish_event(
            "custom_app", "record.changed", "C-1", "2", {"name": "Ada"},
            event_id="event-sdk", correlation_id="corr-sdk", occurred_at=occurred_at,
            idempotency_key="request-sdk",
        )
        assert published["event_id"] == "event-sdk"
        assert sdk.event_status("event-sdk")["state"] == "queued"
        assert sdk.event_counts(
            platform="salesforce", transition="completed", occurred_after=occurred_at,
        )["event_count"] == 7
        assert sdk.replay_dead_letter("route-a", "event-sdk")["replayed"]
        assert sdk.claim_openrpa_job("robot-a", "salesforce", 60)["job"]["job_id"] == "job-sdk"
        completed = sdk.complete_openrpa_job(
            "job-sdk", "robot-a", "successful", target_record_id="SF-1",
            target_version="3", receipt={"verified": True},
        )
        assert completed["status"] == "successful"

    publish = next(request for request in requests if request.url.path == "/api/v1/events")
    assert publish.headers["Idempotency-Key"] == "request-sdk"
    body = json.loads(publish.content)
    assert body["occurred_at"] == "2026-01-02T03:04:00+00:00"
    assert body["correlation_id"] == "corr-sdk"
    completion = json.loads(requests[-1].content)
    assert completion["target_record_id"] == "SF-1"
    assert completion["target_version"] == "3"

    bad_sdk = LegacyBridgeClient("https://bridge.example", "wrong")
    bad_sdk.client.close()
    bad_sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=transport, headers={"X-API-Key": "wrong"},
    )
    with bad_sdk, pytest.raises(BridgeAPIError) as error:
        bad_sdk.list_routes()
    assert error.value.status_code == 401
    assert error.value.detail == "Invalid API key"


async def test_asynchronous_sdk_uses_the_same_contract():
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(mock_server(requests))
    sdk = AsyncLegacyBridgeClient("https://bridge.example", API_KEY)
    await sdk.client.aclose()
    sdk.client = httpx.AsyncClient(
        base_url="https://bridge.example", transport=transport, headers={"X-API-Key": API_KEY},
    )
    async with sdk:
        await sdk.list_routes()
        await sdk.platform_circuit("salesforce")
        await sdk.reset_platform_circuit("salesforce")
        await sdk.publish_event("custom_app", "record.changed", "C-1", "2", {})
        await sdk.event_status("event-sdk")
        await sdk.event_counts(platform="salesforce", transition="completed")
        await sdk.replay_dead_letter("route-a", "event-sdk")
        await sdk.claim_openrpa_job("robot-a", "salesforce")
        await sdk.complete_openrpa_job("job-sdk", "robot-a", "successful", target_record_id="SF-1")
    assert [request.url.path for request in requests] == [
        "/api/v1/routes", "/api/v1/platforms/salesforce/circuit",
        "/api/v1/platforms/salesforce/circuit/reset", "/api/v1/events",
        "/api/v1/events/event-sdk", "/api/v1/event-counts",
        "/api/v1/dead-letters/route-a/event-sdk/replay",
        "/api/v1/openrpa/jobs/claim", "/api/v1/openrpa/jobs/job-sdk/complete",
    ]
    completion = json.loads(requests[-1].content)
    assert "target_version" not in completion
    assert completion["receipt"] == {}


def workflow_server(requests: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("X-API-Key") != API_KEY:
            return httpx.Response(401, json={"detail": "Invalid API key"})
        return httpx.Response(200, json={"path": request.url.path, "status": "ok"})
    return handler


async def exercise_async_workflow_sdk(sdk: AsyncLegacyBridgeClient) -> None:
    await sdk.list_workflows(platform="salesforce", name="customer_update")
    await sdk.start_workflow_recording(
        "salesforce", "customer_update", "tester", 3,
        target_id_selector="#record-id", target_id_selector_candidates=[".record-id"],
    )
    await sdk.get_workflow_recording("session-1")
    await sdk.add_workflow_step(
        "session-1", {"action": "fill", "label": "Password", "value": "captured"},
        sensitive_env="LEGACY_PASSWORD",
    )
    await sdk.complete_workflow_recording("session-1")
    await sdk.import_playwright_workflow(
        "salesforce", "customer_update", "page.get_by_role('button', name='Save').click()",
        "tester", sensitive_fields={"password": "LEGACY_PASSWORD"},
    )
    await sdk.get_workflow("workflow-1")
    await sdk.record_workflow_replay("workflow-1", True, "verified")
    await sdk.replay_workflow("workflow-1", {"event_id": "event-1"}, "SF-1")
    await sdk.approve_workflow("workflow-1", "approver")
    await sdk.canary_workflow("workflow-1", "release-manager")
    await sdk.activate_workflow("workflow-1", "release-manager")
    await sdk.rollback_workflow("salesforce", "customer_update", "release-manager")
    await sdk.capabilities()
    await sdk.preview_setup({"routes": []})
    await sdk.list_dead_letters(route="route-a", limit=5)
    await sdk.start_rollout("workflow-1", "release-manager", canary_wait_seconds=60)
    await sdk.rollout_status("workflow-1")
    await sdk.replay_dead_letters(route="route-a", limit=5, rate_per_second=2, actor="operator")


def test_workflow_and_bulk_replay_synchronous_sdk_contract():
    requests: list[httpx.Request] = []
    sdk = LegacyBridgeClient("https://bridge.example", API_KEY)
    sdk.client.close()
    sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=httpx.MockTransport(workflow_server(requests)),
        headers={"X-API-Key": API_KEY},
    )
    with sdk:
        assert sdk.list_workflows(platform="salesforce")["status"] == "ok"
        sdk.start_workflow_recording("salesforce", "customer_update", "tester")
        sdk.get_workflow_recording("session-1")
        sdk.add_workflow_step("session-1", {"action": "click", "role": "button", "name": "Save"})
        sdk.complete_workflow_recording("session-1")
        sdk.import_playwright_workflow("salesforce", "customer_update", "page.goto('https://example.test')", "tester")
        sdk.get_workflow("workflow-1")
        sdk.record_workflow_replay("workflow-1", True)
        sdk.replay_workflow("workflow-1", {"event_id": "event-1"})
        sdk.approve_workflow("workflow-1", "approver")
        sdk.canary_workflow("workflow-1")
        sdk.activate_workflow("workflow-1")
        sdk.rollback_workflow("salesforce", "customer_update")
        sdk.capabilities()
        sdk.preview_setup({"routes": []})
        sdk.list_dead_letters(route="route-a", limit=5)
        sdk.start_rollout("workflow-1", "release-manager", canary_wait_seconds=60)
        sdk.rollout_status("workflow-1")
        sdk.replay_dead_letters(limit=5, rate_per_second=2)
    assert requests[-1].url.path == "/api/v1/dead-letters/replay"
    assert json.loads(requests[-1].content)["rate_per_second"] == 2
    assert json.loads(requests[1].content)["required_successful_replays"] == 2


async def test_workflow_and_bulk_replay_asynchronous_sdk_contract():
    requests: list[httpx.Request] = []
    sdk = AsyncLegacyBridgeClient("https://bridge.example", API_KEY)
    await sdk.client.aclose()
    sdk.client = httpx.AsyncClient(
        base_url="https://bridge.example", transport=httpx.MockTransport(workflow_server(requests)),
        headers={"X-API-Key": API_KEY},
    )
    async with sdk:
        await exercise_async_workflow_sdk(sdk)
    assert len(requests) == 19
    step = json.loads(requests[3].content)
    assert step["sensitive_env"] == "LEGACY_PASSWORD"
    imported = json.loads(requests[5].content)
    assert imported["sensitive_fields"] == {"password": "LEGACY_PASSWORD"}
    assert requests[-1].url.path == "/api/v1/dead-letters/replay"


async def test_v3_control_plane_sdk_contracts():
    requests: list[httpx.Request] = []
    transport = httpx.MockTransport(workflow_server(requests))
    async_sdk = AsyncLegacyBridgeClient("https://bridge.example", API_KEY)
    await async_sdk.client.aclose()
    async_sdk.client = httpx.AsyncClient(
        base_url="https://bridge.example", transport=transport,
        headers={"X-API-Key": API_KEY},
    )
    async with async_sdk:
        await async_sdk.run_preflight(["salesforce"], online=True)
        await async_sdk.preview_mapping({"name": "Ada"}, [{"source": "name", "target": "customer"}])
        await async_sdk.list_human_tasks("open")
        await async_sdk.update_human_task("task-1", "assign", actor="operator")
        await async_sdk.save_notification_rule({"name": "Failures"})
        await async_sdk.register_connector({"name": "Connector", "version": "1.0.0"})
        await async_sdk.save_template({"name": "Template"})
        await async_sdk.run_reconciliation("route-a")
        await async_sdk.resolve_reconciliation("finding-1", "source_wins")
        await async_sdk.register_browser_session({"platform": "salesforce"})
        await async_sdk.transition_browser_session("session-1", "healthy")
        await async_sdk.create_change("Release", "staging", {}, actor="developer")
        await async_sdk.approve_change("change-1")
        await async_sdk.activate_change("change-1")
        await async_sdk.correct_document("review-1", {"total": "5"})
        await async_sdk.approve_document("review-1")
        await async_sdk.reject_document("review-2", "Duplicate")
        await async_sdk.suggest_selector({"workflow_id": "workflow-1"})
        await async_sdk.resolve_selector("suggestion-1", "accepted")
        await async_sdk.debug_workflow("workflow-1")
        await async_sdk.revise_workflow("workflow-1", [], [], actor="developer")
        await async_sdk.claim_robot_job("robot-1", "salesforce")
    assert requests[0].url.path == "/api/v1/control/preflights"
    assert requests[-1].url.path == "/api/v1/openrpa/jobs/claim"
    assert all(request.url.path for request in requests)


def test_v3_sync_sdk_and_bearer_authentication():
    requests: list[httpx.Request] = []

    def bearer_server(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("Authorization") != "Bearer oidc-token":
            return httpx.Response(401, json={"detail": "Bearer token required"})
        if request.method != "GET" and request.headers.get("X-CSRF-Token") != "csrf-token":
            return httpx.Response(403, json={"detail": "CSRF token required"})
        return httpx.Response(200, json={"path": request.url.path, "status": "ok"})

    sdk = LegacyBridgeClient(
        "https://bridge.example", bearer_token="oidc-token", csrf_token="csrf-token",
    )
    sdk.client.close()
    sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=httpx.MockTransport(bearer_server),
        headers={"Authorization": "Bearer oidc-token", "X-CSRF-Token": "csrf-token"},
    )
    with sdk:
        sdk.run_preflight()
        sdk.control_get("documents")
        sdk.control_post("notifications/dispatch")
    assert [request.url.path for request in requests] == [
        "/api/v1/control/preflights", "/api/v1/control/documents", "/api/v1/control/notifications/dispatch",
    ]
    assert all(request.headers["Authorization"] == "Bearer oidc-token" for request in requests)
    assert all("X-API-Key" not in request.headers for request in requests)
    assert requests[0].headers["X-CSRF-Token"] == "csrf-token"


def test_sync_sdk_streams_server_sent_event_frames():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/control/events/stream"
        assert request.url.params["after"] == "41"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=(
            b"id: 42\nevent: event.applied\ndata: {\"sequence\": 42}\n\n"
            b": keepalive\n\n"
        ))
    sdk = LegacyBridgeClient("https://bridge.example", API_KEY)
    sdk.client.close()
    sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=httpx.MockTransport(handler),
        headers={"X-API-Key": API_KEY},
    )
    with sdk:
        lines = list(sdk.stream_live_events(after=41))
        assert 'id: 42' in lines
        assert 'event: event.applied' in lines
        assert 'data: {"sequence": 42}' in lines


async def test_async_sdk_streams_server_sent_event_frames():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=(
            b"id: 43\nevent: event.retry\ndata: {\"sequence\": 43}\n\n"
        ))
    sdk = AsyncLegacyBridgeClient("https://bridge.example", API_KEY)
    await sdk.client.aclose()
    sdk.client = httpx.AsyncClient(
        base_url="https://bridge.example", transport=httpx.MockTransport(handler),
        headers={"X-API-Key": API_KEY},
    )
    async with sdk:
        lines = [line async for line in sdk.stream_live_events()]
        assert 'id: 43' in lines
        assert 'event: event.retry' in lines
        assert 'data: {"sequence": 43}' in lines


def training_action_calls(path):
    evaluation = {
        "name": "Held-out evaluation", "schema_id": "invoice-schema", "schema_version": 1,
        "profile_id": "client-a-invoice", "profile_version": 2, "sample_ids": ["sample-1"],
    }
    rule = {
        "rule_id": "invoice-actions", "name": "Invoice actions", "event_patterns": ["document.analyzed"],
        "payload_allowlist": ["client_id"],
        "steps": [
            {"step_id": "extract", "name": "Extract", "kind": "document_analysis",
             "outputs": [{"source": "fields.admission_date", "target": "payload.admission_date", "data_type": "date"}]},
            {"step_id": "calculate", "name": "Calculate", "kind": "decision_service",
             "destination": "https://actions.example.test/hook", "payload": {"admission_date": "{{ payload.admission_date }}"},
             "decision_path": "decision", "allowed_decisions": ["allow"], "review_decisions": ["requires_review"],
             "outputs": [{"source": "days", "target": "payload.authorized_days", "data_type": "integer", "minimum": 0}]},
        ],
    }
    return [
        ("create_training_sample", (str(path),), {
            "client_id": "client-a", "document_type": "invoice", "schema_id": "invoice-schema",
            "profile_id": "client-a-invoice", "schema_version": 1, "profile_version": 1, "split": "evaluation",
        }),
        ("list_training_samples", (), {}),
        ("training_content", ("sample-1",), {}),
        ("annotate_training_sample", ("sample-1", {"total": 10}), {"absent_fields": ["customer_name"], "actor": "operator"}),
        ("build_training_revision", ("sample-1",), {"actor": "operator"}),
        ("evaluate_training_policy", (evaluation,), {}),
        ("list_document_evaluations", (), {}),
        ("save_action_rule", (rule,), {}),
        ("list_action_rules", (), {}),
        ("activate_action_rule", ("invoice-actions",), {"version": 1, "actor": "approver"}),
        ("preview_actions", ("document.analyzed", {"client_id": "client-a"}), {}),
        ("list_action_runs", (), {"status": "retry_wait"}),
        ("get_action_run", ("run-1",), {}),
        ("dispatch_actions", (), {}),
        ("approve_action_run", ("run-1",), {"actor": "approver"}),
        ("replay_action_run", ("run-1",), {"actor": "operator"}),
        ("cancel_action_run", ("run-2",), {"actor": "operator"}),
    ]


def assert_training_action_requests(requests, path):
    assert len(requests) == 17
    assert requests[0].url.path == "/api/v1/control/documents/training/samples"
    uploaded = json.loads(requests[0].content)
    assert base64.b64decode(uploaded["content_base64"]) == path.read_bytes()
    assert uploaded["filename"] == path.name and uploaded["split"] == "evaluation"
    assert requests[2].url.path.endswith("/samples/sample-1/content")
    annotation = json.loads(requests[3].content)
    assert annotation["absent_fields"] == ["customer_name"] and annotation["actor"] == "operator"
    assert requests[6].url.path == "/api/v1/control/documents/training/evaluations"
    rule = json.loads(requests[7].content)
    assert rule["steps"][0]["outputs"][0]["data_type"] == "date"
    assert rule["steps"][1]["review_decisions"] == ["requires_review"]
    assert rule["steps"][1]["outputs"][0]["target"] == "payload.authorized_days"
    assert rule["steps"][1]["outputs"][0]["minimum"] == 0
    assert requests[8].url.path == "/api/v1/control/actions/rules"
    assert requests[11].url.params["status"] == "retry_wait"
    assert requests[12].url.path == "/api/v1/control/actions/runs/run-1"
    assert requests[-1].url.path == "/api/v1/control/actions/runs/run-2/cancel"


def test_training_and_action_synchronous_sdk_contract(tmp_path):
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-test")
    requests = []
    sdk = LegacyBridgeClient("https://bridge.example", API_KEY)
    sdk.client.close()
    sdk.client = httpx.Client(
        base_url="https://bridge.example", transport=httpx.MockTransport(workflow_server(requests)),
        headers={"X-API-Key": API_KEY},
    )
    with sdk:
        for name, args, kwargs in training_action_calls(path):
            getattr(sdk, name)(*args, **kwargs)
    assert_training_action_requests(requests, path)


async def test_training_and_action_asynchronous_sdk_contract(tmp_path):
    path = tmp_path / "invoice.pdf"
    path.write_bytes(b"%PDF-test")
    requests = []
    sdk = AsyncLegacyBridgeClient("https://bridge.example", API_KEY)
    await sdk.client.aclose()
    sdk.client = httpx.AsyncClient(
        base_url="https://bridge.example", transport=httpx.MockTransport(workflow_server(requests)),
        headers={"X-API-Key": API_KEY},
    )
    async with sdk:
        for name, args, kwargs in training_action_calls(path):
            await getattr(sdk, name)(*args, **kwargs)
    assert_training_action_requests(requests, path)
