"""Catálogo declarativo de planos e limites por organização."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

BillingCycle = Literal["MONTHLY", "YEARLY"]


@dataclass(frozen=True, slots=True)
class PlanDefinition:
    code: str
    name: str
    price_brl_cents: int
    cycle: BillingCycle
    max_members: int
    max_api_keys: int
    max_storage_bytes: int
    features: frozenset[str]


PLANS: dict[str, PlanDefinition] = {
    "free": PlanDefinition(
        code="free",
        name="Gratuito",
        price_brl_cents=0,
        cycle="MONTHLY",
        max_members=5,
        max_api_keys=5,
        max_storage_bytes=100 * 1024 * 1024,  # 100 MB
        features=frozenset(),
    ),
    "pro": PlanDefinition(
        code="pro",
        name="Pro",
        price_brl_cents=9900,
        cycle="MONTHLY",
        max_members=25,
        max_api_keys=25,
        max_storage_bytes=10 * 1024 * 1024 * 1024,  # 10 GB
        features=frozenset({"sso", "audit_export"}),
    ),
    "enterprise": PlanDefinition(
        code="enterprise",
        name="Enterprise",
        price_brl_cents=29900,
        cycle="MONTHLY",
        max_members=250,
        max_api_keys=100,
        max_storage_bytes=100 * 1024 * 1024 * 1024,  # 100 GB
        features=frozenset({"sso", "audit_export", "priority_support"}),
    ),
}


def get_plan(code: str) -> PlanDefinition:
    return PLANS.get(code, PLANS["free"])
