from __future__ import annotations

import uuid

from ..models import ApplyResult, BridgeEvent
from .openrpa import OpenRPATargetAdapter


class ExternalRobotTargetAdapter(OpenRPATargetAdapter):
    """OpenRPA-compatible durable jobs for desktop, mainframe, and commercial robot workers.

    Vendor workers authenticate through the same robot API. UiPath/Automation Anywhere
    dispatchers map their queue item/job identifiers to the bridge job receipt; no vendor
    credential is stored in an event or workflow definition.
    """

    def __init__(self, config, system, store):
        super().__init__(config, system, store)
        self.mode = config.mode

    def job_id(self, event: BridgeEvent, operation: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.mode}:{event.event_id}:{operation}"))

    async def apply(self, operation: str, event: BridgeEvent, mapped_record_id: str | None = None) -> ApplyResult:
        result = await super().apply(operation, event, mapped_record_id)
        terminal_type = getattr(self.config, "terminal_type", "none")
        result.receipt.update({"adapter": self.mode, "terminal_type": terminal_type})
        return result
