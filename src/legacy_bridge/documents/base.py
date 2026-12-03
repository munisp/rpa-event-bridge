from __future__ import annotations

from typing import Protocol

from ..models import SystemName


class DocumentTriggerLike(Protocol):
    source: SystemName
    event_type: str
    result_event_type: str
