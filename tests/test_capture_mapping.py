from __future__ import annotations

import json
from pathlib import Path

import pytest

from legacy_bridge.adapters.capture import CDCSourceAdapter, DatabasePollSourceAdapter, FileSourceAdapter
from legacy_bridge.adapters.robot import ExternalRobotTargetAdapter
from legacy_bridge.config import AppConfig
from legacy_bridge.control_models import FieldMapping
from legacy_bridge.mapping import mapped_event, transform_payload
from legacy_bridge.models import BridgeEvent
from legacy_bridge.runtime import build_adapters


def test_declarative_mapping_preserves_envelope_and_rejects_bad_values():
    event = BridgeEvent(
        event_id="mapped-1", event_type="record.changed", origin="custom_app",
        source_record_id="C-1", source_version="4", payload={"name": "  Ada ", "region": "ng"},
    )
    mapped = mapped_event(event, [
        FieldMapping(source="name", target="customer_name", transform="trim", required=True),
        FieldMapping(source="region", target="region_code", transform="lookup", lookup={"ng": "NG"}),
        FieldMapping(source="ignored", target="source", transform="constant", constant="legacy"),
    ])
    assert mapped.event_id == event.event_id
    assert mapped.payload == {"customer_name": "Ada", "region_code": "NG", "source": "legacy"}
    with pytest.raises(RuntimeError, match="required"):
        transform_payload({}, [FieldMapping(source="name", target="name", required=True)])


async def test_file_drop_is_batched_and_moves_only_after_every_ack(tmp_path):
    source = FileSourceAdapter(__import__("legacy_bridge.config", fromlist=["FileSourceConfig"]).FileSourceConfig(
        mode="file", input_dir=str(tmp_path / "input"), processed_dir=str(tmp_path / "done"), limit=2,
    ))
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    drop = input_dir / "records.json"
    drop.write_text(json.dumps([
        {"record_id": f"C-{index}", "version": "1", "payload": {"index": index}}
        for index in range(3)
    ]))
    first = await source.fetch()
    assert len(first) == 2 and drop.exists()
    for item in first:
        await source.acknowledge(item)
    assert drop.exists()
    second = await source.fetch()
    assert len(second) == 1
    for item in second:
        await source.acknowledge(item)
    assert not drop.exists()
    assert len(list((tmp_path / "done").glob("*.json"))) == 1
    assert await source.fetch() == []


async def test_capture_dispatch_and_safe_database_identifiers(tmp_path):
    with pytest.raises(ValueError, match="Unsafe SQL"):
        DatabasePollSourceAdapter(__import__("legacy_bridge.config", fromlist=["DatabasePollSourceConfig"]).DatabasePollSourceConfig(
            mode="database", table="customers; DROP TABLE customers",
        ))
    config = AppConfig.model_validate({
        "bus": {"mode": "memory"}, "store": {"mode": "memory"}, "api": {"enabled": True},
        "routes": [{"name": "files_to_robot", "event_type": "record.changed", "source": "custom_app", "target": "salesforce", "operation": "upsert"}],
        "sources": {"custom_app": {"mode": "cdc"}},
        "targets": {"salesforce": {"mode": "mainframe", "terminal_type": "tn3270"}},
    })
    sources, targets = build_adapters(config, store=__import__("legacy_bridge.store", fromlist=["InMemoryStateStore"]).InMemoryStateStore())
    assert isinstance(sources["custom_app"], CDCSourceAdapter)
    assert isinstance(targets["salesforce"], ExternalRobotTargetAdapter)
    assert await sources["custom_app"].fetch() == []
