"""Tasks de billing e webhooks no Procrastinate."""

from __future__ import annotations

from uuid import UUID

from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.jobs.app import register_task

log = get_logger("jobs.billing")


@register_task("billing", "process_webhook", max_retries=5)
async def process_webhook_event(ctx: object, *, webhook_event_id: str) -> str:
    """Processa evento persistido em `webhook_events` com retry e DLQ automática."""
    del ctx
    from app.services.webhooks import (  # noqa: PLC0415 — evita ciclo com services.webhooks
        process_stored_webhook_event,
    )

    wid = UUID(webhook_event_id)
    async with SessionLocal() as session:
        outcome = await process_stored_webhook_event(session, webhook_event_id=wid)
    log.info("jobs.billing.webhook_done", webhook_event_id=webhook_event_id, outcome=outcome)
    return outcome
