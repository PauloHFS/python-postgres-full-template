"""Dependências injetadas nos endpoints do FastAPI."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_session_token, verify_password_async
from app.db.models.user import User
from app.db.session import get_db
from app.permissions import Actor, OrgRole, actor_from_user

DB = Annotated[AsyncSession, Depends(get_db)]

_SESSION_LOOKUP_SQL = """
    SELECT s.id        AS session_id,
           s.active_org_id,
           s.expires_at,
           s.last_seen,
           s.reauth_at,
           m.role      AS org_role,
           u.id        AS user_id,
           u.email,
           u.password_hash,
           u.full_name,
           u.is_active,
           u.is_superuser,
           u.email_verified_at,
           u.totp_enabled,
           u.totp_secret_enc,
           u.totp_confirmed_at,
           u.created_at,
           u.updated_at
      FROM sessions s
      JOIN users u ON u.id = s.user_id
 LEFT JOIN memberships m
        ON m.org_id = s.active_org_id
       AND m.user_id = u.id
     WHERE s.token_hash = :th
"""

_TOUCH_SESSION_SQL = """
    UPDATE sessions
       SET last_seen = now()
     WHERE id = :id
       AND last_seen < :threshold
"""


@dataclass(slots=True)
class SessionContext:
    """Contexto completo da sessão autenticada."""

    user: User
    session_id: UUID
    token_hash: str
    reauth_at: datetime | None
    active_org_id: UUID | None = None
    org_role: OrgRole | None = None


async def get_session_context(request: Request, session: DB) -> SessionContext:
    """Resolve sessão, usuário e org ativa em uma única query com throttle de `last_seen`."""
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
    if not row["is_active"]:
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

    user = User(
        id=row["user_id"],
        email=row["email"],
        password_hash=row["password_hash"],
        full_name=row["full_name"],
        is_active=row["is_active"],
        is_superuser=row["is_superuser"],
        email_verified_at=row["email_verified_at"],
        totp_enabled=row["totp_enabled"],
        totp_secret_enc=row["totp_secret_enc"],
        totp_confirmed_at=row["totp_confirmed_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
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


def get_current_user(ctx: CurrentSession) -> User:
    """Usuário autenticado derivado do contexto de sessão."""
    return ctx.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_actor(ctx: CurrentSession) -> Actor:
    """Ator das políticas ABAC, derivado do usuário e da org ativa na sessão."""
    return actor_from_user(ctx.user, org_id=ctx.active_org_id, org_role=ctx.org_role)


CurrentActor = Annotated[Actor, Depends(get_actor)]


async def verify_step_up(
    ctx: SessionContext,
    current_password: str | None = None,
) -> None:
    """Exige confirmação recente de senha (reauth recente na sessão ou senha no payload)."""
    if current_password is not None:
        if not await verify_password_async(current_password, ctx.user.password_hash):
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
