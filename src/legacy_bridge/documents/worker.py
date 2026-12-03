from __future__ import annotations

import asyncio
import logging

from ..bus import EventBus
from ..config import DocumentsConfig, ProcessingConfig, RouteConfig
from ..models import BridgeEvent, Outcome
from ..observability import DOCUMENTS_COMPLETED, DOCUMENTS_FAILED, DOCUMENT_LATENCY
from ..store import StateStore
from ..telemetry import increment, trace_attributes, traced_async
from .base import DocumentTriggerLike
from .fetcher import DocumentFetcher
from .pipeline import DocumentPipeline, DocumentValidationError
from .repository import DocumentRepository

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
        self.repository = DocumentRepository(config)
        self.pipeline = pipeline or DocumentPipeline(config)
        self.fetcher = fetcher or DocumentFetcher(config, self.repository)
        self.review_sink = review_sink
        self.worker_slots = asyncio.Semaphore(config.worker_concurrency)
        self._client_slots: dict[str, asyncio.Semaphore] = {}
        self._client_slots_lock = asyncio.Lock()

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

    async def _client_slot(self, client_id: str) -> asyncio.Semaphore:
        key = client_id or "unassigned"
        async with self._client_slots_lock:
            return self._client_slots.setdefault(
                key, asyncio.Semaphore(self.config.per_client_concurrency)
            )

    async def _job(self, event: BridgeEvent, method: str, *args, **kwargs) -> None:
        operation = getattr(self.review_sink, method, None)
        if operation is not None:
            await operation(event.event_id, *args, **kwargs)

    @traced_async("document.worker.process", "document-worker")
    async def process(self, trigger: DocumentTriggerLike, event: BridgeEvent) -> Outcome:
        trace_attributes(bridge_event_id=event.event_id, bridge_event_type=event.event_type)
        route = self.claim_route(trigger)
        claim = await self.store.claim(route, event, self.processing.claim_lease_seconds)
        if not claim.acquired:
            return Outcome(action="ack", detail=claim.reason)
        engine_label = "unknown"
        document_id = str(event.payload.get("document_id") or event.event_id)[:200]
        client_id = str(event.payload.get("client_id") or "")[:100]
        document_type = str(event.payload.get("document_type") or "")[:100]
        try:
            begin = getattr(self.review_sink, "begin_document_job", None)
            if begin is not None:
                await begin(event, document_id=document_id, attempts=claim.attempts)
            schema = profile = None
            resolve = getattr(self.review_sink, "resolve_document_policy", None)
            if resolve is not None:
                try:
                    schema, profile = await resolve(event)
                except ValueError as exc:
                    raise DocumentValidationError(str(exc)) from exc

            async def execute():
                located_id, located_path = await self.fetcher.locate(event)
                try:
                    reference, repository_path = self.repository.put_file(located_path)
                except (OSError, ValueError) as exc:
                    raise DocumentValidationError(str(exc)) from exc
                if begin is not None:
                    await begin(
                        event, document_id=located_id, document_ref=reference,
                        client_id=client_id, document_type=document_type,
                        schema=schema, profile=profile, attempts=claim.attempts,
                    )
                return await self.pipeline.analyze(
                    located_id, repository_path, schema=schema, profile=profile,
                    client_id=client_id, document_type=document_type,
                )

            slot = await self._client_slot(client_id or event.origin)
            async with self.worker_slots, slot:
                with DOCUMENT_LATENCY.labels("pipeline").time():
                    result, result_path = await asyncio.wait_for(
                        execute(), timeout=self.config.job_timeout_seconds,
                    )
            engine_label = "+".join(result.engines)
            result_event = self.pipeline.result_event(trigger, event, result, result_path)
            review_id = ""
            if result.review_required and self.review_sink is not None:
                review = await self.review_sink.register_document_review(
                    trigger=trigger, event=event, result=result, result_path=result_path,
                )
                review_id = review.review_id
            else:
                # Legacy standalone workers may publish directly. Runtime workers always
                # have a review sink, so validation failures cannot bypass human review.
                await self.bus.publish(result_event)
            await self._job(
                event, "update_document_job",
                "review_required" if review_id else "completed",
                review_id=review_id, result_event_id="" if review_id else result_event.event_id,
                result_path=str(result_path), document_ref=result.document_ref, error="",
            )
            await self.store.mark_completed(route, event)
            await self.store.audit(route.name, event.event_id, "document_completed", {
                "document_id": result.document_id, "sha256": result.sha256,
                "engines": result.engines, "review_required": result.review_required,
                "result_event_id": "" if review_id else result_event.event_id,
                "review_id": review_id,
            })
            DOCUMENTS_COMPLETED.labels(engine_label).inc()
            increment("legacy_bridge_documents_completed_total", {"engine": engine_label})
            return Outcome(action="ack", detail=review_id or result_event.event_id)
        except (DocumentValidationError, asyncio.TimeoutError) as exc:
            DOCUMENTS_FAILED.labels("validation").inc()
            detail = "Document analysis exceeded the configured job timeout" if isinstance(exc, asyncio.TimeoutError) else str(exc)
            return await self._dead_letter(route, event, detail)
        except Exception as exc:
            log.exception("Document analysis failed", extra={"event_id": event.event_id})
            if claim.attempts >= self.processing.max_attempts:
                DOCUMENTS_FAILED.labels("retry_exhausted").inc()
                return await self._dead_letter(route, event, str(exc))
            DOCUMENTS_FAILED.labels("transient").inc()
            await self._job(event, "update_document_job", "failed", error=str(exc)[:2000])
            await self.store.mark_retry(route, event, str(exc))
            delay = min(
                self.processing.retry_base_seconds * (2 ** max(0, claim.attempts - 1)),
                self.processing.retry_max_seconds,
            )
            return Outcome(action="retry", retry_delay_seconds=delay, detail=str(exc))

    async def _dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> Outcome:
        await self._job(event, "update_document_job", "dead_letter", error=error[:2000])
        await self.store.mark_dead_letter(route, event, error)
        await self.store.audit(route.name, event.event_id, "dead_letter", {"error": error})
        await self.bus.publish_dead_letter(route, event, error)
        return Outcome(action="dead_letter", detail=error)
