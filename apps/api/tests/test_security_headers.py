"""Headers de segurança e proteção CSRF via middlewares ASGI puros (AD-008: sem banco)."""

from __future__ import annotations

from collections.abc import MutableMapping
from types import SimpleNamespace
from typing import Any

import pytest

from app.core import middleware
from app.core.middleware import (
    CSP_POLICY,
    CsrfOriginMiddleware,
    SecurityHeadersMiddleware,
)


async def _ok_app(_scope: Any, _receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


async def _run_asgi(
    asgi_app: Any,
    *,
    method: str = "GET",
    path: str = "/",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    messages: list[MutableMapping[str, Any]] = []
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "scheme": "http",
        "path": path,
        "headers": headers or [],
    }

    async def send(msg: MutableMapping[str, Any]) -> None:
        messages.append(msg)

    await asgi_app(scope, _receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    resp_headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in start["headers"]}
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return int(start["status"]), resp_headers, body


async def test_prod_adds_hsts_and_csp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "settings", SimpleNamespace(is_prod=True))

    status, headers, _ = await _run_asgi(SecurityHeadersMiddleware(_ok_app))

    assert status == 200
    assert headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert headers["content-security-policy"] == CSP_POLICY


async def test_non_prod_omits_hsts_and_csp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "settings", SimpleNamespace(is_prod=False))

    status, headers, _ = await _run_asgi(SecurityHeadersMiddleware(_ok_app))

    assert status == 200
    assert "strict-transport-security" not in headers
    assert "content-security-policy" not in headers
    assert headers["x-content-type-options"] == "nosniff"


async def test_prod_csp_allows_sentry_origin_and_extra_connect_src(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        middleware,
        "settings",
        SimpleNamespace(
            is_prod=True,
            sentry_dsn="https://publickey123@errors.observability.example.com/1",
            csp_connect_src="https://api.example.com",
        ),
    )

    _, headers, _ = await _run_asgi(SecurityHeadersMiddleware(_ok_app))
    csp = headers["content-security-policy"]

    assert (
        "connect-src 'self' https://api.example.com https://errors.observability.example.com;"
        in csp
    )
    assert "publickey123" not in csp


async def test_csrf_allows_same_origin_and_blocks_cross_origin_and_subdomain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        middleware,
        "settings",
        SimpleNamespace(is_prod=True, web_origin="https://app.example.com"),
    )
    app = CsrfOriginMiddleware(_ok_app)

    # Mesma origem permitida
    status, _, _ = await _run_asgi(
        app,
        method="POST",
        path="/api/v1/auth/logout",
        headers=[(b"origin", b"https://app.example.com")],
    )
    assert status == 200

    # Subdomínio irmão (mesmo eTLD+1) bloqueado
    status_sub, _, _ = await _run_asgi(
        app,
        method="POST",
        path="/api/v1/auth/logout",
        headers=[(b"origin", b"https://blog.example.com")],
    )
    assert status_sub == 403

    # Sec-Fetch-Site same-site / cross-site bloqueado quando sem Origin
    status_sfs, _, _ = await _run_asgi(
        app,
        method="DELETE",
        path="/api/v1/users/123",
        headers=[(b"sec-fetch-site", b"same-site")],
    )
    assert status_sfs == 403

    # GET sempre permitido
    status_get, _, _ = await _run_asgi(
        app,
        method="GET",
        path="/api/v1/auth/me",
        headers=[(b"origin", b"https://evil.example.com")],
    )
    assert status_get == 200

    # Authorization: Bearer sem cookie (M2M/mobile) não exige Origin
    status_bearer, _, _ = await _run_asgi(
        app,
        method="POST",
        path="/api/v1/orgs/00000000-0000-0000-0000-000000000001/files/presign-upload",
        headers=[(b"authorization", b"Bearer app_sk_abc123")],
    )
    assert status_bearer == 200

    # Bearer + cookie de sessão ainda exige Origin/Sec-Fetch-Site válido
    status_bearer_cookie, _, _ = await _run_asgi(
        app,
        method="POST",
        path="/api/v1/orgs/00000000-0000-0000-0000-000000000001/files/presign-upload",
        headers=[
            (b"authorization", b"Bearer app_sk_abc123"),
            (b"cookie", b"__Host-app_session=xyz"),
            (b"origin", b"https://evil.example.com"),
        ],
    )
    assert status_bearer_cookie == 403
