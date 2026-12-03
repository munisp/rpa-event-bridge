from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx


class VendorRobotError(RuntimeError):
    pass


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str) and value:
        value = json.loads(value)
    return dict(value) if isinstance(value, dict) else {}


class UiPathRobotClient:
    """Minimal Orchestrator dispatch client used by an isolated vendor worker."""

    def __init__(
        self, base_url: str, token: str, release_key: str, *,
        folder_id: str = "", robot_id: int | None = None,
        timeout_seconds: float = 300, poll_seconds: float = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        headers = {"Authorization": f"Bearer {token}"}
        if folder_id:
            headers["X-UIPATH-OrganizationUnitId"] = folder_id
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=30, transport=transport,
        )
        self.release_key = release_key
        self.robot_id = robot_id
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds

    async def start(self, job) -> str:
        arguments = {
            "bridge_job_id": job.job_id, "operation": job.operation,
            "event": job.event.model_dump(mode="json"),
            "mapped_record_id": job.mapped_record_id,
        }
        start_info: dict[str, Any] = {
            "ReleaseKey": self.release_key, "InputArguments": json.dumps(arguments),
            "JobsCount": 1, "Strategy": "JobsCount",
        }
        if self.robot_id is not None:
            start_info = {
                "ReleaseKey": self.release_key, "InputArguments": json.dumps(arguments),
                "RobotIds": [self.robot_id], "Strategy": "Specific",
            }
        response = await self.client.post(
            "/odata/Jobs/UiPath.Server.Configuration.OData.StartJobs",
            json={"startInfo": start_info},
        )
        response.raise_for_status()
        values = response.json().get("value", [])
        if not values or "Id" not in values[0]:
            raise VendorRobotError("Orchestrator did not return a job ID")
        return str(values[0]["Id"])

    async def status(self, vendor_job_id: str) -> dict[str, Any]:
        response = await self.client.get(f"/odata/Jobs({vendor_job_id})")
        response.raise_for_status()
        return response.json()

    async def execute(self, job) -> dict[str, Any]:
        vendor_id = await self.start(job)
        elapsed = 0.0
        while elapsed < self.timeout_seconds:
            state = await self.status(vendor_id)
            status = str(state.get("State", ""))
            if status == "Successful":
                output = _json_object(state.get("OutputArguments"))
                if not output.get("target_record_id"):
                    raise VendorRobotError("UiPath output requires target_record_id")
                return {
                    "target_record_id": str(output["target_record_id"]),
                    "target_version": str(output.get("target_version", vendor_id)),
                    "receipt": {"vendor_job_id": vendor_id, "verified": True},
                }
            if status in {"Faulted", "Stopped", "Suspended", "Cancelled"}:
                raise VendorRobotError(str(state.get("Info") or f"UiPath job {status}"))
            await asyncio.sleep(self.poll_seconds)
            elapsed += self.poll_seconds
        raise TimeoutError("UiPath job exceeded the vendor-worker timeout")

    async def close(self) -> None:
        await self.client.aclose()


class AutomationAnywhereRobotClient:
    """Automation 360 deployment client; output fields form the verified bridge receipt."""

    def __init__(
        self, base_url: str, token: str, file_id: str, run_as_user_ids: list[str], *,
        timeout_seconds: float = 300, poll_seconds: float = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers={"X-Authorization": token},
            timeout=30, transport=transport,
        )
        self.file_id = file_id
        self.run_as_user_ids = run_as_user_ids
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds

    async def start(self, job) -> str:
        arguments = json.dumps({
            "bridge_job_id": job.job_id, "operation": job.operation,
            "event": job.event.model_dump(mode="json"),
            "mapped_record_id": job.mapped_record_id,
        })
        response = await self.client.post("/v3/automations/deploy", json={
            "fileId": self.file_id, "runAsUserIds": self.run_as_user_ids,
            "botInput": {"bridgeRequest": {"type": "STRING", "string": arguments}},
        })
        response.raise_for_status()
        body = response.json()
        deployment_id = body.get("deploymentId", body.get("id"))
        if deployment_id is None:
            raise VendorRobotError("Control Room did not return a deployment ID")
        return str(deployment_id)

    async def status(self, deployment_id: str) -> dict[str, Any]:
        response = await self.client.get(f"/v3/activity/execution/{deployment_id}")
        response.raise_for_status()
        return response.json()

    async def execute(self, job) -> dict[str, Any]:
        deployment_id = await self.start(job)
        elapsed = 0.0
        while elapsed < self.timeout_seconds:
            state = await self.status(deployment_id)
            status = str(state.get("status", state.get("deploymentStatus", ""))).lower()
            if status in {"completed", "successful", "success"}:
                output = _json_object(state.get("output", state.get("botOutput")))
                if not output.get("target_record_id"):
                    raise VendorRobotError("Automation Anywhere output requires target_record_id")
                return {
                    "target_record_id": str(output["target_record_id"]),
                    "target_version": str(output.get("target_version", deployment_id)),
                    "receipt": {"deployment_id": deployment_id, "verified": True},
                }
            if status in {"failed", "faulted", "cancelled", "stopped"}:
                raise VendorRobotError(str(state.get("message") or f"Automation Anywhere job {status}"))
            await asyncio.sleep(self.poll_seconds)
            elapsed += self.poll_seconds
        raise TimeoutError("Automation Anywhere deployment exceeded the vendor-worker timeout")

    async def close(self) -> None:
        await self.client.aclose()
