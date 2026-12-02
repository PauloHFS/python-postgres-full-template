"""Auth endpoints — rotas finas que validam entrada e delegam aos serviços."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from opentelemetry import trace
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError

from app.api.deps import (
    DB,
    CurrentSession,
    CurrentUser,
    fetch_user_password_hash,
)
from app.api.schemas import OkOut, Password, UserOut
from app.core import auth_tokens
from app.core import totp as totp_mod
from app.core.config import settings
from app.core.logging import get_logger
from app.core.observability import inject_trace_context
from app.core.ratelimit import enforce_account_limit, rate_limit
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    clear_session_cookie,
    hash_password_async,
    hash_session_token,
    set_session_cookie,
    verify_password_async,
)
from app.jobs.app import defer_job
from app.jobs.tasks.email import send_email
from app.services import auth as auth_service
from app.services.auth import (
    email_fingerprint as _email_fingerprint,
)
from app.services.auth import (
    email_otp_cache_key as _email_otp_cache_key,
)
from app.services.auth import (
    hash_reset_token as _hash_reset_token,
)
from app.services.auth import (
    validate_nist_password,
)
from app.services.orgs import create_personal_org, first_org_for_user

router = APIRouter()
log = get_logger("auth")

_EMAIL_VERIFY_TTL_S = 60 * 60 * 24  # 24 horas
_PASSWORD_RESET_TTL_S = 1800  # 30 minutos
_EMAIL_OTP_TTL_S = 600  # 10 minutos
_EMAIL_OTP_MAX_ATTEMPTS = 5


class RegisterIn(BaseModel):
    email: EmailStr
    password: Password
    full_name: str | None = Field(default=None, max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: Password


class PasswordChangeIn(BaseModel):
    current_password: Password | None = None
    new_password: Password


class ReauthIn(BaseModel):
    current_password: Password


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=16, max_length=256)
    new_password: Password


class EmailOtpRequestIn(BaseModel):
    email: EmailStr


class EmailOtpVerifyIn(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


class EmailVerifyIn(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class SessionItemOut(BaseModel):
    id: UUID
    user_agent: str | None
    ip: str | None
    created_at: datetime
    last_seen: datetime
    expires_at: datetime
    is_current: bool


class RevokeSessionsOut(BaseModel):
    revoked: int


class LoginOut(BaseModel):
    """Resposta de login: ou UserOut (login OK) ou challenge de 2FA pendente."""

    requires_2fa: bool = False
    pending_token: str | None = None
    methods: list[str] = []

    user: UserOut | None = None


async def _issue_email_verification(*, email: str, user_id: str) -> None:
    """Gera token de confirmação de e-mail e enfileira o envio."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    await auth_tokens.put(
        f"email_verify:{token_hash}",
        "email_verify",
        {"user_id": user_id},
        ttl_s=_EMAIL_VERIFY_TTL_S,
    )
    verify_url = f"{settings.web_origin.rstrip('/')}/verify-email?token={raw_token}"
    tracer = trace.get_tracer("app.api")
    with tracer.start_as_current_span("auth.email.verify.send"):
        job_payload = inject_trace_context(
            {
                "to": email,
                "subject": f"Confirme seu e-mail — {settings.app_name}",
                "text": (
                    f"Bem-vindo ao {settings.app_name}.\n\n"
                    f"Confirme seu endereço de e-mail acessando o link abaixo (válido por 24 horas):\n"
                    f"{verify_url}\n"
                ),
            }
        )
        await defer_job(
            send_email,
            rate_limit_kind="email.send",
            rate_limit_key=f"email_verify:{user_id}",
            rate_limit_limit=5,
            rate_limit_window_s=3600,
            **job_payload,
        )


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("auth.register", limit=10, window_s=60))],
)
async def register(payload: RegisterIn, session: DB) -> UserOut:
    await enforce_account_limit("register", payload.email, limit=3, window_s=3600)
    validate_nist_password(payload.password, payload.email)
    ph = await hash_password_async(payload.password)
    try:
        row, pii_row = await auth_service.insert_user_with_pii(
            session,
            email=payload.email,
            password_hash=ph,
            full_name=payload.full_name,
        )
        org_id = await create_personal_org(
            session,
            user_id=row["id"],
            email=str(pii_row["email"]),
            full_name=pii_row["full_name"],
        )
        await auth_service.record_audit(
            session,
            entity_type="user",
            entity_id=row["id"],
            action="user.registered",
            actor_id=row["id"],
            org_id=org_id,
        )
        await session.commit()
    except IntegrityError:
        raise HTTPException(status_code=409, detail="email already registered") from None
    try:
        await _issue_email_verification(email=str(pii_row["email"]), user_id=str(row["id"]))
    except Exception:  # noqa: BLE001 — conta já foi criada; falha no enqueue não deve gerar 500/409 no retry
        log.exception(
            "auth.register.verification_email_failed",
            user_id=str(row["id"]),
            email_fp=_email_fingerprint(payload.email),
        )
    log.info(
        "auth.register",
        outcome="success",
        email_fp=_email_fingerprint(payload.email),
        user_id=str(row["id"]),
    )
    return UserOut(
        id=row["id"],
        email=pii_row["email"],
        full_name=pii_row["full_name"],
        is_active=row["is_active"],
        is_superuser=row["is_superuser"],
        email_verified_at=row["email_verified_at"],
        active_org_id=org_id,
    )


