"""Testes unitários das melhorias de Go-Live (sem Postgres — AD-008)."""

from __future__ import annotations

import base64
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import cli
from app.api.v1.endpoints import auth as auth_endpoints
from app.api.v1.endpoints.auth import ResetPasswordIn, reset_password
from app.core import auth_tokens, crypto, totp
from app.jobs.app import dlq_replay_aad, encode_dlq_replay


class _MappingResult:
    def __init__(self, row: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None):
        self._row = row
        self._rows = rows or []

    def mappings(self) -> _MappingResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._row

    def all(self) -> list[dict[str, Any]]:
        return self._rows


async def test_reset_password_preserves_token_on_422_and_pops_on_valid_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()
    token_store: dict[str, dict[str, Any]] = {}
    peek_calls = 0
    pop_calls = 0

    async def fake_peek(key: str, kind: str) -> dict[str, Any] | None:
        nonlocal peek_calls
        del kind
        peek_calls += 1
        return token_store.get(key)

    async def fake_pop(key: str, kind: str) -> dict[str, Any] | None:
        nonlocal pop_calls
        del kind
        pop_calls += 1
        return token_store.pop(key, None)

    class _FakeSession:
        def __init__(self) -> None:
            self.committed = False

        async def execute(self, stmt: Any, _params: dict[str, Any] | None = None) -> _MappingResult:
            sql = str(stmt)
            if "SELECT p.email" in sql:
                return _MappingResult(row={"email": "alice@example.com"})
            return _MappingResult(row=None)

        async def commit(self) -> None:
            self.committed = True

    monkeypatch.setattr(auth_endpoints.auth_tokens, "peek", fake_peek)
    monkeypatch.setattr(auth_endpoints.auth_tokens, "pop", fake_pop)

    raw_token = "reset-token-1234567890"
    token_key = f"pwd_reset:{auth_endpoints._hash_reset_token(raw_token)}"  # pyright: ignore[reportPrivateUsage]
    token_store[token_key] = {"user_id": str(uid)}

    # Senha fraca -> 422 preservando o token
    session_weak = _FakeSession()
    with pytest.raises(HTTPException) as exc:
        await reset_password(
            ResetPasswordIn(token=raw_token, new_password="password123"),
            session_weak,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 422
    assert peek_calls == 1
    assert pop_calls == 0
    assert token_key in token_store
    assert session_weak.committed is False

    # Senha forte -> consome via pop e commita
    session_ok = _FakeSession()
    out = await reset_password(
        ResetPasswordIn(token=raw_token, new_password="c0rrect-h0rse-battery"),
        session_ok,  # type: ignore[arg-type]
    )
    assert out.ok is True
    assert peek_calls == 2
    assert pop_calls == 1
    assert token_key not in token_store
    assert session_ok.committed is True


async def test_reset_password_rejects_concurrent_consumed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()

    async def fake_peek(_key: str, _kind: str) -> dict[str, Any]:
        return {"user_id": str(uid)}

    async def fake_pop(_key: str, _kind: str) -> None:
        return None

    class _FakeSession:
        def __init__(self) -> None:
            self.committed = False

        async def execute(self, stmt: Any, _params: dict[str, Any] | None = None) -> _MappingResult:
            if "SELECT p.email" in str(stmt):
                return _MappingResult(row={"email": "alice@example.com"})
            return _MappingResult(row=None)

        async def commit(self) -> None:
            self.committed = True

    monkeypatch.setattr(auth_endpoints.auth_tokens, "peek", fake_peek)
    monkeypatch.setattr(auth_endpoints.auth_tokens, "pop", fake_pop)

    session = _FakeSession()
    with pytest.raises(HTTPException) as exc:
        await reset_password(
            ResetPasswordIn(token="reset-token-1234567890", new_password="c0rrect-h0rse-battery"),
            session,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 400
    assert session.committed is False


def test_auth_tokens_user_id_column_contract() -> None:
    assert "user_id" in auth_tokens.PUT_SQL
    uid = uuid4()
    assert auth_tokens._coerce_uuid(uid) == uid  # pyright: ignore[reportPrivateUsage]
    assert auth_tokens._coerce_uuid(str(uid)) == uid  # pyright: ignore[reportPrivateUsage]
    assert auth_tokens._coerce_uuid("not-a-uuid") is None  # pyright: ignore[reportPrivateUsage]
    assert auth_tokens._coerce_uuid(None) is None  # pyright: ignore[reportPrivateUsage]


async def test_cli_rotate_encryption_keys_rotates_and_respects_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_key = "old-secret-key-at-least-32-bytes-long"
    new_key = "new-secret-key-at-least-32-bytes-long"

    monkeypatch.setattr(crypto.settings, "secret_key", old_key)
    monkeypatch.setattr(crypto.settings, "secret_key_previous", None)

    old_totp = totp.encrypt_secret(totp.generate_secret())
    old_dlq_enc = encode_dlq_replay("email.send", 42, {"to": "alice@example.com"})

    monkeypatch.setattr(crypto.settings, "secret_key", new_key)
    monkeypatch.setattr(crypto.settings, "secret_key_previous", old_key)

    current_totp = totp.encrypt_secret(totp.generate_secret())
    current_dlq_enc = encode_dlq_replay("email.send", 43, {"to": "bob@example.com"})

    totp_rows = [
        {"user_id": uuid4(), "totp_secret_enc": old_totp},
        {"user_id": uuid4(), "totp_secret_enc": current_totp},
    ]
    dlq_rows = [
        {"id": 1, "kind": "email.send", "original_job_id": 42, "replay_enc": old_dlq_enc},
        {"id": 2, "kind": "email.send", "original_job_id": 43, "replay_enc": current_dlq_enc},
    ]

    updates: list[tuple[str, dict[str, Any]]] = []

    class _FakeTx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_args: Any) -> None:
            return None

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        def begin(self) -> _FakeTx:
            return _FakeTx()

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _MappingResult:
            sql = str(stmt)
            if "FROM user_pii" in sql:
                return _MappingResult(rows=totp_rows)
            if "FROM dead_letters" in sql:
                return _MappingResult(rows=dlq_rows)
            updates.append((sql, params or {}))
            return _MappingResult()

    monkeypatch.setattr(cli.db_session, "SessionLocal", _FakeSession)

    dry_counts = await cli.rotate_encryption_keys(dry_run=True)
    assert dry_counts == {
        "totp_rotated": 1,
        "totp_skipped": 1,
        "dlq_rotated": 1,
        "dlq_skipped": 1,
    }
    assert updates == []

    real_counts = await cli.rotate_encryption_keys(dry_run=False)
    assert real_counts == dry_counts
    assert len(updates) == 2

    new_totp_bytes = updates[0][1]["enc"]
    assert totp.is_encrypted_with_current_key(new_totp_bytes) is True

    new_dlq_b64 = updates[1][1]["enc"]
    new_dlq_bytes = base64.b64decode(new_dlq_b64.encode("ascii"))
    assert crypto.is_pii_encrypted_with_current_key(
        new_dlq_bytes,
        aad=dlq_replay_aad("email.send", 42),
        purpose="dlq-replay",
    )
