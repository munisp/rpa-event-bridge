from __future__ import annotations

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from legacy_bridge import telemetry
from legacy_bridge.config import TelemetryConfig


async def test_async_span_attributes_and_w3c_trace_propagation(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("telemetry-test")
    monkeypatch.setattr(telemetry.trace, "get_tracer", lambda _: tracer)

    @telemetry.traced_async("test.child", "test-component")
    async def child():
        telemetry.trace_attributes(bridge_event_id="event-1", optional_value=None)
        return telemetry.propagation_headers()

    with tracer.start_as_current_span("test.parent") as parent:
        headers = await child()
        expected_trace_id = format(parent.get_span_context().trace_id, "032x")

    parts = headers["traceparent"].split("-")
    assert parts[0] == "00"
    assert parts[1] == expected_trace_id
    spans = exporter.get_finished_spans()
    child_span = next(span for span in spans if span.name == "test.child")
    parent_span = next(span for span in spans if span.name == "test.parent")
    assert child_span.parent is not None
    assert child_span.parent.span_id == parent_span.context.span_id
    assert child_span.attributes["bridge.component"] == "test-component"
    assert child_span.attributes["bridge_event_id"] == "event-1"
    assert "optional_value" not in child_span.attributes


async def test_telemetry_disabled_is_a_noop_and_application_code_still_runs():
    telemetry.configure_telemetry(TelemetryConfig(enabled=False), "test")

    @telemetry.traced_async("disabled.span", "test")
    async def operation():
        return "ok"

    assert await operation() == "ok"
    telemetry.increment("disabled_counter", {"result": "ok"})
    telemetry.duration("disabled_duration_seconds", 0.01)


def test_metric_helpers_reuse_counter_and_histogram_instruments(monkeypatch):
    class Instrument:
        def __init__(self):
            self.calls = []

        def add(self, value, attributes):
            self.calls.append(("add", value, attributes))

        def record(self, value, attributes):
            self.calls.append(("record", value, attributes))

    class Meter:
        def __init__(self):
            self.counter = Instrument()
            self.histogram = Instrument()

        def create_counter(self, name):
            assert name == "bridge_test_total"
            return self.counter

        def create_histogram(self, name, unit):
            assert (name, unit) == ("bridge_test_seconds", "s")
            return self.histogram

    meter = Meter()
    monkeypatch.setattr(telemetry, "_instruments", {})
    monkeypatch.setattr(telemetry.metrics, "get_meter", lambda _: meter)
    telemetry.increment("bridge_test_total", {"result": "ok"}, 2)
    telemetry.increment("bridge_test_total")
    telemetry.duration("bridge_test_seconds", 0.25, {"route": "route-a"})
    assert meter.counter.calls == [
        ("add", 2, {"result": "ok"}), ("add", 1, {}),
    ]
    assert meter.histogram.calls == [
        ("record", 0.25, {"route": "route-a"}),
    ]
