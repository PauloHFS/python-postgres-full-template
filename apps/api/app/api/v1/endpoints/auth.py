"""Auth: registro, login, logout, /me."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from opentelemetry import trace
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import CursorResult, text
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, CurrentSession, CurrentUser
from app.api.schemas import OkOut, Password, UserOut
from app.core import auth_tokens
from app.core import totp as totp_mod
from app.core.audit import record_audit
from app.core.config import settings
from app.core.logging import get_logger
from app.core.observability import inject_trace_context
from app.core.ratelimit import enforce_account_limit, rate_limit
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    clear_session_cookie,
    generate_session_token,
    hash_password_async,
    hash_session_token,
    session_expiry,
    set_session_cookie,
    verify_password_async,
)
from app.jobs.app import defer_job
from app.jobs.tasks.email import send_email
from app.services.orgs import create_personal_org, first_org_for_user

router = APIRouter()
log = get_logger("auth")


def _email_fingerprint(email: str) -> str:
    """sha256 curto do e-mail normalizado — nunca logamos o endereço cru."""
    normalized = email.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


_COMMON_WEAK_PASSWORDS = frozenset(
    {
        "12345678",
        "123456789",
        "1234567890",
        "87654321",
        "password",
        "password1",
        "password123",
        "qwerty123",
        "qwertyuiop",
        "11111111",
        "00000000",
        "iloveyou",
        "admin123",
        "welcome1",
        "letmein1",
        "monkey123",
        "dragon123",
        "sunshine1",
        "princess1",
        "football1",
        "baseball1",
        "abc12345",
        "abc123456",
        "senha123",
        "senha1234",
        "mudar123",
        "mudar@123",
        "brasil123",
    }
)


def validate_nist_password(password: str, email: str | None = None) -> None:
    """Valida regras NIST SP 800-63B / OWASP ASVS em criação/troca de senha.

    Bloqueia:
    - senhas na blocklist de vazamentos comuns;
    - senhas formadas apenas por 1 único caractere repetido (ex.: 'aaaaaaaa');
    - sequências numéricas triviais;
    - senha igual ao endereço de e-mail ou à parte local do e-mail.
    """
    low = password.strip().lower()
    if low in _COMMON_WEAK_PASSWORDS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Esta senha é muito comum e insegura. Escolha uma senha mais forte.",
        )
    if len(set(low)) <= 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A senha não pode conter apenas caracteres repetidos.",
        )
    if email:
        email_norm = email.strip().lower()
        local_part = email_norm.split("@", 1)[0]
        if low == email_norm or (len(local_part) >= 4 and low == local_part):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="A senha não pode ser igual ao seu e-mail.",
            )


class RegisterIn(BaseModel):
    email: EmailStr
    password: Password
    full_name: str | None = Field(default=None, max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: Password


class PasswordChangeIn(BaseModel):
    current_password: Password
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


_EMAIL_VERIFY_TTL_S = 60 * 60 * 24  # 24 horas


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
        row = (
            (
                await session.execute(
                    text(
                        """
                    INSERT INTO users DEFAULT VALUES
                    RETURNING id, is_active, is_superuser, email_verified_at
                    """
                    )
                )
            )
            .mappings()
            .first()
        )
        if not row:
            raise HTTPException(400, "could not create user")
        pii_row = (
            (
                await session.execute(
                    text(
                        """
                    INSERT INTO user_pii (user_id, email, password_hash, full_name)
                    VALUES (:uid, :email, :ph, :name)
                    RETURNING email, full_name
                    """
                    ),
                    {
                        "uid": row["id"],
                        "email": payload.email,
                        "ph": ph,
                        "name": payload.full_name,
                    },
                )
            )
            .mappings()
            .first()
        )
        if not pii_row:
            raise HTTPException(400, "could not create user")
        org_id = await create_personal_org(
            session,
            user_id=row["id"],
            email=str(pii_row["email"]),
            full_name=pii_row["full_name"],
        )
        await record_audit(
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
    await _issue_email_verification(email=str(pii_row["email"]), user_id=str(row["id"]))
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
    row = (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, p.password_hash, p.full_name, u.is_superuser, "
                    "u.is_active, u.totp_enabled, u.email_verified_at "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE p.email = :e AND u.status = 'active'"
                ),
                {"e": payload.email},
            )
        )
        .mappings()
        .first()
    )

    email_fp = _email_fingerprint(payload.email)
    if not row:
        # Mesmo custo do caminho com usuário: não revela existência da conta.
        await verify_password_async(payload.password, DUMMY_PASSWORD_HASH)
        log.warning("auth.login", outcome="failure", reason="unknown_email", email_fp=email_fp)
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

    # Detecta métodos 2FA habilitados
    methods: list[str] = []
    if row["totp_enabled"]:
        methods.append("totp")
    pk = await session.execute(
        text("SELECT 1 FROM user_passkeys WHERE user_id = :uid LIMIT 1"),
        {"uid": row["id"]},
    )
    if pk.scalar_one_or_none():
        methods.append("passkey")

    log.info(
        "auth.login",
        outcome="success",
        email_fp=email_fp,
        user_id=str(row["id"]),
        requires_2fa=bool(methods),
    )

    if methods:
        # Não emite cookie ainda — guarda pending e pede verificação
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

    # Sem 2FA → emite cookie direto
    active_org_id = await first_org_for_user(session, row["id"])
    token = generate_session_token()
    await session.execute(
        text(
            """
            INSERT INTO sessions (user_id, active_org_id, token_hash, user_agent, ip, expires_at)
            VALUES (:uid, :oid, :th, :ua, :ip, :exp)
            """
        ),
        {
            "uid": row["id"],
            "oid": active_org_id,
            "th": hash_session_token(token),
            "ua": request.headers.get("user-agent"),
            "ip": request.client.host if request.client else None,
            "exp": session_expiry(),
        },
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
        await session.execute(
            text("DELETE FROM sessions WHERE token_hash = :th"),
            {"th": hash_session_token(token)},
        )
        await session.commit()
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

    res = cast(
        CursorResult[object],
        await session.execute(
            text(
                "UPDATE users SET email_verified_at = COALESCE(email_verified_at, now()) "
                "WHERE id = :uid AND status = 'active'"
            ),
            {"uid": user_id},
        ),
    )
    if not res.rowcount:
        raise HTTPException(status_code=400, detail="invalid or expired verification token")
    await record_audit(
        session,
        entity_type="user",
        entity_id=UUID(user_id),
        action="user.email_verified",
        actor_id=UUID(user_id),
    )
    await session.commit()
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
    rows = (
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
                {"uid": ctx.user.id},
            )
        )
        .mappings()
        .all()
    )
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
    res = cast(
        CursorResult[object],
        await session.execute(
            text("DELETE FROM sessions WHERE id = :sid AND user_id = :uid"),
            {"sid": session_id, "uid": ctx.user.id},
        ),
    )
    await session.commit()
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="session not found")
    log.info("auth.session.revoked", user_id=str(ctx.user.id), session_id=str(session_id))


@router.post("/sessions/revoke-others", response_model=RevokeSessionsOut)
async def revoke_other_sessions(ctx: CurrentSession, session: DB) -> RevokeSessionsOut:
    """Encerra todas as outras sessões do usuário preservando a atual."""
    res = cast(
        CursorResult[object],
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid AND id != :sid"),
            {"uid": ctx.user.id, "sid": ctx.session_id},
        ),
    )
    await session.commit()
    revoked = int(res.rowcount or 0)
    log.info("auth.sessions.revoked_others", user_id=str(ctx.user.id), revoked=revoked)
    return RevokeSessionsOut(revoked=revoked)


_PASSWORD_RESET_TTL_S = 1800  # 30 minutos


def _hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@router.post(
    "/reauth",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.reauth", limit=5, window_s=60))],
)
async def reauth(payload: ReauthIn, ctx: CurrentSession, session: DB) -> OkOut:
    """Reautentica a sessão atual para operações sensíveis (step-up auth)."""
    if not await verify_password_async(payload.current_password, ctx.user.password_hash):
        log.warning("auth.reauth", outcome="failure", user_id=str(ctx.user.id))
        raise HTTPException(status_code=401, detail="invalid current password")
    await session.execute(
        text("UPDATE sessions SET reauth_at = now() WHERE id = :id"),
        {"id": ctx.session_id},
    )
    await session.commit()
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
    if not await verify_password_async(payload.current_password, user.password_hash):
        log.warning("auth.password.change", outcome="failure", user_id=str(user.id))
        raise HTTPException(status_code=401, detail="invalid current password")
    validate_nist_password(payload.new_password, user.email)
    new_hash = await hash_password_async(payload.new_password)
    await session.execute(
        text("UPDATE user_pii SET password_hash = :ph WHERE user_id = :id"),
        {"ph": new_hash, "id": user.id},
    )
    # Revoga outras sessões ativas, preservando a atual.
    current_token = request.cookies.get(settings.effective_session_cookie_name)
    if current_token:
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid AND token_hash != :th"),
            {"uid": user.id, "th": hash_session_token(current_token)},
        )
    else:
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid"),
            {"uid": user.id},
        )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user.id,
        action="user.password_changed",
        actor_id=user.id,
    )
    await session.commit()
    log.info("auth.password.change", outcome="success", user_id=str(user.id))
    return OkOut(ok=True)


@router.post(
    "/password/forgot",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.password.forgot", limit=5, window_s=60))],
)
async def forgot_password(payload: ForgotPasswordIn, session: DB) -> OkOut:
    await enforce_account_limit("password.forgot", payload.email, limit=3, window_s=3600)
    row = (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, u.is_active "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE p.email = :e AND u.status = 'active'"
                ),
                {"e": payload.email},
            )
        )
        .mappings()
        .first()
    )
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
    cached = await auth_tokens.pop(key, "pwd_reset")
    if not isinstance(cached, dict):
        log.warning("auth.password.reset", outcome="failure", reason="invalid_or_expired_token")
        raise HTTPException(status_code=400, detail="invalid or expired token")
    raw_uid = cached.get("user_id")
    if not isinstance(raw_uid, str) or not raw_uid:
        log.warning("auth.password.reset", outcome="failure", reason="invalid_or_expired_token")
        raise HTTPException(status_code=400, detail="invalid or expired token")

    user_id = raw_uid
    pii_row = (
        (
            await session.execute(
                text(
                    "SELECT p.email FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE u.id = :id AND u.status = 'active'"
                ),
                {"id": user_id},
            )
        )
        .mappings()
        .first()
    )
    if not pii_row:
        raise HTTPException(status_code=400, detail="invalid or expired token")
    validate_nist_password(payload.new_password, str(pii_row["email"]))
    new_hash = await hash_password_async(payload.new_password)
    await session.execute(
        text("UPDATE user_pii SET password_hash = :ph WHERE user_id = :id"),
        {"ph": new_hash, "id": user_id},
    )
    await session.execute(
        text("DELETE FROM sessions WHERE user_id = :uid"),
        {"uid": user_id},
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=UUID(user_id),
        action="user.password_reset",
        actor_id=UUID(user_id),
    )
    await session.commit()
    log.info("auth.password.reset", outcome="success", user_id=user_id)
    return OkOut(ok=True)


_EMAIL_OTP_TTL_S = 600  # 10 minutos
_EMAIL_OTP_MAX_ATTEMPTS = 5


def _email_otp_cache_key(email: str) -> str:
    norm = email.strip().lower()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    return f"email_otp:{digest}"


@router.post(
    "/otp/email/request",
    response_model=OkOut,
    dependencies=[Depends(rate_limit("auth.otp.email.request", limit=5, window_s=60))],
)
async def request_email_otp(payload: EmailOtpRequestIn, session: DB) -> OkOut:
    """Envia um código de 6 dígitos de uso único (OTP) por e-mail para login sem senha."""
    await enforce_account_limit("otp.email.request", payload.email, limit=5, window_s=900)
    row = (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, u.is_active "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE p.email = :e AND u.status = 'active'"
                ),
                {"e": payload.email},
            )
        )
        .mappings()
        .first()
    )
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
    row = (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, p.full_name, u.is_superuser, u.is_active, "
                    "u.totp_enabled, u.email_verified_at "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE u.id = :uid AND u.status = 'active'"
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if not row or not row["is_active"]:
        raise HTTPException(status_code=403, detail="user inactive")

    methods: list[str] = []
    if not settings.email_otp_bypasses_2fa:
        if row["totp_enabled"]:
            methods.append("totp")
        pk = await session.execute(
            text("SELECT 1 FROM user_passkeys WHERE user_id = :uid LIMIT 1"),
            {"uid": row["id"]},
        )
        if pk.scalar_one_or_none():
            methods.append("passkey")

    log.info(
        "auth.otp.email.verify",
        outcome="success",
        email_fp=email_fp,
        user_id=str(row["id"]),
        requires_2fa=bool(methods),
    )

    if methods:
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
    token = generate_session_token()
    await session.execute(
        text(
            """
            INSERT INTO sessions (user_id, active_org_id, token_hash, user_agent, ip, expires_at)
            VALUES (:uid, :oid, :th, :ua, :ip, :exp)
            """
        ),
        {
            "uid": row["id"],
            "oid": active_org_id,
            "th": hash_session_token(token),
            "ua": request.headers.get("user-agent"),
            "ip": request.client.host if request.client else None,
            "exp": session_expiry(),
        },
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
