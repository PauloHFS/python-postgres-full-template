"""Sanitização LGPD fail-closed e filtros `logging` para logs do Procrastinate.

Isola allowlists, validação estrita W3C Trace Context, parser de `call_string`/
`Result` e interceptação em `logging.Logger.handle` longe da configuração base do
`structlog` em `app.core.logging`.
"""

from __future__ import annotations

import ast
import logging
import re
import traceback
from collections.abc import Mapping
from typing import Any, cast

from app.core.log_redaction import (
    REDACTED,
    contains_sensitive_text,
    is_safe_plain_scalar,
    is_sensitive_log_key,
    normalize_log_key_name,
    redact_free_text,
    sanitize_scalar_or_sequence,
)

_PROCRASTINATE_LOG_PREFIX = "procrastinate"

# --- Política Procrastinate (fail-closed: garantia matemática sobre conjunto fechado) ---
# Diferente de listas de bloqueio em texto livre (espaço sintático infinito), os dados de
# jobs e atributos OTel operam sobre schemas finitos. Qualquer chave, tipo ou resultado não
# literal fora das allowlists abaixo é deterministicamente substituído por `[REDACTED]`.
_SAFE_JOB_KWARG_KEYS = frozenset(
    {
        "timestamp",
        "trace_context",
        "webhook_event_id",
    }
)
_W3C_TRACEPARENT_RE = re.compile(r"^[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")
_W3C_TRACESTATE_ENTRY_RE = re.compile(
    r"^([a-z0-9][a-z0-9_*/@.-]{0,255})=[A-Za-z0-9._~+/=-]{1,256}$"
)

_SAFE_JOB_CONTEXT_FIELDS = frozenset(
    {
        "abort_requested",
        "attempts",
        "call_string",
        "event",
        "id",
        "lock",
        "priority",
        "queue",
        "queueing_lock",
        "scheduled_at",
        "status",
        "task_kwargs",
        "task_name",
        "worker_id",
    }
)
_SAFE_WORKER_FIELDS = frozenset({"job_id", "name", "queues", "worker_id"})

_SAFE_RESULT_STRING_KEYS = frozenset({"outcome", "queue", "status", "webhook_event_id"})
_SAFE_RESULT_NUMERIC_KEYS = frozenset(
    {
        "attempt",
        "attempts",
        "auth_tokens",
        "cleaned",
        "count",
        "dead_letters_resolved",
        "dead_letters_stale_pending",
        "deleted",
        "duration",
        "job_rate_limits",
        "kv_cache",
        "procrastinate_jobs",
        "rate_limits",
        "recipient_count",
        "sessions",
        "stored_files_stale_pending",
        "totp_recovery_codes",
        "webhook_events_processed",
    }
)
_SAFE_PROCRASTINATE_SCALAR_ATTRS = frozenset(
    {
        "action",
        "attempt",
        "attempts",
        "cron",
        "delay",
        "duration",
        "end_timestamp",
        "job_id",
        "level",
        "logger",
        "max_delay",
        "module_name",
        "namespace",
        "next_tick",
        "periodic_id",
        "queue",
        "queueing_lock",
        "queues",
        "span_id",
        "start_timestamp",
        "status",
        "task",
        "task_name",
        "task_names",
        "tasks",
        "timestamp",
        "trace_id",
        "worker_id",
        "worker_name",
    }
)

_CALL_START_RE = re.compile(r"\b([A-Za-z0-9_.-]+)\[(\d+|None)\]\(")
_STANDARD_LOG_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime"}


def is_procrastinate_logger(name: str | None) -> bool:
    """True para o logger raiz `procrastinate` e qualquer sublogger (`procrastinate.*`)."""
    if not name:
        return False
    return name == _PROCRASTINATE_LOG_PREFIX or name.startswith(f"{_PROCRASTINATE_LOG_PREFIX}.")


def _is_valid_tracestate(value: str) -> bool:
    if len(value) > 512 or contains_sensitive_text(value):
        return False
    for part in value.split(","):
        match = _W3C_TRACESTATE_ENTRY_RE.fullmatch(part.strip())
        if match is None or is_sensitive_log_key(match.group(1)):
            return False
    return True


