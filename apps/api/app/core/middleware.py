"""Middleware de cabeçalhos de segurança.

Adiciona um conjunto mínimo e sensato de headers em toda resposta.
HSTS e CSP só entram em produção: não fazem sentido em HTTP local e o CSP
quebraria o HMR/inline styles do Vite. A CSP é estática (sem nonce), o que
basta para um template; sobrescreva `CSP_POLICY` se o app precisar de mais.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.core.config import settings
from app.core.observability import bind_trace_id_to_sentry_scope, current_trace_id

# Valores que valem para a maioria dos apps web.
# Override no seu app se precisar de algo mais permissivo.
_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}

# Constante única para o app sobrescrever sem mexer no middleware.
CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)

_HSTS = "max-age=31536000; includeSubDomains"


def _origin_from_url(raw_url: str | None) -> str | None:
    """Extrai `scheme://host[:port]` (sem credenciais/path) de uma URL HTTP(S)."""
    if not raw_url:
        return None
    parts = urlsplit(raw_url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{host}{port}"


@lru_cache(maxsize=16)
def build_csp_policy(
    extra_connect_src: str | None = None,
    sentry_dsn: str | None = None,
) -> str:
    """Monta a CSP de produção liberando origens extras em `connect-src` quando configuradas."""
    extras: list[str] = []
    seen: set[str] = {"'self'"}

    for token in (extra_connect_src or "").split():
        if token and token not in seen:
            seen.add(token)
            extras.append(token)

    dsn_origin = _origin_from_url(sentry_dsn)
    if dsn_origin and dsn_origin not in seen:
        seen.add(dsn_origin)
        extras.append(dsn_origin)

    if not extras:
        return CSP_POLICY
    return CSP_POLICY.replace("connect-src 'self'", f"connect-src 'self' {' '.join(extras)}", 1)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Any]],
    ) -> Any:
        response = await call_next(request)
        for k, v in _HEADERS.items():
            response.headers.setdefault(k, v)
        if settings.is_prod:
            response.headers.setdefault("Strict-Transport-Security", _HSTS)
            csp = build_csp_policy(
                getattr(settings, "csp_connect_src", None),
                getattr(settings, "sentry_dsn", None),
            )
            response.headers.setdefault("Content-Security-Policy", csp)
        if request.url.path.startswith("/assets/") and response.status_code == 200:
            response.headers.setdefault(
                "Cache-Control",
                "public, max-age=31536000, immutable",
            )
        return response


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Expõe o trace id corrente para o cliente (`X-Trace-Id`) e para handlers/Sentry."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Any]],
    ) -> Any:
        trace_id = current_trace_id()
        if trace_id is not None:
            # Preserva para exception handlers externos (ex.: 500) e escopo Sentry
            # antes que o span OTel encerre no unwind de exceções.
            request.state.trace_id = trace_id
            bind_trace_id_to_sentry_scope(trace_id)

        response = await call_next(request)
        final_trace_id = trace_id or current_trace_id()
        if final_trace_id is not None:
            response.headers.setdefault("X-Trace-Id", final_trace_id)
        return response
