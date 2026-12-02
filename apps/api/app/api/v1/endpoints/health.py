"""Health checks em camadas.

- `livez`  (liveness): o processo está vivo e atendendo HTTP. Não toca no DB.
- `healthz` (readiness): o app está pronto para tráfego. Exige o Postgres.

Orquestradores devem reiniciar com base em `livez` (processo travado) e
remover do balanceamento com base em `healthz` (dependência fora).
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from app.api.schemas import HealthResponse
from app.core.config import settings
from app.core.oauth import list_enabled_oauth_providers
from app.db.session import SessionLocal

router = APIRouter()
livez_router = APIRouter()
config_router = APIRouter()

# Teto do probe de readiness: DB lento não deve segurar o request.
DB_PROBE_TIMEOUT_S = 2.0


class LivenessOut(BaseModel):
    status: Literal["ok"] = "ok"


class OAuthProviderOut(BaseModel):
    slug: str
    name: str


class AppConfigOut(BaseModel):
    app_name: str
    require_email_verification: bool
    oauth_providers: list[OAuthProviderOut] = []
    billing_enabled: bool = False
    billing_provider: str = "none"


@config_router.get("", response_model=AppConfigOut, summary="Public app configuration")
async def app_config() -> AppConfigOut:
    """Metadados públicos da aplicação consumidos pelo frontend."""
    return AppConfigOut(
        app_name=settings.app_name,
        require_email_verification=settings.require_email_verification,
        oauth_providers=[
            OAuthProviderOut(slug=p.slug, name=p.name) for p in list_enabled_oauth_providers()
        ],
        billing_enabled=settings.billing_provider != "none",
        billing_provider=settings.billing_provider,
    )


async def _db_ok() -> bool:
    """Probe isolado do DB (monkeypatchável nos testes)."""
    async with SessionLocal() as session:
        result = await session.execute(text("SELECT 1 AS ok"))
        return result.scalar_one() == 1


@livez_router.get("", response_model=LivenessOut, summary="Liveness (process only)")
async def livez() -> LivenessOut:
    """200 enquanto o processo está vivo. Sem DB, sem dependências externas."""
    return LivenessOut()


@router.get("", response_model=HealthResponse, summary="Readiness (DB required)")
async def healthz(response: Response) -> HealthResponse:
    """200 quando o app + Postgres estão OK; 503 (degraded) caso contrário."""
    try:
        async with asyncio.timeout(DB_PROBE_TIMEOUT_S):
            ok = await _db_ok()
    except Exception:  # noqa: BLE001 — qualquer falha do DB degrada, não estoura 500
        ok = False

    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="degraded", db=False)

    return HealthResponse(status="ok", db=True)
