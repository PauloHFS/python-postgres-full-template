"""Armazenamento durável e atômico de tokens de autenticação em `auth_tokens` (LOGGED).

Usado para reset de senha, verificação de e-mail, OTP por e-mail e pending de 2FA.
Ao contrário de `kv_cache` (UNLOGGED), `auth_tokens` sobrevive a restarts/failovers
do PostgreSQL e garante consumo atômico (`DELETE ... RETURNING`) sem TOCTOU.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text

from app.db.session import SessionLocal

PUT_SQL = """
    INSERT INTO auth_tokens (key, kind, user_id, secret_hash, payload, attempts, expires_at)
    VALUES (:key, :kind, :user_id, :secret_hash, CAST(:payload AS jsonb), 0, :expires_at)
    ON CONFLICT (key) DO UPDATE
       SET kind        = EXCLUDED.kind,
           user_id     = EXCLUDED.user_id,
           secret_hash = EXCLUDED.secret_hash,
           payload     = EXCLUDED.payload,
           attempts    = 0,
           expires_at  = EXCLUDED.expires_at
"""

POP_SQL = """
    DELETE FROM auth_tokens
     WHERE key = :key
       AND kind = :kind
       AND expires_at > :now
    RETURNING payload
"""

PEEK_SQL = """
    SELECT payload
      FROM auth_tokens
     WHERE key = :key
       AND kind = :kind
       AND expires_at > :now
"""

POP_IF_SECRET_MATCH_SQL = """
    DELETE FROM auth_tokens
     WHERE key = :key
       AND kind = :kind
       AND secret_hash = :secret_hash
       AND attempts < :max_attempts
       AND expires_at > :now
    RETURNING payload
"""

BUMP_ATTEMPTS_SQL = """
    UPDATE auth_tokens
       SET attempts = attempts + 1
     WHERE key = :key
       AND kind = :kind
       AND expires_at > :now
    RETURNING attempts
"""

DELETE_SQL = "DELETE FROM auth_tokens WHERE key = :key AND kind = :kind"


def _decode_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        return cast(dict[str, Any], json.loads(raw))
    return cast(dict[str, Any], raw)


def _coerce_uuid(raw: Any) -> UUID | None:
    if isinstance(raw, UUID):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return UUID(raw)
        except ValueError:
            return None
    return None


async def put(
    key: str,
    kind: str,
    payload: dict[str, Any],
    *,
    ttl_s: int,
    secret_hash: str | None = None,
    user_id: UUID | str | None = None,
) -> None:
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl_s)
    resolved_uid = _coerce_uuid(user_id) or _coerce_uuid(payload.get("user_id"))
    async with SessionLocal() as session, session.begin():
        await session.execute(
            text(PUT_SQL),
            {
                "key": key,
                "kind": kind,
                "user_id": resolved_uid,
                "secret_hash": secret_hash,
                "payload": json.dumps(payload),
                "expires_at": expires_at,
            },
        )


async def pop(key: str, kind: str) -> dict[str, Any] | None:
    """Consome atomicamente um token não expirado (uso único)."""
    async with SessionLocal() as session, session.begin():
        row = (
            (
                await session.execute(
                    text(POP_SQL),
                    {"key": key, "kind": kind, "now": datetime.now(UTC)},
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_payload(row["payload"])


async def peek(key: str, kind: str) -> dict[str, Any] | None:
    """Lê um token não expirado sem consumi-lo."""
    async with SessionLocal() as session:
        row = (
            (
                await session.execute(
                    text(PEEK_SQL),
                    {"key": key, "kind": kind, "now": datetime.now(UTC)},
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_payload(row["payload"])


async def delete(key: str, kind: str) -> None:
    """Remove explicitamente um token de `auth_tokens`."""
    async with SessionLocal() as session, session.begin():
        await session.execute(text(DELETE_SQL), {"key": key, "kind": kind})


async def pop_if_secret_match(
    key: str,
    kind: str,
    secret_hash: str,
    *,
    max_attempts: int,
) -> dict[str, Any] | None:
    """Consome atomicamente somente se `secret_hash` bater e estiver abaixo de `max_attempts`."""
    async with SessionLocal() as session, session.begin():
        row = (
            (
                await session.execute(
                    text(POP_IF_SECRET_MATCH_SQL),
                    {
                        "key": key,
                        "kind": kind,
                        "secret_hash": secret_hash,
                        "max_attempts": max_attempts,
                        "now": datetime.now(UTC),
                    },
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_payload(row["payload"])


async def bump_attempts(key: str, kind: str, *, max_attempts: int) -> int | None:
    """Incrementa tentativas atomicamente e remove o token se atingir `max_attempts`."""
    async with SessionLocal() as session, session.begin():
        row = (
            (
                await session.execute(
                    text(BUMP_ATTEMPTS_SQL),
                    {"key": key, "kind": kind, "now": datetime.now(UTC)},
                )
            )
            .mappings()
            .first()
        )
        if not row:
            return None
        attempts = int(row["attempts"])
        if attempts >= max_attempts:
            await session.execute(text(DELETE_SQL), {"key": key, "kind": kind})
        return attempts
