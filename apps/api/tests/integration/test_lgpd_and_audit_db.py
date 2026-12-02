"""Testes de integração LGPD Nível 2: PII Vault, step-up delete, legal hold, export, tombstones e auditoria."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import apply_erasure_tombstones, export_erasure_tombstones
from app.core.retention import run_retention_cleanup

pytestmark = pytest.mark.integration


async def test_lgpd_export_step_up_erasure_and_audit_trail(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "lgpd-user@example.com",
            "password": "correct-horse-battery",
            "full_name": "Titular LGPD",
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["id"]
    personal_org_id = reg.json()["active_org_id"]
    assert personal_org_id is not None

    login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "lgpd-user@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200

    # Art. 18: portabilidade / exportação
    exported = await api_client.get("/api/v1/users/me/export")
    assert exported.status_code == 200
    body = exported.json()
    assert body["profile"]["email"] == "lgpd-user@example.com"
    assert body["profile"]["full_name"] == "Titular LGPD"
    assert len(body["organizations"]) == 1
    assert len(body["sessions"]) == 1

    # Auto-exclusão exige step-up auth
    no_reauth = await api_client.delete(f"/api/v1/users/{user_id}")
    assert no_reauth.status_code == 401
    assert no_reauth.json()["detail"] == "reauthentication required"

    reauth = await api_client.post(
        "/api/v1/auth/reauth",
        json={"current_password": "correct-horse-battery"},
    )
    assert reauth.status_code == 200

    erased = await api_client.delete(f"/api/v1/users/{user_id}")
    assert erased.status_code == 204
    assert (await api_client.get("/api/v1/auth/me")).status_code == 401

    # PII Vault removido fisicamente, identidade técnica mantida como erased e org pessoal limpa
    pii_count = (
        await db_session.execute(
            text("SELECT COUNT(*) FROM user_pii WHERE user_id = :uid"), {"uid": user_id}
        )
    ).scalar_one()
    assert pii_count == 0

    org_count = (
        await db_session.execute(
            text("SELECT COUNT(*) FROM organizations WHERE id = :oid"),
            {"oid": personal_org_id},
        )
    ).scalar_one()
    assert org_count == 0

    user_row = (
        (
            await db_session.execute(
                text("SELECT status, is_active, erased_at FROM users WHERE id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    assert user_row is not None
    assert user_row["status"] == "erased"
    assert user_row["is_active"] is False
    assert user_row["erased_at"] is not None

    erasure = (
        (
            await db_session.execute(
                text("SELECT user_id, actor_id, reason FROM erasure_logs WHERE user_id = :uid"),
                {"uid": user_id},
            )
        )
        .mappings()
        .first()
    )
    assert erasure is not None
    assert erasure["reason"] == "user_request"

    actions = set(
        (
            await db_session.execute(
                text("SELECT action FROM audit_logs WHERE entity_id = :uid"),
                {"uid": user_id},
            )
        )
        .scalars()
        .all()
    )
    assert {"user.registered", "user.exported", "user.erased"}.issubset(actions)

    # Tombstone replay: simula restauração de user_pii de um backup antigo e reaplica esquecimento
    tombstones = await export_erasure_tombstones()
    assert any(t["user_id"] == user_id for t in tombstones)

    await db_session.execute(
        text(
            "UPDATE users SET status = 'active', is_active = TRUE, erased_at = NULL WHERE id = :uid"
        ),
        {"uid": user_id},
    )
    await db_session.execute(
        text(
            "INSERT INTO user_pii (user_id, email, password_hash, full_name) "
            "VALUES (:uid, 'restored@example.com', 'hash', 'Restored')"
        ),
        {"uid": user_id},
    )
    await db_session.commit()

    reapplied = await apply_erasure_tombstones(list[dict[str, Any]](tombstones))
    assert reapplied == 1
    assert (
        await db_session.execute(
            text("SELECT COUNT(*) FROM user_pii WHERE user_id = :uid"), {"uid": user_id}
        )
    ).scalar_one() == 0


async def test_legal_hold_and_shared_org_owner_block_erasure(
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    r_owner = await api_client.post(
        "/api/v1/auth/register",
        json={"email": "hold-owner@example.com", "password": "correct-horse-battery"},
    )
    assert r_owner.status_code == 201
    owner_id = r_owner.json()["id"]

    r_member = await api_client.post(
        "/api/v1/auth/register",
        json={"email": "hold-member@example.com", "password": "correct-horse-battery"},
    )
    assert r_member.status_code == 201
    member_id = r_member.json()["id"]

    login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "hold-owner@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200

    org = await api_client.post("/api/v1/orgs", json={"name": "Shared Co", "slug": "shared-co"})
    assert org.status_code == 201
    org_id = org.json()["id"]
    await db_session.execute(
        text("INSERT INTO memberships (org_id, user_id, role) VALUES (:oid, :uid, 'member')"),
        {"oid": org_id, "uid": member_id},
    )
    await db_session.commit()

    reauth = await api_client.post(
        "/api/v1/auth/reauth",
        json={"current_password": "correct-horse-battery"},
    )
    assert reauth.status_code == 200

    # Único owner de org compartilhada → 409
    blocked_owner = await api_client.delete(f"/api/v1/users/{owner_id}")
    assert blocked_owner.status_code == 409
    assert "ownership" in blocked_owner.json()["detail"]

    # Legal hold ativo também bloqueia com 409
    await db_session.execute(
        text(
            "UPDATE users SET legal_hold_until = :until, legal_hold_reason = 'fiscal' WHERE id = :uid"
        ),
        {"uid": owner_id, "until": datetime.now(UTC) + timedelta(days=30)},
    )
    await db_session.commit()

    blocked_hold = await api_client.delete(f"/api/v1/users/{owner_id}")
    assert blocked_hold.status_code == 409
    assert blocked_hold.json()["detail"] == "account under legal hold"

    # Retenção unificada roda limpa
    counts = await run_retention_cleanup(db_session)
    assert "dead_letters_stale_pending" in counts
