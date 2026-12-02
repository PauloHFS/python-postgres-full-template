"""Testes das correções críticas de segurança da Fase 1 (sem Postgres — AD-008)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from webauthn.helpers.exceptions import InvalidRegistrationResponse

from app.api.deps import SessionContext, verify_step_up
from app.api.schemas import StepUpIn
from app.api.v1.endpoints import auth as auth_endpoints
from app.api.v1.endpoints import twofa as twofa_endpoints
from app.core.email import EmailMessage, SmtpProvider
from app.core.security import hash_password
from app.jobs.tasks.email import send_email


def _request() -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


async def test_email_provider_never_logs_otp_subject_or_raw_recipient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    class _FakeLogger:
        def info(self, event: str, **kwargs: Any) -> None:
            events.append((event, kwargs))

    provider = SmtpProvider("localhost", 1025, "noreply@example.com", log_only=True)
    monkeypatch.setattr(provider, "_log", _FakeLogger())

    await provider.send(
        EmailMessage(
            to="secret.user@example.com",
            subject="Seu código de acesso: 654321",
            text="Código: 654321",
        )
    )

    assert len(events) == 1
    _event, logged = events[0]
    serialized = repr(logged)
    assert "secret.user@example.com" not in serialized
    assert "654321" not in serialized
    assert logged["recipient_count"] == 1
    assert len(logged["recipients_fp"]) == 1


async def test_send_email_task_returns_sanitized_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.core.email.send_email",
        AsyncMock(return_value=None),
    )

    result = await send_email.func(
        SimpleNamespace(job=None),
        to="alice@example.com",
        subject="Assunto confidencial",
        text="Corpo",
    )

    assert result == {"recipient_count": 1, "status": "sent"}


async def test_verify_email_otp_enforces_2fa_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()
    monkeypatch.setattr(auth_endpoints, "enforce_account_limit", AsyncMock(return_value=None))
    monkeypatch.setattr(
        auth_endpoints.auth_tokens,
        "pop_if_secret_match",
        AsyncMock(return_value={"user_id": str(uid)}),
    )
    monkeypatch.setattr(
        auth_endpoints.totp_mod,
        "store_pending",
        AsyncMock(return_value="pending-tok-123456"),
    )

    class _MappingResult:
        def __init__(self, row: dict[str, Any] | None = None, scalar: Any = None) -> None:
            self._row = row
            self._scalar = scalar

        def mappings(self) -> _MappingResult:
            return self

        def first(self) -> dict[str, Any] | None:
            return self._row

        def scalar_one_or_none(self) -> Any:
            return self._scalar

    class _FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, *_args: Any, **_kwargs: Any) -> _MappingResult:
            self.calls += 1
            if self.calls == 1:
                return _MappingResult(
                    row={
                        "id": uid,
                        "email": "alice@example.com",
                        "full_name": "Alice",
                        "is_superuser": False,
                        "is_active": True,
                        "totp_enabled": True,
                        "email_verified_at": datetime.now(UTC),
                    }
                )
            return _MappingResult(scalar=None)

        async def commit(self) -> None:
            raise AssertionError("não deve emitir sessão antes do 2FA")

    response = Response()
    out = await auth_endpoints.verify_email_otp(
        auth_endpoints.EmailOtpVerifyIn(email="alice@example.com", code="123456"),
        _request(),
        response,
        _FakeSession(),  # type: ignore[arg-type]
    )

    assert out.requires_2fa is True
    assert out.pending_token == "pending-tok-123456"
    assert out.methods == ["totp"]
    assert "set-cookie" not in response.headers


async def test_step_up_auth_requires_password_or_recent_reauth() -> None:
    user: Any = SimpleNamespace(
        id=uuid4(),
        password_hash=hash_password("correct-password-123"),
        is_active=True,
        totp_enabled=True,
    )
    stale_ctx = SessionContext(
        user=user,
        session_id=uuid4(),
        token_hash="th",
        reauth_at=datetime.now(UTC) - timedelta(minutes=10),
    )

    with pytest.raises(HTTPException) as exc:
        await verify_step_up(stale_ctx)
    assert exc.value.status_code == 401
    assert exc.value.detail == "reauthentication required"

    with pytest.raises(HTTPException) as exc_wrong:
        await verify_step_up(stale_ctx, "wrong-password-123")
    assert exc_wrong.value.status_code == 401

    # Senha correta no payload passa mesmo com reauth antigo
    await verify_step_up(stale_ctx, "correct-password-123")

    fresh_ctx = SessionContext(
        user=user,
        session_id=uuid4(),
        token_hash="th",
        reauth_at=datetime.now(UTC) - timedelta(seconds=30),
    )
    await verify_step_up(fresh_ctx)


async def test_totp_disable_rejects_without_step_up() -> None:
    user: Any = SimpleNamespace(
        id=uuid4(),
        password_hash=hash_password("correct-password-123"),
        is_active=True,
        totp_enabled=True,
    )
    ctx = SessionContext(user=user, session_id=uuid4(), token_hash="th", reauth_at=None)

    with pytest.raises(HTTPException) as exc:
        await twofa_endpoints.totp_disable(
            ctx, cast(Any, SimpleNamespace()), StepUpIn(current_password="wrong-password")
        )
    assert exc.value.status_code == 401


async def test_passkey_register_verify_maps_webauthn_exception_to_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()
    monkeypatch.setattr(
        twofa_endpoints,
        "_consume_challenge",
        AsyncMock(return_value={"user_id": str(uid)}),
    )

    def _raise_invalid(**_kwargs: Any) -> NoReturn:
        raise InvalidRegistrationResponse("bad attestation")

    monkeypatch.setattr(
        twofa_endpoints.wa,
        "complete_registration",
        _raise_invalid,
    )

    payload = twofa_endpoints.PasskeyRegisterIn(
        challenge="abc12345:pending-token-123",
        credential=twofa_endpoints.PasskeyRegistrationCredential(
            id="AQID",
            rawId="AQID",
            type="public-key",
            response=twofa_endpoints.PasskeyRegistrationResponse(
                clientDataJSON="abc",
                attestationObject="def",
            ),
        ),
    )
    user: Any = SimpleNamespace(id=uid)

    with pytest.raises(HTTPException) as exc:
        await twofa_endpoints.passkey_register_verify(payload, user, SimpleNamespace())  # type: ignore[arg-type]
    assert exc.value.status_code == 400
