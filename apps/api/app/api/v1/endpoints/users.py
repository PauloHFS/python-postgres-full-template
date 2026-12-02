"""Users endpoints — rotas finas: validam entrada e delegam à camada de serviço.

Autorização NÃO vive aqui: está em `app/permissions` e é aplicada pelos serviços.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, EmailStr, Field

from app.api.deps import DB, CurrentActor, CurrentSession, verify_step_up
from app.api.schemas import PageOut, UserDataExportOut, UserOut, UserUpdateIn
from app.core.ratelimit import rate_limit
from app.core.security import clear_session_cookie
from app.services import outbound_email
from app.services import users as users_service

router = APIRouter()


class EnqueueEmailIn(BaseModel):
    to: EmailStr
    subject: str = Field(max_length=200)
    body: str = Field(max_length=100_000)


class EnqueueEmailOut(BaseModel):
    job_id: int  # id do job no Procrastinate
    status: str


@router.get("", response_model=PageOut[UserOut])
async def list_users(
    actor: CurrentActor,
    session: DB,
    # Teto de 100 evita varredura/payload descontrolado num endpoint autenticado.
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> PageOut[UserOut]:
    return await users_service.list_users(session, actor, limit=limit, offset=offset)


@router.get("/me", response_model=UserOut)
async def get_me(ctx: CurrentSession) -> UserOut:
    return UserOut.model_validate(ctx.user).model_copy(update={"active_org_id": ctx.active_org_id})


@router.get(
    "/me/export",
    response_model=UserDataExportOut,
    dependencies=[Depends(rate_limit("users.export", limit=5, window_s=3600))],
)
async def export_me(
    ctx: CurrentSession,
    actor: CurrentActor,
    session: DB,
) -> UserDataExportOut:
    """Exporta os dados pessoais do usuário autenticado (Art. 18, II e V da LGPD)."""
    return await users_service.export_user_data(session, actor, ctx.user.id)


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: UUID, payload: UserUpdateIn, actor: CurrentActor, session: DB
) -> UserOut:
    changes = payload.model_dump(exclude_unset=True)
    return await users_service.update_user(session, actor, user_id, changes)


@router.delete("/{user_id}", status_code=204, response_model=None)
async def delete_user(
    user_id: UUID,
    ctx: CurrentSession,
    actor: CurrentActor,
    session: DB,
    response: Response,
) -> None:
    if actor.id == user_id:
        await verify_step_up(ctx, session=session)
    await users_service.delete_user(session, actor, user_id)
    if actor.id == user_id:
        clear_session_cookie(response)


@router.post(
    "/enqueue-email",
    response_model=EnqueueEmailOut,
    status_code=202,
    dependencies=[Depends(rate_limit("users.enqueue_email", limit=5, window_s=60))],
)
async def enqueue_email(payload: EnqueueEmailIn, actor: CurrentActor) -> EnqueueEmailOut:
    """Enfileira um `email.send` na fila do Procrastinate (mesma task do worker/CLI)."""
    job_id = await outbound_email.enqueue_email(
        actor, to=payload.to, subject=payload.subject, body=payload.body
    )
    return EnqueueEmailOut(job_id=job_id, status="queued")
