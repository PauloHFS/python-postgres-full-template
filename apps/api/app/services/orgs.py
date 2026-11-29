"""Serviço multi-tenant de organizações e membros."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import CursorResult, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.logging import get_logger
from app.permissions import (
    Action,
    Actor,
    OrgRole,
    Resource,
    authorize,
    authorize_class,
    to_sql,
)
from app.services.errors import NotFoundError

log = get_logger("orgs")

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


class OrgMembershipOut(BaseModel):
    id: UUID
    name: str
    slug: str
    role: OrgRole
    is_active_org: bool
    created_at: datetime


class MemberOut(BaseModel):
    user_id: UUID
    email: str
    full_name: str | None
    role: OrgRole
    joined_at: datetime


def _slugify(value: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned[:48] or "workspace"


async def first_org_for_user(session: AsyncSession, user_id: UUID | str) -> UUID | None:
    """Retorna a primeira organização do usuário para popular `sessions.active_org_id`."""
    row = (
        (
            await session.execute(
                text(
                    "SELECT org_id FROM memberships "
                    "WHERE user_id = :uid ORDER BY created_at ASC LIMIT 1"
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return cast(UUID, row["org_id"])


async def create_personal_org(
    session: AsyncSession,
    *,
    user_id: UUID,
    email: str,
    full_name: str | None,
) -> UUID:
    """Cria workspace pessoal e membership `owner` dentro da transação corrente."""
    label = (full_name or "").strip() or email.split("@", 1)[0]
    org_name = f"Workspace de {label}"[:120]
    base_slug = _slugify(label)
    slug = f"{base_slug}-{secrets.token_hex(3)}"

    org_row = (
        (
            await session.execute(
                text(
                    """
                    INSERT INTO organizations (name, slug)
                    VALUES (:name, :slug)
                    RETURNING id
                    """
                ),
                {"name": org_name, "slug": slug},
            )
        )
        .mappings()
        .first()
    )
    if org_row is None:
        raise RuntimeError("falha ao criar organização pessoal")
    org_id = cast(UUID, org_row["id"])
    await session.execute(
        text(
            """
            INSERT INTO memberships (org_id, user_id, role)
            VALUES (:oid, :uid, 'owner')
            """
        ),
        {"oid": org_id, "uid": user_id},
    )
    return org_id


async def list_my_orgs(
    session: AsyncSession,
    actor: Actor,
    active_org_id: UUID | None,
) -> list[OrgMembershipOut]:
    authorize_class(actor, Action.LIST, Resource.ORGANIZATION)
    rows = (
        (
            await session.execute(
                text(
                    """
                    SELECT o.id, o.name, o.slug, m.role, o.created_at
                      FROM memberships m
                      JOIN organizations o ON o.id = m.org_id
                     WHERE m.user_id = :uid
                     ORDER BY o.created_at ASC
                    """
                ),
                {"uid": actor.id},
            )
        )
        .mappings()
        .all()
    )
    return [
        OrgMembershipOut(
            id=r["id"],
            name=r["name"],
            slug=r["slug"],
            role=OrgRole(r["role"]),
            is_active_org=(active_org_id is not None and r["id"] == active_org_id),
            created_at=r["created_at"],
        )
        for r in rows
    ]


async def create_org(
    session: AsyncSession,
    actor: Actor,
    *,
    session_id: UUID,
    name: str,
    slug: str | None = None,
) -> OrgMembershipOut:
    authorize_class(actor, Action.CREATE, Resource.ORGANIZATION)
    # Slug explícito é do usuário (colisão = 409). Sem slug, deriva do nome com
    # sufixo aleatório para que dois "Acme" não conflitem.
    final_slug = _slugify(slug) if slug else f"{_slugify(name)}-{secrets.token_hex(3)}"
    try:
        org_row = (
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO organizations (name, slug)
                        VALUES (:name, :slug)
                        RETURNING id, name, slug, created_at
                        """
                    ),
                    {"name": name.strip(), "slug": final_slug},
                )
            )
            .mappings()
            .first()
        )
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="organization slug already exists",
        ) from None

    if org_row is None:
        raise RuntimeError("falha ao criar organização")
    org_id = cast(UUID, org_row["id"])
    await session.execute(
        text(
            """
            INSERT INTO memberships (org_id, user_id, role)
            VALUES (:oid, :uid, 'owner')
            """
        ),
        {"oid": org_id, "uid": actor.id},
    )
    await session.execute(
        text("UPDATE sessions SET active_org_id = :oid WHERE id = :sid"),
        {"oid": org_id, "sid": session_id},
    )
    await record_audit(
        session,
        entity_type="organization",
        entity_id=org_id,
        action="org.created",
        actor_id=actor.id,
        org_id=org_id,
    )
    await session.commit()
    log.info("orgs.created", org_id=str(org_id), actor_id=str(actor.id))
    return OrgMembershipOut(
        id=org_id,
        name=org_row["name"],
        slug=org_row["slug"],
        role=OrgRole.OWNER,
        is_active_org=True,
        created_at=org_row["created_at"],
    )


