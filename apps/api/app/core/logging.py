"""Logging estruturado (JSON em prod, console em dev).

Configura o stdlib logging + structlog para que os logs saiam no formato escolhido
pelo operador, conectando a sanitização LGPD de `app.core.log_redaction` e
`app.jobs.log_redaction`.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping, MutableMapping
from typing import Any

import structlog
from opentelemetry import trace

from app.core.config import settings
from app.core.log_redaction import REDACTED, is_sensitive_log_key, redact_app_value
from app.jobs.log_redaction import (
    install_procrastinate_log_filters,
    is_procrastinate_logger,
    sanitize_procrastinate_attr,
)


def _sanitize_structured_entry(
    key: str,
    value: Any,
    *,
    procrastinate_record: bool,
) -> Any:
    if procrastinate_record:
        return sanitize_procrastinate_attr(key, value)
    if is_sensitive_log_key(key):
        return REDACTED
    return redact_app_value(value)


def sanitize_log_attributes(
    attributes: Mapping[str, Any],
    *,
    logger_name: str | None = None,
) -> dict[str, Any]:
    """Sanitiza atributos estruturados de um `LogRecord` antes da exportação OTel."""
    procrastinate_record = is_procrastinate_logger(logger_name)
    return {
        key: _sanitize_structured_entry(key, value, procrastinate_record=procrastinate_record)
        for key, value in attributes.items()
    }


def redact_pii(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Processor structlog: redige PII/segredos sem tocar fingerprints (`*_fp`)."""
    logger_name = str(event_dict.get("logger") or "")
    procrastinate_event = is_procrastinate_logger(logger_name)

    for key in list(event_dict.keys()):
        event_dict[key] = _sanitize_structured_entry(
            key,
            event_dict[key],
            procrastinate_record=procrastinate_event,
        )
    return event_dict


def add_trace_context(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Processor structlog: anexa `trace_id`/`span_id` do span corrente.

    Sem span válido, grava `None` (nunca a string de zeros).
    """
    span_context = trace.get_current_span().get_span_context()
    if span_context.is_valid:
        event_dict["trace_id"] = format(span_context.trace_id, "032x")
        event_dict["span_id"] = format(span_context.span_id, "016x")
    else:
        event_dict["trace_id"] = None
        event_dict["span_id"] = None
    return event_dict


def _configure_logging() -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    json_mode = settings.is_prod

    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        add_trace_context,
        redact_pii,
        timestamper,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if json_mode:
        # Produção: uma linha JSON por evento, ideal para agregadores
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        # Dev: colorido, legível
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    install_procrastinate_log_filters()

    # Silencia bibliotecas muito barulhentas
    for noisy in ("uvicorn.access", "sqlalchemy.engine.Engine", "httpx"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))


_configure_logging()


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
