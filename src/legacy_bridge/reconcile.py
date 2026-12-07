from __future__ import annotations

import uuid

from .adapters.outbox import OutboxSourceAdapter
from .config import RouteConfig
from .models import BridgeEvent, Observation, payload_fingerprint
from .runtime import BridgeRuntime


class Reconciler:
    """Compares currently visible records and queues source-of-truth corrections."""

    def __init__(self, runtime: BridgeRuntime):
        self.runtime = runtime

    async def reconcile(self, route: RouteConfig, limit: int = 100) -> list[str]:
        source = self.runtime.sources[route.source]
        target = self.runtime.sources[route.target]
        if isinstance(source, OutboxSourceAdapter) or isinstance(target, OutboxSourceAdapter):
            raise RuntimeError("Outbox adapters are event streams, not full-record views; use a Playwright/source view for reconciliation")
        source_rows = await source.fetch()
        target_rows = await fetch_target_rows(self.runtime, route)
        target_index = {row.record_id: row for row in target_rows}
        published: list[str] = []
        for observation in source_rows:
            if observation.event_type != route.event_type:
                continue
            if len(published) >= limit:
                break
            source_event = observation.to_event().filtered(route.fields)
            mapping = await self.runtime.store.get_mapping(route, observation.record_id)
            linked_id = await self.runtime.store.get_linked_record(
                route.source, observation.record_id, route.target
            )
            target_id = mapping.target_record_id if mapping else linked_id or observation.record_id
            target_row = target_index.get(target_id)
            if target_row and self._matches(source_event, target_row, route.fields):
                continue
            target_fingerprint = self._target_fingerprint(target_row, route.fields) if target_row else "missing"
            replay_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"reconcile:{route.name}:{source_event.event_id}:{target_fingerprint}",
            ))
            correction = source_event.model_copy(update={
                "event_id": replay_id,
                "correlation_id": str(uuid.uuid4()),
            })
            await self.runtime.bus.publish(correction)
            await self.runtime.store.audit(route.name, replay_id, "reconciliation_queued", {
                "source_record_id": observation.record_id,
                "target_record_id": target_id,
                "target_state": target_fingerprint,
            })
            published.append(replay_id)
        return published

    @staticmethod
    def _project(payload: dict, fields: list[str]) -> dict:
        return {key: value for key, value in payload.items() if not fields or key in fields}

    def _matches(self, event: BridgeEvent, target: Observation, fields: list[str]) -> bool:
        return payload_fingerprint(event.payload) == payload_fingerprint(self._project(target.payload, fields))

    def _target_fingerprint(self, target: Observation | None, fields: list[str]) -> str:
        return payload_fingerprint(self._project(target.payload, fields)) if target else "missing"


async def fetch_target_rows(runtime, route):
    """Rows of the route's target app; uses the route's reconcile_view when one is configured."""
    target = runtime.sources[route.target]
    view = getattr(route, "reconcile_view", None)
    if view is not None:
        from .adapters.playwright_browser import PlaywrightSourceAdapter
        if isinstance(target, PlaywrightSourceAdapter):
            return await PlaywrightSourceAdapter(target.config.model_copy(update={"poll": view}), route.target).fetch()
    return await target.fetch()
