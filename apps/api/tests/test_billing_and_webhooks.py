"""Testes unitários de Billing Asaas v3, Webhooks, Entitlements e ABAC."""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.billing.entitlements import resolve_entitlements
from app.billing.plans import get_plan
from app.billing.providers import AsaasProvider
from app.core.config import Settings
from app.core.middleware import CsrfOriginMiddleware
from app.permissions import Action, Actor, OrgRole, Resource, Role, can
from app.services.webhooks import _extract_org_and_plan, _map_asaas_transition  # pyright: ignore[reportPrivateUsage]


def test_asaas_webhook_verification_and_parsing() -> None:
    provider = AsaasProvider(
        api_key="asaas_key_123",
        webhook_token="super-secret-webhook-token-32-chars",
        environment="sandbox",
    )
    assert provider.verify_webhook(
        {"Asaas-Access-Token": "super-secret-webhook-token-32-chars"}, b"{}"
    )
    assert not provider.verify_webhook({"Asaas-Access-Token": "wrong"}, b"{}")
    assert not provider.verify_webhook({}, b"{}")

    org_id = uuid4()
    payload = json.dumps(
        {
            "id": "evt_001",
            "event": "PAYMENT_RECEIVED",
            "payment": {
                "id": "pay_1",
                "subscription": "sub_123",
                "customer": "cus_456",
                "billingType": "PIX",
                "status": "RECEIVED",
                "dueDate": "2026-12-10",
                "externalReference": f"org:{org_id}:plan:pro",
            },
        }
    ).encode("utf-8")

    parsed = provider.parse_webhook(payload)
    assert parsed.event_id == "evt_001"
    assert parsed.event_type == "PAYMENT_RECEIVED"
    assert parsed.external_subscription_id == "sub_123"
    assert parsed.external_customer_id == "cus_456"
    assert parsed.billing_type == "PIX"
    assert _extract_org_and_plan(parsed.external_reference) == (org_id, "pro")

    status_out, plan_out, period_end = _map_asaas_transition(
        parsed.event_type,
        current_plan="pro",
        due_date=parsed.current_period_end,
    )
    assert status_out == "active"
    assert plan_out == "pro"
    assert period_end is not None

    canceled_status, canceled_plan, _ = _map_asaas_transition(
        "SUBSCRIPTION_DELETED",
        current_plan="pro",
        due_date=None,
    )
    assert canceled_status == "canceled"
    assert canceled_plan == "free"


async def test_asaas_provider_http_calls_with_mock_transport() -> None:
    seen_requests: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (request.method, request.url.path, request.headers.get("access_token"))
        )
        if request.method == "GET" and request.url.path == "/v3/customers":
            return httpx.Response(200, json={"data": []})
        if request.method == "POST" and request.url.path == "/v3/customers":
            return httpx.Response(201, json={"id": "cus_new_1"})
        if request.method == "POST" and request.url.path == "/v3/subscriptions":
            return httpx.Response(201, json={"id": "sub_new_1", "status": "ACTIVE"})
        if request.method == "GET" and request.url.path == "/v3/subscriptions/sub_new_1/payments":
            return httpx.Response(
                200,
                json={"data": [{"id": "pay_1", "invoiceUrl": "https://sandbox.asaas.com/i/pay_1"}]},
            )
        if request.method == "DELETE" and request.url.path == "/v3/subscriptions/sub_new_1":
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404)

    provider = AsaasProvider(
        api_key="$aact_sandbox_key",
        webhook_token="tok",
        environment="sandbox",
        transport=httpx.MockTransport(handler),
    )
    org_id = uuid4()
    cust_id = await provider.ensure_customer(org_id=org_id, name="Acme", email="billing@acme.com")
    assert cust_id == "cus_new_1"

    created = await provider.create_subscription(
        org_id=org_id,
        customer_id=cust_id,
        plan=get_plan("pro"),
        billing_type="PIX",
    )
    assert created.external_subscription_id == "sub_new_1"
    assert created.invoice_url == "https://sandbox.asaas.com/i/pay_1"
    assert created.billing_type == "PIX"

    await provider.cancel_subscription("sub_new_1")
    assert all(tok == "$aact_sandbox_key" for _, _, tok in seen_requests)


def test_entitlements_resolution_and_billing_abac() -> None:
    pro = resolve_entitlements("pro", "active", {"max_members": 40, "features": ["custom_flag"]})
    assert pro.plan_code == "pro"
    assert pro.max_members == 40
    assert "sso" in pro.features
    assert "custom_flag" in pro.features

    downgraded = resolve_entitlements("pro", "canceled")
    assert downgraded.plan_code == "free"
    assert downgraded.max_members == 5

    org_a = uuid4()
    org_b = uuid4()
    uid = uuid4()
    owner = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.OWNER)
    admin = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.ADMIN)
    member = Actor(id=uid, role=Role.MEMBER, org_id=org_a, org_role=OrgRole.MEMBER)

    assert can(owner, Action.READ, Resource.BILLING, {"org_id": org_a})
    assert can(owner, Action.UPDATE, Resource.BILLING, {"org_id": org_a})
    assert can(admin, Action.READ, Resource.BILLING, {"org_id": org_a})
    assert not can(admin, Action.UPDATE, Resource.BILLING, {"org_id": org_a})
    assert not can(member, Action.READ, Resource.BILLING, {"org_id": org_a})
    assert not can(owner, Action.READ, Resource.BILLING, {"org_id": org_b})


def test_prod_settings_fail_fast_when_asaas_incomplete() -> None:
    with pytest.raises(ValueError, match="ASAAS_API_KEY"):
        Settings(
            app_env="prod",
            secret_key="x" * 40,
            cookie_secure=True,
            web_origin="https://app.example.com",
            billing_provider="asaas",
            asaas_api_key=None,
            asaas_webhook_token="w" * 40,
        )


async def test_csrf_middleware_allows_webhooks_without_cookie() -> None:
    called = False

    async def dummy_app(_scope: Any, _receive: Any, send: Any) -> None:
        nonlocal called
        called = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = CsrfOriginMiddleware(dummy_app)
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b"{}"}

    async def send(msg: MutableMapping[str, Any]) -> None:
        sent.append(msg)

    await mw(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/webhooks/asaas",
            "headers": [(b"asaas-access-token", b"secret")],
        },
        receive,
        send,
    )
    assert called is True
    assert sent[0]["status"] == 200
