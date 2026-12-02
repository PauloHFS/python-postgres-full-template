"""Serviço de usuários — ÚNICO caminho para ler/mutar `users` e `user_pii`.

Rotas, CLI e jobs chamam estas funções; cada uma autoriza (`authorize*`) e, nas
leituras em lote, empurra a política para o banco (`to_sql`). Nenhuma outra
camada decide permissão.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    PageOut,
    UserDataExportOut,
    UserExportIdentityOut,
    UserExportOrgOut,
    UserExportPasskeyOut,
    UserExportProfileOut,
    UserExportSessionOut,
    UserOut,
    build_page,
)
from app.core.audit import record_audit
from app.core.logging import get_logger
from app.db.pagination import execute_scoped_page
from app.permissions import Action, Actor, Resource, authorize, authorize_class, to_sql
from app.permissions.types import Scalar
from app.services.errors import NotFoundError

log = get_logger("users")

_COUNT_SQL = """
SELECT COUNT(*)::int
  FROM users u
  JOIN user_pii p ON p.user_id = u.id
 WHERE __SCOPE__
   AND u.status = 'active'
"""

# `__SCOPE__` é substituído pelo predicado compilado da política (ver sql.py).
_LIST_SQL = """
SELECT u.id, p.email, p.full_name, u.is_active, u.is_superuser, u.email_verified_at,
       (p.password_hash IS NOT NULL) AS has_password
  FROM users u
  JOIN user_pii p ON p.user_id = u.id
 WHERE __SCOPE__
   AND u.status = 'active'
 ORDER BY u.created_at DESC
 LIMIT :lim OFFSET :off
"""

_UPDATE_USER_SQL = text(
    """
UPDATE users
   SET is_active    = CASE WHEN :set_is_active    THEN CAST(:is_active AS boolean)  ELSE is_active END,
       is_superuser = CASE WHEN :set_is_superuser THEN CAST(:is_superuser AS boolean) ELSE is_superuser END,
       updated_at   = now()
 WHERE id = :id
   AND status = 'active'
"""
)

_UPDATE_PII_SQL = text(
    """
UPDATE user_pii
   SET full_name  = CASE WHEN :set_full_name THEN CAST(:full_name AS text) ELSE full_name END,
       updated_at = now()
 WHERE user_id = :id
"""
)

_SELECT_USER_OUT_SQL = text(
    """
SELECT u.id, p.email, p.full_name, u.is_active, u.is_superuser, u.email_verified_at,
       (p.password_hash IS NOT NULL) AS has_password
  FROM users u
  JOIN user_pii p ON p.user_id = u.id
 WHERE u.id = :id
   AND u.status = 'active'
"""
)

_SOLE_OWNER_SHARED_ORG_SQL = text(
    """
SELECT 1
  FROM memberships m1
 WHERE m1.user_id = :uid
   AND m1.role = 'owner'
   AND EXISTS (
       SELECT 1
         FROM memberships m2
        WHERE m2.org_id = m1.org_id
          AND m2.user_id != :uid
   )
   AND NOT EXISTS (
       SELECT 1
         FROM memberships m3
        WHERE m3.org_id = m1.org_id
          AND m3.role = 'owner'
          AND m3.user_id != :uid
   )
 LIMIT 1
"""
)

_DELETE_SOLO_ORGS_SQL = text(
    """
DELETE FROM organizations o
 WHERE EXISTS (
       SELECT 1
         FROM memberships m
        WHERE m.org_id = o.id
          AND m.user_id = :uid
   )
   AND NOT EXISTS (
       SELECT 1
         FROM memberships m2
        WHERE m2.org_id = o.id
          AND m2.user_id != :uid
   )
