"""Structured JSON logging (structlog) and OpenTelemetry distributed tracing."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter

from omnicare_agent.config import get_settings
from omnicare_agent.pii import default_redactor

_CONFIGURED = False
_TRACER_PROVIDER: TracerProvider | None = None


def _inject_trace_context(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Attach active OpenTelemetry trace_id and span_id to every JSON log entry."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def _redact_log_event(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Scrub PII from every field before JSON serialization."""
    return default_redactor.redact_payload(event_dict)


def configure_observability(
    *,
    span_exporter: SpanExporter | None = None,
    force: bool = False,
) -> TracerProvider:
    """Initialize structured JSON logging and OpenTelemetry tracing once per process.

    Args:
        span_exporter: Optional custom OpenTelemetry SpanExporter (e.g., InMemorySpanExporter
            in unit tests or OTLP/Cloud Trace exporter in production).
        force: If True, reconfigure providers (useful for isolated unit test runs).

    Returns:
        Active OpenTelemetry TracerProvider.
    """
    global _CONFIGURED, _TRACER_PROVIDER
    settings = get_settings()

    if not _CONFIGURED or force:
        level = getattr(logging, settings.log_level.upper(), logging.INFO)
        logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level, force=force)

        structlog.configure(
            processors=[
                structlog.contextvars.merge_contextvars,
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
                _inject_trace_context,
                _redact_log_event,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(level),
            logger_factory=structlog.PrintLoggerFactory(),
            cache_logger_on_first_use=False,
        )

        resource = Resource.create({"service.name": settings.otel_service_name})
        provider = TracerProvider(resource=resource)
        if span_exporter is not None:
            provider.add_span_processor(SimpleSpanProcessor(span_exporter))
        _TRACER_PROVIDER = provider
        trace.set_tracer_provider(provider)
        _CONFIGURED = True
    elif span_exporter is not None and _TRACER_PROVIDER is not None:
        _TRACER_PROVIDER.add_span_processor(SimpleSpanProcessor(span_exporter))

    assert _TRACER_PROVIDER is not None
    return _TRACER_PROVIDER


def get_logger(name: str) -> Any:
    """Return a structlog JSON logger bound to module `name`."""
    if not _CONFIGURED:
        configure_observability()
    return structlog.get_logger(name)


def get_tracer(name: str = "omnicare_agent") -> trace.Tracer:
    """Return an OpenTelemetry tracer backed by the configured TracerProvider."""
    if not _CONFIGURED:
        configure_observability()
    assert _TRACER_PROVIDER is not None
    return _TRACER_PROVIDER.get_tracer(name)
