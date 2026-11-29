"""Task periódica de retenção e limpeza LGPD no Procrastinate."""

from __future__ import annotations

import procrastinate

from app.core.retention import run_retention_cleanup
from app.jobs.app import app, register_task


@app.periodic(cron="0 4 * * *")
@register_task("retention", "cleanup", max_retries=2)
async def cleanup_expired_records(
    ctx: procrastinate.JobContext,
    timestamp: int,
) -> dict[str, int]:
    """Executa diariamente às 04:00 UTC a limpeza de dados operacionais expirados."""
    del ctx, timestamp
    return await run_retention_cleanup()