async def switch_active_org(
    session: AsyncSession,
    actor: Actor,
    *,
    session_id: UUID,
    org_id: UUID,
) -> None:
    membership = (
        (
            await session.execute(
                text("SELECT id FROM memberships WHERE org_id = :oid AND user_id = :uid"),
                {"oid": org_id, "uid": actor.id},
            )
        )
        .mappings()
        .first()
    )
    if membership is None:
        raise NotFoundError("organization")

    await session.execute(
        text("UPDATE sessions SET active_org_id = :oid WHERE id = :sid AND user_id = :uid"),
        {"oid": org_id, "sid": session_id, "uid": actor.id},
    )
    await session.commit()
    log.info("orgs.switched", org_id=str(org_id), actor_id=str(actor.id))


_LIST_MEMBERS_SQL = """
    SELECT m.user_id, p.email, p.full_name, m.role, m.created_at AS joined_at
      FROM memberships m
      JOIN users u ON u.id = m.user_id
      JOIN user_pii p ON p.user_id = u.id
     WHERE __SCOPE__
       AND m.org_id = :oid
       AND u.status = 'active'
     ORDER BY m.created_at ASC
"""


async def list_org_members(
    session: AsyncSession,
    actor: Actor,
    org_id: UUID,
) -> list[MemberOut]:
    authorize(actor, Action.LIST, Resource.MEMBERSHIP, {"org_id": org_id})
    scope = to_sql(actor, Action.READ, Resource.MEMBERSHIP, alias="m")
    rows = (
        (
            await session.execute(
                scope.apply(_LIST_MEMBERS_SQL),
                {**scope.params, "oid": org_id},
            )
        )
        .mappings()
        .all()
    )
    return [
        MemberOut(
            user_id=r["user_id"],
            email=str(r["email"]),
            full_name=r["full_name"],
            role=OrgRole(r["role"]),
            joined_at=r["joined_at"],
        )
        for r in rows
    ]


async def add_org_member(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    email: str,
    role: OrgRole,
) -> MemberOut:
    authorize(actor, Action.CREATE, Resource.MEMBERSHIP, {"org_id": org_id})
    user_row = (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, p.full_name, u.is_active "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE p.email = :e AND u.status = 'active'"
                ),
                {"e": email},
            )
        )
        .mappings()
        .first()
    )
    if user_row is None or not user_row["is_active"]:
        raise NotFoundError("user")

    try:
        mem_row = (
            (
                await session.execute(
                    text(
                        """
                        INSERT INTO memberships (org_id, user_id, role)
                        VALUES (:oid, :uid, :role)
                        RETURNING created_at
                        """
                    ),
                    {"oid": org_id, "uid": user_row["id"], "role": role.value},
                )
            )
            .mappings()
            .first()
        )
        await record_audit(
            session,
            entity_type="membership",
            entity_id=user_row["id"],
            action="membership.created",
            actor_id=actor.id,
            org_id=org_id,
            metadata={"role": role.value},
        )
        await session.commit()
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="user is already a member",
        ) from None

    if mem_row is None:
        raise RuntimeError("falha ao adicionar membro")
    log.info(
        "orgs.member_added",
        org_id=str(org_id),
        target_user_id=str(user_row["id"]),
        role=role.value,
    )
    return MemberOut(
        user_id=user_row["id"],
        email=str(user_row["email"]),
        full_name=user_row["full_name"],
        role=role,
        joined_at=mem_row["created_at"],
    )


