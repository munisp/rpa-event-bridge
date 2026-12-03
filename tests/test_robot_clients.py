from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from legacy_bridge.models import BridgeEvent
from legacy_bridge.robot_clients import AutomationAnywhereRobotClient, UiPathRobotClient, VendorRobotError


def robot_job():
    return SimpleNamespace(
        job_id="bridge-job-1", operation="upsert", mapped_record_id=None,
        event=BridgeEvent(
            event_id="event-1", event_type="record.changed", origin="custom_app",
            source_record_id="C-1", source_version="1", payload={"name": "Ada"},
        ),
    )


async def test_uipath_dispatch_and_verified_output():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"value": [{"Id": 42}]})
        return httpx.Response(200, json={
            "State": "Successful", "OutputArguments": json.dumps({
                "target_record_id": "SF-42", "target_version": "2",
            }),
        })

    client = UiPathRobotClient(
        "https://cloud.uipath.test/org/tenant/orchestrator_", "token", "release",
        folder_id="9", poll_seconds=0, transport=httpx.MockTransport(handler),
    )
    async with client.client:
        result = await client.execute(robot_job())
    assert result["target_record_id"] == "SF-42"
    start = json.loads(requests[0].content)["startInfo"]
    assert start["ReleaseKey"] == "release"
    assert json.loads(start["InputArguments"])["event"]["source_record_id"] == "C-1"
    assert requests[0].headers["X-UIPATH-OrganizationUnitId"] == "9"
    assert requests[1].url.path.endswith("/odata/Jobs(42)")


async def test_automation_anywhere_dispatch_and_failure():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"deploymentId": "deploy-1"})
        return httpx.Response(200, json={
            "status": "completed", "output": {"target_record_id": "AA-1"},
        })

    client = AutomationAnywhereRobotClient(
        "https://control-room.test", "token", "file-1", ["runner-1"],
        poll_seconds=0, transport=httpx.MockTransport(handler),
    )
    async with client.client:
        result = await client.execute(robot_job())
    assert result["target_record_id"] == "AA-1"
    assert requests[0].headers["X-Authorization"] == "token"
    assert json.loads(requests[0].content)["runAsUserIds"] == ["runner-1"]

    async def failed_execute():
        failing = AutomationAnywhereRobotClient(
            "https://control-room.test", "token", "file-1", ["runner-1"],
            poll_seconds=0, transport=httpx.MockTransport(lambda request: httpx.Response(
                200, json={"deploymentId": "d"} if request.method == "POST" else {
                    "status": "failed", "message": "mainframe rejected transaction",
                },
            )),
        )
        async with failing.client:
            await failing.execute(robot_job())

    with pytest.raises(VendorRobotError, match="mainframe"):
        await failed_execute()
