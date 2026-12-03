from __future__ import annotations

import asyncio
import socket

import httpx
import uvicorn

from legacy_bridge.adapters.playwright_browser import PlaywrightSourceAdapter, PlaywrightTargetAdapter
from legacy_bridge.config import (
    BrowserConfig, BrowserStep, OperationConfig, PlaywrightSourceConfig,
    PlaywrightTargetConfig, PollConfig,
)
from legacy_bridge.models import BridgeEvent
from legacy_bridge.synthetic_legacy import create_synthetic_legacy


async def test_synthetic_legacy_real_browser_source_and_verified_target():
    # Allocate an ephemeral local port, then run the disposable application normally over HTTP.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        create_synthetic_legacy(), host="127.0.0.1", port=port,
        log_level="error", access_log=False,
    ))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            if task.done():
                await task
            await asyncio.sleep(0.03)
        assert server.started
        base = f"http://127.0.0.1:{port}"
        source = PlaywrightSourceAdapter(PlaywrightSourceConfig(
            mode="playwright", browser=BrowserConfig(headless=True),
            poll=PollConfig(
                url=f"{base}/records", row_selector="tr.record-row",
                record_id_attribute="data-record-id", version_attribute="data-version",
                fields={"name": ".record-name", "status": ".record-status"},
                event_type="record.changed",
            ),
        ), "custom_app")
        initial = await source.fetch()
        assert [item.record_id for item in initial] == ["C-100", "C-200"]
        assert initial[0].version == "1"

        target = PlaywrightTargetAdapter(PlaywrightTargetConfig(
            mode="playwright", browser=BrowserConfig(headless=True),
            operations={"upsert": OperationConfig(
                steps=[
                    BrowserStep(action="goto", url=f"{base}/edit?id={{{{ event.source_record_id }}}}"),
                    BrowserStep(action="fill", label="Name", value="{{ event.payload.name }}"),
                    BrowserStep(action="select_option", label="Status", value="{{ event.payload.status }}"),
                    BrowserStep(action="click", role="button", name="Save"),
                ],
                verify=[BrowserStep(
                    action="assert_text", selector="#confirmation",
                    value="Saved {{ event.source_record_id }}",
                )],
            )},
        ), "salesforce")
        result = await target.apply("upsert", BridgeEvent(
            event_type="record.changed", origin="custom_app", source_record_id="C-100",
            source_version="1", payload={"name": "Ada Updated", "status": "active"},
        ))
        assert result.target_record_id == "C-100"
        assert result.receipt["verified"] is True

        async with httpx.AsyncClient(base_url=base) as client:
            records = (await client.get("/records.json")).json()["records"]
        changed = next(item for item in records if item["id"] == "C-100")
        assert changed == {"id": "C-100", "name": "Ada Updated", "status": "active", "version": 2}
        refreshed = await source.fetch()
        assert refreshed[0].version == "2"
        assert refreshed[0].payload == {"name": "Ada Updated", "status": "active"}
    finally:
        server.should_exit = True
        await asyncio.gather(task, return_exceptions=True)