def _is_valid_trace_context_entry(norm_key: str, value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if norm_key == "traceparent":
        return _W3C_TRACEPARENT_RE.fullmatch(value) is not None
    if norm_key == "tracestate":
        return _is_valid_tracestate(value)
    return False


def _safe_unknown_key_label(key_str: str) -> str:
    """Preserva apenas nomes técnicos de parâmetros; chaves anômalas/com PII viram `[REDACTED]`."""
    if key_str.isidentifier() and not contains_sensitive_text(key_str):
        return key_str
    return REDACTED


def _sanitize_trace_context(value: Any) -> Any:
    """Sanitiza `trace_context` em modo fail-closed com validação estrita W3C Trace Context."""
    if not isinstance(value, Mapping):
        return REDACTED
    cleaned: dict[str, str] = {}
    for k, v in cast(Mapping[Any, Any], value).items():
        key_str = str(k)
        if _is_valid_trace_context_entry(normalize_log_key_name(key_str), v):
            cleaned[key_str] = v
        else:
            cleaned[_safe_unknown_key_label(key_str)] = REDACTED
    return cleaned


def _sanitize_safe_job_kwarg_value(norm_key: str, value: Any) -> Any:
    if norm_key == "trace_context":
        return _sanitize_trace_context(value)
    if norm_key == "timestamp":
        return value if isinstance(value, int) and not isinstance(value, bool) else REDACTED
    return value if is_safe_plain_scalar(value) else REDACTED


def sanitize_job_kwargs(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Redige `task_kwargs` em modo fail-closed (apenas chaves técnicas da allowlist)."""
    cleaned: dict[str, Any] = {}
    for k, v in kwargs.items():
        key_str = str(k)
        norm_key = normalize_log_key_name(key_str)
        if norm_key in _SAFE_JOB_KWARG_KEYS:
            cleaned[key_str] = _sanitize_safe_job_kwarg_value(norm_key, v)
        else:
            cleaned[_safe_unknown_key_label(key_str)] = REDACTED
    return cleaned


def format_sanitized_call_string(
    task_name: str,
    job_id: int | None,
    task_kwargs: Mapping[str, Any],
) -> str:
    """Formata `<task_name>[<id>](...)` com política fail-closed nos kwargs."""
    sanitized = sanitize_job_kwargs(task_kwargs)
    kwargs_string = ", ".join(f"{key}={value!r}" for key, value in sanitized.items())
    return f"{task_name}[{job_id}]({kwargs_string})"


def _find_matching_paren(text: str, open_idx: int) -> int | None:
    depth = 0
    in_quote: str | None = None
    escaped = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if in_quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth -= 1
            if depth == 0 and ch == ")":
                return idx
            if depth < 0:
                return None
    return None


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_quote: str | None = None
    escaped = False
    start = 0
    for idx, ch in enumerate(text):
        if in_quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}") and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:idx].strip())
            start = idx + 1
    tail = text[start:].strip()
    if tail or parts:
        parts.append(tail)
    return parts


def _redact_call_kwargs_str(inner: str) -> str:
    if not inner.strip():
        return ""
    redacted_parts: list[str] = []
    for segment in _split_top_level_commas(inner):
        if not segment:
            continue
        key, sep, raw_val = segment.partition("=")
        if not sep:
            redacted_parts.append(REDACTED)
            continue
        key_clean = key.strip()
        norm_key = normalize_log_key_name(key_clean)
        if norm_key not in _SAFE_JOB_KWARG_KEYS:
            redacted_parts.append(f"{_safe_unknown_key_label(key_clean)}='{REDACTED}'")
            continue
        try:
            parsed = ast.literal_eval(raw_val.strip())
        except (ValueError, SyntaxError):
            redacted_parts.append(f"{key_clean}='{REDACTED}'")
            continue
        sanitized = _sanitize_safe_job_kwarg_value(norm_key, parsed)
        redacted_parts.append(f"{key_clean}={sanitized!r}")
    return ", ".join(redacted_parts)


def _sanitize_procrastinate_result_value(value: Any) -> Any:
    """Redige resultados de jobs em modo fail-closed (apenas chaves e tipos da allowlist)."""
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in cast(Mapping[Any, Any], value).items():
            key_str = str(k)
            norm_key = normalize_log_key_name(key_str)
            if norm_key in _SAFE_RESULT_STRING_KEYS:
                cleaned[key_str] = (
                    v if isinstance(v, str) and not contains_sensitive_text(v) else REDACTED
                )
            elif norm_key in _SAFE_RESULT_NUMERIC_KEYS:
                cleaned[key_str] = (
                    v if isinstance(v, (int, float)) and not isinstance(v, bool) else REDACTED
                )
            else:
                # Chave fora da allowlist pode ser PII por si so ({"alice@example.com": ...});
                # `str(k)` cru a colocaria no log mesmo com o valor redigido.
                cleaned[_safe_unknown_key_label(key_str)] = REDACTED
        return cleaned
    if isinstance(value, list):
        return [_sanitize_procrastinate_result_value(item) for item in cast(list[Any], value)]
    if isinstance(value, tuple):
        return tuple(
            _sanitize_procrastinate_result_value(item) for item in cast(tuple[Any, ...], value)
        )
    if value is None or isinstance(value, bool):
        return value
    return REDACTED


def _sanitize_procrastinate_result_suffix(message: str) -> str:
    if " - Result: " not in message:
        return message
    prefix, _, result_str = message.rpartition(" - Result: ")
    stripped = result_str.strip()
    try:
        parsed = ast.literal_eval(stripped)
    except (ValueError, SyntaxError):
        return f"{prefix} - Result: {REDACTED}"
    sanitized = _sanitize_procrastinate_result_value(parsed)
    return f"{prefix} - Result: {sanitized!r}" if sanitized != parsed else message


def sanitize_procrastinate_message(message: str) -> str:
    """Redige kwargs, resultados e segredos livres em mensagens formatadas pelo Procrastinate."""
    out: list[str] = []
    cursor = 0
    while cursor < len(message):
        match = _CALL_START_RE.search(message, cursor)
        if match is None:
            out.append(message[cursor:])
            break
        out.append(message[cursor : match.start()])
        task_name = match.group(1)
        job_id = match.group(2)
        open_paren = match.end() - 1
        close_paren = _find_matching_paren(message, open_paren)
        if close_paren is None:
            out.append(f"{task_name}[{job_id}]({REDACTED})")
            cursor = len(message)
            break
        inner = message[open_paren + 1 : close_paren]
        out.append(f"{task_name}[{job_id}]({_redact_call_kwargs_str(inner)})")
        cursor = close_paren + 1
    result_sanitized = _sanitize_procrastinate_result_suffix("".join(out))
    return redact_free_text(result_sanitized)


def _sanitize_exception_text(
    text: str,
    replacements: list[tuple[str, str]] | None = None,
) -> str:
    sanitized = text
    for raw_cs, safe_cs in replacements or ():
        sanitized = sanitized.replace(raw_cs, safe_cs)
    return sanitize_procrastinate_message(sanitized)


def _sanitize_worker_context(worker_ctx: Mapping[Any, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for k, v in worker_ctx.items():
        key_str = str(k)
        if normalize_log_key_name(key_str) in _SAFE_WORKER_FIELDS:
            cleaned[key_str] = sanitize_scalar_or_sequence(v)
        else:
            cleaned[_safe_unknown_key_label(key_str)] = REDACTED
    return cleaned


def sanitize_procrastinate_job_context(job_ctx: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitiza `Job.log_context()` em modo fail-closed preservando metadados operacionais."""
    cleaned: dict[str, Any] = {}
    for k, v in job_ctx.items():
        key_str = str(k)
        norm_key = normalize_log_key_name(key_str)
        if norm_key == "task_kwargs":
            cleaned[key_str] = (
                sanitize_job_kwargs(cast(Mapping[str, Any], v))
                if isinstance(v, Mapping)
                else REDACTED
            )
        elif norm_key in ("call_string", "event"):
            cleaned[key_str] = sanitize_procrastinate_message(v) if isinstance(v, str) else REDACTED
        elif norm_key in _SAFE_JOB_CONTEXT_FIELDS:
            cleaned[key_str] = v if is_safe_plain_scalar(v) else REDACTED
        else:
            cleaned[key_str] = REDACTED

    task_name = cleaned.get("task_name")
    task_kwargs = cleaned.get("task_kwargs")
    if isinstance(task_name, str) and isinstance(task_kwargs, Mapping):
        raw_id = cleaned.get("id")
        job_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None
        cleaned["call_string"] = format_sanitized_call_string(
            task_name,
            job_id,
            cast(Mapping[str, Any], task_kwargs),
        )
    return cleaned


def _sanitize_job_list_attr(value: Any) -> Any:
    if not isinstance(value, (list, tuple)):
        return REDACTED
    return [
        sanitize_procrastinate_job_context(cast(Mapping[str, Any], item))
        if isinstance(item, Mapping)
        else REDACTED
        for item in cast(list[Any] | tuple[Any, ...], value)
    ]


def sanitize_procrastinate_attr(key: str, value: Any) -> Any:
    """Sanitiza atributos estruturados emitidos por loggers do Procrastinate."""
    norm_key = normalize_log_key_name(key)
    sanitized: Any = REDACTED
    if norm_key == "job" and isinstance(value, Mapping):
        sanitized = sanitize_procrastinate_job_context(cast(Mapping[str, Any], value))
    elif norm_key == "jobs":
        sanitized = _sanitize_job_list_attr(value)
    elif norm_key == "result":
        sanitized = _sanitize_procrastinate_result_value(value)
    elif norm_key == "task_kwargs" and isinstance(value, Mapping):
        sanitized = sanitize_job_kwargs(cast(Mapping[str, Any], value))
    elif norm_key == "worker" and isinstance(value, Mapping):
        sanitized = _sanitize_worker_context(cast(Mapping[Any, Any], value))
    elif norm_key in ("call_string", "event") and isinstance(value, str):
        sanitized = sanitize_procrastinate_message(value)
    elif norm_key == "exception" and isinstance(value, str):
        sanitized = _sanitize_exception_text(value)
    elif norm_key in _SAFE_PROCRASTINATE_SCALAR_ATTRS:
        sanitized = sanitize_scalar_or_sequence(value)
    return sanitized


def _collect_call_string_replacements(record: logging.LogRecord) -> list[tuple[str, str]]:
    replacements: list[tuple[str, str]] = []
    candidates: list[Mapping[str, Any]] = []
    job_attr = record.__dict__.get("job")
    if isinstance(job_attr, Mapping):
        candidates.append(cast(Mapping[str, Any], job_attr))
    jobs_attr = record.__dict__.get("jobs")
    if isinstance(jobs_attr, (list, tuple)):
        for item in cast(list[Any] | tuple[Any, ...], jobs_attr):
            if isinstance(item, Mapping):
                candidates.append(cast(Mapping[str, Any], item))
    for job_ctx in candidates:
        raw_call_string = job_ctx.get("call_string")
        task_name = job_ctx.get("task_name")
        task_kwargs = job_ctx.get("task_kwargs")
        if (
            isinstance(raw_call_string, str)
            and isinstance(task_name, str)
            and isinstance(task_kwargs, Mapping)
        ):
            raw_id = job_ctx.get("id")
            job_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None
            safe_call_string = format_sanitized_call_string(
                task_name,
                job_id,
                cast(Mapping[str, Any], task_kwargs),
            )
            if raw_call_string != safe_call_string:
                replacements.append((raw_call_string, safe_call_string))
    return replacements


class ProcrastinateLogRedactionFilter(logging.Filter):
    """Filtro `logging` que aplica redação fail-closed em logs do Procrastinate."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not is_procrastinate_logger(record.name):
            return True

        replacements = _collect_call_string_replacements(record)

        raw_msg: Any = record.msg
        if isinstance(raw_msg, Mapping):
            record.msg = sanitize_procrastinate_job_context(cast(Mapping[str, Any], raw_msg))
        else:
            raw_text = record.getMessage() if record.args else str(record.msg)
            sanitized_text = raw_text
            for raw_cs, safe_cs in replacements:
                sanitized_text = sanitized_text.replace(raw_cs, safe_cs)
            sanitized_text = sanitize_procrastinate_message(sanitized_text)
            if sanitized_text != raw_text or record.args:
                record.msg = sanitized_text
                record.args = ()

        if record.exc_info and record.exc_info[1] is not None:
            formatted_tb = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
            record.exc_text = _sanitize_exception_text(formatted_tb, replacements)
            record.exc_info = None
        elif isinstance(record.exc_text, str) and record.exc_text:
            record.exc_text = _sanitize_exception_text(record.exc_text, replacements)

        for key in list(record.__dict__.keys()):
            if key in _STANDARD_LOG_RECORD_ATTRS or key in ("_logger", "_name"):
                continue
            record.__dict__[key] = sanitize_procrastinate_attr(key, record.__dict__[key])

        return True


_PROCRASTINATE_RECORD_FILTER = ProcrastinateLogRedactionFilter()


def _install_procrastinate_handle_hook() -> None:
    """Garante redação antes da distribuição a qualquer handler ou logger filho."""
    logger_cls = cast(Any, logging.Logger)
    if getattr(logger_cls, "_lgpd_procrastinate_handle_installed", False):
        return
    original_handle = logger_cls.handle

    def _safe_handle(self: logging.Logger, record: logging.LogRecord) -> None:
        if is_procrastinate_logger(record.name):
            _PROCRASTINATE_RECORD_FILTER.filter(record)
        original_handle(self, record)

    logger_cls.handle = _safe_handle
    logger_cls._lgpd_procrastinate_handle_installed = True


def _add_filter_once(target: logging.Filterer) -> None:
    if not any(
        isinstance(existing, ProcrastinateLogRedactionFilter) for existing in target.filters
    ):
        target.addFilter(ProcrastinateLogRedactionFilter())


def install_procrastinate_log_filters() -> None:
    """Instala redação no despacho (`Logger.handle`) e nos handlers do root."""
    _install_procrastinate_handle_hook()
    for logger_name in (
        "procrastinate",
        "procrastinate.worker",
        "procrastinate.jobs",
        "procrastinate.periodic",
    ):
        _add_filter_once(logging.getLogger(logger_name))
    for handler in logging.getLogger().handlers:
        _add_filter_once(handler)
