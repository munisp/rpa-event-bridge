from __future__ import annotations

import asyncio
import logging

from .adapters.base import SourceAdapter, TargetAdapter
from .adapters.capture import CDCSourceAdapter, DatabasePollSourceAdapter, FileSourceAdapter
from .adapters.openrpa import OpenRPATargetAdapter
from .adapters.robot import ExternalRobotTargetAdapter
from .adapters.outbox import OutboxSourceAdapter
from .adapters.playwright_browser import PlaywrightSourceAdapter, PlaywrightTargetAdapter
from .adapters.simulated import SimulatedAdapter
from .api import APIServer
from .bus import EventBus, InMemoryEventBus, NatsEventBus
from .config import AppConfig
from .control_plane import ControlPlaneService
from .control_store import InMemoryControlStore, PostgresControlStore
from .documents import DocumentWorker
from .engine import SourcePublisher, SyncEngine
from .observability import HealthServer, HealthState
from .orchestration import TemporalOrchestrator
from .models import SystemName
from .store import InMemoryStateStore, PostgresStateStore, StateStore
from .synthetic import SyntheticMonitor
from .telemetry import configure_telemetry, flush_telemetry

log = logging.getLogger(__name__)


def build_adapters(
    config: AppConfig, health: HealthState | None = None, store: StateStore | None = None
) -> tuple[dict[SystemName, SourceAdapter], dict[SystemName, TargetAdapter]]:
    sources: dict[SystemName, SourceAdapter] = {}
    targets: dict[SystemName, TargetAdapter] = {}
    simulated: dict[SystemName, SimulatedAdapter] = {}
    for system, source_config in config.sources.items():
        if source_config.mode == "simulated":
            adapter = SimulatedAdapter(system, source_config.poll_event_type)
            simulated[system] = adapter
            sources[system] = adapter
        elif source_config.mode == "outbox":
            sources[system] = OutboxSourceAdapter(source_config)
        elif source_config.mode == "database":
            sources[system] = DatabasePollSourceAdapter(source_config)
        elif source_config.mode == "file":
            sources[system] = FileSourceAdapter(source_config)
        elif source_config.mode == "cdc":
            sources[system] = CDCSourceAdapter(source_config)
        else:
            sources[system] = PlaywrightSourceAdapter(source_config, system, health)
    for system, target_config in config.targets.items():
        if target_config.mode == "simulated":
            targets[system] = simulated.get(system) or SimulatedAdapter(system)
        elif target_config.mode in {"openrpa", "uipath", "automation_anywhere", "desktop", "mainframe"}:
            if store is None:
                raise ValueError("Robot targets require a state store")
            if target_config.mode == "openrpa":
                targets[system] = OpenRPATargetAdapter(target_config, system, store)
            else:
                targets[system] = ExternalRobotTargetAdapter(target_config, system, store)
        else:
            targets[system] = PlaywrightTargetAdapter(target_config, system, health, store=store)
    return sources, targets


