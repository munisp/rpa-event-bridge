from legacy_bridge.models import BridgeEvent, Observation, payload_fingerprint


def test_event_roundtrip_and_canonical_fingerprint():
    event = BridgeEvent(
        event_type="customer.changed", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={"b": 2, "a": 1},
    )
    restored = BridgeEvent.from_bytes(event.to_bytes())
    assert restored == event
    assert payload_fingerprint({"a": 1, "b": 2}) == event.fingerprint


def test_observation_id_is_deterministic():
    observation = Observation(
        system="salesforce", record_id="0031", version="2026-01-01T00:00:00Z",
        event_type="customer.changed", payload={"name": "Example"},
    )
    assert observation.to_event().event_id == observation.to_event().event_id


def test_field_filtering_preserves_event_identity():
    event = BridgeEvent(
        event_type="customer.changed", origin="custom_app", source_record_id="C-1",
        source_version="1", payload={"name": "Example", "secret": "hidden"},
    )
    filtered = event.filtered(["name"])
    assert filtered.event_id == event.event_id
    assert filtered.payload == {"name": "Example"}