@router.post(
    "/login",
    response_model=LoginOut,
    response_model_exclude_unset=True,
    dependencies=[Depends(rate_limit("auth.login", limit=5, window_s=60))],
)
async def login(payload: LoginIn, request: Request, response: Response, session: DB) -> LoginOut:
    await enforce_account_limit("login", payload.email, limit=10, window_s=300)
    row = await auth_service.find_active_user_by_email(session, payload.email)

    email_fp = _email_fingerprint(payload.email)
    if not row:
        # Mesmo custo do caminho com usuário: não revela existência da conta.
        await verify_password_async(payload.password, DUMMY_PASSWORD_HASH)
        log.warning("auth.login", outcome="failure", reason="unknown_email", email_fp=email_fp)
        raise HTTPException(status_code=401, detail="invalid credentials")
    if not row["password_hash"]:
        await verify_password_async(payload.password, DUMMY_PASSWORD_HASH)
        log.warning("auth.login", outcome="failure", reason="no_password", email_fp=email_fp)
        raise HTTPException(status_code=401, detail="invalid credentials")
    if not await verify_password_async(payload.password, row["password_hash"]):
        log.warning("auth.login", outcome="failure", reason="invalid_password", email_fp=email_fp)
        raise HTTPException(status_code=401, detail="invalid credentials")
    if not row["is_active"]:
        log.warning(
            "auth.login",
            outcome="failure",
            reason="inactive",
            email_fp=email_fp,
            user_id=str(row["id"]),
        )
        raise HTTPException(status_code=403, detail="user inactive")
    if settings.require_email_verification and row["email_verified_at"] is None:
        log.warning(
            "auth.login",
            outcome="failure",
            reason="email_unverified",
            email_fp=email_fp,
            user_id=str(row["id"]),
        )
        raise HTTPException(status_code=403, detail="email not verified")

    methods = await auth_service.detect_twofa_methods(
        session,
        user_id=row["id"],
        totp_enabled=bool(row["totp_enabled"]),
    )
    log.info(
        "auth.login",
        outcome="success",
        email_fp=email_fp,
        user_id=str(row["id"]),
        requires_2fa=bool(methods),
    )

    if methods:
        token = await totp_mod.store_pending(
            str(row["id"]),
            ip=request.client.host if request.client else None,
            ua=request.headers.get("user-agent"),
        )
        return LoginOut(
            requires_2fa=True,
            pending_token=token,
            methods=methods,
            user=None,
        )

    active_org_id = await first_org_for_user(session, row["id"])
    token = await auth_service.create_session(
        session,
        user_id=row["id"],
        active_org_id=active_org_id,
        user_agent=request.headers.get("user-agent"),
        ip=request.client.host if request.client else None,
    )
    await session.commit()

    set_session_cookie(response, token)
    return LoginOut(
        requires_2fa=False,
        user=UserOut(
            id=row["id"],
            email=row["email"],
            full_name=row["full_name"],
            is_active=row["is_active"],
            is_superuser=row["is_superuser"],
            email_verified_at=row["email_verified_at"],
            active_org_id=active_org_id,
        ),
    )


@router.post("/logout", status_code=204, response_model=None)
async def logout(request: Request, response: Response, session: DB) -> None:
    token = request.cookies.get(settings.effective_session_cookie_name)
    if token:
        await auth_service.delete_session_by_token_hash(session, hash_session_token(token))
    log.info("auth.logout", outcome="success" if token else "no_session")
    clear_session_cookie(response)


@router.get("/me", response_model=UserOut)
async def me(ctx: CurrentSession) -> UserOut:
    return UserOut.model_validate(ctx.user).model_copy(update={"active_org_id": ctx.active_org_id})


