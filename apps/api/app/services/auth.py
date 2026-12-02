"""Serviço de autenticação, sessões, senha e verificação de e-mail."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.security import generate_session_token, hash_session_token, session_expiry

COMMON_WEAK_PASSWORDS = frozenset(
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


def email_fingerprint(email: str) -> str:
    """sha256 curto do e-mail normalizado — nunca logamos o endereço cru."""
    normalized = email.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def email_otp_cache_key(email: str) -> str:
    norm = email.strip().lower()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    return f"email_otp:{digest}"


def validate_nist_password(password: str, email: str | None = None) -> None:
    """Valida regras NIST SP 800-63B / OWASP ASVS em criação/troca de senha."""
    low = password.strip().lower()
    if low in COMMON_WEAK_PASSWORDS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="password is too common",
        )
    if len(set(low)) <= 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="password cannot contain only repeated characters",
        )
    if email:
        email_norm = email.strip().lower()
        local_part = email_norm.split("@", 1)[0]
        if low == email_norm or (len(local_part) >= 4 and low == local_part):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="password cannot match email",
            )


async def insert_user_with_pii(
    session: AsyncSession,
    *,
    email: str,
    password_hash: str | None,
    full_name: str | None,
    email_verified_at_now: bool = False,
) -> tuple[Mapping[Any, Any], Mapping[Any, Any]]:
    users_sql = (
        """
        INSERT INTO users (email_verified_at) VALUES (now())
        RETURNING id, is_active, is_superuser, email_verified_at
        """
        if email_verified_at_now
        else """
        INSERT INTO users DEFAULT VALUES
        RETURNING id, is_active, is_superuser, email_verified_at
        """
    )
    row = (await session.execute(text(users_sql))).mappings().first()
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
                    "email": email,
                    "ph": password_hash,
                    "name": full_name,
                },
            )
        )
        .mappings()
        .first()
    )
    if not pii_row:
        raise HTTPException(400, "could not create user")
    return row, pii_row


async def find_active_user_by_email(session: AsyncSession, email: str) -> Mapping[Any, Any] | None:
    return (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, p.password_hash, p.full_name, u.is_superuser, "
                    "u.is_active, u.totp_enabled, u.email_verified_at "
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


async def find_active_user_by_id(
    session: AsyncSession, user_id: UUID | str
) -> Mapping[Any, Any] | None:
    return (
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


async def find_active_user_email_by_id(session: AsyncSession, user_id: UUID | str) -> str | None:
    row = (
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
    if row is None:
        return None
    return str(row["email"])


async def detect_twofa_methods(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    totp_enabled: bool,
    bypass_2fa: bool = False,
) -> list[str]:
    methods: list[str] = []
    if bypass_2fa:
        return methods
    if totp_enabled:
        methods.append("totp")
    pk = await session.execute(
        text("SELECT 1 FROM user_passkeys WHERE user_id = :uid LIMIT 1"),
        {"uid": user_id},
    )
    if pk.scalar_one_or_none():
        methods.append("passkey")
    return methods


async def create_session(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    active_org_id: UUID | None,
    user_agent: str | None,
    ip: str | None,
    reauth_now: bool = False,
) -> str:
    token = generate_session_token()
    await session.execute(
        text(
            """
            INSERT INTO sessions (user_id, active_org_id, token_hash, user_agent, ip, reauth_at, expires_at)
            VALUES (:uid, :oid, :th, :ua, :ip, CASE WHEN :reauth_now THEN now() ELSE NULL END, :exp)
            """
        ),
        {
            "uid": user_id,
            "oid": active_org_id,
            "th": hash_session_token(token),
            "ua": user_agent,
            "ip": ip,
            "reauth_now": reauth_now,
            "exp": session_expiry(),
        },
    )
    return token


async def delete_session_by_token_hash(session: AsyncSession, token_hash: str) -> None:
    await session.execute(
        text("DELETE FROM sessions WHERE token_hash = :th"),
        {"th": token_hash},
    )
    await session.commit()


async def mark_email_verified(session: AsyncSession, user_id: UUID) -> bool:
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
        return False
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.email_verified",
        actor_id=user_id,
    )
    await session.commit()
    return True


async def mark_email_verified_returning(session: AsyncSession, user_id: UUID) -> datetime | None:
    verified_row = (
        (
            await session.execute(
                text(
                    "UPDATE users SET email_verified_at = COALESCE(email_verified_at, now()) "
                    "WHERE id = :uid RETURNING email_verified_at"
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.email_verified",
        actor_id=user_id,
    )
    return cast(datetime | None, verified_row["email_verified_at"]) if verified_row else None


async def list_active_sessions(session: AsyncSession, user_id: UUID) -> list[Mapping[Any, Any]]:
    return list(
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


async def revoke_session_by_id(session: AsyncSession, *, session_id: UUID, user_id: UUID) -> bool:
    res = cast(
        CursorResult[object],
        await session.execute(
            text("DELETE FROM sessions WHERE id = :sid AND user_id = :uid"),
            {"sid": session_id, "uid": user_id},
        ),
    )
    await session.commit()
    return bool(res.rowcount)


async def revoke_other_sessions(
    session: AsyncSession, *, user_id: UUID, current_session_id: UUID
) -> int:
    res = cast(
        CursorResult[object],
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid AND id != :sid"),
            {"uid": user_id, "sid": current_session_id},
        ),
    )
    await session.commit()
    return int(res.rowcount or 0)


async def mark_reauth(session: AsyncSession, session_id: UUID) -> None:
    await session.execute(
        text("UPDATE sessions SET reauth_at = now() WHERE id = :id"),
        {"id": session_id},
    )
    await session.commit()


async def update_password_and_revoke_sessions(
    session: AsyncSession,
    *,
    user_id: UUID,
    new_password_hash: str,
    audit_action: str,
    preserve_token_hash: str | None = None,
) -> None:
    await session.execute(
        text("UPDATE user_pii SET password_hash = :ph WHERE user_id = :id"),
        {"ph": new_password_hash, "id": user_id},
    )
    if preserve_token_hash is not None:
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid AND token_hash != :th"),
            {"uid": user_id, "th": preserve_token_hash},
        )
    else:
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :uid"),
            {"uid": user_id},
        )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action=audit_action,
        actor_id=user_id,
    )
    await session.commit()