"""
)

_UPDATABLE = ("full_name", "is_active", "is_superuser")


async def list_users(
    session: AsyncSession, actor: Actor, *, limit: int, offset: int
) -> PageOut[UserOut]:
    authorize_class(actor, Action.LIST, Resource.USER)
    scope = to_sql(actor, Action.READ, Resource.USER, alias="u")
    rows, total = await execute_scoped_page(
        session,
        scope=scope,
        count_sql=_COUNT_SQL,
        list_sql=_LIST_SQL,
        limit=limit,
        offset=offset,
    )
    items = [UserOut.model_validate(r) for r in rows]
    return build_page(items, total=total, limit=limit, offset=offset)


async def update_user(
    session: AsyncSession, actor: Actor, user_id: UUID, changes: dict[str, Scalar]
) -> UserOut:
    unknown = set(changes) - set(_UPDATABLE)
    if unknown:
        raise ValueError(f"campos não atualizáveis: {sorted(unknown)}")
    authorize(actor, Action.UPDATE, Resource.USER, {"id": user_id}, fields=changes.keys())

    existing = (
        (
            await session.execute(
                text("SELECT id FROM users WHERE id = :id AND status = 'active'"),
                {"id": user_id},
            )
        )
        .mappings()
        .first()
    )
    if existing is None:
        raise NotFoundError("user")

    if "is_active" in changes or "is_superuser" in changes:
        await session.execute(
            _UPDATE_USER_SQL,
            {
                "id": user_id,
                "set_is_active": "is_active" in changes,
                "is_active": changes.get("is_active"),
                "set_is_superuser": "is_superuser" in changes,
                "is_superuser": changes.get("is_superuser"),
            },
        )
    if "full_name" in changes:
        await session.execute(
            _UPDATE_PII_SQL,
            {
                "id": user_id,
                "set_full_name": True,
                "full_name": changes.get("full_name"),
            },
        )

    row = (await session.execute(_SELECT_USER_OUT_SQL, {"id": user_id})).mappings().first()
    if row is None:
        raise NotFoundError("user")

    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.updated",
        actor_id=actor.id,
        metadata={"fields": sorted(changes)},
    )
    await session.commit()
    log.info(
        "users.update",
        actor_id=str(actor.id),
        target_id=str(user_id),
        fields=sorted(changes),
    )
    return UserOut.model_validate(dict(row))


async def erase_user_data(
    session: AsyncSession,
    *,
    user_id: UUID,
    actor_id: UUID | None,
    reason: str,
) -> None:
    """Executa o fluxo de esquecimento Nível 2 (Hard Delete no PII Vault + tombstone)."""
    await session.execute(_DELETE_SOLO_ORGS_SQL, {"uid": user_id})
    await session.execute(text("DELETE FROM memberships WHERE user_id = :uid"), {"uid": user_id})
    await session.execute(text("DELETE FROM sessions WHERE user_id = :uid"), {"uid": user_id})
    await session.execute(
        text("DELETE FROM totp_recovery_codes WHERE user_id = :uid"), {"uid": user_id}
    )
    await session.execute(text("DELETE FROM user_passkeys WHERE user_id = :uid"), {"uid": user_id})
    await session.execute(
        text("DELETE FROM auth_tokens WHERE user_id = :uid"),
        {"uid": user_id},
    )
    await session.execute(text("DELETE FROM user_pii WHERE user_id = :uid"), {"uid": user_id})
    await session.execute(
        text(
            """
            UPDATE users
               SET status = 'erased',
                   is_active = FALSE,
                   is_superuser = FALSE,
                   email_verified_at = NULL,
                   totp_enabled = FALSE,
                   totp_confirmed_at = NULL,
                   erased_at = COALESCE(erased_at, now())
             WHERE id = :uid
            """
        ),
        {"uid": user_id},
    )
    await session.execute(
        text(
            """
            INSERT INTO erasure_logs (user_id, actor_id, reason)
            VALUES (:uid, :actor_id, :reason)
            """
        ),
        {"uid": user_id, "actor_id": actor_id, "reason": reason},
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.erased",
        actor_id=actor_id,
        metadata={"reason": reason},
    )


async def delete_user(
    session: AsyncSession,
    actor: Actor,
    user_id: UUID,
    *,
    reason: str | None = None,
) -> None:
    """Apaga dados pessoais do usuário (PII Vault) preservando integridade referencial."""
    authorize(actor, Action.DELETE, Resource.USER, {"id": user_id})

    row = (
        (
            await session.execute(
                text("SELECT id, status, legal_hold_until FROM users WHERE id = :id FOR UPDATE"),
                {"id": user_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or row["status"] == "erased":
        raise NotFoundError("user")

    legal_hold_until = row["legal_hold_until"]
    if isinstance(legal_hold_until, datetime) and legal_hold_until > datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="account under legal hold",
        )

    shared_owned = (await session.execute(_SOLE_OWNER_SHARED_ORG_SQL, {"uid": user_id})).first()
    if shared_owned is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="transfer organization ownership before deleting account",
        )

    effective_reason = reason or ("user_request" if actor.id == user_id else "admin_action")
    await erase_user_data(
        session,
        user_id=user_id,
        actor_id=actor.id,
        reason=effective_reason,
    )
    await session.commit()
    log.info(
        "users.erased",
        actor_id=str(actor.id),
        target_id=str(user_id),
        reason=effective_reason,
    )


async def export_user_data(
    session: AsyncSession,
    actor: Actor,
    user_id: UUID,
) -> UserDataExportOut:
    """Exporta os dados pessoais do titular (Art. 18, II e V da LGPD)."""
    authorize(actor, Action.READ, Resource.USER, {"id": user_id})

    profile_row = (
        (
            await session.execute(
                text(
                    """
                    SELECT u.id, p.email, p.full_name, u.is_active,
                           u.email_verified_at, u.totp_enabled, u.created_at
                      FROM users u
                      JOIN user_pii p ON p.user_id = u.id
                     WHERE u.id = :uid
                       AND u.status = 'active'
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if profile_row is None:
        raise NotFoundError("user")

    org_rows = (
        (
            await session.execute(
                text(
                    """
                    SELECT o.id AS org_id, o.name, o.slug, m.role, m.created_at AS joined_at
                      FROM memberships m
                      JOIN organizations o ON o.id = m.org_id
                     WHERE m.user_id = :uid
                     ORDER BY m.created_at ASC
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )
    session_rows = (
        (
            await session.execute(
                text(
                    """
                    SELECT id, user_agent, host(ip) AS ip, created_at, last_seen, expires_at
                      FROM sessions
                     WHERE user_id = :uid
                       AND expires_at > now()
                     ORDER BY last_seen DESC
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )
    passkey_rows = (
        (
            await session.execute(
                text(
                    """
                    SELECT id, name, created_at, last_used_at
                      FROM user_passkeys
                     WHERE user_id = :uid
                     ORDER BY created_at DESC
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )
    identity_rows = (
        (
            await session.execute(
                text(
                    """
                    SELECT id, provider, created_at, last_login_at
                      FROM user_identities
                     WHERE user_id = :uid
                     ORDER BY created_at ASC
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )

    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.exported",
        actor_id=actor.id,
    )
    await session.commit()

    return UserDataExportOut(
        exported_at=datetime.now(UTC),
        profile=UserExportProfileOut(
            id=profile_row["id"],
            email=str(profile_row["email"]),
            full_name=profile_row["full_name"],
            is_active=profile_row["is_active"],
            email_verified_at=profile_row["email_verified_at"],
            totp_enabled=profile_row["totp_enabled"],
            created_at=profile_row["created_at"],
        ),
        organizations=[
            UserExportOrgOut(
                org_id=r["org_id"],
                name=r["name"],
                slug=str(r["slug"]),
                role=r["role"],
                joined_at=r["joined_at"],
            )
            for r in org_rows
        ],
        sessions=[
            UserExportSessionOut(
                id=r["id"],
                user_agent=r["user_agent"],
                ip=r["ip"],
                created_at=r["created_at"],
                last_seen=r["last_seen"],
                expires_at=r["expires_at"],
            )
            for r in session_rows
        ],
        passkeys=[
            UserExportPasskeyOut(
                id=r["id"],
                name=r["name"],
                created_at=r["created_at"],
                last_used_at=r["last_used_at"],
            )
            for r in passkey_rows
        ],
        identities=[
            UserExportIdentityOut(
                id=r["id"],
                provider=r["provider"],
                created_at=r["created_at"],
                last_login_at=r["last_login_at"],
            )
            for r in identity_rows
        ],
    )
