"""Serviço de API Keys opacas por organização (autenticação M2M / mobile)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import PageOut, build_page
from app.billing.entitlements import enforce_quota
from app.core.audit import record_audit
from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import generate_api_key
from app.db.pagination import execute_scoped_page
from app.permissions import Action, Actor, Resource, authorize, authorize_class, to_sql
from app.services.errors import NotFoundError

log = get_logger("api_keys")

ALLOWED_API_KEY_SCOPES = frozenset({"org:read", "files:read", "files:write", "admin"})

_COUNT_KEYS_SQL = """
SELECT COUNT(*)::int
  FROM api_keys
 WHERE __SCOPE__
   AND org_id = :oid
"""

_LIST_KEYS_SQL = """
SELECT id, org_id, name, key_prefix, scopes, expires_at, last_used_at, revoked_at, created_at
  FROM api_keys
 WHERE __SCOPE__
   AND org_id = :oid
 ORDER BY created_at DESC
 LIMIT :lim OFFSET :off
"""


class ApiKeyOut(BaseModel):
    id: UUID
    org_id: UUID
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class ApiKeyCreatedOut(ApiKeyOut):
    """Retorna o segredo cru (`secret`) uma única vez na criação."""

    secret: str


def normalize_scopes(raw_scopes: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_scopes:
        scope = raw.strip().lower()
        if not scope:
            continue
        if scope not in ALLOWED_API_KEY_SCOPES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="invalid api key scope",
            )
        if scope not in seen:
            seen.add(scope)
            cleaned.append(scope)
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="at least one api key scope is required",
        )
    return cleaned


async def list_org_api_keys(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> PageOut[ApiKeyOut]:
    authorize_class(actor, Action.LIST, Resource.API_KEY)
    authorize(actor, Action.LIST, Resource.API_KEY, {"org_id": org_id})
    scope = to_sql(actor, Action.READ, Resource.API_KEY)
    rows, total = await execute_scoped_page(
        session,
        scope=scope,
        count_sql=_COUNT_KEYS_SQL,
        list_sql=_LIST_KEYS_SQL,
        params={"oid": org_id},
        limit=limit,
        offset=offset,
    )
    items = [
        ApiKeyOut(
            id=r["id"],
            org_id=r["org_id"],
            name=r["name"],
            key_prefix=r["key_prefix"],
            scopes=[str(s) for s in cast(list[Any], r["scopes"] or [])],
            expires_at=r["expires_at"],
            last_used_at=r["last_used_at"],
            revoked_at=r["revoked_at"],
            created_at=r["created_at"],
        )
        for r in rows
    ]
    return build_page(items, total=total, limit=limit, offset=offset)


async def create_org_api_key(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    name: str,
    scopes: list[str],
    expires_in_days: int | None = None,
) -> ApiKeyCreatedOut:
    authorize(actor, Action.CREATE, Resource.API_KEY, {"org_id": org_id})
    active_count = (
        await session.execute(
            text("SELECT COUNT(*)::int FROM api_keys WHERE org_id = :oid AND revoked_at IS NULL"),
            {"oid": org_id},
        )
    ).scalar_one()
    await enforce_quota(session, org_id, "max_api_keys", int(active_count or 0))
    clean_scopes = normalize_scopes(scopes)
    raw_key, key_prefix, key_hash = generate_api_key(settings.app_slug)
    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days is not None else None
    )

    row = (
        (
            await session.execute(
                text(
                    """
                    INSERT INTO api_keys (org_id, created_by, name, key_prefix, key_hash, scopes, expires_at)
                    VALUES (:oid, :uid, :name, :prefix, :khash, CAST(:scopes AS jsonb), :exp)
                    RETURNING id, org_id, name, key_prefix, scopes, expires_at,
                              last_used_at, revoked_at, created_at
                    """
                ),
                {
                    "oid": org_id,
                    "uid": actor.id,
                    "name": name.strip(),
                    "prefix": key_prefix,
                    "khash": key_hash,
                    "scopes": json.dumps(clean_scopes),
                    "exp": expires_at,
                },
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise RuntimeError("falha ao criar API Key")

    await record_audit(
        session,
        entity_type="api_key",
        entity_id=row["id"],
        action="api_key.created",
        actor_id=actor.id,
        org_id=org_id,
        metadata={"key_prefix": key_prefix, "scopes": clean_scopes},
    )
    await session.commit()
    log.info("api_keys.created", org_id=str(org_id), key_id=str(row["id"]), prefix=key_prefix)
    return ApiKeyCreatedOut(
        id=row["id"],
        org_id=row["org_id"],
        name=row["name"],
        key_prefix=row["key_prefix"],
        scopes=[str(s) for s in cast(list[Any], row["scopes"] or [])],
        expires_at=row["expires_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
        created_at=row["created_at"],
        secret=raw_key,
    )


async def revoke_org_api_key(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    key_id: UUID,
) -> None:
    authorize(actor, Action.DELETE, Resource.API_KEY, {"id": key_id, "org_id": org_id})
    res = cast(
        CursorResult[Any],
        await session.execute(
            text(
                """
                UPDATE api_keys
                   SET revoked_at = COALESCE(revoked_at, now())
                 WHERE id = :kid
                   AND org_id = :oid
                   AND revoked_at IS NULL
                """
            ),
            {"kid": key_id, "oid": org_id},
        ),
    )
    if not res.rowcount:
        raise NotFoundError("api_key")

    await record_audit(
        session,
        entity_type="api_key",
        entity_id=key_id,
        action="api_key.revoked",
        actor_id=actor.id,
        org_id=org_id,
    )
    await session.commit()
    log.info("api_keys.revoked", org_id=str(org_id), key_id=str(key_id))
