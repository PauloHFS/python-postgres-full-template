"""Testes de integração do schema, triggers e `alembic check`."""

from __future__ import annotations

import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.conftest import API_DIR, make_test_env

pytestmark = pytest.mark.integration


async def test_core_tables_and_extensions_exist(db_session: AsyncSession) -> None:
    ext = (
        await db_session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'citext'"))
    ).scalar_one_or_none()
    assert ext == 1

    tables = set(
        (
            await db_session.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        )
        .scalars()
        .all()
    )
    assert {
        "users",
        "user_pii",
        "erasure_logs",
        "audit_logs",
        "organizations",
        "memberships",
        "sessions",
        "auth_tokens",
        "kv_cache",
        "rate_limits",
        "job_rate_limits",
        "dead_letters",
        "totp_recovery_codes",
        "user_passkeys",
        "api_keys",
        "stored_files",
        "user_identities",
        "webhook_events",
        "org_subscriptions",
        "procrastinate_jobs",
    }.issubset(tables)


def test_alembic_check_has_no_schema_drift(_migrated_test_database: str) -> None:
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=API_DIR,
        env=make_test_env(_migrated_test_database),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"alembic check falhou:\n{res.stdout}\n{res.stderr}"
