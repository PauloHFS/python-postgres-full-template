"""Serviço de ingestão idempotente e processamento de webhooks de billing."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.providers import (
    BillingNotConfiguredError,
    ParsedWebhookEvent,
    get_billing_provider,
)
from app.core.audit import record_audit
from app.core.logging import get_logger
from app.core.realtime import publish_event
from app.jobs.app import defer_job
from app.jobs.tasks.billing import process_webhook_event

log = get_logger("webhooks")

_EXT_REF_RE = re.compile(
    r"^org:([0-9a-fA-F-]{36}):plan:([a-z0-9_-]+)$",
)


def _extract_org_and_plan(external_reference: str | None) -> tuple[UUID | None, str | None]:
    if not external_reference:
        return None, None
    match = _EXT_REF_RE.fullmatch(external_reference.strip())
    if not match:
        return None, None
    try:
        return UUID(match.group(1)), match.group(2)
    except ValueError:
        return None, None


async def ingest_webhook(
    session: AsyncSession,
    *,
    provider_name: str,
    headers: Mapping[str, str],
    raw_body: bytes,
) -> tuple[bool, UUID | None]:
    """Valida assinatura/token, persiste idempotentemente e enfileira processamento."""
    try:
        provider = get_billing_provider(provider_name)
    except BillingNotConfiguredError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="webhook provider not configured",
        ) from None

    if provider.name == "none":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="webhook provider not configured",
        )

    if not provider.verify_webhook(headers, raw_body):
        log.warning("webhooks.invalid_signature", provider=provider.name)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid webhook signature",
        )

    try:
        parsed = provider.parse_webhook(raw_body)
        payload_dict = cast(dict[str, Any], json.loads(raw_body.decode("utf-8")))
    except Exception as exc:  # noqa: BLE001 — payload malformado retorna 400
        log.warning("webhooks.invalid_payload", provider=provider.name, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid webhook payload",
        ) from None

    inserted = (
        (
            await session.execute(
                text(
                    """
                    INSERT INTO webhook_events (provider, event_id, event_type, payload, status)
                    VALUES (:prov, :eid, :etype, CAST(:payload AS jsonb), 'pending')
                    ON CONFLICT (provider, event_id) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "prov": provider.name,
                    "eid": parsed.event_id,
                    "etype": parsed.event_type,
                    "payload": json.dumps(payload_dict),
                },
            )
        )
        .mappings()
        .first()
    )
    if inserted is None:
        await session.rollback()
        log.info("webhooks.duplicate", provider=provider.name, event_id=parsed.event_id)
        return True, None

    webhook_uuid = cast(UUID, inserted["id"])
    await session.commit()
    try:
        await defer_job(process_webhook_event, webhook_event_id=str(webhook_uuid))
    except Exception:  # noqa: BLE001 — evento já persistido em webhook_events; não gera 500 ao gateway
        log.exception(
            "webhooks.enqueue_failed",
            provider=provider.name,
            webhook_event_id=str(webhook_uuid),
        )
    return False, webhook_uuid


async def _resolve_org_id_for_event(
    session: AsyncSession,
    parsed: ParsedWebhookEvent,
) -> tuple[UUID | None, str | None]:
    org_id, plan_code = _extract_org_and_plan(parsed.external_reference)
    if org_id is not None:
        return org_id, plan_code

    if parsed.external_subscription_id:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT org_id, plan_code FROM org_subscriptions "
                        "WHERE external_subscription_id = :sid"
                    ),
                    {"sid": parsed.external_subscription_id},
                )
            )
            .mappings()
            .first()
        )
        if row is not None:
            return cast(UUID, row["org_id"]), str(row["plan_code"])

    if parsed.external_customer_id:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT org_id, plan_code FROM org_subscriptions "
                        "WHERE external_customer_id = :cid"
                    ),
                    {"cid": parsed.external_customer_id},
                )
            )
            .mappings()
            .first()
        )
        if row is not None:
            return cast(UUID, row["org_id"]), str(row["plan_code"])

    return None, None


def _map_asaas_transition(
    event_type: str,
    *,
    current_plan: str,
    due_date: datetime | None,
) -> tuple[str | None, str | None, datetime | None]:
    """Mapeia evento Asaas v3 para `(new_status, new_plan_code, new_period_end)`."""
    if event_type in {"PAYMENT_RECEIVED", "PAYMENT_CONFIRMED"}:
        base = due_date or datetime.now(UTC)
        return "active", current_plan, base + timedelta(days=30)
    if event_type == "PAYMENT_OVERDUE":
        return "past_due", current_plan, due_date
    if event_type in {"PAYMENT_REFUNDED", "SUBSCRIPTION_INACTIVATED", "SUBSCRIPTION_DELETED"}:
        return "canceled", "free", None
    if event_type in {"SUBSCRIPTION_CREATED", "SUBSCRIPTION_UPDATED"}:
        return "active", current_plan, due_date
    return None, None, None


