"""Tests do cache (sem DB: SQL e a função de geração de password)."""

import string

from sqlalchemy import text

from app.cli import gen_password
from app.core.cache import (
    BUMP_ATTEMPTS_SQL,
    DELETE_SQL,
    GET_SQL,
    POP_IF_CODE_MATCH_SQL,
    POP_SQL,
    UPSERT_SQL,
)


def test_get_sql_filters_expired_rows():
    assert "WHERE key = :key" in GET_SQL
    assert "expires_at > :now" in GET_SQL
    # Permite cache sem expiração (expires_at IS NULL)
    assert "expires_at IS NULL" in GET_SQL


def test_upsert_sql_uses_jsonb_and_on_conflict():
    assert "INSERT INTO kv_cache" in UPSERT_SQL
    assert "CAST(:value AS jsonb)" in UPSERT_SQL
    assert "ON CONFLICT (key) DO UPDATE" in UPSERT_SQL
    assert "EXCLUDED.value" in UPSERT_SQL


def test_upsert_sql_binds_value_despite_jsonb_cast():
    """`:value::jsonb` não é bind reconhecido: o `::` quebra o regex do SQLAlchemy.

    O Postgres recebia o literal `:value::jsonb` e devolvia syntax error no
    `cache.set` (todo login de usuário com 2FA ativo dava 500). Compilar a
    query é o que prova o reconhecimento do bind sem tocar no banco (AD-008).
    """
    assert ":value::" not in UPSERT_SQL
    assert "value" in text(UPSERT_SQL).compile().params


def test_delete_sql_is_simple():
    assert DELETE_SQL.strip() == "DELETE FROM kv_cache WHERE key = :key"


def test_atomic_pop_sql_deletes_non_expired_and_returns():
    assert "DELETE FROM kv_cache" in POP_SQL
    assert "RETURNING value" in POP_SQL
    assert "expires_at > :now" in POP_SQL
    assert "DELETE FROM kv_cache" in POP_IF_CODE_MATCH_SQL
    assert "value->>'code_hash' = :code_hash" in POP_IF_CODE_MATCH_SQL
    assert "UPDATE kv_cache" in BUMP_ATTEMPTS_SQL
    assert "RETURNING" in BUMP_ATTEMPTS_SQL


def test_gen_password_length_and_alphabet():
    p = gen_password(length=24)
    assert len(p) == 24
    assert all(c in string.ascii_letters + string.digits for c in p)


def test_gen_password_is_random():
    a = gen_password(32)
    b = gen_password(32)
    assert a != b
