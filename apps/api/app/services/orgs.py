"""Serviço multi-tenant de organizações e membros."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from opentelemetry import trace
from pydantic import BaseModel
from sqlalchemy import CursorResult, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.entitlements import enforce_quota
from app.core import auth_tokens
from app.core.audit import record_audit
from app.core.config import settings
from app.core.crypto import blind_index
from app.core.logging import get_logger
from app.core.observability import inject_trace_context
from app.core.realtime import publish_event
from app.jobs.app import defer_job
from app.jobs.tasks.email import send_email
from app.permissions import (
    Action,
    Actor,
    OrgRole,
    PermissionDenied,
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


# nosemgrep: multitenant-list-requires-scope -- lista apenas orgs em que `m.user_id = :uid` (escopo do próprio ator, não de um tenant específico)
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


_ORG_INVITE_TTL_S = 60 * 60 * 24 * 7  # 7 dias
_ORG_UPDATABLE = ("name", "slug")


def _hash_invite_value(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def update_org(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    changes: dict[str, str],
) -> OrgMembershipOut:
    """Atualiza nome/slug da organização ativa respeitando ABAC e unicidade de slug."""
    unknown = set(changes) - set(_ORG_UPDATABLE)
    if unknown:
        raise ValueError(f"campos não atualizáveis: {sorted(unknown)}")
    authorize(
        actor, Action.UPDATE, Resource.ORGANIZATION, {"org_id": org_id}, fields=changes.keys()
    )

    set_name = "name" in changes
    set_slug = "slug" in changes
    clean_name = changes["name"].strip() if set_name else None
    clean_slug = _slugify(changes["slug"]) if set_slug else None

    try:
        row = (
            (
                await session.execute(
                    text(
                        """
                        UPDATE organizations
                           SET name = CASE WHEN :set_name THEN CAST(:name AS text) ELSE name END,
                               slug = CASE WHEN :set_slug THEN CAST(:slug AS citext) ELSE slug END,
                               updated_at = now()
                         WHERE id = :oid
                        RETURNING id, name, slug, created_at
                        """
                    ),
                    {
                        "oid": org_id,
                        "set_name": set_name,
                        "name": clean_name,
                        "set_slug": set_slug,
                        "slug": clean_slug,
                    },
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

    if row is None:
        raise NotFoundError("organization")

    await record_audit(
        session,
        entity_type="organization",
        entity_id=org_id,
        action="org.updated",
        actor_id=actor.id,
        org_id=org_id,
        metadata={"fields": sorted(changes)},
    )
    await session.commit()
    log.info("orgs.updated", org_id=str(org_id), actor_id=str(actor.id), fields=sorted(changes))
    return OrgMembershipOut(
        id=row["id"],
        name=row["name"],
        slug=str(row["slug"]),
        role=actor.org_role or OrgRole.OWNER,
        is_active_org=(actor.org_id == org_id),
        created_at=row["created_at"],
    )


async def delete_org(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
) -> None:
    """Exclui a organização ativa (somente owner). Cascateia memberships; sessões viram NULL."""
    authorize(actor, Action.DELETE, Resource.ORGANIZATION, {"org_id": org_id})
    res = cast(
        CursorResult[Any],
        await session.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id}),
    )
    if not res.rowcount:
        raise NotFoundError("organization")
    await record_audit(
        session,
        entity_type="organization",
        entity_id=org_id,
        action="org.deleted",
        actor_id=actor.id,
        org_id=None,
    )
    await session.commit()
    log.info("orgs.deleted", org_id=str(org_id), actor_id=str(actor.id))


async def invite_org_member(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    email: str,
    role: OrgRole,
) -> None:
    """Emite convite por e-mail sem vazar existência ou PII de terceiros."""
    authorize(actor, Action.CREATE, Resource.MEMBERSHIP, {"org_id": org_id})
    if role == OrgRole.OWNER and actor.org_role != OrgRole.OWNER:
        raise PermissionDenied(Action.CREATE, Resource.MEMBERSHIP, "only owners can invite owners")

    org_row = (
        (
            await session.execute(
                text("SELECT name FROM organizations WHERE id = :oid"),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if org_row is None:
        raise NotFoundError("organization")

    members_count = (
        await session.execute(
            text("SELECT COUNT(*)::int FROM memberships WHERE org_id = :oid"),
            {"oid": org_id},
        )
    ).scalar_one()
    await enforce_quota(session, org_id, "max_members", int(members_count or 0))

    email_norm = email.strip().lower()
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_invite_value(raw_token)
    email_hash = _hash_invite_value(email_norm)

    await auth_tokens.put(
        f"org_invite:{token_hash}",
        "org_invite",
        {
            "org_id": str(org_id),
            "role": role.value,
            "invited_by": str(actor.id),
        },
        ttl_s=_ORG_INVITE_TTL_S,
        secret_hash=email_hash,
    )

    accept_url = f"{settings.web_origin.rstrip('/')}/accept-invite?token={raw_token}"
    tracer = trace.get_tracer("app.api")
    with tracer.start_as_current_span("orgs.invite.send"):
        job_payload = inject_trace_context(
            {
                "to": email_norm,
                "subject": f"Convite para {org_row['name']} — {settings.app_name}",
                "text": (
                    f"Você foi convidado para participar da organização {org_row['name']} "
                    f"como {role.value}.\n\n"
                    f"Acesse o link abaixo com este mesmo e-mail para aceitar (válido por 7 dias):\n"
                    f"{accept_url}\n"
                ),
            }
        )
        recipient_key = blind_index(email_norm, purpose="org-invite")[:16]
        await defer_job(
            send_email,
            rate_limit_kind="email.send",
            rate_limit_key=f"org_invite:{org_id}:{recipient_key}",
            rate_limit_limit=5,
            rate_limit_window_s=3600,
            **job_payload,
        )

    await record_audit(
        session,
        entity_type="organization",
        entity_id=org_id,
        action="org.invite_sent",
        actor_id=actor.id,
        org_id=org_id,
        metadata={"role": role.value},
    )
    await session.commit()
    log.info("orgs.invite_sent", org_id=str(org_id), actor_id=str(actor.id), role=role.value)


async def accept_org_invite(
    session: AsyncSession,
    *,
    user_id: UUID,
    user_email: str,
    session_id: UUID,
    token: str,
) -> OrgMembershipOut:
    """Consome convite vinculado ao e-mail autenticado e cria a membership."""
    token_hash = _hash_invite_value(token.strip())
    email_hash = _hash_invite_value(user_email.strip().lower())
    data = await auth_tokens.pop_if_secret_match(
        f"org_invite:{token_hash}",
        "org_invite",
        email_hash,
        max_attempts=5,
    )
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid or expired invite",
        )

    raw_org_id = data.get("org_id")
    raw_role = data.get("role")
    if not isinstance(raw_org_id, str) or not isinstance(raw_role, str):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid invite")

    org_id = UUID(raw_org_id)
    role = OrgRole(raw_role)

    org_row = (
        (
            await session.execute(
                text("SELECT id, name, slug, created_at FROM organizations WHERE id = :oid"),
                {"oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if org_row is None:
        raise NotFoundError("organization")

    try:
        await session.execute(
            text(
                """
                INSERT INTO memberships (org_id, user_id, role)
                VALUES (:oid, :uid, :role)
                """
            ),
            {"oid": org_id, "uid": user_id, "role": role.value},
        )
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="user is already a member",
        ) from None

    await session.execute(
        text("UPDATE sessions SET active_org_id = :oid WHERE id = :sid AND user_id = :uid"),
        {"oid": org_id, "sid": session_id, "uid": user_id},
    )
    await record_audit(
        session,
        entity_type="membership",
        entity_id=user_id,
        action="membership.invite_accepted",
        actor_id=user_id,
        org_id=org_id,
        metadata={"role": role.value},
    )
    await publish_event(
        session,
        event_type="org.member_changed",
        org_id=org_id,
        user_id=user_id,
        entity_id=user_id,
    )
    await session.commit()
    log.info("orgs.invite_accepted", org_id=str(org_id), user_id=str(user_id), role=role.value)
    return OrgMembershipOut(
        id=org_row["id"],
        name=org_row["name"],
        slug=str(org_row["slug"]),
        role=role,
        is_active_org=True,
        created_at=org_row["created_at"],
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
    # Bloqueia acesso cross-org antes de revelar existência do alvo (403 vs 404).
    authorize(actor, Action.READ, Resource.ORGANIZATION, {"org_id": org_id})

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

    authorize(
        actor,
        Action.UPDATE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_user_id, "role": current["role"]},
        fields=["role"],
    )
    if new_role == OrgRole.OWNER and actor.org_role != OrgRole.OWNER:
        raise PermissionDenied(
            Action.UPDATE, Resource.MEMBERSHIP, "only owners can assign owner role"
        )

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
    await publish_event(
        session,
        event_type="org.member_changed",
        org_id=org_id,
        user_id=member_user_id,
        entity_id=member_user_id,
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
    authorize(actor, Action.READ, Resource.ORGANIZATION, {"org_id": org_id})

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

    authorize(
        actor,
        Action.DELETE,
        Resource.MEMBERSHIP,
        {"org_id": org_id, "user_id": member_user_id, "role": current["role"]},
    )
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
        await publish_event(
            session,
            event_type="org.member_changed",
            org_id=org_id,
            user_id=member_user_id,
            entity_id=member_user_id,
        )
    await session.commit()
    log.info("orgs.member_removed", org_id=str(org_id), target_user_id=str(member_user_id))