class BridgeRuntime:
    def __init__(self, config: AppConfig):
        self.config = config
        self.bus: EventBus = (
            InMemoryEventBus(config.bus.subject_prefix)
            if config.bus.mode == "memory"
            else NatsEventBus(config.bus, config.processing)
        )
        self.store: StateStore = (
            InMemoryStateStore() if config.store.mode == "memory" else PostgresStateStore(config.store)
        )
        self.health = HealthState(config.availability.listener_stale_after_seconds)
        self.health_server = HealthServer(
            config.availability.host, config.availability.port, self.health
        )
        self.sources, self.targets = build_adapters(config, self.health, self.store)
        control_store = (
            InMemoryControlStore() if config.store.mode == "memory"
            else PostgresControlStore(config.store)
        )
        self.control_plane = ControlPlaneService(self, control_store)
        self.bus.action_observer = self.control_plane.observe_bridge_event
        self.engine = SyncEngine(
            self.store, self.bus, self.targets, config.processing, platforms=config.platforms,
            live=self.control_plane,
        )
        accepted_events = {
            (trigger.source, trigger.event_type) for trigger in config.documents.triggers
        } if config.documents.enabled else set()
        ledger_routes = list(config.routes) + ([
            DocumentWorker.claim_route(trigger) for trigger in config.documents.triggers
        ] if config.documents.enabled else [])
        self.publisher = SourcePublisher(
            self.sources, config.routes, self.store, self.bus, config.processing,
            health=self.health, accepted_events=accepted_events, platforms=config.platforms,
            ledger_routes=ledger_routes, live=self.control_plane,
        )
        self.document_worker = DocumentWorker(
            config.documents, self.store, self.bus, config.processing,
            review_sink=self.control_plane,
        ) if config.documents.enabled else None
        self.orchestrator = TemporalOrchestrator(config.temporal) if config.temporal.enabled else None
        self.api_server = APIServer(config.api, self) if config.api.enabled else None

    async def start(self, enable_health: bool = True) -> None:
        await self.store.start()
        await self.control_plane.start()
        await self.bus.start()
        if self.orchestrator is not None:
            await self.orchestrator.start()
        if enable_health and self.config.availability.enabled:
            self.health_server.start()
        self.health.ready = True

    async def migrate(self) -> None:
        await self.store.start()
        await self.store.migrate()

    async def run(
        self, stop: asyncio.Event, workload: str = "all",
        selected_platforms: set[str] | None = None,
    ) -> None:
        if workload not in {"all", "listeners", "documents", "api", "actions"}:
            raise ValueError(f"Unknown workload: {workload}")
        if workload == "api" and self.api_server is None:
            raise ValueError("The api workload requires api.enabled")
        if workload == "actions" and not self.config.actions.enabled:
            raise ValueError("The actions workload requires actions.enabled")
        unknown_platforms = (selected_platforms or set()) - set(self.config.platforms)
        if unknown_platforms:
            raise ValueError(f"Unknown platforms: {sorted(unknown_platforms)}")
        routes = [
            route for route in self.config.routes
            if selected_platforms is None or route.target in selected_platforms
        ]
        source_systems = [
            system for system in self.config.sources
            if selected_platforms is None or system in selected_platforms
        ]
        configure_telemetry(self.config.telemetry, workload)
        await self.start()
        tasks: list[asyncio.Task] = []
        try:
            if workload in {"all", "api"} and self.api_server:
                await self.api_server.start()
            if workload in {"all", "listeners"}:
                for route in routes:
                    tasks.append(asyncio.create_task(
                        self.bus.serve(route, self.engine.process, stop), name=f"worker:{route.name}"
                    ))
                for system in source_systems:
                    tasks.append(asyncio.create_task(
                        self.publisher.run(system, stop), name=f"source:{system}"
                    ))
                synthetic_routes = [
                    route for route in routes
                    if route.name in self.config.availability.synthetic_routes
                ]
                if synthetic_routes:
                    monitor = SyntheticMonitor(self.bus, self.store, self.config.availability)
                    tasks.append(asyncio.create_task(monitor.run(synthetic_routes, stop), name="synthetic"))
            if workload in {"all", "documents"} and self.document_worker:
                for trigger in self.config.documents.triggers:
                    if selected_platforms is not None and trigger.source not in selected_platforms:
                        continue
                    for consumer_index in range(self.config.documents.worker_concurrency):
                        tasks.append(asyncio.create_task(
                            self.bus.serve_event_type(
                                trigger.source,
                                trigger.event_type,
                                f"document_intake_{trigger.source}",
                                self.document_worker.handler(trigger),
                                stop,
                            ),
                            name=f"document:{trigger.source}:{consumer_index + 1}",
                        ))
            if self.config.notifications.enabled:
                tasks.append(asyncio.create_task(self._notifications(stop), name="notifications"))
            if self.config.actions.enabled and workload in {"all", "actions"}:
                tasks.append(asyncio.create_task(self._actions(stop), name="actions"))
            tasks.append(asyncio.create_task(self._heartbeat(stop), name="heartbeat"))
            log.info("Bridge runtime started", extra={"workers": len(tasks), "workload": workload})
            await stop.wait()
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()

    async def _heartbeat(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self.health.heartbeat()
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=self.config.availability.heartbeat_interval_seconds
                )
            except asyncio.TimeoutError:
                pass

    async def _notifications(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.control_plane.dispatch_notifications()
            except Exception:
                log.warning("Notification dispatch pass failed", exc_info=True)
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=self.config.notifications.dispatch_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def _actions(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.control_plane.dispatch_actions()
            except Exception:
                log.warning("Action dispatch pass failed", exc_info=True)
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=self.config.actions.dispatch_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def close(self) -> None:
        self.health.ready = False
        if self.api_server is not None:
            await self.api_server.close()
        self.health_server.close()
        for adapter in {id(a): a for a in [*self.sources.values(), *self.targets.values()]}.values():
            await adapter.close()
        if self.orchestrator is not None:
            await self.orchestrator.close()
        await self.bus.close()
        await self.control_plane.close()
        await self.store.close()
        flush_telemetry()
