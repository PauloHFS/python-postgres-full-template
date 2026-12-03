"""Testes de segurança dos endpoints 2FA (sem DB — AD-008).

Cobrem os três achados da lane A2:
- a passkey usada no login precisa pertencer ao user do pending;
- os endpoints sensíveis têm rate limit ligado;
- o pending token de login não pode ser trocado por challenge mais de uma vez.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from pyotp.totp import TOTP
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.deps import AuthenticatedUser, SessionContext
from app.api.v1.endpoints import twofa
from app.core import ratelimit

_CLIENT_IP = "203.0.113.7"


def _route(path: str) -> Any:
    for route in twofa.router.routes:
        if getattr(route, "path", None) == path:
            return route
    raise AssertionError(f"rota {path} não encontrada")


def _request() -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [],
        "client": (_CLIENT_IP, 12345),
    }
    return Request(scope)


def _rate_limit_callables(route: Any) -> list[Callable[..., Awaitable[None]]]:
    callables: list[Callable[..., Awaitable[None]]] = []
    for dep in route.dependencies:
        if dep.dependency is not None:
            callables.append(cast(Callable[..., Awaitable[None]], dep.dependency))
    return callables


async def _call_dep(dep: Callable[..., Awaitable[None]]) -> None:
    await dep(_request())


# --- 1. Passkey scoped to the pending user ---------------------------------
def test_passkey_lookup_sql_filters_by_user() -> None:
    """Sem `user_id = :uid`, a passkey do atacante autentica a vítima (ATO)."""
    assert "credential_id = :cid" in twofa.PASSKEY_LOOKUP_SQL
    assert "user_id = :uid" in twofa.PASSKEY_LOOKUP_SQL
    # bind params, nunca interpolação
    assert ":cid" in twofa.PASSKEY_LOOKUP_SQL
    assert ":uid" in twofa.PASSKEY_LOOKUP_SQL


def test_passkey_update_sql_filters_by_user() -> None:
    assert "credential_id = :cid" in twofa.PASSKEY_UPDATE_SQL
    assert "user_id = :uid" in twofa.PASSKEY_UPDATE_SQL


# --- 2. Rate limit wired to sensitive endpoints -----------------------------
@pytest.mark.parametrize(
    ("path", "scope", "limit", "window_s"),
    [
        ("/2fa/totp/confirm", "2fa.totp.confirm", 10, 60),
        ("/2fa/verify", "2fa.verify", 10, 60),
        ("/2fa/passkey/login/options", "2fa.passkey.login.options", 20, 60),
        ("/2fa/passkey/login/verify", "2fa.passkey.login.verify", 20, 60),
        ("/2fa/passkey/passwordless/options", "2fa.passkey.passwordless.options", 20, 60),
        ("/2fa/passkey/passwordless/verify", "2fa.passkey.passwordless.verify", 20, 60),
    ],
)
def test_sensitive_endpoint_has_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    scope: str,
    limit: int,
    window_s: int,
) -> None:
    calls: list[tuple[str, int, int]] = []

    async def fake_hit(key: str, limit: int, window_s: int) -> tuple[int, Any]:
        calls.append((key, limit, window_s))
        return 1, None

    monkeypatch.setattr(ratelimit, "hit", fake_hit)

    deps = _rate_limit_callables(_route(path))
    assert deps, f"{path} sem dependency de rate limit"
    for dep in deps:
        asyncio.run(_call_dep(dep))

    assert calls == [(f"{_CLIENT_IP}:{scope}", limit, window_s)]


# --- 3. Pending token cannot be refreshed forever ---------------------------
def test_login_options_rejects_pending_that_already_has_challenge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_consume(_token: str) -> dict[str, Any]:
        return {"user_id": "user-1", "challenge": "already-minted"}

    monkeypatch.setattr(twofa.totp_mod, "consume_pending", fake_consume)

    async def call() -> None:
        await twofa.passkey_login_options(twofa.PendingIn(pending_token="x" * 16), cast(Any, None))

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(call())

    assert exc_info.value.status_code == 401


# --- 4. TOTP re-setup preserves active secret until /confirm ----------------
def test_totp_setup_stores_pending_without_overwriting_active_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()
    active_secret = twofa.totp_mod.generate_secret()
    active_enc = twofa.totp_mod.encrypt_secret(active_secret)
    pending_store: dict[str, bytes] = {}
    executed_sqls: list[str] = []
    committed = False

    async def fake_store_setup(user_id: str, encrypted: bytes) -> None:
        pending_store[user_id] = encrypted

    async def fake_get_setup(user_id: str) -> bytes | None:
        return pending_store.get(user_id)

    async def fake_delete_setup(user_id: str) -> None:
        pending_store.pop(user_id, None)

    monkeypatch.setattr(twofa.totp_mod, "store_setup_secret", fake_store_setup)
    monkeypatch.setattr(twofa.totp_mod, "get_setup_secret", fake_get_setup)
    monkeypatch.setattr(twofa.totp_mod, "delete_setup_secret", fake_delete_setup)

    user = AuthenticatedUser(
        id=uid,
        email="alice@example.com",
        password_hash="x",
        full_name="Alice",
        status="active",
        is_active=True,
        is_superuser=False,
        email_verified_at=None,
        totp_enabled=True,
        totp_secret_enc=active_enc,
        totp_confirmed_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    ctx = SessionContext(
        user=user,
        session_id=uuid4(),
        token_hash="th",
        reauth_at=datetime.now(UTC),
    )

    setup_out = asyncio.run(twofa.totp_setup(ctx, payload=None))
    assert str(uid) in pending_store
    assert setup_out.secret != active_secret

    class _FakeSession:
        async def execute(self, sql: Any, params: dict[str, Any] | None = None) -> None:
            del params
            executed_sqls.append(str(sql))

        async def commit(self) -> None:
            nonlocal committed
            committed = True

    # Código inválido mantém segredo pendente e não altera o banco
    with pytest.raises(HTTPException) as bad_exc:
        asyncio.run(
            twofa.totp_confirm(
                twofa.TotpConfirmIn(code="000000"),
                user,
                cast(Any, _FakeSession()),
            )
        )
    assert bad_exc.value.status_code == 401
    assert str(uid) in pending_store
    assert executed_sqls == []
    assert committed is False

    # Código válido promove segredo para user_pii, limpa códigos antigos e remove pendente
    valid_code = TOTP(setup_out.secret).now()
    confirm_out = asyncio.run(
        twofa.totp_confirm(
            twofa.TotpConfirmIn(code=valid_code),
            user,
            cast(Any, _FakeSession()),
        )
    )
    assert confirm_out.enabled is True
    assert len(confirm_out.recovery_codes) == 10
    assert committed is True
    assert str(uid) not in pending_store
    assert any("UPDATE user_pii SET totp_secret_enc" in s for s in executed_sqls)
    assert any("DELETE FROM totp_recovery_codes" in s for s in executed_sqls)
