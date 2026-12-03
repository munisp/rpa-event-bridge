"""Run one isolated UiPath or Automation Anywhere dispatch worker.

All credentials come from the environment. The vendor bot must verify its own write and
return target_record_id plus target_version before the bridge job is completed.
"""
from __future__ import annotations

import asyncio
import os

from legacy_bridge.models import RPAJob
from legacy_bridge.robot_clients import AutomationAnywhereRobotClient, UiPathRobotClient
from legacy_bridge.sdk import AsyncLegacyBridgeClient


def required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def vendor_client():
    if os.environ.get("VENDOR") == "uipath":
        return UiPathRobotClient(
            required("UIPATH_ORCHESTRATOR_URL"), required("UIPATH_ACCESS_TOKEN"),
            required("UIPATH_RELEASE_KEY"), folder_id=os.environ.get("UIPATH_FOLDER_ID", ""),
            robot_id=int(os.environ["UIPATH_ROBOT_ID"]) if os.environ.get("UIPATH_ROBOT_ID") else None,
        )
    return AutomationAnywhereRobotClient(
        required("AA_CONTROL_ROOM_URL"), required("AA_ACCESS_TOKEN"), required("AA_FILE_ID"),
        required("AA_RUN_AS_USER_IDS").split(","),
    )


async def run() -> None:
    bridge = AsyncLegacyBridgeClient(required("BRIDGE_URL"), api_key=required("BRIDGE_API_KEY"))
    vendor = vendor_client()
    try:
        while True:
            claimed = await bridge.claim_robot_job(
                required("ROBOT_ID"), required("TARGET_SYSTEM"), lease_seconds=300,
            )
            if not claimed.get("job"):
                await asyncio.sleep(2)
                continue
            job = RPAJob.model_validate(claimed["job"])
            try:
                result = await vendor.execute(job)
                await bridge.complete_robot_job(job.job_id, job.robot_id or required("ROBOT_ID"), "successful", **result)
            except Exception as exc:
                await bridge.complete_robot_job(
                    job.job_id, job.robot_id or required("ROBOT_ID"), "retry",
                    error=f"{type(exc).__name__}: {exc}"[:4000],
                )
    finally:
        await vendor.close()
        await bridge.close()


if __name__ == "__main__":
    asyncio.run(run())
