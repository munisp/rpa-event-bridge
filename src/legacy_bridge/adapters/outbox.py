from __future__ import annotations

import json
import os
import re
from datetime import datetime

import asyncpg

from ..config import OutboxSourceConfig
from ..models import Observation
from .base import SourceAdapter


class OutboxSourceAdapter(SourceAdapter):
    """Publishes an existing transactional outbox and marks rows only after publication."""

    def __init__(self, config: OutboxSourceConfig):
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", config.table):
            raise ValueError("Outbox table must be an unqualified SQL identifier")
        self.config = config
        self.pool: asyncpg.Pool | None = None

    async def _get_pool(self) -> asyncpg.Pool:
        if self.pool is None:
            dsn = os.environ.get(self.config.dsn_env)
            if not dsn:
                raise RuntimeError(f"Environment variable {self.config.dsn_env} is required")
            self.pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3)
        return self.pool

    async def fetch(self) -> list[Observation]:
        pool = await self._get_pool()
        rows = await pool.fetch(
            f"""SELECT id::text AS id, aggregate_id::text AS aggregate_id,
                       event_type, payload, occurred_at
                FROM {self.config.table}
                WHERE published_at IS NULL
                ORDER BY occurred_at, id LIMIT $1""",
            self.config.limit,
        )
        observations = []
        for row in rows:
            payload = row["payload"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            occurred_at = row["occurred_at"]
            if not isinstance(occurred_at, datetime):
                occurred_at = datetime.fromisoformat(str(occurred_at))
            observations.append(Observation(
                system=self.config.system,
                record_id=str(row["aggregate_id"]),
                version=occurred_at.isoformat(),
                event_type=row["event_type"],
                payload=dict(payload),
                event_id=str(row["id"]),
                occurred_at=occurred_at,
            ))
        return observations

    async def acknowledge(self, observation: Observation) -> None:
        if observation.event_id is None:
            raise RuntimeError("Outbox observations require event_id")
        pool = await self._get_pool()
        await pool.execute(
            f"UPDATE {self.config.table} SET published_at=now() WHERE id::text=$1 AND published_at IS NULL",
            observation.event_id,
        )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
