"""CSP de produção: diretivas travadas por teste + seleção do header (enforce vs report-only).

Estes testes existem para que *afrouxar* a CSP exija editar este arquivo e, por consequência,
apareça na revisão do PR. Cada diretiva é assertada individualmente — `==` contra o
dicionário inteiro quebraria em mudança de ordem/formatação sem mudança de política.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from types import SimpleNamespace
from typing import Any

import pytest

from app.core import middleware
from app.core.config import Settings
from app.core.middleware import (
    CSP_POLICY,
    SecurityHeadersMiddleware,
    build_csp_policy,
)

# Contrato da CSP. Mudar qualquer valor aqui (ou em CSP_POLICY) deve ser decisão explícita.
EXPECTED_AS_WRITTEN: dict[str, str] = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data:",
    "font-src": "'self' data:",
    "connect-src": "'self'",
    "object-src": "'none'",
    "base-uri": "'self'",
    "frame-ancestors": "'none'",
    "form-action": "'self'",
}

EXPECTED_SOURCES: dict[str, frozenset[str]] = {
    directive: frozenset(value.split()) for directive, value in EXPECTED_AS_WRITTEN.items()
}

_DEFAULT_ORDER = list(EXPECTED_AS_WRITTEN)


def _parse_csp(policy: str) -> dict[str, str]:
    """`default-src 'self'; object-src 'none'` -> `{"default-src": "'self'", ...}`."""
    parsed: dict[str, str] = {}
    for segment in policy.split(";"):
        directive = segment.strip()
        if not directive:
            continue
        name, _, value = directive.partition(" ")
        parsed[name] = value.strip()
    return parsed


def _sources(policy: str, directive: str) -> frozenset[str]:
    return frozenset(_parse_csp(policy).get(directive, "").split())


async def _ok_app(_scope: Any, _receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


async def _run_asgi(asgi_app: Any) -> tuple[int, dict[str, str]]:
    messages: list[MutableMapping[str, Any]] = []
    scope: dict[str, Any] = {"type": "http", "method": "GET", "scheme": "http", "path": "/"}

    async def send(msg: MutableMapping[str, Any]) -> None:
        messages.append(msg)

    await asgi_app(scope, _receive, send)  # type: ignore[arg-type]
    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in start["headers"]}
    return int(start["status"]), headers


# ---------------------------------------------------------------------------
# (1) Conjunto de diretivas travado
# ---------------------------------------------------------------------------


def test_csp_policy_exposes_exactly_the_expected_directives() -> None:
    parsed = _parse_csp(CSP_POLICY)

    assert set(parsed) == set(EXPECTED_AS_WRITTEN)


@pytest.mark.parametrize(
    ("directive", "written"),
    list(EXPECTED_AS_WRITTEN.items()),
    ids=_DEFAULT_ORDER,
)
def test_csp_policy_pins_each_directive(directive: str, written: str) -> None:
    assert _parse_csp(CSP_POLICY)[directive] == written


def test_build_csp_policy_without_config_is_identical_to_csp_policy() -> None:
    assert build_csp_policy() == CSP_POLICY
    assert build_csp_policy(None, None) == CSP_POLICY
    assert build_csp_policy("   ", "") == CSP_POLICY


def test_build_csp_policy_keeps_every_other_directive_intact_with_extras() -> None:
    policy = build_csp_policy("https://api.example.com", "https://key@errors.example.com/1")
    parsed = _parse_csp(policy)

    assert set(parsed) == set(EXPECTED_AS_WRITTEN)
    for directive, value in EXPECTED_AS_WRITTEN.items():
        if directive == "connect-src":
            continue
        assert parsed[directive] == value


def test_csp_policy_has_no_duplicate_sources_or_directives() -> None:
    policy = build_csp_policy(
        "https://api.example.com https://api.example.com https://cdn.example.com",
        "https://key@errors.example.com/1",
    )

    for directive, written in _parse_csp(policy).items():
        sources = written.split()
        assert len(sources) == len(set(sources)), f"{directive} tem fonte duplicada"


# ---------------------------------------------------------------------------
# (2) connect-src: extras + origem do Sentry, sem duplicar
# ---------------------------------------------------------------------------


def test_connect_src_adds_extras_and_sentry_origin_without_duplication() -> None:
    policy = build_csp_policy(
        "https://api.example.com https://cdn.example.com",
        "https://publickey123@errors.observability.example.com/42?x=1",
    )

    assert _sources(policy, "connect-src") == frozenset(
        {
            "'self'",
            "https://api.example.com",
            "https://cdn.example.com",
            "https://errors.observability.example.com",
        }
    )
    # A DSN carrega credencial/path: nada disso pode vazar para o header.
    assert "publickey123" not in policy
    assert "errors.observability.example.com/42" not in policy


def test_connect_src_deduplicates_extras_that_repeat_self_or_each_other() -> None:
    policy = build_csp_policy("'self' https://api.example.com https://api.example.com")

    source_list = _parse_csp(policy)["connect-src"].split()
    assert source_list == ["'self'", "https://api.example.com"]


def test_connect_src_does_not_duplicate_when_sentry_origin_already_in_extras() -> None:
    policy = build_csp_policy(
        "https://errors.example.com",
        "https://key@errors.example.com/1",
    )

    assert _parse_csp(policy)["connect-src"] == "'self' https://errors.example.com"


def test_connect_src_ignores_non_http_sentry_dsn() -> None:
    policy = build_csp_policy(None, "not-a-dsn")

    assert policy == CSP_POLICY


def test_malformed_extra_dsn_does_not_break_policy() -> None:
    policy = build_csp_policy(None, "https:///no-host")

    assert policy == CSP_POLICY


# ---------------------------------------------------------------------------
# (3) Diretivas que não podem virar curinga
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("directive", ["object-src", "base-uri", "frame-ancestors"])
def test_lockdown_directives_can_never_become_wildcard(directive: str) -> None:
    for policy in (
        CSP_POLICY,
        build_csp_policy("https://api.example.com", "https://key@errors.example.com/1"),
    ):
        sources = _sources(policy, directive)
        assert "*" not in sources, f"{directive} liberou curinga em {policy!r}"
        assert sources == EXPECTED_SOURCES[directive]


def test_object_src_is_none_and_framing_is_denied() -> None:
    parsed = _parse_csp(CSP_POLICY)

    assert parsed["object-src"] == "'none'"
    assert parsed["frame-ancestors"] == "'none'"
    assert parsed["base-uri"] == "'self'"


# ---------------------------------------------------------------------------
# (4) Header emitido: enforce vs report-only
# ---------------------------------------------------------------------------


async def test_prod_default_emits_enforcing_header_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        middleware,
        "settings",
        SimpleNamespace(is_prod=True, csp_connect_src=None, sentry_dsn=None),
    )

    status, headers = await _run_asgi(SecurityHeadersMiddleware(_ok_app))

    assert status == 200
    assert headers["content-security-policy"] == CSP_POLICY
    assert "content-security-policy-report-only" not in headers


async def test_prod_report_only_emits_report_only_header_and_not_enforce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        middleware,
        "settings",
        SimpleNamespace(
            is_prod=True,
            csp_report_only=True,
            csp_connect_src="https://api.example.com",
            sentry_dsn=None,
        ),
    )

    status, headers = await _run_asgi(SecurityHeadersMiddleware(_ok_app))

    assert status == 200
    assert headers["content-security-policy-report-only"] == build_csp_policy(
        "https://api.example.com", None
    )
    assert "content-security-policy" not in headers
    # Os demais headers de segurança continuam valendo em report-only.
    assert headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert headers["x-frame-options"] == "DENY"


async def test_non_prod_never_emits_csp_even_in_report_only_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        middleware,
        "settings",
        SimpleNamespace(is_prod=False, csp_report_only=True),
    )

    status, headers = await _run_asgi(SecurityHeadersMiddleware(_ok_app))

    assert status == 200
    assert "content-security-policy" not in headers
    assert "content-security-policy-report-only" not in headers


async def test_middleware_tem_precedencia_sobre_header_da_rota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O middleware é a fonte da verdade da CSP, não a rota.

    Antes isto era um `setdefault` "que respeita override" -- e era o bug: a rota
    definia o header e o middleware deixava passar, então a configuração de CSP
    ficava desligada por uma rota. Nenhuma rota deve poder afrouxar a CSP sem
    alterar esta config.
    """
    monkeypatch.setattr(middleware, "settings", SimpleNamespace(is_prod=True, csp_report_only=True))

    async def app_with_header(_scope: Any, _receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-security-policy-report-only", b"default-src 'none'")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    _, headers = await _run_asgi(SecurityHeadersMiddleware(app_with_header))

    # O valor vem da config (build_csp_policy), nao da rota.
    assert headers["content-security-policy-report-only"] != "default-src 'none'"
    assert "frame-ancestors 'none'" in headers["content-security-policy-report-only"]


async def test_report_only_remove_enforce_setado_pela_rota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ligado o report-only, um `Content-Security-Policy` já posto não pode sobreviver.

    Este é o bug que o `setdefault` escondia: a rota define o header enforce, o
    middleware adiciona o report-only por cima, e o browser continua aplicando a
    política bloqueante -- o modo de relatório vira decorativo sem nenhum erro.
    """
    monkeypatch.setattr(middleware, "settings", SimpleNamespace(is_prod=True, csp_report_only=True))

    async def app_with_enforce_header(_scope: Any, _receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-security-policy", b"default-src 'none'")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    _, headers = await _run_asgi(SecurityHeadersMiddleware(app_with_enforce_header))

    assert "content-security-policy" not in headers, (
        "rota definiu o header enforce e o modo report-only deveria remove-lo; "
        f"o browser aplicaria a politica bloqueante. headers={headers}"
    )
    assert "content-security-policy-report-only" in headers


async def test_enforce_remove_report_only_setado_pela_rota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O inverso: no modo enforce, o header report-only da rota tem de sair."""
    monkeypatch.setattr(
        middleware, "settings", SimpleNamespace(is_prod=True, csp_report_only=False)
    )

    async def app_with_report_only_header(_scope: Any, _receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-security-policy-report-only", b"default-src 'none'")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    _, headers = await _run_asgi(SecurityHeadersMiddleware(app_with_report_only_header))

    assert "content-security-policy-report-only" not in headers
    assert "content-security-policy" in headers


# ---------------------------------------------------------------------------
# (5) Settings: modo default é enforce, report-only é opt-in via env
# ---------------------------------------------------------------------------


def test_settings_default_is_enforce() -> None:
    assert Settings.model_fields["csp_report_only"].default is False
