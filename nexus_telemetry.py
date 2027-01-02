"""Bounded metric labels and opt-in tracing without payload capture."""

import json
import logging
import os
from time import perf_counter

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

log = logging.getLogger("nexus.access")
if not log.handlers:
    log.addHandler(logging.StreamHandler())
log.setLevel(logging.INFO)
log.propagate = False


class Telemetry:
    def __init__(self, exporter=None):
        self.registry = registry = CollectorRegistry()
        self.requests = Counter(
            "nexus_requests", "Gateway requests", ["route", "status"], registry=registry
        )
        self.latency = Histogram(
            "nexus_request_seconds", "End to end latency", ["route"], registry=registry
        )
        self.upstream = Histogram(
            "nexus_provider_seconds", "Provider latency", ["alias"], registry=registry
        )
        self.active = Gauge("nexus_in_flight", "Active provider calls", registry=registry)
        self.events = Counter("nexus_events", "Gateway outcomes", ["outcome"], registry=registry)
        self.tokens = Counter(
            "nexus_tokens", "Settled tokens", ["alias", "kind"], registry=registry
        )
        self.cost = Counter(
            "nexus_cost_micros", "Settled microdollars", ["alias"], registry=registry
        )
        self.daily_calls = Gauge(
            "nexus_daily_calls", "UTC day dispatches", ["state"], registry=registry
        )
        self.daily_cost = Gauge(
            "nexus_daily_micros", "UTC day ledger by state", ["state"], registry=registry
        )
        self.provider = TracerProvider(
            resource=Resource.create({"service.name": "nexus"}), shutdown_on_exit=False
        )
        if exporter is None and (
            os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
            or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        ):
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )

            exporter = OTLPSpanExporter(timeout=5)
        if exporter is not None:
            self.provider.add_span_processor(BatchSpanProcessor(exporter))
        self.tracer = self.provider.get_tracer("nexus.gateway")

    def span(self, name):
        return self.tracer.start_as_current_span(
            name, record_exception=False, set_status_on_exception=False
        )

    def update_ledger(self, rows):
        for state in ("pending", "done", "rejected", "unknown"):
            count, amount = rows.get(state, (0, 0))
            self.daily_calls.labels(state).set(count)
            self.daily_cost.labels(state).set(amount)

    def settled(self, alias, response, cost):
        usage = response["usage"]
        cached = usage["prompt_tokens_details"]["cached_tokens"]
        for kind, count in (
            ("input", usage["prompt_tokens"] - cached),
            ("cached", cached),
            ("output", usage["completion_tokens"]),
        ):
            self.tokens.labels(alias, kind).inc(count)
        self.cost.labels(alias).inc(cost)

    def record(self, route, status, start, trace_id, outcome):
        elapsed = perf_counter() - start
        self.requests.labels(route, str(status)).inc()
        self.latency.labels(route).observe(elapsed)
        self.events.labels(outcome).inc()
        if route not in {"health", "ready", "metrics"} or status >= 400:
            log.info(
                json.dumps(
                    {
                        "route": route,
                        "status": status,
                        "elapsed_ms": round(elapsed * 1000, 2),
                        "trace_id": trace_id,
                        "outcome": outcome,
                    }
                )
            )
