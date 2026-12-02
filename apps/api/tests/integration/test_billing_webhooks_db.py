"""Testes de integração de webhooks idempotentes, billing Asaas e quotas no Postgres 18."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.retention import run_retention_cleanup
from app.services import webhooks as webhooks_service

pytestmark = pytest.mark.integration


async def test_webhook_idempotency_subscription_transition_and_quota(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "billing_provider", "asaas")
    monkeypatch.setattr(settings, "asaas_api_key", "asaas-test-key")
    monkeypatch.setattr(settings, "asaas_webhook_token", "webhook-secret-token-minimum-32-chars")

    enqueued: list[str] = []

    async def fake_defer_job(task: Any, **kwargs: Any) -> int:
        del task
        enqueued.append(str(kwargs["webhook_event_id"]))
        return len(enqueued)

    monkeypatch.setattr(webhooks_service, "defer_job", fake_defer_job)

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={"email": "billing-owner@example.com", "password": "correct-horse-battery"},
    )
    assert reg.status_code == 201
    org_id = str(reg.json()["active_org_id"])

    await api_client.post(
        "/api/v1/auth/login",
        json={"email": "billing-owner@example.com", "password": "correct-horse-battery"},
    )

    # 1. Quota do plano free (5 API keys): cria 5 e a 6ª falha com 402
    for idx in range(5):
        created_key = await api_client.post(
            f"/api/v1/orgs/{org_id}/api-keys",
            json={"name": f"key-{idx}", "scopes": ["org:read"]},
        )
        assert created_key.status_code == 201
    blocked_key = await api_client.post(
        f"/api/v1/orgs/{org_id}/api-keys",
        json={"name": "key-overflow", "scopes": ["org:read"]},
    )
    assert blocked_key.status_code == 402

    # 2. Webhook sem token retorna 401
    payload = {
        "id": "evt_asaas_999",
        "event": "PAYMENT_RECEIVED",
        "payment": {
            "id": "pay_999",
            "subscription": "sub_asaas_999",
            "customer": "cus_asaas_999",
            "billingType": "PIX",
            "status": "RECEIVED",
            "dueDate": "2026-12-20",
            "externalReference": f"org:{org_id}:plan:pro",
        },
    }
    bad_wh = await api_client.post("/api/v1/webhooks/asaas", json=payload)
    assert bad_wh.status_code == 401

    # 3. Webhook válido persiste e é idempotente no reenvio
    headers = {"asaas-access-token": "webhook-secret-token-minimum-32-chars"}
    ok1 = await api_client.post("/api/v1/webhooks/asaas", json=payload, headers=headers)
    assert ok1.status_code == 200
    assert ok1.json() == {"received": True, "duplicate": False}
    assert len(enqueued) == 1

    ok2 = await api_client.post("/api/v1/webhooks/asaas", json=payload, headers=headers)
    assert ok2.status_code == 200
    assert ok2.json() == {"received": True, "duplicate": True}
    assert len(enqueued) == 1

    # 4. Processamento promove plano para PRO e libera 6ª API key
    outcome = await webhooks_service.process_stored_webhook_event(
        db_session, webhook_event_id=UUID(enqueued[0])
    )
    assert outcome == "processed"

    billing_res = await api_client.get(f"/api/v1/orgs/{org_id}/billing")
    assert billing_res.status_code == 200
    assert billing_res.json()["plan_code"] == "pro"
    assert billing_res.json()["max_api_keys"] == 25

    key6 = await api_client.post(
        f"/api/v1/orgs/{org_id}/api-keys",
        json={"name": "key-6-after-upgrade", "scopes": ["org:read"]},
    )
    assert key6.status_code == 201

    # 5. Retenção limpa webhook_events processados antigos (> 90 dias)
    await db_session.execute(
        text(
            "INSERT INTO webhook_events (provider, event_id, event_type, payload, status, received_at) "
            "VALUES ('asaas', 'evt_old', 'PAYMENT_RECEIVED', CAST(:p AS jsonb), 'processed', now() - interval '95 days')"
        ),
        {"p": json.dumps(payload)},
    )
    await db_session.commit()
    removed = await run_retention_cleanup(db_session)
    assert removed["webhook_events_processed"] >= 1
