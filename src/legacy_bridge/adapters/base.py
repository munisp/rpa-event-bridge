from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import ApplyResult, BridgeEvent, Observation


class SourceAdapter(ABC):
    @abstractmethod
    async def fetch(self) -> list[Observation]: ...

    @abstractmethod
    async def acknowledge(self, observation: Observation) -> None: ...

    async def close(self) -> None:
        return None


class TargetAdapter(ABC):
    @abstractmethod
    async def apply(
        self, operation: str, event: BridgeEvent, mapped_record_id: str | None = None
    ) -> ApplyResult: ...

    async def close(self) -> None:
        return None


class PermanentAdapterError(RuntimeError):
    """A validation, mapping or conflict error that retries cannot repair."""


class AuthenticationError(RuntimeError):
    """An expired or failed legacy session; retry while alerting operations."""
