"""Testes de integração de OAuth 2.0 / `user_identities` no PostgreSQL 18 real."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth_tokens
from app.core.config import settings
from app.core.oauth import OAuthUserInfo
from app.services import oauth as oauth_service

pytestmark = pytest.mark.integration


async def test_oauth_creates_passwordless_user_allows_setting_password_and_antilockout(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "oauth_google_client_id", "gid")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "gsec")

    class _FakeGoogle:
        slug = "google"
        name = "Google"

        async def build_authorize_url(self, **_kw: Any) -> str:
            return "https://accounts.google.com/o/oauth2/v2/auth?state=ok"

        async def fetch_user_info(self, **_kw: Any) -> OAuthUserInfo:
            return OAuthUserInfo(
                provider="google",
                subject="google-sub-42",
                email="oauth-only@example.com",
                email_verified=True,
                full_name="OAuth Only",
            )

    def fake_get_adapter(_provider: str) -> _FakeGoogle:
        return _FakeGoogle()

    monkeypatch.setattr(oauth_service, "get_oauth_adapter", fake_get_adapter)

    await auth_tokens.put(
        f"oauth_state:{hashlib.sha256(b'state-1').hexdigest()}",
        "oauth_state",
        {
            "provider": "google",
            "code_verifier": "verifier",
            "nonce": "nonce",
            "bind_hash": hashlib.sha256(b"bind-1").hexdigest(),
            "next_path": "/dashboard",
        },
        ttl_s=600,
    )
    api_client.cookies.set(settings.effective_oauth_bind_cookie_name, "bind-1")

    cb = await api_client.get(
        "/api/v1/auth/oauth/google/callback?code=abc&state=state-1",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"].endswith("/dashboard")

    me = await api_client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "oauth-only@example.com"
    assert me.json()["has_password"] is False

    # Login por senha em conta sem senha retorna 401 sem quebrar bcrypt
    bad_pw_login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "oauth-only@example.com", "password": "correct-horse-battery"},
    )
    assert bad_pw_login.status_code == 401

    identities = await api_client.get("/api/v1/auth/identities")
    assert identities.status_code == 200
    assert len(identities.json()) == 1
    identity_id = identities.json()[0]["id"]

    # Exportação LGPD inclui identidades federadas
    exported = await api_client.get("/api/v1/users/me/export")
    assert exported.status_code == 200
    assert exported.json()["identities"][0]["provider"] == "google"

    # Anti-lockout impede remover única identidade sem senha/passkey
    blocked = await api_client.delete(f"/api/v1/auth/identities/{identity_id}")
    assert blocked.status_code == 409

    # Definir senha inicial libera has_password=True e permite desvincular
    set_pw = await api_client.post(
        "/api/v1/auth/password/change",
        json={"new_password": "correct-horse-battery-2"},
    )
    assert set_pw.status_code == 200
    me_after = await api_client.get("/api/v1/auth/me")
    assert me_after.json()["has_password"] is True

    unlinked = await api_client.delete(f"/api/v1/auth/identities/{identity_id}")
    assert unlinked.status_code == 204
    remaining = (
        await db_session.execute(
            text("SELECT COUNT(*)::int FROM user_identities WHERE id = :iid"),
            {"iid": identity_id},
        )
    ).scalar_one()
    assert remaining == 0
