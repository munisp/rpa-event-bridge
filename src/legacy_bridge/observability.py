from __future__ import annotations

import json
import socket
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from .models import utc_now
from .telemetry import increment

EVENTS_PUBLISHED = Counter("legacy_bridge_events_published_total", "Events published", ["system", "event_type"])
EVENTS_APPLIED = Counter("legacy_bridge_events_applied_total", "Target updates completed", ["route"])
EVENT_RETRIES = Counter("legacy_bridge_event_retries_total", "Target retries", ["route"])
EVENTS_DEAD = Counter("legacy_bridge_dead_letters_total", "Events sent to dead letter", ["route"])
ECHOES = Counter("legacy_bridge_echoes_suppressed_total", "Write echoes suppressed", ["system"])
POLL_FAILURES = Counter("legacy_bridge_poll_failures_total", "Source polling failures", ["system"])
AUTH_FAILURES = Counter("legacy_bridge_auth_failures_total", "Legacy authentication failures", ["system"])
DOCUMENTS_COMPLETED = Counter("legacy_bridge_documents_completed_total", "Documents analyzed", ["engine"])
DOCUMENTS_FAILED = Counter("legacy_bridge_documents_failed_total", "Document processing failures", ["reason"])
TARGET_LATENCY = Histogram("legacy_bridge_target_apply_seconds", "Target UI apply duration", ["route"])
DOCUMENT_LATENCY = Histogram("legacy_bridge_document_analysis_seconds", "Document analysis duration", ["engine"])
LISTENER_HEALTH = Gauge("legacy_bridge_listener_healthy", "Current listener health", ["system"])
AUTH_HEALTH = Gauge("legacy_bridge_authenticated", "Current legacy authentication state", ["system"])
SYNTHETIC_SUCCESS = Counter("legacy_bridge_synthetic_success_total", "Successful synthetic transactions", ["route"])
SYNTHETIC_FAILURE = Counter("legacy_bridge_synthetic_failure_total", "Failed synthetic transactions", ["route"])
SYNTHETIC_LATENCY = Histogram("legacy_bridge_synthetic_seconds", "Synthetic transaction duration", ["route"])
API_REQUESTS = Counter("legacy_bridge_api_requests_total", "Public API requests", ["method", "route", "status"])
RPA_JOBS = Counter("legacy_bridge_openrpa_jobs_total", "OpenRPA jobs", ["target", "result"])
CIRCUIT_STATE = Gauge(
    "legacy_bridge_platform_circuit_state",
    "Current platform circuit state: 0 closed, 1 open, 2 half-open",
    ["platform"],
)
CIRCUIT_TRANSITIONS = Counter(
    "legacy_bridge_platform_circuit_transitions_total",
    "Platform circuit state transitions",
    ["platform", "state"],
)
CIRCUIT_REJECTED = Counter(
    "legacy_bridge_platform_circuit_rejected_total",
    "Calls deferred because a platform circuit was not closed",
    ["platform", "role"],
)

CIRCUIT_STATES = {"closed": 0, "open": 1, "half_open": 2}


def observe_circuit(platform: str, state: str, *, transitioned: bool = False) -> None:
    """Expose only bounded platform/state labels; never event or record identifiers."""
    CIRCUIT_STATE.labels(platform).set(CIRCUIT_STATES[state])
    if transitioned:
        CIRCUIT_TRANSITIONS.labels(platform, state).inc()
        increment("legacy_bridge_platform_circuit_transitions_total", {
            "platform": platform, "state": state,
        })


class HealthState:
    def __init__(self, stale_after_seconds: float):
        self.instance_id = socket.gethostname()
        self.stale_after = timedelta(seconds=stale_after_seconds)
        self.started_at = utc_now()
        self.last_heartbeat = self.started_at
        self.ready = False
        self.listeners: dict[str, dict[str, Any]] = {}
        self.authentication: dict[str, dict[str, Any]] = {}

    def heartbeat(self) -> None:
        self.last_heartbeat = utc_now()

    def listener_success(self, system: str) -> None:
        self.listeners[system] = {"last_success": utc_now(), "last_error": None}
        LISTENER_HEALTH.labels(system).set(1)

    def listener_failure(self, system: str, error: str) -> None:
        previous = self.listeners.get(system, {})
        self.listeners[system] = {
            "last_success": previous.get("last_success"), "last_error": error, "last_failure": utc_now(),
        }
        LISTENER_HEALTH.labels(system).set(0)

    def auth_status(self, system: str, authenticated: bool, detail: str = "") -> None:
        self.authentication[system] = {
            "authenticated": authenticated, "detail": detail, "checked_at": utc_now(),
        }
        AUTH_HEALTH.labels(system).set(1 if authenticated else 0)

    def snapshot(self) -> dict[str, Any]:
        now = utc_now()
        listeners = {}
        stale = []
        for system, state in self.listeners.items():
            last_success = state.get("last_success")
            is_stale = last_success is None or now - last_success > self.stale_after
            listeners[system] = {
                **{k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in state.items()},
                "stale": is_stale,
            }
            if is_stale:
                stale.append(system)
        unauthenticated = [s for s, state in self.authentication.items() if not state["authenticated"]]
        return {
            "instance": self.instance_id,
            "started_at": self.started_at.isoformat(),
            "last_heartbeat": self.last_heartbeat.isoformat(),
            "ready": self.ready and not stale and not unauthenticated,
            "stale_listeners": stale,
            "unauthenticated_systems": unauthenticated,
            "listeners": listeners,
            "authentication": {
                system: {**state, "checked_at": state["checked_at"].isoformat()}
                for system, state in self.authentication.items()
            },
        }


class HealthServer:
    def __init__(self, host: str, port: int, state: HealthState):
        self.host = host
        self.port = port
        self.state = state
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        health = self.state

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/metrics":
                    body = generate_latest()
                    self.send_response(200)
                    self.send_header("Content-Type", CONTENT_TYPE_LATEST)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path not in {"/live", "/ready", "/health"}:
                    self.send_error(404)
                    return
                snapshot = health.snapshot()
                status = 200
                if self.path == "/ready" and not snapshot["ready"]:
                    status = 503
                body = json.dumps(snapshot, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, name="health-http", daemon=True)
        self.thread.start()

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
