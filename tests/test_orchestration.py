from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from legacy_bridge.config import BrowserStep
from legacy_bridge.orchestration import (
    GovernedRolloutWorkflow, RolloutRequest, TemporalActivities, workflow,
)
from legacy_bridge.store import InMemoryStateStore
from legacy_bridge.workflow_models import RecordingSession


async def make_validated_workflow(store: InMemoryStateStore):
    session = await store.create_recording_session(RecordingSession(
        platform="salesforce", name="upsert", created_by="recorder",
        steps=[BrowserStep(action="goto", url="https://legacy.example.test")],
        verify=[BrowserStep(action="assert_text", text="Saved")], required_successful_replays=1,
    ))
    definition = await store.complete_recording_session(session.session_id)
    return await store.record_workflow_replay(definition.workflow_id, True, "verified")


async def test_temporal_activities_preserve_governance_transitions():
    store = InMemoryStateStore()
    definition = await make_validated_workflow(store)
    activities = TemporalActivities(store)
    await activities.assert_validated(definition.workflow_id)
    with pytest.raises(ValueError, match="Cannot transition"):
        # Human approval is deliberately not an activity and cannot be bypassed.
        await store.transition_workflow(definition.workflow_id, "canary", "robot")
    await store.transition_workflow(definition.workflow_id, "approved", "release-manager")
    await activities.promote_canary(definition.workflow_id, "release-manager")
    assert (await store.get_workflow(definition.workflow_id)).status == "canary"
    await activities.activate(definition.workflow_id, "release-manager")
    assert (await store.get_workflow(definition.workflow_id)).status == "active"


@pytest.mark.skipif(workflow is None, reason="Temporal optional dependency is not installed")
async def test_temporal_rollout_waits_for_human_approval_and_canary_delay():
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    store = InMemoryStateStore()
    definition = await make_validated_workflow(store)
    activities = TemporalActivities(store)
    async with await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter) as environment:
        async with Worker(
            environment.client, task_queue="bridge-test",
            workflows=[GovernedRolloutWorkflow], activities=activities.definitions(),
        ):
            handle = await environment.client.start_workflow(
                GovernedRolloutWorkflow.run,
                RolloutRequest(workflow_id=definition.workflow_id, actor="release-manager", canary_wait_seconds=900),
                id="rollout-test", task_queue="bridge-test",
            )
            await asyncio.sleep(0)
            assert (await store.get_workflow(definition.workflow_id)).status == "validated"
            await handle.signal(GovernedRolloutWorkflow.approve, "release-manager")
            # Approval is recorded by the existing API/store, then signaled to Temporal.
            await store.transition_workflow(definition.workflow_id, "approved", "release-manager")
            result = await handle.result()
            assert result == "active"
            assert (await store.get_workflow(definition.workflow_id)).status == "active"


def test_optional_temporal_import_does_not_break_base_package():
    # The decorators are present in the verification extra; the module itself is
    # importable without them by design.
    assert RolloutRequest(workflow_id="id", actor="operator").canary_wait_seconds == 900
