"""Cache key/value em `kv_cache` (Postgres-only, sem Redis).

- `get(key)`: retorna o valor se existir e não estiver expirado; caso contrário None.
- `set(key, value, ttl_s=None)`: upsert com TTL opcional.
- `pop(key)`: lê e apaga atomicamente (DELETE ... RETURNING), evitando TOCTOU.
- `delete(key)`: remove.

`value` é qualquer coisa serializável em JSON (dict, list, str, int, float, bool, None).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from app.db.session import SessionLocal

# SQL exposto para testabilidade: testa-se a string, não o resultado.
GET_SQL = """
    SELECT value
      FROM kv_cache
     WHERE key = :key
       AND (expires_at IS NULL OR expires_at > :now)
"""

UPSERT_SQL = """
    INSERT INTO kv_cache (key, value, expires_at)
    VALUES (:key, CAST(:value AS jsonb), :expires_at)
    ON CONFLICT (key) DO UPDATE
       SET value      = EXCLUDED.value,
           expires_at = EXCLUDED.expires_at
"""

DELETE_SQL = "DELETE FROM kv_cache WHERE key = :key"

POP_SQL = """
    DELETE FROM kv_cache
     WHERE key = :key
       AND (expires_at IS NULL OR expires_at > :now)
    RETURNING value
"""

POP_IF_CODE_MATCH_SQL = """
    DELETE FROM kv_cache
     WHERE key = :key
       AND (expires_at IS NULL OR expires_at > :now)
       AND value->>'code_hash' = :code_hash
       AND COALESCE((value->>'attempts')::int, 0) < :max_attempts
    RETURNING value
"""

BUMP_ATTEMPTS_SQL = """
    UPDATE kv_cache
       SET value = jsonb_set(
               value,
               '{attempts}',
               to_jsonb(COALESCE((value->>'attempts')::int, 0) + 1)
           )
     WHERE key = :key
       AND (expires_at IS NULL OR expires_at > :now)
    RETURNING (value->>'attempts')::int AS attempts
"""


def _decode_value(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


async def get(key: str) -> Any | None:
    async with SessionLocal() as session:
        row = (
            (await session.execute(text(GET_SQL), {"key": key, "now": datetime.now(UTC)}))
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_value(row["value"])


async def set(key: str, value: Any, ttl_s: int | None = None) -> None:
    expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_s)) if ttl_s is not None else None
    async with SessionLocal() as session, session.begin():
        await session.execute(
            text(UPSERT_SQL),
            {"key": key, "value": json.dumps(value), "expires_at": expires_at},
        )


async def pop(key: str) -> Any | None:
    """Consome atomicamente (DELETE ... RETURNING) um item não expirado."""
    async with SessionLocal() as session, session.begin():
        row = (
            (await session.execute(text(POP_SQL), {"key": key, "now": datetime.now(UTC)}))
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_value(row["value"])


async def pop_if_code_match(key: str, code_hash: str, *, max_attempts: int) -> Any | None:
    """Consome atomicamente somente se `code_hash` bater e estiver dentro do teto."""
    async with SessionLocal() as session, session.begin():
        row = (
            (
                await session.execute(
                    text(POP_IF_CODE_MATCH_SQL),
                    {
                        "key": key,
                        "now": datetime.now(UTC),
                        "code_hash": code_hash,
                        "max_attempts": max_attempts,
                    },
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return None
    return _decode_value(row["value"])


async def bump_attempts(key: str, *, max_attempts: int) -> int | None:
    """Incrementa tentativas atomicamente; remove a chave se atingir `max_attempts`."""
    async with SessionLocal() as session, session.begin():
        row = (
            (
                await session.execute(
                    text(BUMP_ATTEMPTS_SQL),
                    {"key": key, "now": datetime.now(UTC)},
                )
            )
            .mappings()
            .first()
        )
        if not row:
            return None
        attempts = int(row["attempts"])
        if attempts >= max_attempts:
            await session.execute(text(DELETE_SQL), {"key": key})
        return attempts


async def delete(key: str) -> None:
    async with SessionLocal() as session, session.begin():
        await session.execute(text(DELETE_SQL), {"key": key})
