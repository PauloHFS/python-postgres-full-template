"""Testes de integração de autenticação, sessão, throttle de last_seen e step-up auth."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from pyotp.totp import TOTP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

pytestmark = pytest.mark.integration


async def test_register_login_session_touch_throttle_and_logout(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "alice@example.com",
            "password": "correct-horse-battery",
            "full_name": "Alice",
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["id"]

    login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200
    assert login.json()["requires_2fa"] is False
    assert settings.effective_session_cookie_name in api_client.cookies

    me1 = await api_client.get("/api/v1/auth/me")
    assert me1.status_code == 200
    assert me1.json()["email"] == "alice@example.com"

    first_seen = (
        await db_session.execute(
            text("SELECT last_seen FROM sessions WHERE user_id = :uid"),
            {"uid": user_id},
        )
    ).scalar_one()

    # Segunda chamada imediata não deve atualizar last_seen (throttle de 300s).
    me2 = await api_client.get("/api/v1/auth/me")
    assert me2.status_code == 200
    second_seen = (
        await db_session.execute(
            text("SELECT last_seen FROM sessions WHERE user_id = :uid"),
            {"uid": user_id},
        )
    ).scalar_one()
    assert second_seen == first_seen

    # Setup + confirm TOTP
    setup = await api_client.post("/api/v1/auth/2fa/totp/setup")
    assert setup.status_code == 200
    secret = setup.json()["secret"]

    confirm = await api_client.post(
        "/api/v1/auth/2fa/totp/confirm",
        json={"code": TOTP(secret).now()},
    )
    assert confirm.status_code == 200

    # Desabilitar TOTP sem senha/reauth deve falhar (step-up auth).
    disable_no_auth = await api_client.post("/api/v1/auth/2fa/totp/disable")
    assert disable_no_auth.status_code == 401

    # Reautenticação habilita a janela de step-up.
    reauth = await api_client.post(
        "/api/v1/auth/reauth",
        json={"current_password": "correct-horse-battery"},
    )
    assert reauth.status_code == 200

    disable_ok = await api_client.post("/api/v1/auth/2fa/totp/disable")
    assert disable_ok.status_code == 200

    logout = await api_client.post("/api/v1/auth/logout")
    assert logout.status_code == 204
    assert (await api_client.get("/api/v1/auth/me")).status_code == 401
