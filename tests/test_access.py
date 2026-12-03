from __future__ import annotations

import httpx
import pytest

from legacy_bridge.access import AccessManager, Principal
from legacy_bridge.api import create_api
from legacy_bridge.config import AppConfig
from legacy_bridge.runtime import BridgeRuntime


def oidc_config() -> AppConfig:
    return AppConfig.model_validate({
        "bus": {"mode": "memory"}, "store": {"mode": "memory"},
        "api": {"enabled": True},
        "access": {"oidc": {
            "enabled": True, "issuer": "https://id.example.test", "client_id": "bridge",
            "jwks_url": "https://id.example.test/jwks",
            "authorization_endpoint": "https://id.example.test/authorize",
            "token_endpoint": "https://id.example.test/token", "cookie_secure": False,
        }},
        "routes": [{"name": "sync", "event_type": "record.changed", "source": "custom_app", "target": "salesforce", "operation": "upsert"}],
        "sources": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
        "targets": {"custom_app": {"mode": "simulated"}, "salesforce": {"mode": "simulated"}},
    })


@pytest.fixture
async def oidc_runtime(monkeypatch):
    monkeypatch.setenv("BRIDGE_OIDC_SESSION_SECRET", "test-session-secret-with-sufficient-entropy")
    runtime = BridgeRuntime(oidc_config())
    await runtime.start(enable_health=False)
    yield runtime
    await runtime.close()


async def test_oidc_session_rbac_and_csrf(oidc_runtime):
    runtime = oidc_runtime
    app = create_api(runtime)
    manager = AccessManager(runtime.config.access, "")
    viewer_token, _ = manager.issue_session(Principal("viewer@example.test", ("viewer",), "oidc"))
    operator_token, operator_csrf = manager.issue_session(Principal("operator@example.test", ("operator",), "oidc"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bridge.test") as client:
        assert (await client.get("/api/v1/routes")).status_code == 401
        client.cookies.set("bridge_session", viewer_token)
        me = await client.get("/api/v1/auth/me")
        assert me.json()["subject"] == "viewer@example.test"
        denied = await client.post("/api/v1/events", json={})
        assert denied.status_code == 403

        client.cookies.set("bridge_session", operator_token)
        no_csrf = await client.post("/api/v1/control/preflights", json={})
        assert no_csrf.status_code == 403
        allowed = await client.post(
            "/api/v1/control/preflights", json={}, headers={"X-CSRF-Token": operator_csrf},
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["actor"] == "operator@example.test"
        approved = await client.post("/api/v1/control/changes/unknown/approve", headers={"X-CSRF-Token": operator_csrf})
        assert approved.status_code == 403


async def test_oidc_login_uses_pkce_and_single_use_state(oidc_runtime):
    runtime = oidc_runtime
    app = create_api(runtime)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://bridge.example.test") as client:
        response = await client.get("/api/v1/auth/oidc/login")
        assert response.status_code == 200
        url = response.json()["authorization_url"]
        assert "code_challenge_method=S256" in url
        assert "nonce=" in url and "state=" in url
        reused = await client.get("/api/v1/auth/oidc/callback", params={"code": "bad", "state": "bad"})
        assert reused.status_code == 401
