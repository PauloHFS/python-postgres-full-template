"""Testes de integração de verificação de e-mail, gestão de sessões ativas e CLI cleanup."""

from __future__ import annotations

import hashlib
import secrets

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import run_cleanup
from app.core import auth_tokens
from app.core.config import settings

pytestmark = pytest.mark.integration


async def test_email_verification_and_require_flag(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={"email": "verify@example.com", "password": "correct-horse-battery"},
    )
    assert reg.status_code == 201
    uid = reg.json()["id"]
    assert reg.json()["email_verified_at"] is None

    monkeypatch.setattr(settings, "require_email_verification", True)
    blocked = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "verify@example.com", "password": "correct-horse-battery"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "email not verified"

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    await auth_tokens.put(
        f"email_verify:{token_hash}",
        "email_verify",
        {"user_id": uid},
        ttl_s=3600,
    )

    verified = await api_client.post("/api/v1/auth/email/verify", json={"token": raw_token})
    assert verified.status_code == 200

    # Token é de uso único
    reused = await api_client.post("/api/v1/auth/email/verify", json={"token": raw_token})
    assert reused.status_code == 400

    ok_login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "verify@example.com", "password": "correct-horse-battery"},
    )
    assert ok_login.status_code == 200
    assert ok_login.json()["user"]["email_verified_at"] is not None

    # Cria segunda sessão sintética para testar listagem e revogação
    await db_session.execute(
        text(
            "INSERT INTO sessions (user_id, token_hash, user_agent, expires_at) "
            "VALUES (:uid, 'other-hash', 'Mobile App', now() + interval '1 day')"
        ),
        {"uid": uid},
    )
    await db_session.commit()

    sessions_resp = await api_client.get("/api/v1/auth/sessions")
    assert sessions_resp.status_code == 200
    assert len(sessions_resp.json()) == 2
    assert sum(1 for s in sessions_resp.json() if s["is_current"]) == 1

    revoke_others = await api_client.post("/api/v1/auth/sessions/revoke-others")
    assert revoke_others.status_code == 200
    assert revoke_others.json()["revoked"] == 1

    # CLI cleanup roda limpo contra tabelas reais
    counts = await run_cleanup()
    assert set(counts) >= {"auth_tokens", "sessions", "procrastinate_jobs"}


async def test_email_otp_marks_email_verified(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    email = "otp-verify@example.com"
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "correct-horse-battery"},
    )
    assert reg.status_code == 201
    uid = reg.json()["id"]
    assert reg.json()["email_verified_at"] is None

    code = "123456"
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
    email_digest = hashlib.sha256(email.encode("utf-8")).hexdigest()
    await auth_tokens.put(
        f"email_otp:{email_digest}",
        "email_otp",
        {"user_id": uid},
        ttl_s=600,
        secret_hash=code_hash,
    )

    resp = await api_client.post(
        "/api/v1/auth/otp/email/verify",
        json={"email": email, "code": code},
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["email_verified_at"] is not None

    verified_db = (
        await db_session.execute(
            text("SELECT email_verified_at FROM users WHERE id = :uid"),
            {"uid": uid},
        )
    ).scalar_one()
    assert verified_db is not None