async def process_stored_webhook_event(session: AsyncSession, *, webhook_event_id: UUID) -> str:
    """Processa um evento persistido em `webhook_events` de forma idempotente."""
    row = (
        (
            await session.execute(
                text(
                    """
                    SELECT id, provider, event_id, event_type, payload, status
                      FROM webhook_events
                     WHERE id = :wid
                       FOR UPDATE
                    """
                ),
                {"wid": webhook_event_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return "missing"
    if row["status"] == "processed":
        return "already_processed"

    provider_name = str(row["provider"])
    raw_bytes = json.dumps(row["payload"]).encode("utf-8")
    try:
        provider = get_billing_provider(provider_name)
        parsed = provider.parse_webhook(raw_bytes)
    except Exception as exc:
        await session.execute(
            text(
                """
                UPDATE webhook_events
                   SET status = 'failed',
                       attempts = attempts + 1,
                       error = :err
                 WHERE id = :wid
                """
            ),
            {"wid": webhook_event_id, "err": f"{type(exc).__name__}: {exc}"[:500]},
        )
        await session.commit()
        raise

    org_id, ref_plan = await _resolve_org_id_for_event(session, parsed)
    if org_id is None:
        await session.execute(
            text(
                """
                UPDATE webhook_events
                   SET status = 'ignored',
                       attempts = attempts + 1,
                       processed_at = now()
                 WHERE id = :wid
                """
            ),
            {"wid": webhook_event_id},
        )
        await session.commit()
        return "ignored"

    existing_sub = (
        (
            await session.execute(
                text("SELECT plan_code FROM org_subscriptions WHERE org_id = :oid"),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    effective_plan = ref_plan or (str(existing_sub["plan_code"]) if existing_sub else "free")
    new_status, new_plan, new_period_end = _map_asaas_transition(
        parsed.event_type,
        current_plan=effective_plan,
        due_date=parsed.current_period_end,
    )

    if new_status is None or new_plan is None:
        await session.execute(
            text(
                """
                UPDATE webhook_events
                   SET status = 'ignored',
                       attempts = attempts + 1,
                       processed_at = now()
                 WHERE id = :wid
                """
            ),
            {"wid": webhook_event_id},
        )
        await session.commit()
        return "ignored"

    await session.execute(
        text(
            """
            INSERT INTO org_subscriptions (
                org_id, provider, external_customer_id, external_subscription_id,
                plan_code, status, billing_type, current_period_end
            )
            VALUES (:oid, :prov, :cid, :sid, :plan, :st, :btype, :pend)
            ON CONFLICT (org_id) DO UPDATE
               SET provider                 = EXCLUDED.provider,
                   external_customer_id     = COALESCE(EXCLUDED.external_customer_id, org_subscriptions.external_customer_id),
                   external_subscription_id = COALESCE(EXCLUDED.external_subscription_id, org_subscriptions.external_subscription_id),
                   plan_code                = EXCLUDED.plan_code,
                   status                   = EXCLUDED.status,
                   billing_type             = COALESCE(EXCLUDED.billing_type, org_subscriptions.billing_type),
                   current_period_end       = COALESCE(EXCLUDED.current_period_end, org_subscriptions.current_period_end),
                   updated_at               = now()
            """
        ),
        {
            "oid": org_id,
            "prov": provider_name,
            "cid": parsed.external_customer_id,
            "sid": parsed.external_subscription_id,
            "plan": new_plan,
            "st": new_status,
            "btype": parsed.billing_type,
            "pend": new_period_end,
        },
    )

    await record_audit(
        session,
        entity_type="org_subscription",
        entity_id=org_id,
        action=f"billing.webhook.{parsed.event_type.lower()}",
        org_id=org_id,
        metadata={"plan_code": new_plan, "status": new_status, "event_id": parsed.event_id},
    )
    await publish_event(
        session,
        event_type="billing.updated",
        org_id=org_id,
        entity_id=org_id,
    )
    await session.execute(
        text(
            """
            UPDATE webhook_events
               SET status = 'processed',
                   attempts = attempts + 1,
                   error = NULL,
                   processed_at = now()
             WHERE id = :wid
            """
        ),
        {"wid": webhook_event_id},
    )
    await session.commit()
    log.info(
        "webhooks.processed",
        provider=provider_name,
        event_type=parsed.event_type,
        org_id=str(org_id),
        status=new_status,
    )
    return "processed"
