"""Testes de integração de multi-tenancy (organizations, memberships, switch e isolamento ABAC)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.integration


async def test_register_creates_personal_org_and_supports_switching_and_members(
    api_client: AsyncClient,
) -> None:
    # 1. Registra usuário A (cria org pessoal automaticamente).
    r1 = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "owner@example.com",
            "password": "correct-horse-battery",
            "full_name": "Owner",
        },
    )
    assert r1.status_code == 201
    personal_org_id = r1.json()["active_org_id"]
    assert personal_org_id is not None

    # 2. Registra usuário B antes de logar como A.
    r2 = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "member@example.com",
            "password": "correct-horse-battery",
            "full_name": "Member",
        },
    )
    assert r2.status_code == 201
    member_uid = r2.json()["id"]

    # 3. Login como A
    login = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "correct-horse-battery"},
    )
    assert login.status_code == 200
    assert login.json()["user"]["active_org_id"] == personal_org_id

    # 4. Cria segunda org e verifica switch automático
    created = await api_client.post(
        "/api/v1/orgs",
        json={"name": "Acme Corp", "slug": "acme-corp"},
    )
    assert created.status_code == 201
    acme_id = created.json()["id"]
    assert created.json()["is_active_org"] is True

    orgs = await api_client.get("/api/v1/orgs")
    assert orgs.status_code == 200
    assert len(orgs.json()) == 2

    # 5. Adiciona membro B como 'member' e depois promove para 'admin'
    added = await api_client.post(
        f"/api/v1/orgs/{acme_id}/members",
        json={"email": "member@example.com", "role": "member"},
    )
    assert added.status_code == 201
    assert added.json()["role"] == "member"

    updated = await api_client.patch(
        f"/api/v1/orgs/{acme_id}/members/{member_uid}",
        json={"role": "admin"},
    )
    assert updated.status_code == 200
    assert updated.json()["role"] == "admin"

    # Não pode remover o último owner
    owner_uid = r1.json()["id"]
    cannot_demote = await api_client.patch(
        f"/api/v1/orgs/{acme_id}/members/{owner_uid}",
        json={"role": "member"},
    )
    assert cannot_demote.status_code == 400

    # Volta para a org pessoal
    switched = await api_client.post(f"/api/v1/orgs/{personal_org_id}/switch")
    assert switched.status_code == 200
    assert (await api_client.get("/api/v1/auth/me")).json()["active_org_id"] == personal_org_id
