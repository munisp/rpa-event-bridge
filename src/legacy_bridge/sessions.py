from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

from .config import SessionConfig


class SecretResolver:
    """Resolve explicit references at execution time; resolved values never enter the API."""

    def __init__(self, config: SessionConfig):
        self.config = config

    async def resolve(self, reference: str) -> str:
        if reference.startswith("env:"):
            name = reference[4:]
            if not name.isidentifier():
                raise ValueError("Invalid environment secret reference")
            value = os.environ.get(name)
            if value is None:
                raise KeyError(f"Required secret reference {name} is unavailable")
            return value
        if reference.startswith("file:"):
            root = Path(self.config.kubernetes_secret_root).resolve()
            path = (root / reference[5:]).resolve()
            if root != path and root not in path.parents:
                raise ValueError("Secret file escapes the configured secret root")
            return path.read_text(encoding="utf-8").strip()
        if reference.startswith(("vault:", "openbao:")):
            if self.config.provider not in {"vault", "openbao"}:
                raise ValueError("Vault/OpenBao provider is not enabled")
            token = os.environ.get(self.config.vault_token_env)
            if not token or not self.config.vault_address.startswith("https://"):
                raise RuntimeError("A Vault/OpenBao token and HTTPS address are required")
            target = reference.split(":", 1)[1]
            path, separator, key = target.partition("#")
            key = key or "value"
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    f"{self.config.vault_address.rstrip('/')}/v1/{path.lstrip('/')}",
                    headers={"X-Vault-Token": token},
                )
                response.raise_for_status()
                data = response.json()["data"]
                if isinstance(data.get("data"), dict):
                    data = data["data"]
                value = data[key]
            if not isinstance(value, str):
                raise ValueError("Resolved secret must be a string")
            return value
        raise ValueError("Use env:, file:, vault:, or openbao: secret references")

    def status(self) -> dict[str, Any]:
        return {
            "provider": self.config.provider,
            "vault_configured": bool(self.config.vault_address),
            "token_available": bool(os.environ.get(self.config.vault_token_env)),
            "kubernetes_root": self.config.kubernetes_secret_root,
        }


class BrowserSessionManager:
    def __init__(self, config: SessionConfig):
        self.config = config
        self.root = Path(config.state_root).resolve()

    def _state_path(self, reference: str) -> Path:
        path = (self.root / reference).resolve()
        if path == self.root or self.root not in path.parents:
            raise ValueError("Browser state reference escapes the session root")
        return path

    def revoke_local_state(self, reference: str) -> bool:
        if not reference:
            return False
        path = self._state_path(reference)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def storage_status(self, reference: str) -> dict[str, Any]:
        if not reference:
            return {"present": False}
        path = self._state_path(reference)
        return {
            "present": path.is_file(),
            "owner_only": oct(path.stat().st_mode & 0o777) == "0o600" if path.is_file() else False,
        }
