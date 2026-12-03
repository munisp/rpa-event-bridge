from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from pathlib import Path

from .bus import InMemoryEventBus
from .config import ProcessingConfig, RouteConfig, load_config
from .engine import SourcePublisher, SyncEngine
from .models import BridgeEvent, SystemName
from .orchestration import run_temporal_worker
from .workflows import WorkflowService
from .reconcile import Reconciler
from .runtime import BridgeRuntime
from .adapters.simulated import SimulatedAdapter
from .store import InMemoryStateStore


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="legacy-bridge", description="Bidirectional legacy web integration")
    result.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    commands = result.add_subparsers(dest="command", required=True)
    for name in ["validate", "migrate", "run"]:
        command = commands.add_parser(name)
        command.add_argument("--config", required=True)
        if name == "run":
            command.add_argument("--workload", choices=["all", "listeners", "documents", "api", "actions"], default="all")
            command.add_argument(
                "--platform", action="append", default=None,
                help="Serve only this registered platform; repeat for multiple platforms",
            )
    reconcile = commands.add_parser("reconcile", help="Queue corrections for one configured route")
    reconcile.add_argument("--config", required=True)
    reconcile.add_argument("--route", required=True)
    reconcile.add_argument("--limit", type=int, default=100)
    replay = commands.add_parser("replay", help="Republish a resolved dead-letter event")
    replay.add_argument("--config", required=True)
    replay.add_argument("--route", required=True)
    replay.add_argument("--event-id", required=True)
    workflow_replay = commands.add_parser(
        "workflow-replay", help="Replay an exact workflow version using an isolated browser target",
    )
    workflow_replay.add_argument("--config", required=True)
    workflow_replay.add_argument("--workflow-id", required=True)
    workflow_replay.add_argument("--event-file", required=True, help="JSON BridgeEvent used as a canary input")
    workflow_replay.add_argument("--mapped-record-id")
    temporal = commands.add_parser("temporal-worker", help="Run durable governed-rollout activities")
    temporal.add_argument("--config", required=True)
    commands.add_parser("demo", help="Run the dependency-free bidirectional behavioral demo")
    return result


async def run_demo() -> None:
    routes = [
        RouteConfig(name="custom_to_salesforce", event_type="record.changed", source="custom_app",
                    target="salesforce", operation="upsert", fields=["name", "status", "email"]),
        RouteConfig(name="salesforce_to_custom", event_type="record.changed", source="salesforce",
                    target="custom_app", operation="upsert", fields=["name", "status", "email"]),
    ]
    processing = ProcessingConfig(poll_interval_seconds=0.05, retry_base_seconds=0.01)
    bus = InMemoryEventBus()
    store = InMemoryStateStore()
    custom = SimulatedAdapter("custom_app")
    salesforce = SimulatedAdapter("salesforce")
    targets: dict[SystemName, SimulatedAdapter] = {"custom_app": custom, "salesforce": salesforce}
    sources: dict[SystemName, SimulatedAdapter] = {"custom_app": custom, "salesforce": salesforce}
    engine = SyncEngine(store, bus, targets, processing)
    publisher = SourcePublisher(sources, routes, store, bus, processing)
    stop = asyncio.Event()
    workers = [asyncio.create_task(bus.serve(route, engine.process, stop)) for route in routes]
    try:
        custom.external_upsert("CUST-1001", {
            "name": "Example Ltd", "status": "prospect", "email": "ops@example.test",
        })
        await publisher.poll_once("custom_app")
        await asyncio.sleep(0.15)
        assert salesforce.public_record("CUST-1001")["status"] == "prospect"

        # Consume the reflection of our own Salesforce write before a human change.
        assert await publisher.poll_once("salesforce") == 0

        salesforce.external_upsert("CUST-1001", {
            "name": "Example Ltd", "status": "qualified", "email": "ops@example.test",
        })
        assert await publisher.poll_once("salesforce") == 1
        await asyncio.sleep(0.15)
        assert custom.public_record("CUST-1001")["status"] == "qualified"

        # Poll both sides repeatedly: no ping-pong events or duplicate applications.
        assert await publisher.poll_once("custom_app") == 0
        assert await publisher.poll_once("salesforce") == 0
        assert salesforce.apply_calls == 1 and custom.apply_calls == 1
        assert not bus.dead_letters
        print(json.dumps({
            "result": "PASS",
            "custom_app": custom.public_record("CUST-1001"),
            "salesforce": salesforce.public_record("CUST-1001"),
            "salesforce_apply_calls": salesforce.apply_calls,
            "custom_app_apply_calls": custom.apply_calls,
            "echo_suppressions": sum(a["status"] == "echo_suppressed" for a in store.audits),
            "dead_letters": len(bus.dead_letters),
        }, indent=2))
    finally:
        stop.set()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


async def execute(args: argparse.Namespace) -> None:
    if args.command == "demo":
        await run_demo()
        return
    config = load_config(args.config)
    if args.command == "validate":
        print(json.dumps({
            "valid": True,
            "routes": [route.name for route in config.routes],
            "sources": list(config.sources),
            "targets": list(config.targets),
            "platforms": {
                name: {
                    "worker_pool": platform.worker_pool,
                    "max_concurrency": platform.max_concurrency,
                    "circuit_breaker": platform.circuit_breaker.enabled,
                }
                for name, platform in config.platforms.items()
            },
        }, indent=2))
        return
    runtime = BridgeRuntime(config)
    if args.command == "temporal-worker":
        if not config.temporal.enabled:
            raise ValueError("Set temporal.enabled to run the Temporal worker")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signal_name in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signal_name, stop.set)
        await run_temporal_worker(config.temporal, runtime.store, stop)
        return
    if args.command == "migrate":
        try:
            await runtime.migrate()
            print("Database schema is up to date.")
        finally:
            await runtime.store.close()
        return
    if args.command == "workflow-replay":
        try:
            await runtime.start(enable_health=False)
            event = BridgeEvent.model_validate_json(Path(args.event_file).read_text(encoding="utf-8"))
            workflow = await WorkflowService(config, runtime.store, runtime.targets).replay(
                args.workflow_id, event, args.mapped_record_id,
            )
            print(json.dumps({
                "workflow_id": workflow.workflow_id, "version": workflow.version,
                "status": workflow.status, "successful_replays": workflow.successful_replays,
            }, indent=2))
        finally:
            await runtime.close()
        return
    if args.command == "reconcile":
        route = next((item for item in config.routes if item.name == args.route), None)
        if route is None:
            raise ValueError(f"Unknown route: {args.route}")
        try:
            await runtime.start(enable_health=False)
            queued = await Reconciler(runtime).reconcile(route, args.limit)
            print(json.dumps({"route": route.name, "corrections_queued": len(queued), "event_ids": queued}, indent=2))
        finally:
            await runtime.close()
        return
    if args.command == "replay":
        try:
            await runtime.start(enable_health=False)
            event = await runtime.store.replay_dead_letter(args.route, args.event_id)
            if event is None:
                raise ValueError("No unresolved dead letter exists for that route and event ID")
            await runtime.bus.publish(event)
            print(json.dumps({"replayed": True, "route": args.route, "event_id": args.event_id}, indent=2))
        finally:
            await runtime.close()
        return
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signal_name, stop.set)
    selected = set(args.platform) if getattr(args, "platform", None) else None
    await runtime.run(stop, args.workload, selected_platforms=selected)


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        asyncio.run(execute(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
