from __future__ import annotations

import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from legacy_bridge.config import AppConfig, StoreConfig
from legacy_bridge.control_models import LiveEvent
from legacy_bridge.control_plane import ControlPlaneService
from legacy_bridge.control_store import PostgresControlStore
from legacy_bridge.models import BridgeEvent
from legacy_bridge.store import PostgresStateStore

DSN = os.environ.get("BRIDGE_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not DSN, reason="Set BRIDGE_TEST_DATABASE_URL to run live PostgreSQL integration tests")
async def test_migrations_and_postgres_control_store_round_trip(tmp_path):
    config = StoreConfig(mode="postgres", dsn=DSN)
    state = PostgresStateStore(config)
    control = PostgresControlStore(config)
    await state.start()
    try:
        # Applying the complete migration chain twice proves idempotent upgrades.
        await state.migrate()
        await state.migrate()
    finally:
        await state.close()

    suffix = uuid.uuid4().hex
    record_id = f"task-{suffix}"
    await control.start()
    try:
        await control.put("human_task", record_id, {"task_id": record_id, "status": "open"}, insert_only=True)
        with pytest.raises(ValueError, match="already exists"):
            await control.put("human_task", record_id, {"task_id": record_id}, insert_only=True)
        await control.put("human_task", record_id, {"task_id": record_id, "status": "resolved"})
        assert (await control.get("human_task", record_id))["status"] == "resolved"
        assert any(item["task_id"] == record_id for item in await control.list("human_task"))

        first = await control.append_event(LiveEvent(event_type="event.applied", reference_id=record_id))
        second = await control.append_event(LiveEvent(event_type="event.retry", reference_id=record_id))
        assert second.sequence > first.sequence > 0
        events = await control.events(after=first.sequence)
        assert any(item.sequence == second.sequence and item.reference_id == record_id for item in events)
        await control.delete("human_task", record_id)
        assert await control.get("human_task", record_id) is None

        optimistic_id = f"revision-probe-{suffix}"
        await control.put("revision_probe", optimistic_id, {"probe_id": optimistic_id, "revision": 0}, insert_only=True)
        await control.put(
            "revision_probe", optimistic_id, {"probe_id": optimistic_id, "revision": 1}, expected_revision=0,
        )
        with pytest.raises(ValueError, match="revision conflict"):
            await control.put(
                "revision_probe", optimistic_id, {"probe_id": optimistic_id, "revision": 1}, expected_revision=0,
            )
        assert (await control.get("revision_probe", optimistic_id))["revision"] == 1

        # Exercise document policy/job serialization and active-version resolution
        # through the real PostgreSQL store, not only the in-memory test double.
        runtime = SimpleNamespace(
            config=AppConfig.model_validate({
                "bus": {"mode": "memory"},
                "actions": {"enabled": True},
                "documents": {"repository_dir": str(tmp_path / "documents")},
                "routes": [{
                    "name": "documents", "event_type": "document.analyzed", "source": "custom_app",
                    "target": "salesforce", "operation": "upsert",
                }],
                "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
                "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
            }),
            store=SimpleNamespace(audit=AsyncMock()),
        )
        service = ControlPlaneService(runtime, control)
        schema = await service.save_document_schema(
            "developer", schema_id=f"schema-{suffix}", name="Invoice", document_type=f"invoice-{suffix}",
            fields=[{"name": "total", "aliases": ["Amount Due"], "data_type": "number", "required": True}],
        )
        await service.activate_document_schema(schema.schema_id, "approver")
        profile = await service.save_document_profile(
            "developer", profile_id=f"profile-{suffix}", client_id=f"client-{suffix}",
            document_type=schema.document_type, aliases={"total": ["Balance payable"]},
        )
        await service.activate_document_profile(profile.profile_id, "approver")
        event = BridgeEvent(
            event_id=f"document-event-{suffix}", event_type="document.uploaded", origin="custom_app",
            source_record_id=record_id, source_version="1",
            payload={
                "schema_id": schema.schema_id, "profile_id": profile.profile_id,
                "client_id": profile.client_id, "document_type": schema.document_type,
            },
        )
        resolved_schema, resolved_profile = await service.resolve_document_policy(event)
        assert resolved_schema.version == 1 and resolved_schema.status == "active"
        assert resolved_profile.version == 1 and resolved_profile.status == "active"
        job = await service.begin_document_job(
            event, document_id=f"document-{suffix}", client_id=profile.client_id,
            document_type=schema.document_type, schema=resolved_schema, profile=resolved_profile,
        )
        completed = await service.update_document_job(event.event_id, "completed", result_event_id=f"result-{suffix}")
        assert completed.status == "completed" and completed.completed_at is not None
        assert any(item.job_id == job.job_id for item in await service.list_document_jobs())

        # The dispatcher intentionally scans the shared queue. Remove runs left by
        # earlier invocations of this integration test so only this probe can be leased.
        for stale_run in await control.list("action_run", limit=10000):
            await control.delete("action_run", stale_run["run_id"])

        rule = await service.save_action_rule("developer", **{
            "rule_id": f"postgres-actions-{suffix}", "name": "PostgreSQL action lease",
            "event_patterns": [f"document.approved.{suffix}"], "payload_allowlist": ["client_id"],
            "steps": [{"step_id": "notify", "name": "Notify", "kind": "webhook",
                       "destination": "https://actions.example.test/hook"}],
        })
        await service.activate_action_rule(rule.rule_id, "approver")
        action_event = BridgeEvent(
            event_id=f"action-event-{suffix}", event_type=f"document.approved.{suffix}", origin="custom_app",
            source_record_id=record_id, source_version="2", payload={"client_id": profile.client_id},
        )
        action_run = (await service.enqueue_actions(service._bridge_context(action_event)))[0]
        service._execute_action_run = AsyncMock()
        first_pass, second_pass = await asyncio.gather(service.dispatch_actions(), service.dispatch_actions())
        assert len(first_pass) + len(second_pass) == 1
        assert service._execute_action_run.await_count == 1
        leased = await service.get_action_run(action_run.run_id)
        assert leased.status == "running" and leased.lease_owner
        assert await service.dispatch_actions() == []  # A live lease cannot be claimed by another worker.
    finally:
        await control.close()
