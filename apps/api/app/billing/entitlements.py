"""Resolução e enforcement de quotas/features (`entitlements`) por organização."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.plans import get_plan

QuotaKey = Literal["max_members", "max_api_keys", "max_storage_bytes"]


@dataclass(frozen=True, slots=True)
class EffectiveEntitlements:
    plan_code: str
    plan_name: str
    status: str
    max_members: int
    max_api_keys: int
    max_storage_bytes: int
    features: frozenset[str]


def resolve_entitlements(
    plan_code: str,
    sub_status: str,
    overrides: Mapping[str, Any] | None = None,
) -> EffectiveEntitlements:
    effective_code = "free" if sub_status in {"canceled", "unpaid"} else plan_code
    plan = get_plan(effective_code)
    ov = overrides or {}

    max_members = (
        int(ov["max_members"]) if isinstance(ov.get("max_members"), int) else plan.max_members
    )
    max_api_keys = (
        int(ov["max_api_keys"]) if isinstance(ov.get("max_api_keys"), int) else plan.max_api_keys
    )
    max_storage_bytes = (
        int(ov["max_storage_bytes"])
        if isinstance(ov.get("max_storage_bytes"), int)
        else plan.max_storage_bytes
    )

    extra_features_raw = ov.get("features")
    extra_features: set[str] = (
        {str(f) for f in cast(list[Any], extra_features_raw)}
        if isinstance(extra_features_raw, list)
        else set()
    )

    return EffectiveEntitlements(
        plan_code=plan.code,
        plan_name=plan.name,
        status=sub_status,
        max_members=max_members,
        max_api_keys=max_api_keys,
        max_storage_bytes=max_storage_bytes,
        features=plan.features | frozenset(extra_features),
    )


async def get_org_entitlements(session: AsyncSession, org_id: UUID) -> EffectiveEntitlements:
    row = (
        (
            await session.execute(
                text(
                    """
                    SELECT plan_code, status, entitlement_overrides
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
    if row is None:
        return resolve_entitlements("free", "active", None)
    overrides = (
        cast(dict[str, Any], row["entitlement_overrides"])
        if isinstance(row["entitlement_overrides"], dict)
        else None
    )
    return resolve_entitlements(str(row["plan_code"]), str(row["status"]), overrides)


async def require_feature(session: AsyncSession, org_id: UUID, feature: str) -> None:
    ent = await get_org_entitlements(session, org_id)
    if feature not in ent.features:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="feature not included in plan",
        )


async def enforce_quota(
    session: AsyncSession,
    org_id: UUID,
    quota_key: QuotaKey,
    current_usage: int,
    *,
    increment: int = 1,
) -> None:
    ent = await get_org_entitlements(session, org_id)
    limit = getattr(ent, quota_key)
    if current_usage + increment > limit:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="plan quota exceeded",
        )
