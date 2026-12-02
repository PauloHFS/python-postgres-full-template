"""Testes de integração de multi-tenancy (organizations, invites, hierarquia ABAC e CRUD)."""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auth_tokens
from app.services import orgs as orgs_service

pytestmark = pytest.mark.integration


async def _register_and_login(
    api_client: AsyncClient, email: str, full_name: str
) -> tuple[str, str]:
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "correct-horse-battery", "full_name": full_name},
    )
    assert reg.status_code == 201
    login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "correct-horse-battery"},
    )
    assert login.status_code == 200
    return str(reg.json()["id"]), str(reg.json()["active_org_id"])


async def test_register_creates_personal_org_and_supports_invites_and_crud(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_defer_job(task: Any, **kwargs: Any) -> int:
        del task, kwargs
        return 1

    monkeypatch.setattr(orgs_service, "defer_job", fake_defer_job)

    owner_uid, personal_org_id = await _register_and_login(api_client, "owner@example.com", "Owner")
    created = await api_client.post(
        "/api/v1/orgs",
        json={"name": "Acme Corp", "slug": "acme-corp"},
    )
    assert created.status_code == 201
    acme_id = created.json()["id"]
    assert created.json()["is_active_org"] is True

    patched = await api_client.patch(
        f"/api/v1/orgs/{acme_id}",
        json={"name": "Acme Updated", "slug": "acme-updated"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Acme Updated"
    assert patched.json()["slug"] == "acme-updated"

    orgs = await api_client.get("/api/v1/orgs")
    assert orgs.status_code == 200
    assert len(orgs.json()) == 2

    # Convite para existente e inexistente respondem 202 sem vazar PII
    for target_email in ("member@example.com", "nao-existe@example.com"):
        invited = await api_client.post(
            f"/api/v1/orgs/{acme_id}/invites",
            json={"email": target_email, "role": "admin"},
        )
        assert invited.status_code == 202
        assert invited.json() == {"ok": True}

    cannot_demote = await api_client.patch(
        f"/api/v1/orgs/{acme_id}/members/{owner_uid}",
        json={"role": "member"},
    )
    assert cannot_demote.status_code == 400

    deleted = await api_client.delete(f"/api/v1/orgs/{acme_id}")
    assert deleted.status_code == 204
    remaining = (
        await db_session.execute(
            text("SELECT id FROM organizations WHERE id = :oid"),
            {"oid": acme_id},
        )
    ).first()
    assert remaining is None

    switched = await api_client.post(f"/api/v1/orgs/{personal_org_id}/switch")
    assert switched.status_code == 200
    assert (await api_client.get("/api/v1/auth/me")).json()["active_org_id"] == personal_org_id


async def test_org_invite_accept_and_admin_hierarchy_blocks_owner_escalation(
    api_client: AsyncClient,
) -> None:
    owner_uid, _ = await _register_and_login(api_client, "owner2@example.com", "Owner 2")
    created = await api_client.post(
        "/api/v1/orgs",
        json={"name": "Beta Corp", "slug": "beta-corp"},
    )
    assert created.status_code == 201
    beta_id = created.json()["id"]

    raw_token = secrets.token_urlsafe(32)
    await auth_tokens.put(
        f"org_invite:{hashlib.sha256(raw_token.encode()).hexdigest()}",
        "org_invite",
        {"org_id": beta_id, "role": "admin", "invited_by": owner_uid},
        ttl_s=3600,
        secret_hash=hashlib.sha256(b"admin2@example.com").hexdigest(),
    )

    await api_client.post("/api/v1/auth/logout")
    admin_uid, _ = await _register_and_login(api_client, "admin2@example.com", "Admin 2")

    accepted = await api_client.post("/api/v1/orgs/invites/accept", json={"token": raw_token})
    assert accepted.status_code == 200
    assert accepted.json()["id"] == beta_id
    assert accepted.json()["role"] == "admin"

    reused = await api_client.post("/api/v1/orgs/invites/accept", json={"token": raw_token})
    assert reused.status_code == 400

    # Admin não pode convidar/promover owner, alterar/remover owner nem deletar org
    assert (
        await api_client.post(
            f"/api/v1/orgs/{beta_id}/invites",
            json={"email": "outro@example.com", "role": "owner"},
        )
    ).status_code == 403
    assert (
        await api_client.patch(
            f"/api/v1/orgs/{beta_id}/members/{admin_uid}",
            json={"role": "owner"},
        )
    ).status_code == 403
    assert (
        await api_client.patch(
            f"/api/v1/orgs/{beta_id}/members/{owner_uid}",
            json={"role": "member"},
        )
    ).status_code == 403
    assert (
        await api_client.delete(f"/api/v1/orgs/{beta_id}/members/{owner_uid}")
    ).status_code == 403
    assert (await api_client.delete(f"/api/v1/orgs/{beta_id}")).status_code == 403