@router.post(
    "/email/verify",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.email.verify", limit=10, window_s=60))],
)
async def verify_email(payload: EmailVerifyIn, session: DB) -> OkOut:
    """Consome token de confirmação de e-mail e marca `email_verified_at`."""
    token_hash = hashlib.sha256(payload.token.strip().encode("utf-8")).hexdigest()
    data = await auth_tokens.pop(f"email_verify:{token_hash}", "email_verify")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="invalid or expired verification token")
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=400, detail="invalid or expired verification token")

    if not await auth_service.mark_email_verified(session, UUID(user_id)):
        raise HTTPException(status_code=400, detail="invalid or expired verification token")
    log.info("auth.email.verified", user_id=user_id)
    return OkOut(ok=True)


@router.post(
    "/email/resend-verification",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.email.resend", limit=5, window_s=60))],
)
async def resend_verification(ctx: CurrentSession) -> OkOut:
    """Reenvia link de confirmação para o usuário autenticado se ainda não verificado."""
    await enforce_account_limit("email.resend", ctx.user.email, limit=3, window_s=3600)
    if ctx.user.email_verified_at is not None:
        return OkOut(ok=True)
    await _issue_email_verification(email=ctx.user.email, user_id=str(ctx.user.id))
    log.info("auth.email.verification_resent", user_id=str(ctx.user.id))
    return OkOut(ok=True)


@router.get("/sessions", response_model=list[SessionItemOut])
async def list_sessions(ctx: CurrentSession, session: DB) -> list[SessionItemOut]:
    """Lista sessões ativas do usuário autenticado."""
    rows = await auth_service.list_active_sessions(session, ctx.user.id)
    return [
        SessionItemOut(
            id=r["id"],
            user_agent=r["user_agent"],
            ip=r["ip"],
            created_at=r["created_at"],
            last_seen=r["last_seen"],
            expires_at=r["expires_at"],
            is_current=(r["id"] == ctx.session_id),
        )
        for r in rows
    ]


@router.delete("/sessions/{session_id}", status_code=204, response_model=None)
async def revoke_session(session_id: UUID, ctx: CurrentSession, session: DB) -> None:
    """Revoga uma sessão específica do usuário autenticado."""
    if not await auth_service.revoke_session_by_id(
        session, session_id=session_id, user_id=ctx.user.id
    ):
        raise HTTPException(status_code=404, detail="session not found")
    log.info("auth.session.revoked", user_id=str(ctx.user.id), session_id=str(session_id))


@router.post("/sessions/revoke-others", response_model=RevokeSessionsOut)
async def revoke_other_sessions(ctx: CurrentSession, session: DB) -> RevokeSessionsOut:
    """Encerra todas as outras sessões do usuário preservando a atual."""
    revoked = await auth_service.revoke_other_sessions(
        session, user_id=ctx.user.id, current_session_id=ctx.session_id
    )
    log.info("auth.sessions.revoked_others", user_id=str(ctx.user.id), revoked=revoked)
    return RevokeSessionsOut(revoked=revoked)


@router.post(
    "/reauth",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.reauth", limit=5, window_s=60))],
)
async def reauth(payload: ReauthIn, ctx: CurrentSession, session: DB) -> OkOut:
    """Reautentica a sessão atual para operações sensíveis (step-up auth)."""
    password_hash = ctx.user.password_hash or await fetch_user_password_hash(session, ctx.user.id)
    if not password_hash or not await verify_password_async(
        payload.current_password, password_hash
    ):
        log.warning("auth.reauth", outcome="failure", user_id=str(ctx.user.id))
        raise HTTPException(status_code=401, detail="invalid current password")
    await auth_service.mark_reauth(session, ctx.session_id)
    log.info("auth.reauth", outcome="success", user_id=str(ctx.user.id))
    return OkOut(ok=True)


@router.post(
    "/password/change",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.password.change", limit=5, window_s=60))],
)
async def change_password(
    payload: PasswordChangeIn, request: Request, user: CurrentUser, session: DB
) -> OkOut:
    password_hash = user.password_hash or await fetch_user_password_hash(session, user.id)
    if password_hash is not None and (
        not payload.current_password
        or not await verify_password_async(payload.current_password, password_hash)
    ):
        log.warning("auth.password.change", outcome="failure", user_id=str(user.id))
        raise HTTPException(status_code=401, detail="invalid current password")
    validate_nist_password(payload.new_password, user.email)
    new_hash = await hash_password_async(payload.new_password)
    current_token = request.cookies.get(settings.effective_session_cookie_name)
    await auth_service.update_password_and_revoke_sessions(
        session,
        user_id=user.id,
        new_password_hash=new_hash,
        audit_action="user.password_changed",
        preserve_token_hash=hash_session_token(current_token) if current_token else None,
    )
    log.info("auth.password.change", outcome="success", user_id=str(user.id))
    return OkOut(ok=True)


