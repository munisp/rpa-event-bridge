"""Optional durable orchestration for human-governed rollouts.

Temporal is deliberately outside the event hot path. JetStream, the state store,
and idempotent adapters remain authoritative for delivery and accounting.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

try:  # The base installation remains usable without Temporal.
    from temporalio import activity, workflow
    from temporalio.client import Client
    from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
    from temporalio.worker import Worker
except ImportError:  # pragma: no cover - exercised by installations without the extra
    activity = workflow = Client = Worker = None
    RetryPolicy = WorkflowIDReusePolicy = None


class RolloutRequest(BaseModel):
    workflow_id: str
    actor: str = Field(min_length=1, max_length=200)
    canary_wait_seconds: int = Field(default=900, ge=0, le=604800)
    approval_timeout_seconds: int = Field(default=604800, ge=1, le=2592000)


class RolloutStatus(BaseModel):
    execution_id: str
    workflow_id: str
    status: str
    detail: str = ""


if workflow is not None:
    # Typed request models import general-purpose libraries that Temporal's
    # deterministic sandbox cannot proxy. This workflow itself uses only
    # Temporal timers/signals/activities and is safe to run unsandboxed.
    @workflow.defn(sandboxed=False)
    class GovernedRolloutWorkflow:
        """Wait for a human approval signal, then run canary and activation."""

        def __init__(self) -> None:
            self.approval_actor = ""

        @workflow.signal
        def approve(self, actor: str) -> None:
            self.approval_actor = actor

        @workflow.run
        async def run(self, request: RolloutRequest) -> str:
            options = {
                "start_to_close_timeout": timedelta(seconds=30),
                "retry_policy": RetryPolicy(maximum_attempts=5),
            }
            await workflow.execute_activity(
                "assert_rollout_validated", args=[request.workflow_id], **options,
            )
            try:
                await workflow.wait_condition(
                    lambda: bool(self.approval_actor),
                    timeout=timedelta(seconds=request.approval_timeout_seconds),
                )
            except asyncio.TimeoutError:
                return "approval_timed_out"
            await workflow.execute_activity(
                "promote_rollout_canary", args=[request.workflow_id, self.approval_actor], **options,
            )
            if request.canary_wait_seconds:
                await workflow.sleep(timedelta(seconds=request.canary_wait_seconds))
            await workflow.execute_activity(
                "activate_governed_rollout", args=[request.workflow_id, self.approval_actor], **options,
            )
            return "active"
else:
    class GovernedRolloutWorkflow:  # pragma: no cover
        pass


class TemporalOrchestrator:
    """Thin client adapter; no credentials or event payloads enter Temporal."""

    def __init__(self, config: Any):
        if Client is None:
            raise RuntimeError("Install legacy-event-bridge[temporal] to enable Temporal")
        self.config = config
        self.client: Any = None

    async def start(self) -> None:
        from temporalio.contrib.pydantic import pydantic_data_converter
        self.client = await Client.connect(
            self.config.address, namespace=self.config.namespace,
            data_converter=pydantic_data_converter,
        )

    def _require_client(self) -> Any:
        if self.client is None:
            raise RuntimeError("Temporal orchestrator is not connected")
        return self.client

    @staticmethod
    def execution_id(workflow_id: str) -> str:
        # Temporal IDs are deterministic, so a repeated start is idempotent.
        return f"bridge-rollout-{workflow_id}"

    async def start_rollout(self, request: RolloutRequest) -> RolloutStatus:
        client = self._require_client()
        execution_id = self.execution_id(request.workflow_id)
        try:
            handle = await client.start_workflow(
                GovernedRolloutWorkflow.run, request,
                id=execution_id, task_queue=self.config.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except Exception as exc:
            if type(exc).__name__ != "WorkflowExecutionAlreadyStartedError":
                raise
            handle = client.get_workflow_handle(execution_id)
        description = await handle.describe()
        return RolloutStatus(
            execution_id=execution_id, workflow_id=request.workflow_id,
            status=str(description.status.name).lower(), detail="Awaiting or applying governed rollout",
        )

    async def signal_approval(self, workflow_id: str, actor: str) -> None:
        if self.client is None:
            return
        handle = self.client.get_workflow_handle(self.execution_id(workflow_id))
        try:
            await handle.signal(GovernedRolloutWorkflow.approve, actor)
        except Exception as exc:
            # A direct approval remains valid even if no rollout is waiting.
            if type(exc).__name__ not in {"WorkflowNotFoundError", "NotFoundError"}:
                raise

    async def rollout_status(self, workflow_id: str) -> RolloutStatus:
        client = self._require_client()
        execution_id = self.execution_id(workflow_id)
        handle = client.get_workflow_handle(execution_id)
        description = await handle.describe()
        return RolloutStatus(
            execution_id=execution_id, workflow_id=workflow_id,
            status=str(description.status.name).lower(),
        )

    async def close(self) -> None:
        self.client = None


def _activity_definition(name: str):
    if activity is None:
        return lambda function: function
    return activity.defn(name=name)


class TemporalActivities:
    """Activities mutate only the existing governed workflow store."""

    def __init__(self, store: Any):
        self.store = store

    def definitions(self) -> list[Any]:
        if activity is None:
            raise RuntimeError("Temporal is not installed")
        return [self.assert_validated, self.promote_canary, self.activate]

    @_activity_definition("assert_rollout_validated")
    async def assert_validated(self, workflow_id: str) -> None:
        definition = await self.store.get_workflow(workflow_id)
        if definition is None:
            raise ValueError("Unknown workflow")
        if definition.status not in {"validated", "approved"}:
            raise ValueError("Rollout requires a replay-validated workflow")

    @_activity_definition("promote_rollout_canary")
    async def promote_canary(self, workflow_id: str, actor: str) -> None:
        definition = await self.store.get_workflow(workflow_id)
        if definition is not None and definition.status == "approved":
            await self.store.transition_workflow(workflow_id, "canary", actor)

    @_activity_definition("activate_governed_rollout")
    async def activate(self, workflow_id: str, actor: str) -> None:
        definition = await self.store.get_workflow(workflow_id)
        if definition is not None and definition.status in {"approved", "canary"}:
            await self.store.transition_workflow(workflow_id, "active", actor)


async def run_temporal_worker(config: Any, store: Any, stop: asyncio.Event) -> None:
    """Run the separately deployable Temporal worker until stopped."""
    if Worker is None:
        raise RuntimeError("Install legacy-event-bridge[temporal] to run the worker")
    await store.start()
    orchestrator = TemporalOrchestrator(config)
    await orchestrator.start()
    activities = TemporalActivities(store)
    worker = Worker(
        orchestrator.client, task_queue=config.task_queue,
        workflows=[GovernedRolloutWorkflow], activities=activities.definitions(),
    )
    task = asyncio.create_task(worker.run())
    try:
        await stop.wait()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await store.close()
