"""Endpoints OAuth 2.0 / OIDC (start, callback e gestão de identidades vinculadas)."""

from __future__ import annotations

from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse

from app.api.deps import DB, CurrentSession, verify_step_up
from app.core.config import settings
from app.core.logging import get_logger
from app.core.oauth import OAuthError
from app.core.ratelimit import rate_limit
from app.core.security import set_session_cookie
from app.services import oauth as oauth_service
from app.services.oauth import IdentityOut

router = APIRouter()
log = get_logger("oauth")


def _set_bind_cookie(response: Response, bind_token: str) -> None:
    response.set_cookie(
        key=settings.effective_oauth_bind_cookie_name,
        value=bind_token,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/v1/auth/oauth",
    )


def _clear_bind_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.effective_oauth_bind_cookie_name,
        path="/api/v1/auth/oauth",
    )


@router.get(
    "/oauth/{provider}/start",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
    response_model=None,
    dependencies=[Depends(rate_limit("oauth.start", limit=20, window_s=60))],
)
async def oauth_start(
    provider: str,
    next: str | None = Query(default=None, max_length=256),  # noqa: A002
) -> RedirectResponse:
    authorize_url, bind_token = await oauth_service.start_oauth_login(provider, next_path=next)
    resp = RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    _set_bind_cookie(resp, bind_token)
    return resp


@router.get(
    "/oauth/{provider}/callback",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
    response_model=None,
    dependencies=[Depends(rate_limit("oauth.callback", limit=20, window_s=60))],
)
async def oauth_callback(
    provider: str,
    request: Request,
    session: DB,
    *,
    code: str | None = Query(default=None, max_length=2048),
    state: str | None = Query(default=None, max_length=512),
    error: str | None = Query(default=None, max_length=120),
) -> RedirectResponse:
    base_web = settings.web_origin.rstrip("/")
    if error or not code or not state:
        err_code = error or "missing_params"
        resp = RedirectResponse(
            url=f"{base_web}/login?{urlencode({'oauth_error': err_code})}",
            status_code=status.HTTP_302_FOUND,
        )
        _clear_bind_cookie(resp)
        return resp

    bind_token = request.cookies.get(settings.effective_oauth_bind_cookie_name)
    try:
        result = await oauth_service.complete_oauth_callback(
            session,
            provider=provider,
            code=code,
            state=state,
            bind_token=bind_token,
            user_agent=request.headers.get("user-agent"),
            ip=request.client.host if request.client else None,
        )
    except OAuthError as exc:
        log.warning("oauth.callback.failed", provider=provider, code=exc.code)
        resp = RedirectResponse(
            url=f"{base_web}/login?{urlencode({'oauth_error': exc.code})}",
            status_code=status.HTTP_302_FOUND,
        )
        _clear_bind_cookie(resp)
        return resp

    if result.requires_2fa and result.pending_token:
        qs = urlencode(
            {
                "pending_2fa": result.pending_token,
                "methods": ",".join(result.methods),
            }
        )
        resp = RedirectResponse(
            url=f"{base_web}/login?{qs}",
            status_code=status.HTTP_302_FOUND,
        )
        _clear_bind_cookie(resp)
        return resp

    resp = RedirectResponse(
        url=f"{base_web}{result.next_path}",
        status_code=status.HTTP_302_FOUND,
    )
    if result.session_token:
        set_session_cookie(resp, result.session_token)
    _clear_bind_cookie(resp)
    return resp


@router.get("/identities", response_model=list[IdentityOut])
async def list_identities(ctx: CurrentSession, session: DB) -> list[IdentityOut]:
    return await oauth_service.list_user_identities(session, user_id=ctx.user.id)


@router.delete("/identities/{identity_id}", status_code=204, response_model=None)
async def unlink_identity(identity_id: UUID, ctx: CurrentSession, session: DB) -> None:
    await verify_step_up(ctx, session=session)
    await oauth_service.unlink_user_identity(
        session,
        user_id=ctx.user.id,
        identity_id=identity_id,
    )
