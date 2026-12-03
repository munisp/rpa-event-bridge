from __future__ import annotations

import functools
import logging
import os
import socket
import threading
from typing import Any, Callable

from opentelemetry import metrics, trace
from opentelemetry.propagate import inject
from opentelemetry.trace import SpanKind

from .config import TelemetryConfig

_TRACER_NAME = "legacy_bridge"
_lock = threading.Lock()
_configured = False
_instruments: dict[tuple[str, str], Any] = {}


def configure_telemetry(config: TelemetryConfig, component: str) -> None:
    """Configure OTLP traces, metrics, and optional logs once per process."""
    global _configured
    if not config.enabled:
        return
    with _lock:
        if _configured:
            return
        from opentelemetry._logs import set_logger_provider
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXInstrumentor
        from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio

        endpoint = config.otlp_endpoint.rstrip("/")
        resource = Resource.create({
            "service.name": f"{config.service_name}-{component}",
            "service.namespace": config.service_name,
            "service.version": "3.0.0",
            "service.instance.id": os.environ.get("POD_NAME", socket.gethostname()),
            "deployment.environment.name": config.environment,
            "bridge.component": component,
        })
        tracer_provider = TracerProvider(
            resource=resource, sampler=ParentBasedTraceIdRatio(config.sample_ratio)
        )
        tracer_provider.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces")
        ))
        trace.set_tracer_provider(tracer_provider)
        meter_provider = MeterProvider(
            resource=resource,
            metric_readers=[PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics")
            )],
        )
        metrics.set_meter_provider(meter_provider)
        if config.export_logs:
            logger_provider = LoggerProvider(resource=resource)
            logger_provider.add_log_record_processor(BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=f"{endpoint}/v1/logs")
            ))
            set_logger_provider(logger_provider)
            handler = LoggingHandler(level=logging.NOTSET, logger_provider=logger_provider)
            logging.getLogger().addHandler(handler)
        HTTPXInstrumentor().instrument()
        AsyncPGInstrumentor().instrument()
        _configured = True


def traced_async(name: str, component: str, kind: SpanKind = SpanKind.INTERNAL) -> Callable:
    """Instrument an async boundary without capturing payloads or credentials."""
    def decorator(function: Callable) -> Callable:
        @functools.wraps(function)
        async def wrapper(*args, **kwargs):
            with trace.get_tracer(_TRACER_NAME).start_as_current_span(
                name, kind=kind, attributes={"bridge.component": component}
            ):
                return await function(*args, **kwargs)
        return wrapper
    return decorator


def trace_attributes(**attributes: Any) -> None:
    trace.get_current_span().set_attributes({
        key: value for key, value in attributes.items() if value is not None
    })


def propagation_headers() -> dict[str, str]:
    carrier: dict[str, str] = {}
    inject(carrier)
    return carrier


def increment(name: str, attributes: dict[str, Any] | None = None, value: int = 1) -> None:
    key = ("counter", name)
    instrument = _instruments.get(key)
    if instrument is None:
        instrument = metrics.get_meter(_TRACER_NAME).create_counter(name)
        _instruments[key] = instrument
    instrument.add(value, attributes or {})


def duration(name: str, seconds: float, attributes: dict[str, Any] | None = None) -> None:
    key = ("histogram", name)
    instrument = _instruments.get(key)
    if instrument is None:
        instrument = metrics.get_meter(_TRACER_NAME).create_histogram(name, unit="s")
        _instruments[key] = instrument
    instrument.record(seconds, attributes or {})


def flush_telemetry() -> None:
    for provider in (trace.get_tracer_provider(), metrics.get_meter_provider()):
        flush = getattr(provider, "force_flush", None)
        if flush is not None:
            flush(timeout_millis=3000)
