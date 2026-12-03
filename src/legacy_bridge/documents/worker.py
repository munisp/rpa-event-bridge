from __future__ import annotations

import logging

from ..bus import EventBus
from ..config import DocumentsConfig, ProcessingConfig, RouteConfig
from ..models import BridgeEvent, Outcome
from ..observability import (
    DOCUMENTS_COMPLETED,
    DOCUMENTS_FAILED,
    DOCUMENT_LATENCY,
)
from ..store import StateStore
from ..telemetry import increment, trace_attributes, traced_async
from .base import DocumentTriggerLike
from .fetcher import DocumentFetcher
from .pipeline import DocumentPipeline, DocumentValidationError

log = logging.getLogger(__name__)


class DocumentWorker:
    """CPU/GPU-intensive work isolated from the revenue-critical route workers."""

    def __init__(
        self,
        config: DocumentsConfig,
        store: StateStore,
        bus: EventBus,
        processing: ProcessingConfig,
        pipeline: DocumentPipeline | None = None,
        fetcher: DocumentFetcher | None = None,
        review_sink=None,
    ):
        self.config = config
        self.store = store
        self.bus = bus
        self.processing = processing
        self.pipeline = pipeline or DocumentPipeline(config)
        self.fetcher = fetcher or DocumentFetcher(config)
        self.review_sink = review_sink

    @staticmethod
    def claim_route(trigger: DocumentTriggerLike) -> RouteConfig:
        return RouteConfig(
            name=f"document_intake_{trigger.source}",
            event_type=trigger.event_type,
            source=trigger.source,
            target="salesforce" if trigger.source == "custom_app" else "custom_app",
            operation="analyze_document",
        )

    def handler(self, trigger: DocumentTriggerLike):
        return lambda event: self.process(trigger, event)

    @traced_async("document.worker.process", "document-worker")
    async def process(self, trigger: DocumentTriggerLike, event: BridgeEvent) -> Outcome:
        trace_attributes(bridge_event_id=event.event_id, bridge_event_type=event.event_type)
        route = self.claim_route(trigger)
        claim = await self.store.claim(route, event, self.processing.claim_lease_seconds)
        if not claim.acquired:
            return Outcome(action="ack", detail=claim.reason)
        engine_label = "unknown"
        try:
            document_id, path = await self.fetcher.locate(event)
            with DOCUMENT_LATENCY.labels("pipeline").time():
                result, result_path = await self.pipeline.analyze(document_id, path)
            engine_label = "+".join(result.engines)
            result_event = self.pipeline.result_event(trigger, event, result, result_path)
            review_id = ""
            if result.review_required and self.review_sink is not None:
                review = await self.review_sink.register_document_review(
                    trigger=trigger, event=event, result=result, result_path=result_path,
                )
                review_id = review.review_id
            else:
                # Low-confidence results never bypass an available human review workspace.
                await self.bus.publish(result_event)
            await self.store.mark_completed(route, event)
            await self.store.audit(route.name, event.event_id, "document_completed", {
                "document_id": result.document_id,
                "sha256": result.sha256,
                "engines": result.engines,
                "review_required": result.review_required,
                "result_event_id": "" if review_id else result_event.event_id,
                "review_id": review_id,
            })
            DOCUMENTS_COMPLETED.labels(engine_label).inc()
            increment("legacy_bridge_documents_completed_total", {"engine": engine_label})
            return Outcome(action="ack", detail=review_id or result_event.event_id)
        except DocumentValidationError as exc:
            DOCUMENTS_FAILED.labels("validation").inc()
            return await self._dead_letter(route, event, str(exc))
        except Exception as exc:
            log.exception("Document analysis failed", extra={"event_id": event.event_id})
            if claim.attempts >= self.processing.max_attempts:
                DOCUMENTS_FAILED.labels("retry_exhausted").inc()
                return await self._dead_letter(route, event, str(exc))
            DOCUMENTS_FAILED.labels("transient").inc()
            await self.store.mark_retry(route, event, str(exc))
            delay = min(
                self.processing.retry_base_seconds * (2 ** max(0, claim.attempts - 1)),
                self.processing.retry_max_seconds,
            )
            return Outcome(action="retry", retry_delay_seconds=delay, detail=str(exc))

    async def _dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> Outcome:
        await self.store.mark_dead_letter(route, event, error)
        await self.store.audit(route.name, event.event_id, "dead_letter", {"error": error})
        await self.bus.publish_dead_letter(route, event, error)
        return Outcome(action="dead_letter", detail=error)
