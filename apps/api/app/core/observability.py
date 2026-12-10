"""OpenTelemetry (OTLP HTTP/Protobuf + Logs) e Rustrak/Sentry opcional (AD-011).

Ativado quando `OTEL_EXPORTER_OTLP_ENDPOINT` ou `SENTRY_DSN` estão setados.
Sem env, é no-op — não custa nada.

Decisão: vendor-agnostic no app. No Modo B, exporta traces, métricas e logs via
OTLP HTTP/Protobuf (`gzip`, `Bearer`, timeouts curtos) e correlaciona erros no
Rustrak/Sentry via tag `trace_id`.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Mapping, MutableMapping
from typing import Any, Literal, cast

import structlog
from fastapi import FastAPI
from opentelemetry import _logs, metrics, trace
from opentelemetry.baggage.propagation import W3CBaggagePropagator
from opentelemetry.context import Context
from opentelemetry.metrics import Meter
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_OFF,
    ALWAYS_ON,
    ParentBased,
    Sampler,
    TraceIdRatioBased,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from app.core.config import Settings, settings
from app.core.logging import (
    add_trace_context,
    redact_pii,
    sanitize_log_attributes,
)
from app.jobs.log_redaction import ProcrastinateLogRedactionFilter

_tracer_provider: TracerProvider | None = None
_meter_provider: MeterProvider | None = None
_logger_provider: Any = None
_otel_log_handler: logging.Handler | None = None


def _parse_kv_pairs(raw: str | None) -> dict[str, str]:
    """Parseia lista `k=v,k2=v2` preservando `=` dentro do valor (ex.: base64/tokens)."""
    if not raw:
        return {}
    result: dict[str, str] = {}
    for item in raw.split(","):
        entry = item.strip()
        if not entry or "=" not in entry:
            continue
        key, value = entry.split("=", 1)
        clean_key = key.strip()
        if clean_key:
            result[clean_key] = value.strip()
    return result


def parse_otlp_headers(raw: str | None) -> dict[str, str]:
    """Converte `OTEL_EXPORTER_OTLP_HEADERS` (`k=v,...`) em dict para o exporter HTTP."""
    return _parse_kv_pairs(raw)


def parse_resource_attributes(raw: str | None) -> dict[str, str]:
    """Converte `OTEL_RESOURCE_ATTRIBUTES` (`k=v,...`) em atributos de Resource."""
    return _parse_kv_pairs(raw)


def otlp_signal_endpoint(
    base_endpoint: str,
    signal: Literal["traces", "metrics", "logs"],
) -> str:
    """Resolve URL explícita `/v1/<signal>` para os exporters OTLP HTTP do SDK Python."""
    base = base_endpoint.strip().rstrip("/")
    suffix = f"/v1/{signal}"
    if base.endswith(suffix):
        return base
    return f"{base}{suffix}"


def otlp_timeout_seconds(timeout_ms: int) -> float:
    """Converte `OTEL_EXPORTER_OTLP_TIMEOUT` (ms) para segundos com piso seguro."""
    return max(0.1, timeout_ms / 1000.0)


def _otlp_compression() -> Any:
    from opentelemetry.exporter.otlp.proto.http import Compression

    if settings.otel_exporter_otlp_compression == "none":
        return Compression.NoCompression
    return Compression.Gzip


def build_resource(config: Settings | None = None) -> Resource:
    """Resource com a identidade do serviço (app, versão, ambiente e atributos extras)."""
    cfg = config if config is not None else settings
    attributes: dict[str, str] = {
        SERVICE_NAME: cfg.otel_service_name or cfg.app_name,
        "service.version": cfg.app_version,
        "deployment.environment": cfg.app_env,
        "service.namespace": cfg.effective_otel_namespace,
    }
    attributes.update(parse_resource_attributes(cfg.otel_resource_attributes))
    return Resource.create(attributes)


def build_sampler(config: Settings | None = None) -> Sampler:
    """Mapeia `OTEL_TRACES_SAMPLER` para o sampler do SDK.

    Valores aceitos: "always_on", "always_off", "traceidratio" e
    "parentbased_traceidratio". Ausente → parentbased_traceidratio.
    """
    cfg = config if config is not None else settings
    name = (cfg.otel_traces_sampler or "").lower().replace("-", "_")
    ratio = cfg.otel_sample_ratio

    if name == "always_on":
        return ALWAYS_ON
    if name == "always_off":
        return ALWAYS_OFF
    if name == "traceidratio":
        return TraceIdRatioBased(ratio)
    return ParentBased(TraceIdRatioBased(ratio))


def setup_tracing() -> TracerProvider | None:
    """Configura propagator e provider OTLP HTTP (API ou worker). Retorna None se desligado.

    O propagator W3C é sempre instalado, mesmo sem exporter, para que o
    contexto de entrada (`traceparent`) alimente logs e spans manuais.
    """
    global _tracer_provider  # noqa: PLW0603 (singleton do provider do processo)

    set_global_textmap(
        CompositePropagator([TraceContextTextMapPropagator(), W3CBaggagePropagator()])
    )

    if _tracer_provider is not None:
        return _tracer_provider
    if not settings.otel_exporter_otlp_endpoint:
        return None

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    exporter = OTLPSpanExporter(
        endpoint=otlp_signal_endpoint(settings.otel_exporter_otlp_endpoint, "traces"),
        headers=parse_otlp_headers(settings.otel_exporter_otlp_headers) or None,
        timeout=otlp_timeout_seconds(settings.otel_exporter_otlp_timeout),
        compression=_otlp_compression(),
    )
    provider = TracerProvider(
        resource=build_resource(settings),
        sampler=build_sampler(settings),
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            exporter,
            max_queue_size=settings.otel_bsp_max_queue_size,
            max_export_batch_size=settings.otel_bsp_max_export_batch_size,
            schedule_delay_millis=settings.otel_bsp_schedule_delay,
        )
    )
    trace.set_tracer_provider(provider)
    _tracer_provider = provider
    return provider


def setup_metrics() -> MeterProvider | None:
    """Configura MeterProvider OTLP HTTP para API ou worker. Retorna None se desligado."""
    global _meter_provider  # noqa: PLW0603

    if _meter_provider is not None:
        return _meter_provider
    if not settings.otel_exporter_otlp_endpoint:
        return None

    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

    exporter = OTLPMetricExporter(
        endpoint=otlp_signal_endpoint(settings.otel_exporter_otlp_endpoint, "metrics"),
        headers=parse_otlp_headers(settings.otel_exporter_otlp_headers) or None,
        timeout=otlp_timeout_seconds(settings.otel_exporter_otlp_timeout),
        compression=_otlp_compression(),
    )
    reader = PeriodicExportingMetricReader(exporter, export_interval_millis=30000)
    provider = MeterProvider(
        resource=build_resource(settings),
        metric_readers=[reader],
    )
    metrics.set_meter_provider(provider)
    _meter_provider = provider
    return provider


def _render_otel_log_line(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> str:
    """Renderiza log limpo sem ANSI com `trace_id=` para correlação no Loki/Grafana."""
    level = str(event_dict.pop("level", "info")).upper()
    logger_name = str(event_dict.pop("logger", "root"))
    trace_id = event_dict.pop("trace_id", None)
    event_dict.pop("span_id", None)
    event_dict.pop("timestamp", None)
    exc_text = event_dict.pop("exception", None)
    event = str(event_dict.pop("event", ""))

    extras = " ".join(f"{k}={v!r}" for k, v in event_dict.items())
    parts = [f"{level} [{logger_name}]"]
    if trace_id:
        parts.append(f"trace_id={trace_id}")
    if event:
        parts.append(event)
    if extras:
        parts.append(extras)
    line = " ".join(parts)
    if exc_text:
        return f"{line}\n{exc_text}"
    return line


def build_otel_log_handler(logger_provider: Any, level: int) -> logging.Handler:
    """Cria `LoggingHandler` compatível com `structlog` sem vazar `_logger`/`_name`."""
    from opentelemetry.instrumentation.logging.handler import LoggingHandler

    class _StructlogSafeLoggingHandler(LoggingHandler):
        def _get_attributes(self, record: logging.LogRecord) -> tuple[dict[str, Any], str | None]:
            attributes, event_name = super()._get_attributes(record)
            # `ProcessorFormatter.wrap_for_formatter` injeta `_logger` (objeto não serializável)
            # e `_name` no LogRecord; filtrá-los evita warning + recursão no OTel SDK.
            attributes.pop("_logger", None)
            attributes.pop("_name", None)
            return sanitize_log_attributes(attributes, logger_name=record.name), event_name

    handler = _StructlogSafeLoggingHandler(level=level, logger_provider=logger_provider)
    handler.addFilter(ProcrastinateLogRedactionFilter())
    foreign_chain: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        cast("structlog.types.Processor", add_trace_context),
        cast("structlog.types.Processor", redact_pii),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    processors: list[structlog.types.Processor] = [
        structlog.stdlib.ProcessorFormatter.remove_processors_meta,
        _render_otel_log_line,
    ]
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=foreign_chain,
            processors=processors,
        )
    )
    return handler


def setup_logs() -> Any | None:
    """Configura exportação OTLP HTTP de logs para Alloy/Loki. Retorna None se desligado."""
    global _logger_provider, _otel_log_handler  # noqa: PLW0603

    if _logger_provider is not None:
        return _logger_provider
    if not settings.otel_exporter_otlp_endpoint:
        return None

    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    exporter = OTLPLogExporter(
        endpoint=otlp_signal_endpoint(settings.otel_exporter_otlp_endpoint, "logs"),
        headers=parse_otlp_headers(settings.otel_exporter_otlp_headers) or None,
        timeout=otlp_timeout_seconds(settings.otel_exporter_otlp_timeout),
        compression=_otlp_compression(),
    )
    provider = LoggerProvider(resource=build_resource(settings))
    provider.add_log_record_processor(
        BatchLogRecordProcessor(
            exporter,
            schedule_delay_millis=settings.otel_bsp_schedule_delay,
            max_export_batch_size=settings.otel_bsp_max_export_batch_size,
            max_queue_size=settings.otel_bsp_max_queue_size,
        )
    )
    _logs.set_logger_provider(provider)

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    handler = build_otel_log_handler(provider, level)
    logging.getLogger().addHandler(handler)

    _logger_provider = provider
    _otel_log_handler = handler
    return provider


def shutdown_tracing() -> None:
    """Flush + shutdown dos providers (evita perder spans, métricas e logs no container)."""
    global _tracer_provider, _meter_provider, _logger_provider, _otel_log_handler  # noqa: PLW0603
    if _otel_log_handler is not None:
        logging.getLogger().removeHandler(_otel_log_handler)
        _otel_log_handler = None
    if _logger_provider is not None:
        _logger_provider.shutdown()
        _logger_provider = None
    if _tracer_provider is not None:
        _tracer_provider.shutdown()
        _tracer_provider = None
    if _meter_provider is not None:
        _meter_provider.shutdown()
        _meter_provider = None


def get_meter(name: str = "app.meter") -> Meter:
    """Retorna um Meter globalmente registrado ou no-op."""
    return metrics.get_meter(name)


def setup_observability(app: FastAPI) -> TracerProvider | None:
    """Inicializa tracing, métricas e logs se `OTEL_EXPORTER_OTLP_ENDPOINT` estiver setado."""
    provider = setup_tracing()
    if provider is None:
        return None

    setup_metrics()
    setup_logs()

    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.logging import LoggingInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="api/v1/livez,api/v1/healthz")
    # `setup_logs()` já instalou o `_StructlogSafeLoggingHandler`. Sem
    # `enable_log_auto_instrumentation=False` o OTel anexa ao root logger um
    # segundo `LoggingHandler` cru, que vaza `_logger` (objeto não serializável)
    # e dispara recursão de logging dentro do SDK.
    LoggingInstrumentor().instrument(
        set_logging_format=False,
        enable_log_auto_instrumentation=False,
    )

    from app.db.session import engine

    # skip_dep_check=True: opentelemetry-instrumentation-sqlalchemy 0.66b2 declara <2.1.0,
    # mas SQLAlchemy 2.1.x é compatível (https://github.com/open-telemetry/opentelemetry-python-contrib/pull/5120).
    # Remover após upgrade do pacote.
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine, skip_dep_check=True)

    from app.core.logging import get_logger

    get_logger("otel").info(
        "observabilidade inicializada (otlp http: traces + métricas + logs)",
        endpoint=settings.otel_exporter_otlp_endpoint,
        sampler=settings.otel_traces_sampler,
        ratio=settings.otel_sample_ratio,
    )
    return provider


def bind_trace_id_to_sentry_scope(trace_id: str | None) -> None:
    """Grava `trace_id` no escopo corrente do Sentry ainda dentro do span da request."""
    if trace_id is None or "sentry_sdk" not in sys.modules:
        return
    import sentry_sdk

    if sentry_sdk.is_initialized():
        sentry_sdk.set_tag("trace_id", trace_id)


_SENTRY_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "cookie",
        "cpf",
        "current_password",
        "email",
        "new_password",
        "password",
        "pending_token",
        "phone",
        "secret",
        "set-cookie",
        "token",
        "x-forwarded-for",
        "x_forwarded_for",
    }
)


def _scrub_sentry_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        mapping_val = cast("Mapping[Any, Any]", value)
        cleaned: dict[str, Any] = {}
        for k, v in mapping_val.items():
            key_str = str(k)
            if key_str.strip().lower() in _SENTRY_SENSITIVE_KEYS:
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = _scrub_sentry_value(v)
        return cleaned
    if isinstance(value, list):
        list_val = cast("list[Any]", value)
        return [_scrub_sentry_value(item) for item in list_val]
    return value


def scrub_sentry_event(event: dict[str, Any], _hint: Any) -> dict[str, Any]:
    """Remove PII/credenciais de eventos Sentry/Rustrak antes do envio."""
    request_data = event.get("request")
    if isinstance(request_data, Mapping):
        req_clean: dict[str, Any] = dict(cast("Mapping[str, Any]", request_data))
        for field in ("headers", "cookies", "data"):
            if field in req_clean:
                req_clean[field] = _scrub_sentry_value(req_clean[field])
        event["request"] = req_clean

    for field in ("extra", "contexts"):
        if field in event and isinstance(event[field], Mapping):
            event[field] = _scrub_sentry_value(event[field])

    user_data = event.get("user")
    if isinstance(user_data, Mapping):
        user_clean: dict[str, Any] = dict(cast("Mapping[str, Any]", user_data))
        user_clean.pop("email", None)
        user_clean.pop("ip_address", None)
        user_clean.pop("username", None)
        event["user"] = user_clean
    return event


def attach_trace_id_to_sentry(event: dict[str, Any], hint: Any) -> dict[str, Any]:
    """Anexa `trace_id` do span corrente como tag e sanitiza PII no Rustrak/Sentry."""
    scrub_sentry_event(event, hint)
    trace_id = current_trace_id()
    if trace_id is not None:
        raw_tags = event.get("tags")
        tags: dict[str, Any] = (
            cast("dict[str, Any]", raw_tags) if isinstance(raw_tags, dict) else {}
        )
        tags["trace_id"] = trace_id
        event["tags"] = tags
    return event


def setup_sentry() -> None:
    """Inicializa Rustrak/Sentry se `SENTRY_DSN` estiver setado."""
    if not settings.sentry_dsn:
        return

    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        release=f"{settings.app_name}@{settings.app_version}",
        integrations=[
            StarletteIntegration(),
            FastApiIntegration(),
        ],
        send_default_pii=False,
        # Profiling: custa CPU, deixa off por padrão
        profiles_sample_rate=0.0,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        before_send=cast("Any", attach_trace_id_to_sentry),
    )


def inject_trace_context(payload: dict[str, Any]) -> dict[str, Any]:
    """Anexa o contexto W3C corrente ao payload da fila (para o worker)."""
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return {**payload, "trace_context": carrier}


def extract_trace_context(payload: Mapping[str, Any]) -> Context:
    """Extrai o contexto W3C do payload da fila (jobs antigos → contexto vazio)."""
    carrier = payload.get("trace_context")
    if not isinstance(carrier, dict):
        return Context()
    return TraceContextTextMapPropagator().extract(cast("dict[str, str]", carrier))


def current_trace_id() -> str | None:
    """hex do trace corrente, ou None quando não há span válido."""
    span_context = trace.get_current_span().get_span_context()
    return format(span_context.trace_id, "032x") if span_context.is_valid else None


# Instrumentação de Jobs (métricas RED para background workers)
_jobs_meter = metrics.get_meter("app.jobs")
_job_duration_histogram = _jobs_meter.create_histogram(
    name="jobs.execution.duration",
    unit="s",
    description="Duração da execução de jobs em segundos",
)
_job_outcomes_counter = _jobs_meter.create_counter(
    name="jobs.outcomes.total",
    unit="1",
    description="Total de execuções de jobs por status (success, retry, dead_letter, aborted)",
)


def record_job_metric(task_name: str, status: str, duration_s: float | None = None) -> None:
    """Registra métricas de execução de jobs no OpenTelemetry."""
    attributes = {"task": task_name, "status": status}
    _job_outcomes_counter.add(1, attributes)
    if duration_s is not None:
        _job_duration_histogram.record(duration_s, {"task": task_name, "status": status})


class JobTimer:
    """Helper contextual para medir duração e status de job."""

    def __init__(self, task_name: str) -> None:
        self.task_name = task_name
        self.start_time = 0.0
        self.status: str | None = None

    def __enter__(self) -> JobTimer:
        self.start_time = time.perf_counter()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        duration_s = max(0.0, time.perf_counter() - self.start_time)
        if self.status is not None:
            status = self.status
        elif exc_type is None:
            status = "success"
        elif exc_type.__name__ == "JobAborted":
            status = "aborted"
        else:
            status = "failure"
        record_job_metric(self.task_name, status, duration_s)