async def _owner_count(session: AsyncSession, org_id: UUID) -> int:
    """Conta owners travando as linhas (FOR UPDATE).

    O lock serializa rebaixar/remover owners concorrentes: sem ele, dois owners
    se removendo ao mesmo tempo passariam ambos na checagem e a org ficaria sem owner.
    """
    rows = (
        await session.execute(
            text(
                "SELECT user_id FROM memberships WHERE org_id = :oid AND role = 'owner' FOR UPDATE"
            ),
            {"oid": org_id},
        )
    ).all()
    return len(rows)


async def update_org_member_role(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    member_user_id: UUID,
    new_role: OrgRole,
) -> MemberOut:
    authorize(
        actor,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_user_id},
        fields=["role"],
    )
    current = (
        (
            await session.execute(
                text(
                    """
                    SELECT m.role, m.created_at, p.email, p.full_name
                      FROM memberships m
                      JOIN users u ON u.id = m.user_id
                      JOIN user_pii p ON p.user_id = u.id
                     WHERE m.org_id = :oid AND m.user_id = :uid AND u.status = 'active'
                    """
                ),
                {"oid": org_id, "uid": member_user_id},
            )
        )
        .mappings()
        .first()
    )
    if current is None:
        raise NotFoundError("membership")

    if (
        current["role"] == OrgRole.OWNER.value
        and new_role != OrgRole.OWNER
        and await _owner_count(session, org_id) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot demote last owner",
        )

    await session.execute(
        text("UPDATE memberships SET role = :role WHERE org_id = :oid AND user_id = :uid"),
        {"role": new_role.value, "oid": org_id, "uid": member_user_id},
    )
    await record_audit(
        session,
        entity_type="membership",
        entity_id=member_user_id,
        action="membership.role_updated",
        actor_id=actor.id,
        org_id=org_id,
        metadata={"previous_role": current["role"], "new_role": new_role.value},
    )
    await session.commit()
    log.info(
        "orgs.member_updated",
        org_id=str(org_id),
        target_user_id=str(member_user_id),
        role=new_role.value,
    )
    return MemberOut(
        user_id=member_user_id,
        email=str(current["email"]),
        full_name=current["full_name"],
        role=new_role,
        joined_at=current["created_at"],
    )


async def remove_org_member(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    member_user_id: UUID,
) -> None:
    authorize(
        actor,
        Action.DELETE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_user_id},
    )
    current = (
        (
            await session.execute(
                text("SELECT role FROM memberships WHERE org_id = :oid AND user_id = :uid"),
                {"oid": org_id, "uid": member_user_id},
            )
        )
        .mappings()
        .first()
    )
    if current is None:
        raise NotFoundError("membership")
    if current["role"] == OrgRole.OWNER.value and await _owner_count(session, org_id) <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot remove last owner",
        )

    res = cast(
        CursorResult[Any],
        await session.execute(
            text("DELETE FROM memberships WHERE org_id = :oid AND user_id = :uid"),
            {"oid": org_id, "uid": member_user_id},
        ),
    )
    if res.rowcount:
        await session.execute(
            text(
                "UPDATE sessions SET active_org_id = NULL "
                "WHERE user_id = :uid AND active_org_id = :oid"
            ),
            {"uid": member_user_id, "oid": org_id},
        )
        await record_audit(
            session,
            entity_type="membership",
            entity_id=member_user_id,
            action="membership.deleted",
            actor_id=actor.id,
            org_id=org_id,
            metadata={"role": current["role"]},
        )
    await session.commit()
    log.info("orgs.member_removed", org_id=str(org_id), target_user_id=str(member_user_id))
