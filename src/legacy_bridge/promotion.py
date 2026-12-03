from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

import yaml

from .config import AppConfig, PromotionConfig
from .control_models import ChangeRequest
from .models import utc_now

_SECRET_KEY = re.compile(r"password|secret|token|private.?key", re.I)
_TOKEN = re.compile(r"(?:github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9]{20,})")


def validate_no_embedded_secrets(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else key
            if _SECRET_KEY.search(key) and not key.endswith((
                "_env", "_reference", "_root", "_dir", "_path",
            )) and item not in (None, ""):
                raise ValueError(f"Use an environment/secret reference for {child}")
            validate_no_embedded_secrets(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            validate_no_embedded_secrets(item, f"{path}[{index}]")
    elif isinstance(value, str) and (_TOKEN.search(value) or "BEGIN PRIVATE KEY" in value):
        raise ValueError(f"Embedded credential detected at {path}")


def configuration_digest(configuration: dict[str, Any]) -> str:
    canonical = json.dumps(configuration, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class PromotionService:
    def __init__(self, config: PromotionConfig):
        self.config = config

    def create(self, title: str, environment: str, configuration: dict[str, Any], actor: str) -> ChangeRequest:
        if not self.config.enabled:
            raise ValueError("Configuration promotion is disabled")
        if environment == "production" and not self.config.allow_production:
            raise ValueError("Production promotion requires promotion.allow_production")
        validate_no_embedded_secrets(configuration)
        AppConfig.model_validate(configuration)
        return ChangeRequest(
            change_id=str(uuid.uuid4()), title=title, environment=environment,
            configuration=configuration, sha256=configuration_digest(configuration),
            status="validated", created_by=actor,
        )

    @staticmethod
    def approve(change: ChangeRequest, actor: str) -> ChangeRequest:
        if change.status != "validated":
            raise ValueError("Only validated changes can be approved")
        if not actor or actor == change.created_by:
            raise ValueError("Approval requires a different authenticated actor")
        return change.model_copy(update={
            "status": "approved", "approved_by": actor, "updated_at": utc_now().isoformat(),
        })

    async def activate(self, change: ChangeRequest) -> ChangeRequest:
        if change.status != "approved":
            raise ValueError("Only approved changes can be activated")
        if configuration_digest(change.configuration) != change.sha256:
            raise ValueError("Configuration digest changed after approval")
        rendered = yaml.safe_dump(change.configuration, sort_keys=False)
        root = Path(self.config.artifact_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"{change.environment}-{change.change_id}.yaml"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(rendered, encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        commit = ""
        if self.config.git_repository:
            commit = await self._git_commit(change, rendered)
        return change.model_copy(update={
            "status": "activated", "artifact_path": str(path), "git_commit": commit,
        })

    async def _git_commit(self, change: ChangeRequest, rendered: str) -> str:
        repository = Path(self.config.git_repository).resolve()
        if not repository.is_dir() or not (repository / ".git").exists():
            raise ValueError("Configured Git promotion path is not a repository")
        if not re.fullmatch(r"[A-Za-z0-9/_-]+", self.config.git_branch):
            raise ValueError("Invalid Git branch")
        target = repository / "config" / f"{change.environment}.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")

        def run() -> str:
            subprocess.run(["git", "-C", str(repository), "checkout", self.config.git_branch], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "add", str(target.relative_to(repository))], check=True, capture_output=True)
            subprocess.run([
                "git", "-C", str(repository), "commit", "-m",
                f"Promote {change.environment} configuration {change.change_id}",
            ], check=True, capture_output=True)
            return subprocess.run([
                "git", "-C", str(repository), "rev-parse", "HEAD",
            ], check=True, capture_output=True, text=True).stdout.strip()

        return await asyncio.to_thread(run)

    @staticmethod
    def unified_diff(current: dict[str, Any], proposed: dict[str, Any]) -> str:
        before = yaml.safe_dump(current, sort_keys=True).splitlines()
        after = yaml.safe_dump(proposed, sort_keys=True).splitlines()
        return "\n".join(difflib.unified_diff(before, after, "running", "proposed", n=3))[:50000]
