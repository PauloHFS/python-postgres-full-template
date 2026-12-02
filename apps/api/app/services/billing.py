"""Serviço de assinaturas, planos, uso de quotas e checkout Asaas por organização."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.entitlements import get_org_entitlements
from app.billing.plans import PLANS
from app.billing.providers import BillingType, get_billing_provider
from app.core.audit import record_audit
from app.core.config import settings
from app.core.logging import get_logger
from app.core.realtime import publish_event
from app.permissions import Action, Actor, Resource, authorize
from app.services.errors import NotFoundError

log = get_logger("billing")


class PlanSummaryOut(BaseModel):
    code: str
    name: str
    price_brl_cents: int
    cycle: str
    max_members: int
    max_api_keys: int
    max_storage_bytes: int
    features: list[str]


class OrgUsageOut(BaseModel):
    members: int
    api_keys: int
    storage_bytes: int


class OrgBillingOut(BaseModel):
    org_id: UUID
    provider: str
    plan_code: str
    plan_name: str
    status: str
    billing_type: str | None = None
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    max_members: int
    max_api_keys: int
    max_storage_bytes: int
    features: list[str]
    usage: OrgUsageOut
    available_plans: list[PlanSummaryOut]


class BillingCheckoutOut(BaseModel):
    subscription_id: str
    invoice_url: str | None = None
    status: str
    plan_code: str
    billing_type: str


def _plan_summaries() -> list[PlanSummaryOut]:
    return [
        PlanSummaryOut(
            code=p.code,
            name=p.name,
            price_brl_cents=p.price_brl_cents,
            cycle=p.cycle,
            max_members=p.max_members,
            max_api_keys=p.max_api_keys,
            max_storage_bytes=p.max_storage_bytes,
            features=sorted(p.features),
        )
        for p in PLANS.values()
    ]


async def get_org_billing(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
) -> OrgBillingOut:
    authorize(actor, Action.READ, Resource.BILLING, {"org_id": org_id})

    sub_row = (
        (
            await session.execute(
                text(
                    """
                    SELECT provider, plan_code, status, billing_type,
                           current_period_end, cancel_at_period_end
                      FROM org_subscriptions
                     WHERE org_id = :oid
                    """
                ),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    usage_row = (
        (
            await session.execute(
                text(
                    """
                    SELECT
                        (SELECT COUNT(*)::int FROM memberships WHERE org_id = :oid) AS members_cnt,
                        (SELECT COUNT(*)::int FROM api_keys WHERE org_id = :oid AND revoked_at IS NULL) AS keys_cnt,
                        (SELECT COALESCE(SUM(size_bytes), 0)::bigint FROM stored_files WHERE org_id = :oid AND status = 'ready') AS storage_bytes
                    """
                ),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )

    ent = await get_org_entitlements(session, org_id)
    return OrgBillingOut(
        org_id=org_id,
        provider=str(sub_row["provider"]) if sub_row else settings.billing_provider,
        plan_code=ent.plan_code,
        plan_name=ent.plan_name,
        status=ent.status,
        billing_type=str(sub_row["billing_type"]) if sub_row and sub_row["billing_type"] else None,
        current_period_end=sub_row["current_period_end"] if sub_row else None,
        cancel_at_period_end=bool(sub_row["cancel_at_period_end"]) if sub_row else False,
        max_members=ent.max_members,
        max_api_keys=ent.max_api_keys,
        max_storage_bytes=ent.max_storage_bytes,
        features=sorted(ent.features),
        usage=OrgUsageOut(
            members=int(usage_row["members_cnt"] or 0) if usage_row else 0,
            api_keys=int(usage_row["keys_cnt"] or 0) if usage_row else 0,
            storage_bytes=int(usage_row["storage_bytes"] or 0) if usage_row else 0,
        ),
        available_plans=_plan_summaries(),
    )


async def create_org_checkout(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    actor_email: str,
    plan_code: str,
    billing_type: BillingType,
    cpf_cnpj: str | None = None,
) -> BillingCheckoutOut:
    authorize(actor, Action.UPDATE, Resource.BILLING, {"org_id": org_id})

    plan = PLANS.get(plan_code)
    if plan is None or plan.price_brl_cents <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid paid plan",
        )

    org_row = (
        (
            await session.execute(
                text("SELECT name FROM organizations WHERE id = :oid"),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if org_row is None:
        raise NotFoundError("organization")

    provider = get_billing_provider()
    customer_id = await provider.ensure_customer(
        org_id=org_id,
        name=str(org_row["name"]),
        email=actor_email,
        cpf_cnpj=cpf_cnpj,
    )
    created = await provider.create_subscription(
        org_id=org_id,
        customer_id=customer_id,
        plan=plan,
        billing_type=billing_type,
    )

    await session.execute(
        text(
            """
            INSERT INTO org_subscriptions (
                org_id, provider, external_customer_id, external_subscription_id,
                plan_code, status, billing_type, cancel_at_period_end
            )
            VALUES (:oid, :prov, :cid, :sid, :plan, 'active', :btype, FALSE)
            ON CONFLICT (org_id) DO UPDATE
               SET provider                 = EXCLUDED.provider,
                   external_customer_id     = EXCLUDED.external_customer_id,
                   external_subscription_id = EXCLUDED.external_subscription_id,
                   plan_code                = EXCLUDED.plan_code,
                   status                   = EXCLUDED.status,
                   billing_type             = EXCLUDED.billing_type,
                   cancel_at_period_end     = FALSE,
                   updated_at               = now()
            """
        ),
        {
            "oid": org_id,
            "prov": provider.name,
            "cid": created.external_customer_id,
            "sid": created.external_subscription_id,
            "plan": plan.code,
            "btype": created.billing_type,
        },
    )
    await record_audit(
        session,
        entity_type="org_subscription",
        entity_id=org_id,
        action="billing.checkout_created",
        actor_id=actor.id,
        org_id=org_id,
        metadata={"plan_code": plan.code, "billing_type": created.billing_type},
    )
    await publish_event(
        session,
        event_type="billing.updated",
        org_id=org_id,
        user_id=actor.id,
        entity_id=org_id,
    )
    await session.commit()
    log.info(
        "billing.checkout_created",
        org_id=str(org_id),
        plan=plan.code,
        provider=provider.name,
    )
    return BillingCheckoutOut(
        subscription_id=created.external_subscription_id,
        invoice_url=created.invoice_url,
        status=created.status,
        plan_code=plan.code,
        billing_type=created.billing_type,
    )


async def cancel_org_subscription(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
) -> OrgBillingOut:
    authorize(actor, Action.UPDATE, Resource.BILLING, {"org_id": org_id})

    row = (
        (
            await session.execute(
                text(
                    "SELECT provider, external_subscription_id "
                    "FROM org_subscriptions WHERE org_id = :oid"
                ),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or not row["external_subscription_id"]:
        raise NotFoundError("subscription")

    provider = get_billing_provider(cast(str, row["provider"]))
    await provider.cancel_subscription(str(row["external_subscription_id"]))

    await session.execute(
        text(
            """
            UPDATE org_subscriptions
               SET status = 'canceled',
                   plan_code = 'free',
                   cancel_at_period_end = TRUE,
                   updated_at = now()
             WHERE org_id = :oid
            """
        ),
        {"oid": org_id},
    )
    await record_audit(
        session,
        entity_type="org_subscription",
        entity_id=org_id,
        action="billing.canceled",
        actor_id=actor.id,
        org_id=org_id,
    )
    await publish_event(
        session,
        event_type="billing.updated",
        org_id=org_id,
        user_id=actor.id,
        entity_id=org_id,
    )
    await session.commit()
    log.info("billing.canceled", org_id=str(org_id))
    return await get_org_billing(session, actor, org_id=org_id)
