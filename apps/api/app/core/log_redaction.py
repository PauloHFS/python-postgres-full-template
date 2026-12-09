"""Primitivas genéricas de redação LGPD para logs da aplicação e OTel.

Separa a política de normalização de chaves e sanitização de strings livres da
configuração do `structlog` e do parser específico do Procrastinate.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

REDACTED = "[REDACTED]"

# --- Política app/structlog (chaves explícitas + sufixos de PII/segredos) ---
_SENSITIVE_LOG_KEYS = frozenset(
    {
        "access_key",
        "access_token",
        "api_key",
        "authorization",
        "bcc",
        "body",
        "cc",
        "client_secret",
        "cookie",
        "cookies",
        "cpf",
        "cnpj",
        "credential",
        "current_password",
        "customer",
        "email",
        "first_name",
        "from_email",
        "full_name",
        "html",
        "id_token",
        "last_name",
        "new_password",
        "object_key",
        "otp",
        "otp_code",
        "passcode",
        "password",
        "password_hash",
        "pending_token",
        "phone",
        "phone_number",
        "private_key",
        "recipient",
        "recipients",
        "recovery_code",
        "refresh_token",
        "reply_to",
        "reset_token",
        "secret",
        "secret_key",
        "set_cookie",
        "subject",
        "text",
        "token",
        "totp_secret",
        "totp_secret_enc",
        "verification_token",
    }
)

_SENSITIVE_LOG_SUFFIXES = (
    "_access_key",
    "_api_key",
    "_body",
    "_cnpj",
    "_cookie",
    "_cpf",
    "_email",
    "_headers",
    "_html",
    "_link",
    "_name",
    "_otp",
    "_password",
    "_phone",
    "_phone_number",
    "_private_key",
    "_secret",
    "_secret_key",
    "_subject",
    "_text",
    "_token",
)

_NON_PII_NAME_KEYS = frozenset(
    {
        "app_name",
        "column_name",
        "constraint_name",
        "event_name",
        "index_name",
        "lock_name",
        "logger_name",
        "metric_name",
        "provider_name",
        "queue_name",
        "schema_name",
        "service_name",
        "span_name",
        "step_name",
        "table_name",
        "task_name",
        "worker_name",
    }
)

_EMAIL_VALUE_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_TOKEN_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)
_KNOWN_SECRET_PREFIX_RE = re.compile(
    r"\b(?:sk|pk|re|whsec|ghp|gho|glpat)_[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])"
)
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}(?![A-Za-z0-9_-])"
)
_PHONE_E164_RE = re.compile(r"(?<!\w)\+\d{10,15}\b")
_CPF_FORMATTED_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
_FREE_TEXT_OTP_RE = re.compile(r"(?<![A-Za-z0-9_.\-\[:/])\d{4,8}(?![A-Za-z0-9_.\-\]:/])")
_FREE_TEXT_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])("
    r"[A-Za-z0-9_]*?secret|[A-Za-z0-9_]*?password|"
    r"password|secret|token|access_?token|refresh_?token|reset_?token|"
    r"pending_?token|otp|passcode|api_?key|access_?key|secret_?key|"
    r"private_?key|authorization|cookie|email|phone|phone_?number|cpf|cnpj"
    r")\s*([=:])\s*('[^'\n]*'|\"[^\"\n]*\"|[^\s,;)}\]]+)"
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_ACRONYM_BOUNDARY_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")


def normalize_log_key_name(key: str) -> str:
    """Normaliza nomes `camelCase`/`kebab-case` para comparação em `snake_case`."""
    stripped = key.strip().replace("-", "_")
    with_acronyms = _ACRONYM_BOUNDARY_RE.sub(r"\1_\2", stripped)
    return _CAMEL_BOUNDARY_RE.sub(r"\1_\2", with_acronyms).lower()


def is_sensitive_log_key(key: str) -> bool:
    """Retorna `True` se a chave estruturada puder carregar PII, conteúdo ou segredo."""
    norm = normalize_log_key_name(key)
    if norm in _NON_PII_NAME_KEYS:
        return False
    return norm in _SENSITIVE_LOG_KEYS or norm.endswith(_SENSITIVE_LOG_SUFFIXES)


def contains_sensitive_text(text: str) -> bool:
    """Detecta padrões de alto sinal (e-mail, CPF, Bearer, JWT, prefixos, E.164, OTP) em strings."""
    stripped = text.strip()
    if not stripped:
        return False
    return bool(
        _EMAIL_VALUE_RE.search(stripped)
        or _CPF_FORMATTED_RE.search(stripped)
        or _BEARER_TOKEN_RE.search(stripped)
        or _KNOWN_SECRET_PREFIX_RE.search(stripped)
        or _JWT_RE.search(stripped)
        or _PHONE_E164_RE.search(stripped)
        or _FREE_TEXT_OTP_RE.search(stripped)
    )


def is_safe_plain_scalar(value: Any) -> bool:
    """Aceita apenas escalares simples sem indício de PII ou segredos (bytes falham fechado)."""
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return not contains_sensitive_text(value)
    return False


def sanitize_scalar_or_sequence(value: Any) -> Any:
    """Sanitiza um escalar ou lista/tupla rasa preservando apenas escalares seguros."""
    if isinstance(value, list):
        items = cast(list[Any], value)
        return [item if is_safe_plain_scalar(item) else REDACTED for item in items]
    if isinstance(value, tuple):
        items_t = cast(tuple[Any, ...], value)
        return tuple(item if is_safe_plain_scalar(item) else REDACTED for item in items_t)
    return value if is_safe_plain_scalar(value) else REDACTED


def redact_free_text(text: str) -> str:
    """Camada secundária (defesa em profundidade) para padrões comuns em strings livres.

    Por que esta função NÃO tenta cobrir todo formato possível de serialização (JSON,
    XML, YAML, query string, Base64 ou prosa multi-palavra) e por que o sistema
    continua matematicamente seguro sem essas heurísticas:

    1. **Fronteira real é estruturada e fechada (fail-closed)**:
       - Todo dado de entrada/saída de jobs do Procrastinate (`task_kwargs`,
         `Job.call_string`, `Job.log_context()`, `Result` não literal via
         `ast.literal_eval`, atributos `extra` e atributos OTel) passa pelas
         allowlists explícitas em `app.jobs.log_redaction`.
       - Campos dentro das allowlists que aceitam strings seguem gramática estrita
         e fechada (ex.: `traceparent` e `tracestate` validados contra formato W3C
         Trace Context em `_sanitize_trace_context`), e qualquer chave nova, objeto
         customizado ou formato fora da allowlist falha fechado para `[REDACTED]`.
    2. **Interceptação antes do despacho**:
       - `_install_procrastinate_handle_hook` intercepta `logging.Logger.handle`
         antes de qualquer filtro/handler, garantindo cobertura inclusive para
         loggers filhos com `propagate=False` e handlers anexados após o boot.
    3. **Por que texto livre não tem fronteira finita (e por que NÃO parseamos JSON em strings)**:
       - Uma string não estruturada admite infinitas representações sintáticas
         (JSON com aspas/escapes, YAML, XML, Base64, query strings, concatenações).
         Para qualquer conjunto finito de regexes em texto livre, sempre existe outra
         sintaxe possível; tentar cercar cada hipótese gera parsers frágeis em
         hot path de log e risco de corromper mensagens diagnósticas legítimas.
       - No código da aplicação, segredos e PII trafegam em dicts/objetos estruturados
         (redigidos por chave em `redact_app_value`) ou como fingerprints `*_fp` /
         `record_audit`, nunca serializados como JSON cru com credenciais em strings.
       - Assim, mantemos aqui apenas padrões objetivos de alto sinal e baixo falso
         positivo (e-mail, CPF formatado, Bearer, JWT, prefixos conhecidos, E.164, OTPs
         isolados e credenciais literais `chave=valor`), usando as allowlists estruturais
         como garantia determinística de segurança.
    """
    sanitized = _FREE_TEXT_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}'{REDACTED}'", text)
    sanitized = _EMAIL_VALUE_RE.sub(REDACTED, sanitized)
    sanitized = _CPF_FORMATTED_RE.sub(REDACTED, sanitized)
    sanitized = _BEARER_TOKEN_RE.sub(f"Bearer {REDACTED}", sanitized)
    sanitized = _KNOWN_SECRET_PREFIX_RE.sub(REDACTED, sanitized)
    sanitized = _JWT_RE.sub(REDACTED, sanitized)
    sanitized = _PHONE_E164_RE.sub(REDACTED, sanitized)
    return _FREE_TEXT_OTP_RE.sub(REDACTED, sanitized)


def _redact_app_bytes(value: bytes) -> str:
    try:
        decoded = value.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return REDACTED
    if "\x00" in decoded:
        return REDACTED
    return redact_free_text(decoded)


def redact_app_value(value: Any) -> Any:
    """Redige estruturas de log da aplicação por chave; strings seguem defesa em profundidade.

    Objetos (`Mapping`/sequências) têm suas chaves sensíveis trocadas por `[REDACTED]`.
    Strings/bytes livres usam apenas `redact_free_text` (padrões objetivos sem parser
    de JSON/YAML/XML) porque o código da aplicação não loga payloads JSON com senhas em
    texto cru e tentar parsear sintaxes arbitrárias em strings livres não tem fronteira fechada.
    """
    if isinstance(value, Mapping):
        return {
            str(k): REDACTED if is_sensitive_log_key(str(k)) else redact_app_value(v)
            for k, v in cast(Mapping[Any, Any], value).items()
        }
    if isinstance(value, list):
        return [redact_app_value(item) for item in cast(list[Any], value)]
    if isinstance(value, tuple):
        return tuple(redact_app_value(item) for item in cast(tuple[Any, ...], value))
    if isinstance(value, str):
        return redact_free_text(value)
    if isinstance(value, bytes):
        return _redact_app_bytes(value)
    # Objeto de tipo arbitrario pode expor PII/segredo no `repr`/`str`, e o formatter
    # o converte em texto depois desta funcao — sem fronteira fechada, falha fechado.
    return REDACTED
