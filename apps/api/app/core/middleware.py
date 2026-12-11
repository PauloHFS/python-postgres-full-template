"""Middlewares ASGI puros de segurança, CSRF e correlação de trace.

Implementados diretamente sobre a interface ASGI (`scope`, `receive`, `send`)
para evitar o overhead e as armadilhas de `BaseHTTPMiddleware` (buffering de
streaming/SSE e perda de `contextvars`).
"""

from __future__ import annotations

import json
from functools import lru_cache
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.observability import bind_trace_id_to_sentry_scope, current_trace_id

_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}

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
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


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


async def _send_forbidden(send: Send, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _allowed_csrf_origins(scope: Scope, headers: Headers) -> set[str]:
    allowed: set[str] = set()
    configured = _origin_from_url(settings.web_origin)
    if configured:
        allowed.add(configured)
    if not settings.is_prod:
        host = headers.get("host")
        scheme = str(scope.get("scheme", "http"))
        if host:
            allowed.add(f"{scheme}://{host}")
    return allowed


class CsrfOriginMiddleware:
    """Defesa em profundidade contra CSRF via validação de `Origin`/`Sec-Fetch-Site`/`Referer`.

    Complementa `SameSite=Lax` bloqueando requisições mutáveis vindas de origens
    estrangeiras ou outros subdomínios (`same-site` ≠ `same-origin`).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if method not in _UNSAFE_METHODS or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        # Webhooks externos (server-to-server) e requisições M2M/mobile autenticadas
        # exclusivamente via Bearer (sem cookie de sessão) não sofrem CSRF de navegador.
        auth_header = headers.get("authorization", "")
        is_stateless = path.startswith("/api/v1/webhooks/") or auth_header.lower().startswith(
            "bearer "
        )
        if is_stateless and not headers.get("cookie"):
            await self.app(scope, receive, send)
            return

        allowed = _allowed_csrf_origins(scope, headers)

        origin = headers.get("origin")
        if origin is not None:
            parsed_origin = _origin_from_url(origin)
            if parsed_origin is None or parsed_origin not in allowed:
                await _send_forbidden(send, "csrf origin mismatch")
                return
        else:
            sec_fetch_site = headers.get("sec-fetch-site")
            if sec_fetch_site is not None and sec_fetch_site.lower() not in {"same-origin", "none"}:
                await _send_forbidden(send, "csrf cross-site request blocked")
                return

            referer = headers.get("referer")
            if referer is not None:
                parsed_ref = _origin_from_url(referer)
                if parsed_ref is None or parsed_ref not in allowed:
                    await _send_forbidden(send, "csrf referer mismatch")
                    return

        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    """Aplica headers de segurança (e HSTS/CSP somente em produção)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in _HEADERS.items():
                    headers.setdefault(k, v)
                if settings.is_prod:
                    headers.setdefault("Strict-Transport-Security", _HSTS)
                    csp = build_csp_policy(
                        getattr(settings, "csp_connect_src", None),
                        getattr(settings, "sentry_dsn", None),
                    )
                    # report-only não é um header "extra": é a mesma política com header
                    # diferente. Emitir os dois faria o browser aplicar o enforce. E
                    # `setdefault` sozinho não basta: se a rota já tiver definido o
                    # header oposto, ele sobreviveria e a configuração viraria decorativa.
                    # Por isso o oposto é removido ANTES de definir o escolhido.
                    csp_header = (
                        "Content-Security-Policy-Report-Only"
                        if getattr(settings, "csp_report_only", False)
                        else "Content-Security-Policy"
                    )
                    csp_oposto = (
                        "Content-Security-Policy"
                        if csp_header.endswith("-Report-Only")
                        else "Content-Security-Policy-Report-Only"
                    )
                    if csp_oposto in headers:
                        del headers[csp_oposto]
                    headers[csp_header] = csp
                if path.startswith("/assets/") and message.get("status") == 200:
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
            await send(message)

        await self.app(scope, receive, send_wrapper)


class TraceIdMiddleware:
    """Expõe o trace id corrente para o cliente (`X-Trace-Id`) e para handlers/Sentry."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = current_trace_id()
        if trace_id is not None:
            # Preserva para exception handlers externos (ex.: 500) e escopo Sentry
            # antes que o span OTel encerre no unwind de exceções.
            state = scope.setdefault("state", {})
            if isinstance(state, dict):
                state["trace_id"] = trace_id
            bind_trace_id_to_sentry_scope(trace_id)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                final_trace_id = trace_id or current_trace_id()
                if final_trace_id is not None:
                    headers = MutableHeaders(scope=message)
                    headers.setdefault("X-Trace-Id", final_trace_id)
            await send(message)

        await self.app(scope, receive, send_wrapper)
