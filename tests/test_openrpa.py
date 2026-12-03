from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from legacy_bridge.adapters.base import PermanentAdapterError
from legacy_bridge.adapters.openrpa import OpenRPATargetAdapter
from legacy_bridge.config import OpenRPATargetConfig
from legacy_bridge.models import BridgeEvent, RPAJob, utc_now
from legacy_bridge.store import InMemoryStateStore


def event() -> BridgeEvent:
    return BridgeEvent(
        event_id="event-openrpa", event_type="record.changed", origin="custom_app",
        source_record_id="C-1", source_version="4", payload={"name": "Ada"},
    )


def adapter(store: InMemoryStateStore, timeout: float = 1.0) -> OpenRPATargetAdapter:
    return OpenRPATargetAdapter(
        OpenRPATargetConfig(
            mode="openrpa", poll_interval_seconds=0.001, job_timeout_seconds=timeout,
        ),
        "salesforce",
        store,
    )


async def robot_completes(store: InMemoryStateStore, status: str) -> None:
    while True:
        jobs = list(store.rpa_jobs.values())
        if jobs:
            job = jobs[0]
            claimed = await store.claim_rpa_job("robot-a", "salesforce", 30)
            assert claimed is not None
            result = {
                "target_record_id": "SF-1", "target_version": "5",
                "receipt": {"screen": "customer-detail"},
            } if status == "successful" else {}
            await store.complete_rpa_job(
                job.job_id, "robot-a", status, result,
                "" if status == "successful" else f"robot reported {status}",
            )
            return
        await asyncio.sleep(0.001)


async def test_adapter_waits_for_verified_robot_success():
    store = InMemoryStateStore()
    target = adapter(store)
    robot = asyncio.create_task(robot_completes(store, "successful"))
    result = await target.apply("upsert", event(), "SF-existing")
    await robot
    assert result.target_record_id == "SF-1"
    assert result.target_version == "5"
    assert result.receipt["screen"] == "customer-detail"
    assert result.receipt["robot_id"] == "robot-a"
    job = await store.get_rpa_job(target.job_id(event(), "upsert"))
    assert job.status == "successful"
    assert job.mapped_record_id == "SF-existing"
    assert job.attempts == 1


@pytest.mark.parametrize("status,error_type", [
    ("failed", PermanentAdapterError),
    ("retry", RuntimeError),
])
async def test_adapter_preserves_permanent_and_transient_failure_semantics(status, error_type):
    store = InMemoryStateStore()
    target = adapter(store)
    robot = asyncio.create_task(robot_completes(store, status))
    with pytest.raises(error_type, match=status):
        await target.apply("upsert", event())
    await robot


async def test_adapter_times_out_without_inventing_a_ui_receipt():
    store = InMemoryStateStore()
    with pytest.raises(TimeoutError, match="did not complete"):
        await adapter(store, timeout=0.01).apply("upsert", event())
    job = next(iter(store.rpa_jobs.values()))
    assert job.status == "queued"


async def test_expired_processing_lease_can_be_claimed_by_another_robot():
    store = InMemoryStateStore()
    await store.enqueue_rpa_job(RPAJob(
        job_id="leased-job", event=event(), target_system="salesforce", operation="upsert",
    ))
    first = await store.claim_rpa_job("robot-a", "salesforce", 30)
    assert first.attempts == 1
    store.rpa_jobs["leased-job"].lease_until = utc_now() - timedelta(seconds=1)
    second = await store.claim_rpa_job("robot-b", "salesforce", 60)
    assert second.robot_id == "robot-b"
    assert second.attempts == 2
    with pytest.raises(ValueError, match="not owned"):
        await store.complete_rpa_job("leased-job", "robot-a", "failed", {}, "stale robot")
    completed = await store.complete_rpa_job(
        "leased-job", "robot-b", "successful",
        {"target_record_id": "SF-1", "target_version": "5"},
    )
    assert completed.status == "successful"


async def test_success_without_target_identifiers_is_a_permanent_invalid_result():
    store = InMemoryStateStore()
    target = adapter(store)
    job_id = target.job_id(event(), "upsert")
    await store.enqueue_rpa_job(RPAJob(
        job_id=job_id, event=event(), target_system="salesforce", operation="upsert",
        status="successful", result={},
    ))
    with pytest.raises(PermanentAdapterError, match="missing target identifiers"):
        await target.apply("upsert", event())


async def test_job_id_is_deterministic_and_operation_scoped():
    first = OpenRPATargetAdapter.job_id(event(), "upsert")
    assert first == OpenRPATargetAdapter.job_id(event(), "upsert")
    assert first != OpenRPATargetAdapter.job_id(event(), "update")
