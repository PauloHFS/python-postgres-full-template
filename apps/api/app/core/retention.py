"""Política unificada de retenção e limpeza de tabelas operacionais (SSOT).

Executada periodicamente pelo worker Procrastinate (`retention.cleanup`) e
manualmente via CLI (`python -m app.cli cleanup`), dispensando `pg_cron`.
"""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db import session as db_session

log = get_logger("retention")

# Queries estáticas com literais de retenção (sem interpolação dinâmica).
CLEANUP_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "kv_cache",
        """
        DELETE FROM kv_cache
         WHERE expires_at IS NOT NULL
           AND expires_at < now() - interval '1 day'
        """,
    ),
    (
        "rate_limits",
        """
        DELETE FROM rate_limits
         WHERE window_start < now() - interval '1 day'
        """,
    ),
    (
        "job_rate_limits",
        """
        DELETE FROM job_rate_limits
         WHERE window_start < now() - interval '1 day'
        """,
    ),
    (
        "dead_letters_resolved",
        """
        DELETE FROM dead_letters
         WHERE status != 'pending'
           AND created_at < now() - interval '90 days'
        """,
    ),
    (
        "dead_letters_stale_pending",
        """
        DELETE FROM dead_letters
         WHERE status = 'pending'
           AND created_at < now() - interval '30 days'
        """,
    ),
    (
        "totp_recovery_codes",
        """
        DELETE FROM totp_recovery_codes
         WHERE used_at IS NOT NULL
           AND used_at < now() - interval '90 days'
        """,
    ),
    (
        "sessions",
        """
        DELETE FROM sessions
         WHERE expires_at < now() - interval '7 days'
        """,
    ),
    (
        "auth_tokens",
        """
        DELETE FROM auth_tokens
         WHERE expires_at < now() - interval '1 hour'
        """,
    ),
    (
        "procrastinate_jobs",
        """
        DELETE FROM procrastinate_jobs j
         WHERE j.status IN ('succeeded', 'aborted')
           AND (j.scheduled_at IS NULL OR j.scheduled_at < now() - interval '7 days')
           AND NOT EXISTS (
               SELECT 1
                 FROM procrastinate_events e
                WHERE e.job_id = j.id
                  AND e.at >= now() - interval '7 days'
           )
        """,
    ),
)


async def _execute_cleanup(session: AsyncSession) -> dict[str, int]:
    removed: dict[str, int] = {}
    for label, sql in CLEANUP_QUERIES:
        res = cast(CursorResult[Any], await session.execute(text(sql)))
        removed[label] = int(res.rowcount or 0)
    return removed


async def run_retention_cleanup(session: AsyncSession | None = None) -> dict[str, int]:
    """Executa todas as purgas de retenção numa única transação."""
    if session is not None:
        removed = await _execute_cleanup(session)
        await session.commit()
    else:
        async with db_session.SessionLocal() as own_session, own_session.begin():
            removed = await _execute_cleanup(own_session)

    log.info("retention.cleanup", **removed)
    return removed
