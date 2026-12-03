from __future__ import annotations

import os
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx

from .control_models import PreflightCheck, PreflightReport


class PreflightService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.config = runtime.config

    @staticmethod
    def _check(component: str, passed: bool, detail: str, remediation: str = "", *, platform: str = "", warning: bool = False, started: float | None = None) -> PreflightCheck:
        return PreflightCheck(
            component=component, platform=platform,
            status="passed" if passed else ("warning" if warning else "failed"),
            detail=detail, remediation=remediation,
            duration_ms=int((time.monotonic() - started) * 1000) if started is not None else 0,
        )

    def _secret_references(self, value: Any) -> list[str]:
        found: list[str] = []
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith("_env") and isinstance(item, str) and item:
                    found.append(item)
                else:
                    found.extend(self._secret_references(item))
        elif isinstance(value, list):
            for item in value:
                found.extend(self._secret_references(item))
        return sorted(set(found))

    async def run(self, platforms: list[str], online: bool, actor: str) -> PreflightReport:
        selected = platforms or sorted(self.config.platforms)
        unknown = set(selected) - set(self.config.platforms)
        if unknown:
            raise ValueError(f"Unknown platforms: {sorted(unknown)}")
        checks: list[PreflightCheck] = []
        for name in selected:
            platform = self.config.platforms[name]
            checks.append(self._check(
                "platform.enabled", platform.enabled, f"{name} is {'enabled' if platform.enabled else 'disabled'}",
                platform=name,
            ))
            source = self.config.sources.get(name)
            target = self.config.targets.get(name)
            checks.append(self._check(
                "connector.registration", source is not None or target is not None,
                f"source={getattr(source, 'mode', 'none')} target={getattr(target, 'mode', 'none')}",
                "Register a source or target connector.", platform=name,
            ))
            authentication = getattr(getattr(source, "browser", None), "authentication", None) or getattr(getattr(target, "browser", None), "authentication", None)
            if authentication is not None:
                checks.append(self._check(
                    "authentication.contract", bool(authentication.login_steps and authentication.authenticated_selector),
                    "Authenticated probe and governed login steps are configured", platform=name,
                ))
            if online:
                for url in self._platform_urls(source, target):
                    checks.append(await self._online(name, url))
        active_configuration: dict[str, Any] = {
            "sources": {name: value.model_dump(mode="json") for name, value in self.config.sources.items()},
            "targets": {name: value.model_dump(mode="json") for name, value in self.config.targets.items()},
        }
        if self.config.documents.enabled:
            active_configuration["documents"] = self.config.documents.model_dump(mode="json")
        if self.config.access.oidc.enabled:
            active_configuration["oidc"] = {
                "session_secret_env": self.config.access.oidc.session_secret_env,
            }
        if self.config.notifications.enabled and self.config.notifications.smtp_host:
            active_configuration["notifications"] = {
                "smtp_username_env": self.config.notifications.smtp_username_env,
                "smtp_password_env": self.config.notifications.smtp_password_env,
            }
        missing = [name for name in self._secret_references(active_configuration) if name not in os.environ]
        checks.append(self._check(
            "secrets.references", not missing,
            "All referenced environment secrets are available" if not missing else f"Missing secret environment variables: {', '.join(missing)}",
            "Provision missing values through the configured secrets manager.",
        ))
        started = time.monotonic()
        try:
            await self.runtime.store.count_events()
            checks.append(self._check("state_store", True, "Authoritative state store query succeeded", started=started))
        except Exception as exc:
            checks.append(self._check("state_store", False, f"State store failed: {type(exc).__name__}", "Check PostgreSQL connectivity and migrations.", started=started))
        bus = self.runtime.bus
        bus_ok = bus.__class__.__name__ == "InMemoryEventBus" or bool(getattr(getattr(bus, "nc", None), "is_connected", False))
        checks.append(self._check(
            "event_bus", bus_ok, "Event bus is connected" if bus_ok else "Event bus is not connected",
            "Check NATS JetStream connectivity and stream provisioning.",
            warning=not online and not bus_ok,
        ))
        status = "failed" if any(item.status == "failed" for item in checks) else "warning" if any(item.status == "warning" for item in checks) else "passed"
        return PreflightReport(report_id=str(uuid.uuid4()), status=status, checks=checks, actor=actor)

    @staticmethod
    def _platform_urls(source: Any, target: Any) -> list[str]:
        urls: list[str] = []
        for config in (source, target):
            if config is None:
                continue
            browser = getattr(config, "browser", None)
            if browser and browser.authentication:
                urls.append(browser.authentication.check_url)
            poll = getattr(config, "poll", None)
            if poll:
                urls.append(poll.url)
            for operation in getattr(config, "operations", {}).values():
                urls.extend(step.url for step in operation.steps if step.action == "goto" and step.url)
        return list(dict.fromkeys(urls))[:10]

    async def _online(self, platform: str, url: str) -> PreflightCheck:
        started = time.monotonic()
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme not in {"http", "https"} or not host:
            return self._check("network", False, "Legacy URL must use HTTP(S)", platform=platform, started=started)
        if parsed.scheme != "https":
            return self._check("network.tls", False, "Legacy URL does not use HTTPS", platform=platform, started=started)
        if host not in self.config.preflight.allowed_hosts:
            return self._check("network.allowlist", False, f"Host {host} is not preflight-allowlisted", "Add the exact host to preflight.allowed_hosts.", platform=platform, started=started)
        try:
            async with httpx.AsyncClient(timeout=self.config.preflight.online_timeout_seconds, follow_redirects=False) as client:
                response = await client.get(url)
            passed = response.status_code < 500
            return self._check(
                "network.https", passed, f"Legacy endpoint returned HTTP {response.status_code}",
                "Inspect legacy availability or authentication redirect.", platform=platform, started=started,
            )
        except Exception as exc:
            return self._check("network.https", False, f"Legacy endpoint failed: {type(exc).__name__}", "Check DNS, TLS, firewall, and legacy availability.", platform=platform, started=started)
