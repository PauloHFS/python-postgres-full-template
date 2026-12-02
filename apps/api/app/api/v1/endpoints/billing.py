"""Endpoints de Billing, Planos e Assinaturas por organização (Asaas API v3)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import DB, CurrentActor, CurrentSession
from app.billing.providers import BillingType
from app.core.ratelimit import rate_limit
from app.services import billing as billing_service
from app.services.billing import BillingCheckoutOut, OrgBillingOut

router = APIRouter()


class BillingCheckoutIn(BaseModel):
    plan_code: str = Field(min_length=2, max_length=32, pattern=r"^[a-z0-9_-]+$")
    billing_type: BillingType = "UNDEFINED"
    cpf_cnpj: str | None = Field(default=None, min_length=11, max_length=18)


@router.get("/{org_id}/billing", response_model=OrgBillingOut)
async def get_billing(org_id: UUID, actor: CurrentActor, session: DB) -> OrgBillingOut:
    return await billing_service.get_org_billing(session, actor, org_id=org_id)


@router.post(
    "/{org_id}/billing/checkout",
    response_model=BillingCheckoutOut,
    dependencies=[Depends(rate_limit("billing.checkout", limit=10, window_s=300))],
)
async def create_checkout(
    org_id: UUID,
    payload: BillingCheckoutIn,
    ctx: CurrentSession,
    actor: CurrentActor,
    session: DB,
) -> BillingCheckoutOut:
    return await billing_service.create_org_checkout(
        session,
        actor,
        org_id=org_id,
        actor_email=ctx.user.email,
        plan_code=payload.plan_code,
        billing_type=payload.billing_type,
        cpf_cnpj=payload.cpf_cnpj,
    )


@router.post(
    "/{org_id}/billing/cancel",
    response_model=OrgBillingOut,
    dependencies=[Depends(rate_limit("billing.cancel", limit=10, window_s=300))],
)
async def cancel_subscription(
    org_id: UUID,
    actor: CurrentActor,
    session: DB,
) -> OrgBillingOut:
    return await billing_service.cancel_org_subscription(session, actor, org_id=org_id)
