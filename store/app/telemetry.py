"""OpenTelemetry setup: traces, metrics and logs exported over OTLP/HTTP.

Export is switched on when OTEL_EXPORTER_OTLP_ENDPOINT is set (docker-compose
sets it to the OTel Collector). Without it -- e.g. in unit tests or CI -- the
app runs normally and telemetry calls are cheap no-ops.
"""
from __future__ import annotations

import logging
import os

from opentelemetry import metrics, trace

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "freshcart-store")

log = logging.getLogger("freshcart")
tracer = trace.get_tracer("freshcart.store")
meter = metrics.get_meter("freshcart.store")

# ---- metric instruments (bound to the real provider once setup_telemetry runs)
http_requests = meter.create_counter(
    "store.http.requests", description="HTTP requests served by the store API"
)
http_duration = meter.create_histogram(
    "store.http.request.duration", unit="ms", description="Store API request latency"
)
orders_placed = meter.create_counter("store.orders", description="Orders by outcome")
revenue_inr = meter.create_counter("store.revenue.inr", description="Revenue in rupees")
checkout_failures = meter.create_counter(
    "store.checkout.failures", description="Failed checkouts by reason"
)
low_stock_events = meter.create_counter(
    "store.low_stock.events", description="Times a product dropped to low stock"
)
cart_value_inr = meter.create_histogram(
    "store.cart.value.inr", description="Value of priced carts in rupees"
)

_configured = False


def setup_telemetry() -> None:
    """Install SDK providers and OTLP exporters. Safe to call more than once."""
    global _configured
    if _configured:
        return
    _configured = True

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        log.info("OTEL_EXPORTER_OTLP_ENDPOINT not set; telemetry export disabled")
        return

    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {
            "service.name": SERVICE_NAME,
            "service.version": os.getenv("APP_VERSION", "0.1.0"),
            "deployment.environment": os.getenv("DEPLOY_ENV", "local"),
        }
    )

    # Traces -> Collector -> Tempo
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)

    # Metrics -> Collector -> Prometheus
    reader = PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=10_000)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))

    # Logs -> Collector -> Loki (each record carries trace_id / span_id)
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logger_provider)
    logging.getLogger().addHandler(LoggingHandler(level=logging.INFO, logger_provider=logger_provider))

    log.info("Telemetry export enabled for service %s", SERVICE_NAME)


def instrument_app(app, engine) -> None:
    """Auto-instrument FastAPI routes and SQLAlchemy queries."""
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,static")
    SQLAlchemyInstrumentor().instrument(engine=engine)


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None
