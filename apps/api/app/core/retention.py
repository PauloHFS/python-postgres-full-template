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

DEFAULT_BATCH_SIZE = 5000
DEFAULT_MAX_BATCHES = 100

# Queries estáticas com literais de retenção e batching por ctid (sem interpolação dinâmica).
CLEANUP_QUERIES: tuple[tuple[str, str], ...] = (
    (
        "kv_cache",
        """
        DELETE FROM kv_cache
         WHERE ctid IN (
             SELECT ctid
               FROM kv_cache
              WHERE expires_at IS NOT NULL
                AND expires_at < now() - interval '1 day'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "rate_limits",
        """
        DELETE FROM rate_limits
         WHERE ctid IN (
             SELECT ctid
               FROM rate_limits
              WHERE window_start < now() - interval '1 day'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "job_rate_limits",
        """
        DELETE FROM job_rate_limits
         WHERE ctid IN (
             SELECT ctid
               FROM job_rate_limits
              WHERE window_start < now() - interval '1 day'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "dead_letters_resolved",
        """
        DELETE FROM dead_letters
         WHERE ctid IN (
             SELECT ctid
               FROM dead_letters
              WHERE status != 'pending'
                AND created_at < now() - interval '90 days'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "dead_letters_stale_pending",
        """
        DELETE FROM dead_letters
         WHERE ctid IN (
             SELECT ctid
               FROM dead_letters
              WHERE status = 'pending'
                AND created_at < now() - interval '30 days'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "totp_recovery_codes",
        """
        DELETE FROM totp_recovery_codes
         WHERE ctid IN (
             SELECT ctid
               FROM totp_recovery_codes
              WHERE used_at IS NOT NULL
                AND used_at < now() - interval '90 days'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "sessions",
        """
        DELETE FROM sessions
         WHERE ctid IN (
             SELECT ctid
               FROM sessions
              WHERE expires_at < now() - interval '7 days'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "auth_tokens",
        """
        DELETE FROM auth_tokens
         WHERE ctid IN (
             SELECT ctid
               FROM auth_tokens
              WHERE expires_at < now() - interval '1 hour'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "procrastinate_jobs",
        """
        DELETE FROM procrastinate_jobs
         WHERE ctid IN (
             SELECT j.ctid
               FROM procrastinate_jobs j
              WHERE j.status IN ('succeeded', 'aborted')
                AND (j.scheduled_at IS NULL OR j.scheduled_at < now() - interval '7 days')
                AND NOT EXISTS (
                    SELECT 1
                      FROM procrastinate_events e
                     WHERE e.job_id = j.id
                       AND e.at >= now() - interval '7 days'
                )
              LIMIT :batch_size
         )
        """,
    ),
    (
        "stored_files_stale_pending",
        """
        DELETE FROM stored_files
         WHERE ctid IN (
             SELECT ctid
               FROM stored_files
              WHERE status = 'pending'
                AND created_at < now() - interval '1 day'
              LIMIT :batch_size
         )
        """,
    ),
    (
        "webhook_events_processed",
        """
        DELETE FROM webhook_events
         WHERE ctid IN (
             SELECT ctid
               FROM webhook_events
              WHERE status IN ('processed', 'ignored')
                AND received_at < now() - interval '90 days'
              LIMIT :batch_size
         )
        """,
    ),
)


async def _delete_batch(
    sql: str,
    *,
    session: AsyncSession | None,
    batch_size: int,
) -> int:
    if session is not None:
        res = cast(
            CursorResult[Any],
            await session.execute(text(sql), {"batch_size": batch_size}),
        )
        await session.commit()
        return int(res.rowcount or 0)

    async with db_session.SessionLocal() as own_session, own_session.begin():
        res = cast(
            CursorResult[Any],
            await own_session.execute(text(sql), {"batch_size": batch_size}),
        )
        return int(res.rowcount or 0)


async def run_retention_cleanup(
    session: AsyncSession | None = None,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_batches: int = DEFAULT_MAX_BATCHES,
) -> dict[str, int]:
    """Executa as purgas de retenção em batches e transações curtas por tabela."""
    if batch_size < 1:
        raise ValueError("batch_size deve ser >= 1")
    if max_batches < 1:
        raise ValueError("max_batches deve ser >= 1")

    removed: dict[str, int] = {}
    for label, sql in CLEANUP_QUERIES:
        total = 0
        try:
            for _ in range(max_batches):
                deleted = await _delete_batch(sql, session=session, batch_size=batch_size)
                total += deleted
                if deleted < batch_size:
                    break
        except Exception:  # noqa: BLE001 — falha em uma tabela não impede a limpeza das demais
            if session is not None:
                await session.rollback()
            log.exception("retention.cleanup.table_failed", table=label)
        removed[label] = total

    log.info("retention.cleanup", **removed)
    return removed