@router.post(
    "/password/forgot",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.password.forgot", limit=5, window_s=60))],
)
async def forgot_password(payload: ForgotPasswordIn, session: DB) -> OkOut:
    await enforce_account_limit("password.forgot", payload.email, limit=3, window_s=3600)
    row = await auth_service.find_active_user_by_email(session, payload.email)
    email_fp = _email_fingerprint(payload.email)
    if not row or not row["is_active"]:
        log.info("auth.password.forgot", outcome="noop", email_fp=email_fp)
        return OkOut(ok=True)

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_reset_token(raw_token)
    await auth_tokens.put(
        f"pwd_reset:{token_hash}",
        "pwd_reset",
        {"user_id": str(row["id"])},
        ttl_s=_PASSWORD_RESET_TTL_S,
    )
    reset_url = f"{settings.web_origin.rstrip('/')}/reset-password?token={raw_token}"
    tracer = trace.get_tracer("app.api")
    with tracer.start_as_current_span("auth.password.forgot.email"):
        job_payload = inject_trace_context(
            {
                "to": str(row["email"]),
                "subject": f"Redefinição de senha — {settings.app_name}",
                "text": (
                    "Recebemos um pedido para redefinir sua senha.\n\n"
                    f"Use o link abaixo (válido por 30 minutos):\n{reset_url}\n\n"
                    "Se você não solicitou esta alteração, ignore este e-mail."
                ),
            }
        )
        await defer_job(
            send_email,
            rate_limit_kind="email.send",
            rate_limit_key=f"pwd_reset:{row['id']}",
            rate_limit_limit=5,
            rate_limit_window_s=3600,
            **job_payload,
        )
    log.info(
        "auth.password.forgot",
        outcome="queued",
        email_fp=email_fp,
        user_id=str(row["id"]),
    )
    return OkOut(ok=True)


@router.post(
    "/password/reset",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.password.reset", limit=5, window_s=60))],
)
async def reset_password(payload: ResetPasswordIn, session: DB) -> OkOut:
    token_hash = _hash_reset_token(payload.token.strip())
    key = f"pwd_reset:{token_hash}"
    cached = await auth_tokens.peek(key, "pwd_reset")
    if not isinstance(cached, dict):
        log.warning("auth.password.reset", outcome="failure", reason="invalid_or_expired_token")
        raise HTTPException(status_code=400, detail="invalid or expired token")
    raw_uid = cached.get("user_id")
    if not isinstance(raw_uid, str) or not raw_uid:
        log.warning("auth.password.reset", outcome="failure", reason="invalid_or_expired_token")
        raise HTTPException(status_code=400, detail="invalid or expired token")

    user_email = await auth_service.find_active_user_email_by_id(session, raw_uid)
    if user_email is None:
        raise HTTPException(status_code=400, detail="invalid or expired token")
    # Valida a senha antes de consumir o token para não queimar o link em erro 422.
    validate_nist_password(payload.new_password, user_email)
    consumed = await auth_tokens.pop(key, "pwd_reset")
    if not isinstance(consumed, dict):
        log.warning("auth.password.reset", outcome="failure", reason="already_consumed")
        raise HTTPException(status_code=400, detail="invalid or expired token")

    new_hash = await hash_password_async(payload.new_password)
    await auth_service.update_password_and_revoke_sessions(
        session,
        user_id=UUID(raw_uid),
        new_password_hash=new_hash,
        audit_action="user.password_reset",
    )
    log.info("auth.password.reset", outcome="success", user_id=raw_uid)
    return OkOut(ok=True)


