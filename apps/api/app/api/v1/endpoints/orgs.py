"""Endpoints multi-tenant de organizações e membros."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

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


class OrgUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=60, pattern=r"^[a-z0-9-]+$")

    @model_validator(mode="after")
    def _non_empty(self) -> OrgUpdateIn:
        if self.name is None and self.slug is None:
            raise ValueError("at least one field must be provided")
        return self


class MemberInviteIn(BaseModel):
    email: EmailStr
    role: OrgRole = OrgRole.MEMBER


class OrgInviteAcceptIn(BaseModel):
    token: str = Field(min_length=16, max_length=256)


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


@router.post(
    "/invites/accept",
    response_model=OrgMembershipOut,
    dependencies=[Depends(rate_limit("orgs.invite.accept", limit=10, window_s=60))],
)
async def accept_invite(
    payload: OrgInviteAcceptIn, ctx: CurrentSession, session: DB
) -> OrgMembershipOut:
    return await orgs_service.accept_org_invite(
        session,
        user_id=ctx.user.id,
        user_email=ctx.user.email,
        session_id=ctx.session_id,
        token=payload.token,
    )


@router.patch("/{org_id}", response_model=OrgMembershipOut)
async def update_org(
    org_id: UUID, payload: OrgUpdateIn, actor: CurrentActor, session: DB
) -> OrgMembershipOut:
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    return await orgs_service.update_org(session, actor, org_id=org_id, changes=changes)


@router.delete("/{org_id}", status_code=204, response_model=None)
async def delete_org(org_id: UUID, actor: CurrentActor, session: DB) -> None:
    await orgs_service.delete_org(session, actor, org_id=org_id)


@router.post("/{org_id}/switch", response_model=OkOut)
async def switch_org(org_id: UUID, ctx: CurrentSession, actor: CurrentActor, session: DB) -> OkOut:
    await orgs_service.switch_active_org(session, actor, session_id=ctx.session_id, org_id=org_id)
    return OkOut(ok=True)


@router.get("/{org_id}/members", response_model=list[MemberOut])
async def list_members(org_id: UUID, actor: CurrentActor, session: DB) -> list[MemberOut]:
    return await orgs_service.list_org_members(session, actor, org_id)


@router.post(
    "/{org_id}/invites",
    response_model=OkOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("orgs.invite", limit=10, window_s=60))],
)
async def invite_member(
    org_id: UUID, payload: MemberInviteIn, actor: CurrentActor, session: DB
) -> OkOut:
    await orgs_service.invite_org_member(
        session, actor, org_id=org_id, email=payload.email, role=payload.role
    )
    return OkOut(ok=True)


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
