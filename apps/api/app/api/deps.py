"""Dependências injetadas nos endpoints do FastAPI."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_api_key, hash_session_token, verify_password_async
from app.db.session import SessionLocal, get_db
from app.permissions import Actor, OrgRole, Role, actor_from_user

DB = Annotated[AsyncSession, Depends(get_db)]

_SESSION_LOOKUP_SQL = """
    SELECT s.id        AS session_id,
           s.active_org_id,
           s.expires_at,
           s.last_seen,
           s.reauth_at,
           m.role      AS org_role,
           u.id        AS user_id,
           u.status,
           u.is_active,
           u.is_superuser,
           u.email_verified_at,
           u.totp_enabled,
           u.totp_confirmed_at,
           u.created_at,
           u.updated_at,
           p.email,
           p.full_name,
           (p.password_hash IS NOT NULL) AS has_password
      FROM sessions s
      JOIN users u ON u.id = s.user_id
      JOIN user_pii p ON p.user_id = u.id
 LEFT JOIN memberships m
        ON m.org_id = s.active_org_id
       AND m.user_id = u.id
     WHERE s.token_hash = :th
"""

_TOUCH_SESSION_SQL = """
    UPDATE sessions
       SET last_seen = now()
     WHERE id = (
         SELECT id
           FROM sessions
          WHERE id = :id
            AND last_seen < :threshold
            FOR UPDATE SKIP LOCKED
     )
"""

_API_KEY_LOOKUP_SQL = """
    SELECT id, org_id, created_by, name, key_prefix, scopes, expires_at, last_used_at, revoked_at
      FROM api_keys
     WHERE key_hash = :kh
"""

_TOUCH_API_KEY_SQL = """
    UPDATE api_keys
       SET last_used_at = now()
     WHERE id = (
         SELECT id
           FROM api_keys
          WHERE id = :id
            AND (last_used_at IS NULL OR last_used_at < :threshold)
            FOR UPDATE SKIP LOCKED
     )
