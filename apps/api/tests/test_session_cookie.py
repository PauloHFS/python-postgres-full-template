"""Cookie de sessão: set mantém TTL, clear expira sem `max_age`, e `__Host-` em prod."""

from __future__ import annotations

from starlette.responses import Response

from app.core.config import Settings, settings
from app.core.security import clear_session_cookie, set_session_cookie


def test_clear_session_cookie_expires_without_max_age_kwarg() -> None:
    # Antes do fix, delete_cookie recebia max_age e estourava TypeError (500).
    response = Response()

    clear_session_cookie(response)

    header = response.headers["set-cookie"].lower()
    assert f"{settings.effective_session_cookie_name.lower()}=" in header
    assert "max-age=0" in header
    assert "expires=" in header
    assert "httponly" in header


def test_set_session_cookie_keeps_ttl() -> None:
    response = Response()

    set_session_cookie(response, "opaque-token")

    header = response.headers["set-cookie"].lower()
    assert f"max-age={settings.session_ttl_seconds}" in header
    assert "opaque-token" in header


def test_effective_session_cookie_name_uses_host_prefix_in_prod() -> None:
    prod_cfg = Settings(
        app_env="prod",
        app_slug="acme",
        secret_key="s" * 40,
        cookie_secure=True,
        web_origin="https://app.example.com",
    )
    assert prod_cfg.effective_session_cookie_name == "__Host-acme_session"

    dev_cfg = Settings(app_env="local", app_slug="acme", cookie_secure=False)
    assert dev_cfg.effective_session_cookie_name == "acme_session"
