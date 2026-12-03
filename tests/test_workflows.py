from __future__ import annotations

import pytest

from legacy_bridge.adapters.base import PermanentAdapterError
from legacy_bridge.adapters.playwright_browser import PlaywrightTargetAdapter
from legacy_bridge.config import (
    AppConfig, BrowserStep, OperationConfig, PlaywrightTargetConfig,
)
from legacy_bridge.models import ApplyResult, BridgeEvent
from legacy_bridge.store import InMemoryStateStore
from legacy_bridge.workflows import WorkflowService, import_playwright_codegen


def config() -> AppConfig:
    return AppConfig.model_validate({
        "bus": {"mode": "memory"}, "store": {"mode": "memory"},
        "routes": [{
            "name": "custom_to_salesforce", "event_type": "record.changed",
            "source": "custom_app", "target": "salesforce", "operation": "upsert",
        }],
        "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
        "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
    })


async def recorded_workflow(service: WorkflowService, required: int = 2):
    session = await service.start_recording(
        "salesforce", "customer_update", "tester", required,
    )
    await service.add_step(session.session_id, BrowserStep(
        action="goto", url="https://legacy.example.test/customer",
    ))
    await service.add_step(session.session_id, BrowserStep(
        action="click", role="button", name="Save", selector_candidates=["#save"],
    ))
    await service.add_step(session.session_id, BrowserStep(
        action="assert_text", selector="#result", value="Saved",
    ), verification=True)
    return await service.complete_recording(session.session_id)


async def validate_and_activate(service: WorkflowService, workflow_id: str):
    workflow = await service.get(workflow_id)
    for _ in range(workflow.required_successful_replays):
        workflow = await service.record_replay(workflow_id, True, "verified in staging")
    assert workflow.status == "validated"
    await service.transition(workflow_id, "approved", "approver")
    await service.transition(workflow_id, "canary", "release-manager")
    return await service.transition(workflow_id, "active", "release-manager")


async def test_recording_masks_secrets_and_enforces_versioned_lifecycle_and_rollback():
    store = InMemoryStateStore()
    service = WorkflowService(config(), store)
    session = await service.start_recording("salesforce", "customer_update", "tester", 2)
    await service.add_step(session.session_id, BrowserStep(
        action="fill", label="Password", value="not-persisted",
    ), sensitive_env="LEGACY_PASSWORD")
    stored = await store.get_recording_session(session.session_id)
    assert stored.steps[0].value == "{{ env.LEGACY_PASSWORD }}"
    assert "not-persisted" not in stored.model_dump_json()
    await service.add_step(session.session_id, BrowserStep(
        action="click", role="button", name="Save",
    ))
    await service.add_step(session.session_id, BrowserStep(
        action="assert_text", selector="#result", value="Saved",
    ), verification=True)
    first = await service.complete_recording(session.session_id)
    assert (first.version, first.status) == (1, "draft")
    with pytest.raises(ValueError, match="Cannot transition"):
        await service.transition(first.workflow_id, "active", "release-manager")
    await validate_and_activate(service, first.workflow_id)
    assert (await store.get_active_workflow("salesforce", "customer_update")).version == 1

    second = await recorded_workflow(service)
    assert second.version == 2
    await validate_and_activate(service, second.workflow_id)
    assert (await store.get_active_workflow("salesforce", "customer_update")).version == 2
    assert (await store.get_workflow(first.workflow_id)).status == "retired"
    rolled_back = await service.rollback("salesforce", "customer_update")
    assert rolled_back.version == 1
    assert rolled_back.status == "active"
    assert (await store.get_workflow(second.workflow_id)).status == "retired"


async def test_failed_replay_revokes_validation_and_approval():
    service = WorkflowService(config(), InMemoryStateStore())
    workflow = await recorded_workflow(service, required=1)
    await service.record_replay(workflow.workflow_id, True)
    await service.transition(workflow.workflow_id, "approved", "approver")
    failed = await service.record_replay(workflow.workflow_id, False, "selector missing")
    assert failed.status == "draft"
    assert failed.successful_replays == 0
    assert failed.replay_failures == 1
    assert failed.approved_by is None
    assert failed.last_replay_error == "selector missing"


def test_playwright_codegen_import_supports_semantic_locators_and_verification():
    steps, verify = import_playwright_codegen("""
        from playwright.sync_api import expect
        page.goto('https://legacy.example.test/form')
        page.get_by_label('Name').fill('Ada')
        page.get_by_label('Password').fill('never-store-this')
        page.locator('#broken').first
        page.get_by_role('button', name='Save').click()
        expect(page.get_by_text('Saved')).to_be_visible()
    """, {"Password": "LEGACY_PASSWORD"})
    assert steps[1].label == "Name"
    assert steps[2].value == "{{ env.LEGACY_PASSWORD }}"
    assert steps[3].role == "button" and steps[3].name == "Save"
    assert verify[0].action == "wait_for_selector" and verify[0].text == "Saved"


def test_codegen_rejects_sensitive_values_and_unsupported_actions():
    with pytest.raises(ValueError, match="Sensitive input"):
        import_playwright_codegen("page.get_by_label('Password').fill('secret')")
    with pytest.raises(ValueError, match="Unsupported Playwright page action"):
        import_playwright_codegen("""page.evaluate('window.location = "https://evil.test"')""")


async def test_registry_backed_target_uses_the_active_workflow_version(monkeypatch):
    store = InMemoryStateStore()
    service = WorkflowService(config(), store)
    workflow = await recorded_workflow(service, required=1)
    await service.record_replay(workflow.workflow_id, True)
    await service.transition(workflow.workflow_id, "approved", "approver")
    await service.transition(workflow.workflow_id, "active", "release-manager")
    target = PlaywrightTargetAdapter(PlaywrightTargetConfig(
        mode="playwright",
        operations={"upsert": OperationConfig(workflow_name="customer_update")},
    ), "salesforce", store=store)
    captured = {}

    async def fake_apply(operation_config, operation, event, mapped_record_id, selected_workflow):
        captured["version"] = selected_workflow.version
        captured["steps"] = operation_config.steps
        return ApplyResult(target_record_id="SF-1", target_version="1")

    monkeypatch.setattr(target, "_apply_operation", fake_apply)
    event = BridgeEvent(
        event_type="record.changed", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={},
    )
    await target.apply("upsert", event)
    assert captured["version"] == 1
    assert captured["steps"][1].role == "button"


async def test_replay_service_executes_the_selected_version_and_records_success():
    class ReplayTarget:
        async def replay_workflow(self, workflow, event, mapped_record_id=None):
            assert workflow.status == "draft"
            return ApplyResult(target_record_id="CANARY-1", target_version="1")

    store = InMemoryStateStore()
    service = WorkflowService(config(), store, {"salesforce": ReplayTarget()})
    workflow = await recorded_workflow(service, required=1)
    event = BridgeEvent(
        event_type="record.changed", origin="custom_app", source_record_id="CANARY",
        source_version="1", payload={},
    )
    replayed = await service.replay(workflow.workflow_id, event)
    assert replayed.status == "validated"
    assert replayed.successful_replays == 1
