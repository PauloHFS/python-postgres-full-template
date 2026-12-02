"""Serviço de 2FA (TOTP, recovery codes e passkeys WebAuthn)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import totp as totp_mod
from app.core.audit import record_audit

PASSKEY_LOOKUP_SQL = (
    "SELECT credential_id, public_key, sign_count "
    "FROM user_passkeys WHERE credential_id = :cid AND user_id = :uid"
)
PASSKEY_UPDATE_SQL = (
    "UPDATE user_passkeys SET sign_count = :sc, last_used_at = now() "
    "WHERE credential_id = :cid AND user_id = :uid"
)


async def get_twofa_status_rows(
    session: AsyncSession, user_id: UUID
) -> tuple[int, Sequence[Mapping[Any, Any]]]:
    rem_row = (
        await session.execute(
            text(
                """
                SELECT COUNT(*)::int AS cnt
                  FROM totp_recovery_codes
                 WHERE user_id = :uid AND used_at IS NULL
                """
            ),
            {"uid": user_id},
        )
    ).scalar_one()
    pk_rows = list(
        (
            await session.execute(
                text(
                    """
                    SELECT id, name, created_at, last_used_at
                      FROM user_passkeys
                     WHERE user_id = :uid
                     ORDER BY created_at DESC
                    """
                ),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )
    return int(rem_row or 0), pk_rows


async def disable_totp_for_user(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        text(
            """
            UPDATE users
               SET totp_enabled = FALSE,
                   totp_confirmed_at = NULL
             WHERE id = :id
            """
        ),
        {"id": user_id},
    )
    await session.execute(
        text("UPDATE user_pii SET totp_secret_enc = NULL WHERE user_id = :id"),
        {"id": user_id},
    )
    await session.execute(
        text("DELETE FROM totp_recovery_codes WHERE user_id = :uid"),
        {"uid": user_id},
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.totp_disabled",
        actor_id=user_id,
    )
    await session.commit()


async def replace_recovery_codes(
    session: AsyncSession,
    *,
    user_id: UUID,
    codes: list[str],
    audit_action: str,
) -> None:
    await session.execute(
        text("DELETE FROM totp_recovery_codes WHERE user_id = :uid"),
        {"uid": user_id},
    )
    for code in codes:
        await session.execute(
            text(
                """
                INSERT INTO totp_recovery_codes (user_id, code_hash)
                VALUES (:uid, :h)
                """
            ),
            {"uid": user_id, "h": totp_mod.hash_recovery_code(code)},
        )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action=audit_action,
        actor_id=user_id,
    )


async def confirm_totp_for_user(
    session: AsyncSession,
    *,
    user_id: UUID,
    encrypted_secret: bytes,
    codes: list[str],
) -> None:
    await session.execute(
        text("UPDATE user_pii SET totp_secret_enc = :enc WHERE user_id = :id"),
        {"enc": encrypted_secret, "id": user_id},
    )
    await session.execute(
        text("UPDATE users SET totp_enabled = TRUE, totp_confirmed_at = now() WHERE id = :id"),
        {"id": user_id},
    )
    await replace_recovery_codes(
        session,
        user_id=user_id,
        codes=codes,
        audit_action="user.totp_enabled",
    )
    await session.commit()


async def find_user_for_twofa_verify(
    session: AsyncSession, user_id: UUID | str
) -> Mapping[Any, Any] | None:
    return (
        (
            await session.execute(
                text(
                    "SELECT u.id, p.email, p.totp_secret_enc, u.totp_enabled, u.is_active "
                    "FROM users u "
                    "JOIN user_pii p ON p.user_id = u.id "
                    "WHERE u.id = :id AND u.status = 'active'"
                ),
                {"id": user_id},
            )
        )
        .mappings()
        .first()
    )


async def consume_recovery_code(session: AsyncSession, *, user_id: UUID | str, code: str) -> bool:
    r = cast(
        CursorResult[Any],
        await session.execute(
            text(
                """
                UPDATE totp_recovery_codes
                   SET used_at = now()
                 WHERE user_id = :uid AND code_hash = :h AND used_at IS NULL
                """
            ),
            {"uid": user_id, "h": totp_mod.hash_recovery_code(code)},
        ),
    )
    await session.commit()
    return r.rowcount > 0


async def list_passkey_credential_ids(session: AsyncSession, user_id: UUID | str) -> list[bytes]:
    rows = (
        (
            await session.execute(
                text("SELECT credential_id FROM user_passkeys WHERE user_id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .all()
    )
    return [bytes(r["credential_id"]) for r in rows]


async def insert_passkey(
    session: AsyncSession,
    *,
    user_id: UUID,
    credential_id: bytes,
    public_key: bytes,
    sign_count: int,
    name: str,
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO user_passkeys
                (user_id, credential_id, public_key, sign_count, name, transports)
            VALUES (:uid, :cid, :pk, :sc, :name, NULL)
            """
        ),
        {
            "uid": user_id,
            "cid": credential_id,
            "pk": public_key,
            "sc": sign_count,
            "name": name,
        },
    )
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.passkey_added",
        actor_id=user_id,
    )
    await session.commit()


async def delete_passkey(session: AsyncSession, *, passkey_id: UUID, user_id: UUID) -> bool:
    res = cast(
        CursorResult[Any],
        await session.execute(
            text("DELETE FROM user_passkeys WHERE id = :id AND user_id = :uid"),
            {"id": passkey_id, "uid": user_id},
        ),
    )
    if not res.rowcount:
        return False
    await record_audit(
        session,
        entity_type="user",
        entity_id=user_id,
        action="user.passkey_removed",
        actor_id=user_id,
        metadata={"passkey_id": str(passkey_id)},
    )
    await session.commit()
    return True


async def find_passkey_for_user(
    session: AsyncSession, *, credential_id: bytes, user_id: UUID | str
) -> Mapping[Any, Any] | None:
    return (
        (
            await session.execute(
                text(PASSKEY_LOOKUP_SQL),
                {"cid": credential_id, "uid": user_id},
            )
        )
        .mappings()
        .first()
    )


async def find_passkey_passwordless(
    session: AsyncSession, *, credential_id: bytes
) -> Mapping[Any, Any] | None:
    return (
        (
            await session.execute(
                text(
                    """
                    SELECT p.user_id, p.credential_id, p.public_key, p.sign_count, u.is_active
                      FROM user_passkeys p
                      JOIN users u ON u.id = p.user_id
                     WHERE p.credential_id = :cid
                       AND u.status = 'active'
                    """
                ),
                {"cid": credential_id},
            )
        )
        .mappings()
        .first()
    )


async def update_passkey_sign_count(
    session: AsyncSession, *, sign_count: int, credential_id: bytes, user_id: UUID | str
) -> None:
    await session.execute(
        text(PASSKEY_UPDATE_SQL),
        {"sc": sign_count, "cid": credential_id, "uid": user_id},
    )


async def get_totp_enabled_flag(session: AsyncSession, user_id: UUID | str) -> bool:
    row = (
        (
            await session.execute(
                text("SELECT totp_enabled FROM users WHERE id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    return bool(row and row["totp_enabled"])
