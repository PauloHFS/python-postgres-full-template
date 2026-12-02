"""Endpoints de API Keys por organização (M2M / Mobile Bearer auth)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field

from app.api.deps import DB, CurrentActor, CurrentApiKey
from app.api.schemas import PageOut
from app.core.ratelimit import rate_limit
from app.services import api_keys as api_keys_service
from app.services.api_keys import ApiKeyCreatedOut, ApiKeyOut

router = APIRouter()


class ApiKeyCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=10)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyWhoAmIOut(BaseModel):
    id: UUID
    org_id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: datetime | None = None


@router.get("/api-keys/whoami", response_model=ApiKeyWhoAmIOut)
async def api_key_whoami(key_ctx: CurrentApiKey) -> ApiKeyWhoAmIOut:
    """Valida e retorna metadados da API Key Bearer usada na requisição."""
    return ApiKeyWhoAmIOut(
        id=key_ctx.id,
        org_id=key_ctx.org_id,
        name=key_ctx.name,
        key_prefix=key_ctx.key_prefix,
        scopes=list(key_ctx.scopes),
        expires_at=key_ctx.expires_at,
    )


@router.get("/orgs/{org_id}/api-keys", response_model=PageOut[ApiKeyOut])
async def list_api_keys(
    org_id: UUID,
    actor: CurrentActor,
    session: DB,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> PageOut[ApiKeyOut]:
    return await api_keys_service.list_org_api_keys(
        session, actor, org_id=org_id, limit=limit, offset=offset
    )


@router.post(
    "/orgs/{org_id}/api-keys",
    response_model=ApiKeyCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("api_keys.create", limit=10, window_s=3600))],
)
async def create_api_key(
    org_id: UUID,
    payload: ApiKeyCreateIn,
    actor: CurrentActor,
    session: DB,
) -> ApiKeyCreatedOut:
    return await api_keys_service.create_org_api_key(
        session,
        actor,
        org_id=org_id,
        name=payload.name,
        scopes=payload.scopes,
        expires_in_days=payload.expires_in_days,
    )


@router.delete("/orgs/{org_id}/api-keys/{key_id}", status_code=204, response_model=None)
async def revoke_api_key(
    org_id: UUID,
    key_id: UUID,
    actor: CurrentActor,
    session: DB,
) -> None:
    await api_keys_service.revoke_org_api_key(session, actor, org_id=org_id, key_id=key_id)
