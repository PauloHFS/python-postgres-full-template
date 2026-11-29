"""Endpoints multi-tenant de organizações e membros."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, EmailStr, Field

from app.api.deps import DB, CurrentActor, CurrentSession
from app.api.schemas import OkOut
from app.core.ratelimit import rate_limit
from app.permissions import OrgRole
from app.services import orgs as orgs_service
from app.services.orgs import MemberOut, OrgMembershipOut

router = APIRouter()


class OrgCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=60, pattern=r"^[a-z0-9-]+$")


class MemberAddIn(BaseModel):
    email: EmailStr
    role: OrgRole = OrgRole.MEMBER


class MemberRoleUpdateIn(BaseModel):
    role: OrgRole


@router.get("", response_model=list[OrgMembershipOut])
async def list_orgs(
    ctx: CurrentSession, actor: CurrentActor, session: DB
) -> list[OrgMembershipOut]:
    return await orgs_service.list_my_orgs(session, actor, ctx.active_org_id)


@router.post(
    "",
    response_model=OrgMembershipOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("orgs.create", limit=10, window_s=3600))],
)
async def create_org(
    payload: OrgCreateIn, ctx: CurrentSession, actor: CurrentActor, session: DB
) -> OrgMembershipOut:
    return await orgs_service.create_org(
        session,
        actor,
        session_id=ctx.session_id,
        name=payload.name,
        slug=payload.slug,
    )


@router.post("/{org_id}/switch", response_model=OkOut)
async def switch_org(org_id: UUID, ctx: CurrentSession, actor: CurrentActor, session: DB) -> OkOut:
    await orgs_service.switch_active_org(session, actor, session_id=ctx.session_id, org_id=org_id)
    return OkOut(ok=True)


@router.get("/{org_id}/members", response_model=list[MemberOut])
async def list_members(org_id: UUID, actor: CurrentActor, session: DB) -> list[MemberOut]:
    return await orgs_service.list_org_members(session, actor, org_id)


@router.post(
    "/{org_id}/members",
    response_model=MemberOut,
    status_code=status.HTTP_201_CREATED,
    # Limita sondagem de e-mails cadastrados (404 vs 201/409).
    dependencies=[Depends(rate_limit("orgs.member.add", limit=10, window_s=60))],
)
async def add_member(
    org_id: UUID, payload: MemberAddIn, actor: CurrentActor, session: DB
) -> MemberOut:
    return await orgs_service.add_org_member(
        session, actor, org_id=org_id, email=payload.email, role=payload.role
    )


@router.patch("/{org_id}/members/{member_user_id}", response_model=MemberOut)
async def update_member_role(
    org_id: UUID,
    member_user_id: UUID,
    payload: MemberRoleUpdateIn,
    actor: CurrentActor,
    session: DB,
) -> MemberOut:
    return await orgs_service.update_org_member_role(
        session,
        actor,
        org_id=org_id,
        member_user_id=member_user_id,
        new_role=payload.role,
    )


@router.delete("/{org_id}/members/{member_user_id}", status_code=204, response_model=None)
async def remove_member(
    org_id: UUID, member_user_id: UUID, actor: CurrentActor, session: DB
) -> None:
    await orgs_service.remove_org_member(
        session, actor, org_id=org_id, member_user_id=member_user_id
    )
