from legacy_bridge import LegacyBridgeClient

with LegacyBridgeClient("https://gateway.example.com", "replace-with-api-key") as client:
    result = client.publish_event(
        source="custom_app",
        event_type="customer.changed",
        record_id="CUST-1001",
        version="2026-12-03T12:00:00Z",
        payload={"name": "Example Ltd", "status": "qualified", "email": "ops@example.test"},
        idempotency_key="customer-CUST-1001-version-2026-12-03T12:00:00Z",
    )
    print(result)
    print(client.event_status(result["event_id"]))  # Includes authoritative lifecycle history.
    print(client.event_counts(
        platform="salesforce", event_type="customer.changed", transition="completed",
    ))
    print(client.platform_circuit("salesforce"))
