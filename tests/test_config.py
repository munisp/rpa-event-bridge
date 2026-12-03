from __future__ import annotations

import pytest
from pydantic import ValidationError

from legacy_bridge.config import AppConfig, load_config


def minimal_config():
    return {
        "bus": {"mode": "memory"},
        "store": {"mode": "memory"},
        "routes": [{
            "name": "custom_to_salesforce", "event_type": "record.changed",
            "source": "custom_app", "target": "salesforce", "operation": "upsert",
        }],
        "sources": {
            "custom_app": {"mode": "simulated"},
            "salesforce": {"mode": "simulated"},
        },
        "targets": {
            "custom_app": {"mode": "simulated"},
            "salesforce": {"mode": "simulated"},
        },
    }


def test_minimal_bidirectional_config_is_valid():
    config = AppConfig.model_validate(minimal_config())
    assert config.routes[0].name == "custom_to_salesforce"


def test_duplicate_routes_are_rejected():
    raw = minimal_config()
    raw["routes"].append(dict(raw["routes"][0]))
    with pytest.raises(ValidationError, match="unique"):
        AppConfig.model_validate(raw)


def test_missing_route_adapter_is_rejected():
    raw = minimal_config()
    del raw["targets"]["salesforce"]
    with pytest.raises(ValidationError, match="Missing target adapter"):
        AppConfig.model_validate(raw)


def test_yaml_environment_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIDGE_TEST_DSN", "postgresql://example/bridge")
    raw = minimal_config()
    raw["store"] = {"mode": "postgres", "dsn": "${BRIDGE_TEST_DSN}"}
    import yaml
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert load_config(path).store.dsn == "postgresql://example/bridge"


def test_missing_environment_variable_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.delenv("BRIDGE_MISSING", raising=False)
    raw = minimal_config()
    raw["store"] = {"mode": "postgres", "dsn": "${BRIDGE_MISSING}"}
    import yaml
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="BRIDGE_MISSING"):
        load_config(path)


def test_document_trigger_requires_result_route():
    raw = minimal_config()
    raw["documents"] = {
        "enabled": True,
        "triggers": [{"source": "custom_app", "event_type": "document.uploaded"}],
    }
    with pytest.raises(ValidationError, match="Missing result route"):
        AppConfig.model_validate(raw)


def test_synthetic_route_must_exist():
    raw = minimal_config()
    raw["availability"] = {"synthetic_routes": ["missing"]}
    with pytest.raises(ValidationError, match="Unknown synthetic routes"):
        AppConfig.model_validate(raw)


def test_openrpa_target_requires_public_api():
    raw = minimal_config()
    raw["targets"]["salesforce"] = {"mode": "openrpa"}
    with pytest.raises(ValidationError, match="OpenRPA targets require api.enabled"):
        AppConfig.model_validate(raw)


def test_openrpa_target_and_telemetry_config_are_valid():
    raw = minimal_config()
    raw["api"] = {"enabled": True}
    raw["targets"]["salesforce"] = {
        "mode": "openrpa", "poll_interval_seconds": 0.1,
        "job_timeout_seconds": 30, "lease_seconds": 60,
    }
    raw["telemetry"] = {
        "enabled": True, "otlp_endpoint": "http://collector:4318",
        "sample_ratio": 0.25, "export_logs": True,
    }
    config = AppConfig.model_validate(raw)
    assert config.targets["salesforce"].lease_seconds == 60
    assert config.telemetry.sample_ratio == 0.25


def test_dynamic_platform_registry_supports_additional_legacy_systems():
    raw = minimal_config()
    raw["platforms"] = {
        "legacy_erp": {
            "display_name": "Legacy ERP", "owner": "erp-operations",
            "worker_pool": "erp-workers", "max_concurrency": 2,
            "circuit_breaker": {"failure_threshold": 3, "recovery_timeout_seconds": 30},
        },
    }
    raw["sources"]["legacy_erp"] = {"mode": "simulated", "poll_event_type": "invoice.changed"}
    raw["targets"]["legacy_erp"] = {"mode": "simulated"}
    raw["routes"].append({
        "name": "custom_invoice_to_erp", "event_type": "invoice.changed",
        "source": "custom_app", "target": "legacy_erp", "operation": "upsert_invoice",
    })
    config = AppConfig.model_validate(raw)
    assert set(config.platforms) == {"custom_app", "salesforce", "legacy_erp"}
    assert config.platforms["legacy_erp"].worker_pool == "erp-workers"
    assert config.platforms["legacy_erp"].circuit_breaker.failure_threshold == 3
    assert config.routes[-1].target == "legacy_erp"


def test_invalid_platform_identifier_and_disabled_route_are_rejected():
    raw = minimal_config()
    raw["sources"]["Legacy ERP"] = {"mode": "simulated"}
    with pytest.raises(ValidationError):
        AppConfig.model_validate(raw)

    raw = minimal_config()
    raw["platforms"] = {"salesforce": {"enabled": False}}
    with pytest.raises(ValidationError, match="disabled platforms"):
        AppConfig.model_validate(raw)
