from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

import asyncpg

from ..config import CDCSourceConfig, DatabasePollSourceConfig, FileSourceConfig
from ..models import Observation
from .base import SourceAdapter

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"Unsafe SQL identifier: {value!r}")
    return value


class DatabasePollSourceAdapter(SourceAdapter):
    """Keyset polling avoids OFFSET scans and never uses submitted SQL fragments."""

    def __init__(self, config: DatabasePollSourceConfig):
        self.config = config
        self.table = _identifier(config.table)
        self.record_id = _identifier(config.record_id_column)
        self.version = _identifier(config.version_column)
        self.columns = {_identifier(column): field for column, field in config.fields.items()}
        self.pool: asyncpg.Pool | None = None
        self.checkpoint: tuple[Any, str] | None = None
        self._raw_versions: dict[str, Any] = {}

    async def _get_pool(self) -> asyncpg.Pool:
        if self.pool is None:
            dsn = os.environ.get(self.config.dsn_env)
            if not dsn:
                raise RuntimeError(f"Environment variable {self.config.dsn_env} is required")
            self.pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3)
        return self.pool

    async def fetch(self) -> list[Observation]:
        pool = await self._get_pool()
        selected = [f'{self.record_id}::text AS record_id', f'{self.version} AS source_version']
        selected += [f'{column} AS "{column}"' for column in self.columns]
        where = ""
        args: list[Any] = [self.config.limit]
        if self.checkpoint is not None:
            where = f"WHERE ({self.version},{self.record_id}::text) > ($2,$3)"
            args = [self.config.limit, self.checkpoint[0], self.checkpoint[1]]
        rows = await pool.fetch(
            f"""SELECT {','.join(selected)} FROM {self.table} {where}
                ORDER BY {self.version},{self.record_id}::text LIMIT $1""", *args,
        )
        result = []
        for row in rows:
            version = str(row["source_version"])
            record_id = str(row["record_id"])
            event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"database:{self.table}:{record_id}:{version}"))
            self._raw_versions[event_id] = row["source_version"]
            result.append(Observation(
                system=self.config.system, record_id=record_id, version=version,
                event_type=self.config.event_type,
                payload={field: row[column] for column, field in self.columns.items()},
                event_id=event_id,
            ))
        return result

    async def acknowledge(self, observation: Observation) -> None:
        raw_version = self._raw_versions.pop(observation.event_id or "", observation.version)
        self.checkpoint = (raw_version, observation.record_id)

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None


class FileSourceAdapter(SourceAdapter):
    def __init__(self, config: FileSourceConfig):
        self.config = config
        self.input_dir = Path(config.input_dir).resolve()
        self.processed_dir = Path(config.processed_dir).resolve()
        self.active_path: Path | None = None
        self.active_records: list[Observation] = []
        self.acknowledged: set[str] = set()

    def _records(self, path: Path) -> list[Observation]:
        text = path.read_text(encoding="utf-8")
        if path.name.endswith(".jsonl"):
            values = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            value = json.loads(text)
            values = value if isinstance(value, list) else [value]
        if not all(isinstance(item, dict) for item in values):
            raise ValueError(f"{path.name} must contain JSON objects")
        result = []
        for index, item in enumerate(values):
            record_id = str(item.get("record_id", item.get("id", "")))
            version = str(item.get("version", ""))
            if not record_id or not version:
                raise ValueError(f"{path.name} record {index + 1} requires record_id and version")
            event_type = str(item.get("event_type", self.config.event_type))
            event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"file:{path.name}:{index}:{record_id}:{version}"))
            result.append(Observation(
                system=self.config.system, record_id=record_id, version=version,
                event_type=event_type, payload=dict(item.get("payload", {})), event_id=event_id,
            ))
        return result

    async def fetch(self) -> list[Observation]:
        self.input_dir.mkdir(parents=True, exist_ok=True)
        if self.active_path is None or not self.active_path.is_file():
            candidates = [
                path for path in sorted(self.input_dir.glob(self.config.pattern))
                if path.is_file() and path.parent.resolve() == self.input_dir
            ]
            self.active_path = candidates[0] if candidates else None
            self.active_records = self._records(self.active_path) if self.active_path else []
            self.acknowledged = set()
            if self.active_path is not None and not self.active_records:
                self.processed_dir.mkdir(parents=True, exist_ok=True)
                os.replace(
                    self.active_path,
                    self.processed_dir / f"{uuid.uuid4().hex}-{self.active_path.name}",
                )
                self.active_path = None
        return [
            item for item in self.active_records
            if item.event_id not in self.acknowledged
        ][:self.config.limit]

    async def acknowledge(self, observation: Observation) -> None:
        if self.active_path is None or observation.event_id not in {
            item.event_id for item in self.active_records
        }:
            return
        self.acknowledged.add(observation.event_id or "")
        if len(self.acknowledged) != len(self.active_records):
            return
        self.processed_dir.mkdir(parents=True, exist_ok=True)
        destination = self.processed_dir / f"{uuid.uuid4().hex}-{self.active_path.name}"
        os.replace(self.active_path, destination)
        self.active_path = None
        self.active_records = []
        self.acknowledged = set()


class CDCSourceAdapter(SourceAdapter):
    """CDC is push-based; the Debezium HTTP sink posts to /api/v1/cdc/{source}."""

    def __init__(self, config: CDCSourceConfig):
        self.config = config

    async def fetch(self) -> list[Observation]:
        return []

    async def acknowledge(self, observation: Observation) -> None:
        return None