"""


@dataclass(slots=True)
class AuthenticatedUser:
    """Visão autenticada que combina identidade técnica (`users`) e PII (`user_pii`)."""

    id: UUID
    email: str
    full_name: str | None
    status: str
    is_active: bool
    is_superuser: bool
    email_verified_at: datetime | None
    totp_enabled: bool
    totp_confirmed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    has_password: bool = True
    password_hash: str | None = None
    totp_secret_enc: bytes | None = None


@dataclass(slots=True)
class SessionContext:
    """Contexto completo da sessão autenticada."""

    user: AuthenticatedUser
    session_id: UUID
    token_hash: str
    reauth_at: datetime | None
    active_org_id: UUID | None = None
    org_role: OrgRole | None = None


@dataclass(slots=True)
class ApiKeyContext:
    """Contexto autenticado via API Key Bearer (M2M/mobile)."""

    id: UUID
    org_id: UUID
    name: str
    key_prefix: str
    scopes: tuple[str, ...]
    created_by: UUID | None
    expires_at: datetime | None


async def fetch_user_password_hash(session: AsyncSession, user_id: UUID) -> str | None:
    """Busca `password_hash` sob demanda apenas em fluxos sensíveis (reauth/troca/step-up)."""
    row = (
        (
            await session.execute(
                text("SELECT password_hash FROM user_pii WHERE user_id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return cast(str, row["password_hash"])


async def fetch_user_totp_secret_enc(session: AsyncSession, user_id: UUID) -> bytes | None:
    """Busca `totp_secret_enc` sob demanda."""
    row = (
        (
            await session.execute(
                text("SELECT totp_secret_enc FROM user_pii WHERE user_id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or row["totp_secret_enc"] is None:
        return None
    return bytes(row["totp_secret_enc"])


async def get_session_context(request: Request, session: DB) -> SessionContext:
    """Resolve sessão, usuário, PII Vault e org ativa numa única query."""
    token = request.cookies.get(settings.effective_session_cookie_name)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated")

    token_hash = hash_session_token(token)
    row = (await session.execute(text(_SESSION_LOOKUP_SQL), {"th": token_hash})).mappings().first()
    if not row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid session")

    now = datetime.now(UTC)
    if row["expires_at"] < now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="expired session")
    if row["status"] != "active" or not row["is_active"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="user inactive")

    touch_interval = settings.session_touch_interval_s
    last_seen = row["last_seen"]
    if (
        touch_interval == 0
        or last_seen is None
        or (now - last_seen) >= timedelta(seconds=touch_interval)
    ):
        threshold = (
            now - timedelta(seconds=touch_interval)
            if touch_interval > 0
            else now + timedelta(seconds=1)
        )
        await session.execute(
            text(_TOUCH_SESSION_SQL),
            {"id": row["session_id"], "threshold": threshold},
        )
        await session.commit()

    user = AuthenticatedUser(
        id=row["user_id"],
        email=str(row["email"]),
        full_name=row["full_name"],
        status=row["status"],
        is_active=row["is_active"],
        is_superuser=row["is_superuser"],
        email_verified_at=row["email_verified_at"],
        totp_enabled=row["totp_enabled"],
        totp_confirmed_at=row["totp_confirmed_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        has_password=bool(row["has_password"]),
    )
    raw_org_role = row["org_role"]
    org_id = row["active_org_id"] if raw_org_role is not None else None
    org_role = OrgRole(raw_org_role) if raw_org_role is not None else None
    return SessionContext(
        user=user,
        session_id=row["session_id"],
        token_hash=token_hash,
        reauth_at=row["reauth_at"],
        active_org_id=org_id,
        org_role=org_role,
    )


CurrentSession = Annotated[SessionContext, Depends(get_session_context)]


def get_current_user(ctx: CurrentSession) -> AuthenticatedUser:
    """Usuário autenticado derivado do contexto de sessão."""
    return ctx.user


CurrentUser = Annotated[AuthenticatedUser, Depends(get_current_user)]


def get_actor(ctx: CurrentSession) -> Actor:
    """Ator das políticas ABAC, derivado do usuário e da org ativa na sessão."""
    return actor_from_user(ctx.user, org_id=ctx.active_org_id, org_role=ctx.org_role)


CurrentActor = Annotated[Actor, Depends(get_actor)]


def _extract_bearer_token(request: Request) -> str | None:
    auth = request.headers.get("authorization")
    if not auth:
        return None
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer":
        return None
    cleaned = token.strip()
    return cleaned or None


async def get_api_key_context(request: Request, session: DB) -> ApiKeyContext:
    """Autentica via `Authorization: Bearer <api_key>` com validação de expiração e revogação."""
    raw_token = _extract_bearer_token(request)
    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="missing api key")

    row = (
        (await session.execute(text(_API_KEY_LOOKUP_SQL), {"kh": hash_api_key(raw_token)}))
        .mappings()
        .first()
    )
    if not row or row["revoked_at"] is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid api key")

    now = datetime.now(UTC)
    expires_at = row["expires_at"]
    if expires_at is not None and expires_at < now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="expired api key")

    touch_interval = settings.session_touch_interval_s
    last_used = row["last_used_at"]
    if (
        touch_interval == 0
        or last_used is None
        or (now - last_used) >= timedelta(seconds=touch_interval)
    ):
        threshold = (
            now - timedelta(seconds=touch_interval)
            if touch_interval > 0
            else now + timedelta(seconds=1)
        )
        await session.execute(
            text(_TOUCH_API_KEY_SQL),
            {"id": row["id"], "threshold": threshold},
        )
        await session.commit()

    raw_scopes = row["scopes"]
    scopes = (
        tuple(str(s) for s in cast(list[Any], raw_scopes)) if isinstance(raw_scopes, list) else ()
    )
    return ApiKeyContext(
        id=row["id"],
        org_id=row["org_id"],
        name=row["name"],
        key_prefix=row["key_prefix"],
        scopes=scopes,
        created_by=row["created_by"],
        expires_at=expires_at,
    )


CurrentApiKey = Annotated[ApiKeyContext, Depends(get_api_key_context)]


async def get_actor_or_api_key(request: Request, session: DB) -> Actor:
    """Aceita sessão em cookie OU `Authorization: Bearer <api_key>`."""
    if _extract_bearer_token(request) is not None:
        key_ctx = await get_api_key_context(request, session)
        request.state.api_key_scopes = frozenset(key_ctx.scopes)
        request.state.actor_user_id = key_ctx.created_by
        org_role = OrgRole.ADMIN if "admin" in key_ctx.scopes else OrgRole.MEMBER
        return Actor(
            id=key_ctx.created_by or key_ctx.id,
            role=Role.MEMBER,
            is_active=True,
            org_id=key_ctx.org_id,
            org_role=org_role,
        )
    ctx = await get_session_context(request, session)
    request.state.actor_user_id = ctx.user.id
    return get_actor(ctx)


CurrentAuthActor = Annotated[Actor, Depends(get_actor_or_api_key)]


def effective_user_id(request: Request, actor: Actor) -> UUID | None:
    """Retorna o `users.id` real para FKs (`uploaded_by`, `audit_logs.actor_id`)."""
    if hasattr(request.state, "actor_user_id"):
        return cast(UUID | None, request.state.actor_user_id)
    return actor.id


def require_api_key_scope(request: Request, required_scope: str) -> None:
    """Valida escopo quando a requisição foi autenticada por API Key."""
    scopes = getattr(request.state, "api_key_scopes", None)
    if scopes is None:
        return
    if "*" in scopes or "admin" in scopes or required_scope in scopes:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="insufficient api key scope",
    )


async def verify_step_up(
    ctx: SessionContext,
    current_password: str | None = None,
    *,
    session: AsyncSession | None = None,
) -> None:
    """Exige confirmação recente de senha (reauth recente na sessão ou senha no payload)."""
    if current_password is not None:
        password_hash = ctx.user.password_hash
        if password_hash is None:
            if session is not None:
                password_hash = await fetch_user_password_hash(session, ctx.user.id)
            else:
                async with SessionLocal() as own_session:
                    password_hash = await fetch_user_password_hash(own_session, ctx.user.id)
        if not password_hash or not await verify_password_async(current_password, password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid current password",
            )
        return

    now = datetime.now(UTC)
    if ctx.reauth_at is not None:
        elapsed = (now - ctx.reauth_at).total_seconds()
        if 0 <= elapsed <= settings.reauth_window_seconds:
            return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="reauthentication required",
    )
