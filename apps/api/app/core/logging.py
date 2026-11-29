"""Logging estruturado (JSON em prod, console em dev).

Configura o stdlib logging + structlog para que os logs saiam
no formato escolhido pelo operador.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping, MutableMapping
from typing import Any, cast

import structlog
from opentelemetry import trace

from app.core.config import settings

_SENSITIVE_LOG_KEYS = frozenset(
    {
        "authorization",
        "body",
        "cookie",
        "cpf",
        "current_password",
        "email",
        "html",
        "new_password",
        "password",
        "password_hash",
        "pending_token",
        "phone",
        "secret",
        "set_cookie",
        "set-cookie",
        "text",
        "token",
        "totp_secret",
        "totp_secret_enc",
    }
)


def _redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if key.strip().lower() in _SENSITIVE_LOG_KEYS:
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, Mapping):
            cleaned[key] = _redact_mapping(cast(Mapping[str, Any], value))
        else:
            cleaned[key] = value
    return cleaned


def redact_pii(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Processor structlog: redige chaves com PII/segredos sem tocar fingerprints (`*_fp`)."""
    for key in list(event_dict.keys()):
        if key.strip().lower() in _SENSITIVE_LOG_KEYS:
            event_dict[key] = "[REDACTED]"
        elif isinstance(event_dict[key], Mapping):
            event_dict[key] = _redact_mapping(cast(Mapping[str, Any], event_dict[key]))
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

    # Silencia bibliotecas muito barulhentas
    for noisy in ("uvicorn.access", "sqlalchemy.engine.Engine", "httpx"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))


_configure_logging()


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
