from __future__ import annotations

import asyncio
import json
import logging
import re
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Awaitable, Callable

import nats
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js.api import StreamConfig
from nats.js.errors import NotFoundError
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind

from .config import BusConfig, ProcessingConfig, RouteConfig
from .models import BridgeEvent, Outcome
from .telemetry import propagation_headers, trace_attributes, traced_async

log = logging.getLogger(__name__)
Handler = Callable[[RouteConfig, BridgeEvent], Awaitable[Outcome]]


class EventBus(ABC):
    action_observer: Callable[[BridgeEvent], Awaitable[None]] | None = None

    def observe_action(self, event: BridgeEvent) -> None:
        """Schedule business-action matching outside the event-delivery hot path."""
        if self.action_observer is None:
            return
        task = asyncio.create_task(self.action_observer(event))
        task.add_done_callback(lambda item: item.exception() if not item.cancelled() else None)

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def publish(self, event: BridgeEvent) -> None: ...

    @abstractmethod
    async def publish_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None: ...

    @abstractmethod
    async def serve(self, route: RouteConfig, handler: Handler, stop: asyncio.Event) -> None: ...

    @abstractmethod
    async def serve_event_type(
        self,
        system: str,
        event_type: str,
        durable_name: str,
        handler: Callable[[BridgeEvent], Awaitable[Outcome]],
        stop: asyncio.Event,
    ) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @staticmethod
    def subject_for(prefix: str, event: BridgeEvent) -> str:
        return f"{prefix}.events.{event.origin}.{event.event_type}"


class NatsEventBus(EventBus):
    def __init__(self, config: BusConfig, processing: ProcessingConfig):
        self.config = config
        self.processing = processing
        self.nc = None
        self.js = None

    async def start(self) -> None:
        self.nc = await nats.connect(self.config.url)
        self.js = self.nc.jetstream()
        subjects = [f"{self.config.subject_prefix}.>"]
        try:
            await self.js.stream_info(self.config.stream)
        except NotFoundError:
            await self.js.add_stream(StreamConfig(
                name=self.config.stream, subjects=subjects, num_replicas=self.config.replicas
            ))

    def _subject(self, event: BridgeEvent) -> str:
        return self.subject_for(self.config.subject_prefix, event)

    @traced_async("nats.publish", "messaging", SpanKind.PRODUCER)
    async def publish(self, event: BridgeEvent) -> None:
        assert self.js is not None
        trace_attributes(**{
            "messaging.system": "nats", "messaging.operation": "publish",
            "messaging.destination.name": self._subject(event), "bridge.event_id": event.event_id,
        })
        await self.js.publish(
            self._subject(event),
            event.to_bytes(),
            headers={"Nats-Msg-Id": event.event_id, **propagation_headers()},
        )
        self.observe_action(event)

    async def publish_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None:
        assert self.js is not None
        body = json.dumps(
            {"route": route.name, "error": error, "event": event.model_dump(mode="json")}
        ).encode("utf-8")
        await self.js.publish(
            f"{self.config.subject_prefix}.dlq.{route.name}",
            body,
            headers={"Nats-Msg-Id": f"dlq:{route.name}:{event.event_id}"},
        )

    async def serve(self, route: RouteConfig, handler: Handler, stop: asyncio.Event) -> None:
        await self.serve_event_type(
            route.source,
            route.event_type,
            f"bridge_{route.name}",
            lambda event: handler(route, event),
            stop,
        )

    async def serve_event_type(
        self,
        system: str,
        event_type: str,
        durable_name: str,
        handler: Callable[[BridgeEvent], Awaitable[Outcome]],
        stop: asyncio.Event,
    ) -> None:
        assert self.js is not None
        subject = f"{self.config.subject_prefix}.events.{system}.{event_type}"
        durable = re.sub(r"[^a-zA-Z0-9_-]", "_", durable_name)
        subscription = await self.js.pull_subscribe(
            subject=subject,
            durable=durable,
            stream=self.config.stream,
        )
        log.info("Worker started", extra={"consumer": durable, "subject": subject})
        while not stop.is_set():
            try:
                messages = await subscription.fetch(1, timeout=self.processing.fetch_timeout_seconds)
            except (NatsTimeoutError, asyncio.TimeoutError):
                continue
            for message in messages:
                context = propagate.extract(message.headers or {})
                with trace.get_tracer("legacy_bridge").start_as_current_span(
                    "nats.consume", context=context, kind=SpanKind.CONSUMER,
                    attributes={"messaging.system": "nats", "messaging.destination.name": subject,
                                "bridge.consumer": durable},
                ):
                    try:
                        event = BridgeEvent.from_bytes(message.data)
                        trace_attributes(bridge_event_id=event.event_id, bridge_event_type=event.event_type)
                        outcome = await handler(event)
                    except Exception:
                        log.exception("Unrecoverable message parsing/worker error", extra={"consumer": durable})
                        await message.term()
                        continue
                    if outcome.action == "ack":
                        await message.ack()
                    elif outcome.action == "retry":
                        await message.nak(delay=outcome.retry_delay_seconds)
                    else:
                        await message.term()

    async def close(self) -> None:
        if self.nc is not None:
            await self.nc.drain()


class InMemoryEventBus(EventBus):
    """Dependency-free bus for tests and the local behavioral demonstration."""

    def __init__(self, prefix: str = "legacy.bridge"):
        self.prefix = prefix
        self.queues: dict[str, asyncio.Queue[BridgeEvent]] = defaultdict(asyncio.Queue)
        self.dead_letters: list[tuple[str, BridgeEvent, str]] = []

    async def start(self) -> None:
        return None

    @traced_async("memory.publish", "messaging", SpanKind.PRODUCER)
    async def publish(self, event: BridgeEvent) -> None:
        trace_attributes(bridge_event_id=event.event_id, bridge_event_type=event.event_type)
        await self.queues[self.subject_for(self.prefix, event)].put(event)
        self.observe_action(event)

    async def publish_dead_letter(self, route: RouteConfig, event: BridgeEvent, error: str) -> None:
        self.dead_letters.append((route.name, event, error))

    async def serve(self, route: RouteConfig, handler: Handler, stop: asyncio.Event) -> None:
        await self.serve_event_type(
            route.source, route.event_type, route.name, lambda event: handler(route, event), stop
        )

    async def serve_event_type(
        self,
        system: str,
        event_type: str,
        durable_name: str,
        handler: Callable[[BridgeEvent], Awaitable[Outcome]],
        stop: asyncio.Event,
    ) -> None:
        subject = f"{self.prefix}.events.{system}.{event_type}"
        queue = self.queues[subject]
        while not stop.is_set():
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                continue
            try:
                outcome = await handler(event)
            except Exception:
                log.exception("Unexpected in-memory worker failure", extra={"consumer": durable_name})
                queue.task_done()
                continue
            if outcome.action == "retry":
                await asyncio.sleep(min(outcome.retry_delay_seconds, 0.05))
                await queue.put(event)
            queue.task_done()

    async def close(self) -> None:
        return None
