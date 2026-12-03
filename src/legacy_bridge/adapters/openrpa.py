from __future__ import annotations

import asyncio
import time
import uuid

from ..config import OpenRPATargetConfig
from ..models import ApplyResult, BridgeEvent, RPAJob, SystemName
from ..observability import RPA_JOBS
from ..store import StateStore
from ..telemetry import increment, trace_attributes, traced_async
from .base import PermanentAdapterError, TargetAdapter


class OpenRPATargetAdapter(TargetAdapter):
    """Dispatch UI work to OpenRPA without losing durable bridge semantics.

    Robots claim jobs through the public API. This adapter waits for the robot's
    verified completion, while the existing sync engine retains retry and DLQ control.
    """

    def __init__(self, config: OpenRPATargetConfig, system: SystemName, store: StateStore):
        self.config = config
        self.system = system
        self.store = store

    @staticmethod
    def job_id(event: BridgeEvent, operation: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"openrpa:{event.event_id}:{operation}"))

    @traced_async("openrpa.job.wait", "openrpa-adapter")
    async def apply(
        self, operation: str, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult:
        job_id = self.job_id(event, operation)
        trace_attributes(bridge_event_id=event.event_id, openrpa_job_id=job_id, openrpa_operation=operation)
        await self.store.enqueue_rpa_job(RPAJob(
            job_id=job_id,
            event=event,
            target_system=self.system,
            operation=operation,
            adapter=getattr(self.config, "mode", "openrpa"),
            mapped_record_id=mapped_record_id,
        ))
        deadline = time.monotonic() + self.config.job_timeout_seconds
        while time.monotonic() < deadline:
            job = await self.store.get_rpa_job(job_id)
            if job is None:
                raise RuntimeError("Durable OpenRPA job disappeared")
            if job.status == "successful":
                try:
                    result = ApplyResult(
                        target_record_id=str(job.result["target_record_id"]),
                        target_version=str(job.result["target_version"]),
                        receipt={**dict(job.result.get("receipt", {})), "robot_id": job.robot_id, "job_id": job_id},
                    )
                except KeyError as exc:
                    RPA_JOBS.labels(self.system, "invalid_result").inc()
                    increment("legacy_bridge_openrpa_jobs_total", {"target": self.system, "result": "invalid_result"})
                    raise PermanentAdapterError("OpenRPA success result is missing target identifiers") from exc
                RPA_JOBS.labels(self.system, "successful").inc()
                increment("legacy_bridge_openrpa_jobs_total", {"target": self.system, "result": "successful"})
                return result
            if job.status == "failed":
                RPA_JOBS.labels(self.system, "failed").inc()
                increment("legacy_bridge_openrpa_jobs_total", {"target": self.system, "result": "failed"})
                raise PermanentAdapterError(job.error or "OpenRPA reported a permanent automation failure")
            if job.status == "retry":
                RPA_JOBS.labels(self.system, "retry").inc()
                increment("legacy_bridge_openrpa_jobs_total", {"target": self.system, "result": "retry"})
                raise RuntimeError(job.error or "OpenRPA requested a retry")
            await asyncio.sleep(self.config.poll_interval_seconds)
        RPA_JOBS.labels(self.system, "timeout").inc()
        increment("legacy_bridge_openrpa_jobs_total", {"target": self.system, "result": "timeout"})
        raise TimeoutError(f"OpenRPA job {job_id} did not complete within {self.config.job_timeout_seconds} seconds")
