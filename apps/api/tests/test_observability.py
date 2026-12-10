"""Testes de tracing/observabilidade (sem rede e sem banco)."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import MutableMapping
from typing import Any, cast

import pytest
import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import (
    InMemoryLogRecordExporter,
    LogRecordExportResult,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.metrics.export import MetricExportResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision
from pydantic import ValidationError
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration

from app.core.config import Settings, settings
from app.core.logging import add_trace_context, get_logger
from app.core.middleware import TraceIdMiddleware
from app.core.observability import (
    JobTimer,
    attach_trace_id_to_sentry,
    build_otel_log_handler,
    build_resource,
    build_sampler,
    current_trace_id,
    extract_trace_context,
    inject_trace_context,
    otlp_signal_endpoint,
    otlp_timeout_seconds,
    parse_otlp_headers,
    parse_resource_attributes,
    record_job_metric,
    setup_logs,
    setup_metrics,
    setup_observability,
    shutdown_tracing,
)
from app.db.session import engine


def _tracer_with_exporter() -> tuple[trace.Tracer, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("test"), exporter


def test_build_resource_identity() -> None:
    resource = build_resource(settings)

    assert resource.attributes["service.name"] == settings.app_name
    assert resource.attributes["service.version"] == settings.app_version
    assert resource.attributes["deployment.environment"] == settings.app_env
    assert resource.attributes["service.namespace"] == settings.effective_otel_namespace


def test_build_sampler_always_off_drops() -> None:
    sampler = build_sampler(settings.model_copy(update={"otel_traces_sampler": "always_off"}))

    assert sampler.should_sample(Context(), 0x1234, "test").decision is Decision.DROP


def test_build_sampler_traceidratio_respects_ratio() -> None:
    off = build_sampler(
        settings.model_copy(
            update={"otel_traces_sampler": "traceidratio", "otel_sample_ratio": 0.0}
        )
    )
    on = build_sampler(
        settings.model_copy(
            update={"otel_traces_sampler": "traceidratio", "otel_sample_ratio": 1.0}
        )
    )

    assert off.should_sample(Context(), 0x1234, "test").decision is Decision.DROP
    assert on.should_sample(Context(), 0x1234, "test").decision is Decision.RECORD_AND_SAMPLE


def test_inject_extract_roundtrip() -> None:
    tracer, exporter = _tracer_with_exporter()

    with tracer.start_as_current_span("parent") as span:
        expected_trace_id = format(span.get_span_context().trace_id, "032x")
        payload = inject_trace_context({"to": "a@b.com"})

    assert payload["to"] == "a@b.com"
    extracted = trace.get_current_span(extract_trace_context(payload))
    assert format(extracted.get_span_context().trace_id, "032x") == expected_trace_id
    assert len(exporter.get_finished_spans()) == 1


def test_current_trace_id_none_outside_span() -> None:
    assert current_trace_id() is None


def test_current_trace_id_inside_span() -> None:
    tracer, _ = _tracer_with_exporter()

    with tracer.start_as_current_span("current") as span:
        expected = format(span.get_span_context().trace_id, "032x")
        assert current_trace_id() == expected


def test_add_trace_context_without_span() -> None:
    event = add_trace_context(None, "info", {})

    assert event == {"trace_id": None, "span_id": None}


def test_add_trace_context_with_span() -> None:
    tracer, _ = _tracer_with_exporter()

    with tracer.start_as_current_span("log") as span:
        span_context = span.get_span_context()
        event = add_trace_context(None, "info", {})

    assert event["trace_id"] == format(span_context.trace_id, "032x")
    assert event["span_id"] == format(span_context.span_id, "016x")


def test_inject_trace_context_without_existing_key() -> None:
    assert inject_trace_context({"to": "a@b.com"})["to"] == "a@b.com"


def test_extract_trace_context_missing_returns_none() -> None:
    context = extract_trace_context({"to": "a@b.com"})

    assert not trace.get_current_span(context).get_span_context().is_valid


def test_setup_metrics_disabled_without_endpoint() -> None:
    assert setup_metrics() is None


def test_setup_logs_disabled_without_endpoint() -> None:
    assert setup_logs() is None


def test_parse_otlp_headers_preserves_equals_in_values() -> None:
    raw = "Authorization=Bearer abc==, X-Custom = val=1 , invalid, =missing"
    assert parse_otlp_headers(raw) == {
        "Authorization": "Bearer abc==",
        "X-Custom": "val=1",
    }
    assert parse_otlp_headers(None) == {}


def test_parse_resource_attributes() -> None:
    raw = "deployment.environment=prod, cloud.provider=garacloud"
    assert parse_resource_attributes(raw) == {
        "deployment.environment": "prod",
        "cloud.provider": "garacloud",
    }


def test_build_resource_respects_otel_service_name_and_attributes() -> None:
    custom = settings.model_copy(
        update={
            "otel_service_name": "meu-projeto-api",
            "otel_resource_attributes": "cloud.provider=garacloud,deployment.environment=prod",
        }
    )
    resource = build_resource(custom)

    assert resource.attributes["service.name"] == "meu-projeto-api"
    assert resource.attributes["cloud.provider"] == "garacloud"
    assert resource.attributes["deployment.environment"] == "prod"


def test_otlp_signal_endpoint_resolves_paths() -> None:
    assert (
        otlp_signal_endpoint("https://otlp.observability.example.com", "traces")
        == "https://otlp.observability.example.com/v1/traces"
    )
    assert (
        otlp_signal_endpoint("https://otlp.observability.example.com/", "metrics")
        == "https://otlp.observability.example.com/v1/metrics"
    )
    assert (
        otlp_signal_endpoint("https://otlp.observability.example.com/v1/logs", "logs")
        == "https://otlp.observability.example.com/v1/logs"
    )


def test_otlp_timeout_seconds() -> None:
    assert otlp_timeout_seconds(5000) == 5.0
    assert otlp_timeout_seconds(0) == 0.1


def test_attach_trace_id_to_sentry_adds_tag_only_inside_span() -> None:
    outside = attach_trace_id_to_sentry({"message": "boom"}, {})
    assert "tags" not in outside

    tracer, _ = _tracer_with_exporter()
    with tracer.start_as_current_span("err") as span:
        expected = format(span.get_span_context().trace_id, "032x")
        inside = attach_trace_id_to_sentry({"message": "boom"}, {})

    assert inside["tags"]["trace_id"] == expected


def test_job_timer_and_metrics_recording() -> None:
    # Não deve levantar exceções mesmo com meter padrão
    record_job_metric("email.send", "success", duration_s=0.05)
    record_job_metric("email.send", "retry")

    with JobTimer("test.job"):
        pass


def test_build_otel_log_handler_filters_structlog_internals_without_warnings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exporter = InMemoryLogRecordExporter()
    log_provider = LoggerProvider()
    log_provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = build_otel_log_handler(log_provider, logging.INFO)
    tracer, _ = _tracer_with_exporter()

    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with tracer.start_as_current_span("log-span") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            get_logger("test.otel").info("evento limpo", user_id=42)
    finally:
        root.removeHandler(handler)
        log_provider.shutdown()

    stderr = capsys.readouterr().err
    assert "Invalid type" not in stderr
    assert "recursive logging" not in stderr

    records = exporter.get_finished_logs()
    assert len(records) == 1
    log_record = records[0].log_record
    assert isinstance(log_record.body, str)
    assert f"trace_id={expected_trace}" in log_record.body
    assert "evento limpo" in log_record.body
    attrs = dict(log_record.attributes or {})
    assert "_logger" not in attrs
    assert "_name" not in attrs


@pytest.mark.asyncio
async def test_unhandled_500_preserves_x_trace_id_and_sentry_tag() -> None:
    span_exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(span_exporter))

    sentry_events: list[dict[str, Any]] = []

    def _capture_only(event: dict[str, Any], hint: Any) -> None:
        sentry_events.append(attach_trace_id_to_sentry(event, hint))

    sentry_sdk.init(
        dsn="https://public@errors.observability.example.com/1",
        integrations=[StarletteIntegration(), FastApiIntegration()],
        before_send=cast("Any", _capture_only),
        traces_sample_rate=0.0,
    )

    test_app = FastAPI()
    test_app.add_middleware(TraceIdMiddleware)

    @test_app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("boom")

    @test_app.exception_handler(Exception)
    async def unhandled(request: Request, _exc: Exception) -> JSONResponse:
        trace_id = getattr(request.state, "trace_id", None) or current_trace_id()
        headers = {"X-Trace-Id": trace_id} if isinstance(trace_id, str) else None
        return JSONResponse(status_code=500, content={"detail": "internal error"}, headers=headers)

    FastAPIInstrumentor.instrument_app(test_app, tracer_provider=provider)

    messages: list[MutableMapping[str, Any]] = []
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/boom",
        "raw_path": b"/boom",
        "query_string": b"",
        "headers": [],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg: MutableMapping[str, Any]) -> None:
        messages.append(msg)

    try:
        with contextlib.suppress(RuntimeError):
            await test_app(scope, receive, send)
    finally:
        FastAPIInstrumentor.uninstrument_app(test_app)
        provider.shutdown()
        sentry_sdk.init(dsn=None)

    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    assert start["status"] == 500
    assert "x-trace-id" in headers
    assert len(headers["x-trace-id"]) == 32

    assert len(sentry_events) == 1
    assert sentry_events[0]["tags"]["trace_id"] == headers["x-trace-id"]


@pytest.mark.parametrize(
    "field_name",
    [
        "otel_exporter_otlp_timeout",
        "otel_bsp_max_queue_size",
        "otel_bsp_max_export_batch_size",
        "otel_bsp_schedule_delay",
    ],
)
def test_settings_rejects_non_positive_otel_limits(field_name: str) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({field_name: 0})


def test_setup_observability_installs_single_structlog_safe_handler(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`setup_observability` não pode anexar um `LoggingHandler` cru além do `_StructlogSafeLoggingHandler`."""

    def _const_export(result: Any) -> Any:
        def _export(*_args: Any, **_kwargs: Any) -> Any:
            return result

        return _export

    monkeypatch.setattr(settings, "otel_exporter_otlp_endpoint", "http://127.0.0.1:4318")
    monkeypatch.setattr(OTLPSpanExporter, "export", _const_export(SpanExportResult.SUCCESS))
    monkeypatch.setattr(OTLPMetricExporter, "export", _const_export(MetricExportResult.SUCCESS))
    monkeypatch.setattr(OTLPLogExporter, "export", _const_export(LogRecordExportResult.SUCCESS))

    test_app = FastAPI()
    root = logging.getLogger()
    handlers_before = list(root.handlers)
    try:
        provider = setup_observability(test_app)
        assert provider is not None
        get_logger("test.setup_observability").info("log limpo", user_id=42)

        otel_handlers = [h for h in root.handlers if isinstance(h, LoggingHandler)]
        assert len(otel_handlers) == 1
        assert type(otel_handlers[0]).__name__ == "_StructlogSafeLoggingHandler"
    finally:
        FastAPIInstrumentor.uninstrument_app(test_app)
        SQLAlchemyInstrumentor().uninstrument(engine=engine.sync_engine)
        LoggingInstrumentor().uninstrument()
        shutdown_tracing()
        # `setup_logs()` troca os handlers do root; restaurá-los evita que os testes
        # seguintes exportem logs para o endpoint OTLP instalado pelo monkeypatch.
        root.handlers = handlers_before

    stderr = capsys.readouterr().err
    assert "Invalid type" not in stderr
    assert "recursive logging" not in stderr
