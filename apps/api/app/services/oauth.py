"""Serviço de autenticação federada (OAuth 2.0 / OIDC) e gestão de identidades."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth_tokens
from app.core import totp as totp_mod
from app.core.audit import record_audit
from app.core.config import settings
from app.core.logging import get_logger
from app.core.oauth import (
    OAuthError,
    OAuthUserInfo,
    generate_nonce,
    generate_pkce_pair,
    generate_state,
    get_oauth_adapter,
    validate_next_path,
)
from app.services import auth as auth_service
from app.services.errors import NotFoundError
from app.services.orgs import create_personal_org, first_org_for_user

log = get_logger("oauth")

_OAUTH_STATE_TTL_S = 600


class IdentityOut(BaseModel):
    id: UUID
    provider: str
    created_at: datetime
    last_login_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OAuthCallbackResult:
    next_path: str
    requires_2fa: bool = False
    pending_token: str | None = None
    methods: tuple[str, ...] = ()
    session_token: str | None = None


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _oauth_redirect_uri(provider: str) -> str:
    return f"{settings.effective_oauth_redirect_base}/api/v1/auth/oauth/{provider}/callback"


async def start_oauth_login(
    provider: str,
    *,
    next_path: str | None = None,
) -> tuple[str, str]:
    """Inicia fluxo OAuth2/OIDC com PKCE, `state`, `nonce` e token de bind anti-Login-CSRF."""
    adapter = get_oauth_adapter(provider)
    if adapter is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="oauth provider disabled")

    state = generate_state()
    nonce = generate_nonce()
    code_verifier, code_challenge = generate_pkce_pair()
    bind_token = secrets.token_urlsafe(32)
    safe_next = validate_next_path(next_path)

    await auth_tokens.put(
        f"oauth_state:{_sha256_hex(state)}",
        "oauth_state",
        {
            "provider": adapter.slug,
            "code_verifier": code_verifier,
            "nonce": nonce,
            "bind_hash": _sha256_hex(bind_token),
            "next_path": safe_next,
        },
        ttl_s=_OAUTH_STATE_TTL_S,
    )
    authorize_url = await adapter.build_authorize_url(
        redirect_uri=_oauth_redirect_uri(adapter.slug),
        state=state,
        code_challenge=code_challenge,
        nonce=nonce,
    )
    return authorize_url, bind_token


async def _find_or_provision_user(
    session: AsyncSession,
    info: OAuthUserInfo,
) -> tuple[UUID, bool, bool]:
    """Resolve ou cria conta respeitando account linking seguro (`email_verified`)."""
    linked = (
        (
            await session.execute(
                text(
                    """
                    SELECT ui.id AS identity_id, u.id AS user_id, u.is_active,
                           u.totp_enabled, u.status
                      FROM user_identities ui
                      JOIN users u ON u.id = ui.user_id
                     WHERE ui.provider = :prov
                       AND ui.provider_subject = :sub
                    """
                ),
                {"prov": info.provider, "sub": info.subject},
            )
        )
        .mappings()
        .first()
    )

    if linked is not None:
        if linked["status"] != "active" or not linked["is_active"]:
            raise OAuthError("user_inactive", "conta desativada")
        await session.execute(
            text("UPDATE user_identities SET last_login_at = now() WHERE id = :iid"),
            {"iid": linked["identity_id"]},
        )
        return cast(UUID, linked["user_id"]), bool(linked["totp_enabled"]), False

    if not info.email_verified:
        raise OAuthError(
            "email_not_verified",
            "provedor não confirmou verificação do e-mail para vincular conta",
        )

    existing = await auth_service.find_active_user_by_email(session, info.email)
    if existing is not None:
        if not existing["is_active"]:
            raise OAuthError("user_inactive", "conta desativada")
        user_id = cast(UUID, existing["id"])
        if existing["email_verified_at"] is None:
            await session.execute(
                text(
                    "UPDATE users SET email_verified_at = COALESCE(email_verified_at, now()) "
                    "WHERE id = :uid"
                ),
                {"uid": user_id},
            )
        await session.execute(
            text(
                """
                INSERT INTO user_identities (user_id, provider, provider_subject, last_login_at)
                VALUES (:uid, :prov, :sub, now())
                """
            ),
            {"uid": user_id, "prov": info.provider, "sub": info.subject},
        )
        await record_audit(
            session,
            entity_type="user_identity",
            entity_id=user_id,
            action="oauth.linked",
            actor_id=user_id,
            metadata={"provider": info.provider},
        )
        return user_id, bool(existing["totp_enabled"]), False

    user_row, _ = await auth_service.insert_user_with_pii(
        session,
        email=info.email,
        password_hash=None,
        full_name=info.full_name,
        email_verified_at_now=True,
    )
    user_id = cast(UUID, user_row["id"])
    org_id = await create_personal_org(
        session,
        user_id=user_id,
        email=info.email,
        full_name=info.full_name,
    )
    await session.execute(
        text(
            """
            INSERT INTO user_identities (user_id, provider, provider_subject, last_login_at)
            VALUES (:uid, :prov, :sub, now())
            """
        ),
        {"uid": user_id, "prov": info.provider, "sub": info.subject},
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.registered_oauth",
        actor_id=user_id,
        org_id=org_id,
        metadata={"provider": info.provider},
    )
    return user_id, False, True


async def complete_oauth_callback(
    session: AsyncSession,
    *,
    provider: str,
    code: str,
    state: str,
    bind_token: str | None,
    user_agent: str | None,
    ip: str | None,
) -> OAuthCallbackResult:
    adapter = get_oauth_adapter(provider)
    if adapter is None:
        raise OAuthError("provider_disabled", "provedor OAuth desabilitado")
    if not bind_token:
        raise OAuthError("csrf_bind_missing", "cookie de verificação OAuth ausente")

    saved = await auth_tokens.pop(f"oauth_state:{_sha256_hex(state)}", "oauth_state")
    if not isinstance(saved, dict):
        raise OAuthError("invalid_state", "estado OAuth inválido ou expirado")

    if saved.get("provider") != adapter.slug:
        raise OAuthError("provider_mismatch", "provedor divergente no state")

    expected_bind_hash = str(saved.get("bind_hash", ""))
    if not expected_bind_hash or not hmac.compare_digest(
        _sha256_hex(bind_token), expected_bind_hash
    ):
        raise OAuthError("csrf_bind_mismatch", "falha na verificação anti-Login-CSRF")

    info = await adapter.fetch_user_info(
        code=code,
        redirect_uri=_oauth_redirect_uri(adapter.slug),
        code_verifier=str(saved["code_verifier"]),
        nonce=str(saved["nonce"]),
    )
    user_id, totp_enabled, created = await _find_or_provision_user(session, info)
    next_path = validate_next_path(
        saved.get("next_path") if isinstance(saved.get("next_path"), str) else None
    )

    methods = await auth_service.detect_twofa_methods(
        session,
        user_id=user_id,
        totp_enabled=totp_enabled,
    )
    if methods:
        await session.commit()
        pending_token = await totp_mod.store_pending(
            str(user_id),
            ip=ip,
            ua=user_agent,
        )
        return OAuthCallbackResult(
            next_path=next_path,
            requires_2fa=True,
            pending_token=pending_token,
            methods=tuple(methods),
        )

    active_org_id = await first_org_for_user(session, user_id)
    session_token = await auth_service.create_session(
        session,
        user_id=user_id,
        active_org_id=active_org_id,
        user_agent=user_agent,
        ip=ip,
        reauth_now=True,
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="oauth.login",
        actor_id=user_id,
        org_id=active_org_id,
        metadata={"provider": adapter.slug, "created": created},
    )
    await session.commit()
    log.info("oauth.login", provider=adapter.slug, user_id=str(user_id), created=created)
    return OAuthCallbackResult(next_path=next_path, session_token=session_token)


async def list_user_identities(session: AsyncSession, *, user_id: UUID) -> list[IdentityOut]:
    rows = (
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
    return [IdentityOut(**dict(r)) for r in rows]


async def unlink_user_identity(
    session: AsyncSession,
    *,
    user_id: UUID,
    identity_id: UUID,
) -> None:
    counts = (
        (
            await session.execute(
                text(
                    """
                    SELECT
                        (SELECT password_hash IS NOT NULL FROM user_pii WHERE user_id = :uid) AS has_password,
                        (SELECT COUNT(*)::int FROM user_passkeys WHERE user_id = :uid) AS passkey_count,
                        (SELECT COUNT(*)::int FROM user_identities WHERE user_id = :uid) AS identity_count
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    if counts is not None:
        has_password = bool(counts["has_password"])
        passkey_count = int(counts["passkey_count"] or 0)
        identity_count = int(counts["identity_count"] or 0)
        if not has_password and passkey_count == 0 and identity_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="cannot unlink last login method",
            )

    res = cast(
        CursorResult[Any],
        await session.execute(
            text(
                "DELETE FROM user_identities WHERE id = :iid AND user_id = :uid RETURNING provider"
            ),
            {"iid": identity_id, "uid": user_id},
        ),
    )
    row = res.mappings().first()
    if row is None:
        raise NotFoundError("identity")

    await record_audit(
        session,
        entity_type="user_identity",
        entity_id=identity_id,
        action="oauth.unlinked",
        actor_id=user_id,
        metadata={"provider": row["provider"]},
    )
    await session.commit()