@router.post(
    "/otp/email/request",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.otp.email.request", limit=5, window_s=60))],
)
async def request_email_otp(payload: EmailOtpRequestIn, session: DB) -> OkOut:
    """Envia um código de 6 dígitos de uso único (OTP) por e-mail para login sem senha."""
    await enforce_account_limit("otp.email.request", payload.email, limit=5, window_s=900)
    row = await auth_service.find_active_user_by_email(session, payload.email)
    email_fp = _email_fingerprint(payload.email)
    if not row or not row["is_active"]:
        log.info("auth.otp.email.request", outcome="noop", email_fp=email_fp)
        return OkOut(ok=True)

    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
    await auth_tokens.put(
        _email_otp_cache_key(str(row["email"])),
        "email_otp",
        {"user_id": str(row["id"])},
        ttl_s=_EMAIL_OTP_TTL_S,
        secret_hash=code_hash,
    )

    tracer = trace.get_tracer("app.api")
    with tracer.start_as_current_span("auth.otp.email.send"):
        job_payload = inject_trace_context(
            {
                "to": str(row["email"]),
                "subject": f"Seu código de acesso — {settings.app_name}",
                "text": (
                    f"Seu código de acesso único para entrar em {settings.app_name} é:\n\n"
                    f"    {code}\n\n"
                    "Este código expira em 10 minutos e vale para um único uso.\n"
                    "Se você não solicitou este código, ignore este e-mail."
                ),
            }
        )
        await defer_job(
            send_email,
            rate_limit_kind="email.send",
            rate_limit_key=f"email_otp:{row['id']}",
            rate_limit_limit=6,
            rate_limit_window_s=900,
            **job_payload,
        )
    log.info(
        "auth.otp.email.request",
        outcome="queued",
        email_fp=email_fp,
        user_id=str(row["id"]),
    )
    return OkOut(ok=True)


@router.post(
    "/otp/email/verify",
    response_model=LoginOut,
    response_model_exclude_unset=True,
    dependencies=[Depends(rate_limit("auth.otp.email.verify", limit=10, window_s=60))],
)
async def verify_email_otp(
    payload: EmailOtpVerifyIn, request: Request, response: Response, session: DB
) -> LoginOut:
    """Valida o código OTP de 6 dígitos enviado por e-mail (respeita 2FA se ativo)."""
    await enforce_account_limit("otp.email.verify", payload.email, limit=10, window_s=300)
    email_fp = _email_fingerprint(payload.email)
    key = _email_otp_cache_key(payload.email)
    given_hash = hashlib.sha256(payload.code.strip().encode("utf-8")).hexdigest()

    matched = await auth_tokens.pop_if_secret_match(
        key,
        "email_otp",
        given_hash,
        max_attempts=_EMAIL_OTP_MAX_ATTEMPTS,
    )
    if not isinstance(matched, dict):
        attempts = await auth_tokens.bump_attempts(
            key,
            "email_otp",
            max_attempts=_EMAIL_OTP_MAX_ATTEMPTS,
        )
        if attempts is None:
            log.warning(
                "auth.otp.email.verify", outcome="failure", reason="not_found", email_fp=email_fp
            )
        else:
            log.warning(
                "auth.otp.email.verify",
                outcome="failure",
                reason="mismatch",
                attempts=attempts,
                email_fp=email_fp,
            )
        raise HTTPException(status_code=401, detail="invalid or expired code")

    user_id = str(matched.get("user_id", ""))
    row = await auth_service.find_active_user_by_id(session, user_id)
    if not row or not row["is_active"]:
        raise HTTPException(status_code=403, detail="user inactive")

    email_verified_at = row["email_verified_at"]
    if email_verified_at is None:
        email_verified_at = await auth_service.mark_email_verified_returning(session, row["id"])

    methods = await auth_service.detect_twofa_methods(
        session,
        user_id=row["id"],
        totp_enabled=bool(row["totp_enabled"]),
        bypass_2fa=settings.email_otp_bypasses_2fa,
    )
    log.info(
        "auth.otp.email.verify",
        outcome="success",
        email_fp=email_fp,
        user_id=str(row["id"]),
        requires_2fa=bool(methods),
    )

    if methods:
        if row["email_verified_at"] is None:
            await session.commit()
        pending = await totp_mod.store_pending(
            str(row["id"]),
            ip=request.client.host if request.client else None,
            ua=request.headers.get("user-agent"),
        )
        return LoginOut(
            requires_2fa=True,
            pending_token=pending,
            methods=methods,
            user=None,
        )

    active_org_id = await first_org_for_user(session, row["id"])
    token = await auth_service.create_session(
        session,
        user_id=row["id"],
        active_org_id=active_org_id,
        user_agent=request.headers.get("user-agent"),
        ip=request.client.host if request.client else None,
    )
    await session.commit()

    set_session_cookie(response, token)
    return LoginOut(
        requires_2fa=False,
        user=UserOut(
            id=row["id"],
            email=row["email"],
            full_name=row["full_name"],
            is_active=row["is_active"],
            is_superuser=row["is_superuser"],
            email_verified_at=email_verified_at,
            active_org_id=active_org_id,
        ),
    )
