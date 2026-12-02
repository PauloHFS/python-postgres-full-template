"""Portabilidade do baseline: extensões opcionais não podem ser obrigatórias.

AD-008: o teste lê a migration como texto — nada aqui abre conexão com
Postgres. O objetivo é impedir que alguém reintroduza extensões não portáteis
(uuid-ossp/pg_cron) no baseline, quebrando `alembic upgrade head` em bancos
gerenciados. A retenção periódica roda via Procrastinate (`retention.cleanup`).
"""

from __future__ import annotations

from pathlib import Path

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0001_initial_schema.py"
)
SOURCE = MIGRATION_PATH.read_text(encoding="utf-8")


def test_uuid_ossp_is_not_required() -> None:
    assert "uuid_generate_v4" not in SOURCE
    assert 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"' not in SOURCE
    assert "CREATE EXTENSION IF NOT EXISTS uuid-ossp" not in SOURCE
    assert SOURCE.count("DEFAULT gen_random_uuid()") == 12


def test_required_citext_is_still_created() -> None:
    # user_pii.email e organizations.slug usam CITEXT: sem citext o schema é impossível.
    assert "CREATE EXTENSION IF NOT EXISTS citext;" in SOURCE


def test_pg_cron_is_not_used_in_baseline() -> None:
    assert "CREATE EXTENSION IF NOT EXISTS pg_cron" not in SOURCE
    assert "cron.schedule(" not in SOURCE
    assert "cron.unschedule(" not in SOURCE


def test_pii_vault_and_lgpd_tables_present() -> None:
    for table in (
        "CREATE TABLE IF NOT EXISTS user_pii",
        "erasure_logs",
        "audit_logs",
        "CREATE TABLE IF NOT EXISTS api_keys",
        "CREATE TABLE IF NOT EXISTS stored_files",
        "CREATE TABLE IF NOT EXISTS user_identities",
        "CREATE TABLE IF NOT EXISTS webhook_events",
        "CREATE TABLE IF NOT EXISTS org_subscriptions",
    ):
        assert table in SOURCE
    assert "ix_auth_tokens_user_id" in SOURCE
