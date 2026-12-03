"""Provedores de Billing (`Protocol BillingProvider` + Asaas API v3 via `httpx`).

Arquitetura extensível: novos provedores (ex.: AbacatePay ou Efí para PIX híbrido)
implementam `BillingProvider` sem alterar os fluxos de webhook/assinatura.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, cast
from uuid import UUID

import httpx

from app.billing.plans import PlanDefinition
from app.core.config import settings

BillingType = Literal["UNDEFINED", "PIX", "CREDIT_CARD", "BOLETO"]


class BillingNotConfiguredError(RuntimeError):
    """Levantada quando operações de gateway são chamadas sem provedor configurado."""


class BillingProviderError(RuntimeError):
    """Falha HTTP ou de contrato ao comunicar com o gateway externo."""


@dataclass(frozen=True, slots=True)
class ParsedWebhookEvent:
    event_id: str
    event_type: str
    external_subscription_id: str | None
    external_customer_id: str | None
    external_reference: str | None
    billing_type: str | None
    current_period_end: datetime | None
    raw_status: str | None


@dataclass(frozen=True, slots=True)
class CreatedSubscription:
    external_customer_id: str
    external_subscription_id: str
    status: str
    invoice_url: str | None
    billing_type: str


class BillingProvider(Protocol):
    name: str

    def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool: ...

    def parse_webhook(self, raw_body: bytes) -> ParsedWebhookEvent: ...

    async def ensure_customer(
        self,
        *,
        org_id: UUID,
        name: str,
        email: str,
        cpf_cnpj: str | None = None,
    ) -> str: ...

    async def create_subscription(
        self,
        *,
        org_id: UUID,
        customer_id: str,
        plan: PlanDefinition,
        billing_type: BillingType,
    ) -> CreatedSubscription: ...

    async def cancel_subscription(self, external_subscription_id: str) -> None: ...


def _parse_asaas_date(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text_val = raw.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text_val, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


class AsaasProvider:
    """Integração oficial Asaas API v3 (`api.asaas.com/v3` / `api-sandbox.asaas.com/v3`)."""

    name = "asaas"

    def __init__(
        self,
        *,
        api_key: str,
        webhook_token: str | None,
        environment: Literal["sandbox", "production"] = "sandbox",
        timeout_s: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.webhook_token = webhook_token or ""
        self.base_url = (
            "https://api.asaas.com/v3"
            if environment == "production"
            else "https://api-sandbox.asaas.com/v3"
        )
        self.timeout_s = timeout_s
        self.transport = transport

    def _headers(self) -> dict[str, str]:
        return {
            "access_token": self.api_key,
            "User-Agent": settings.app_slug,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=self._headers(),
            timeout=self.timeout_s,
            transport=self.transport,
        )

    def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        del raw_body
        if not self.webhook_token:
            return False
        token = ""
        for k, v in headers.items():
            if k.lower() == "asaas-access-token":
                token = v.strip()
                break
        if not token:
            return False
        return hmac.compare_digest(token, self.webhook_token)

    def parse_webhook(self, raw_body: bytes) -> ParsedWebhookEvent:
        data = cast(dict[str, Any], json.loads(raw_body.decode("utf-8")))
        event_id = str(data.get("id") or "").strip()
        event_type = str(data.get("event") or "").strip()
        if not event_id or not event_type:
            raise ValueError("payload Asaas sem id/event")

        payment = (
            cast(dict[str, Any], data["payment"]) if isinstance(data.get("payment"), dict) else {}
        )
        subscription = (
            cast(dict[str, Any], data["subscription"])
            if isinstance(data.get("subscription"), dict)
            else {}
        )

        ext_sub = payment.get("subscription") or subscription.get("id")
        ext_cust = payment.get("customer") or subscription.get("customer")
        ext_ref = payment.get("externalReference") or subscription.get("externalReference")
        billing_type = payment.get("billingType") or subscription.get("billingType")
        raw_status = payment.get("status") or subscription.get("status")
        due_date = _parse_asaas_date(payment.get("dueDate") or subscription.get("nextDueDate"))

        return ParsedWebhookEvent(
            event_id=event_id,
            event_type=event_type,
            external_subscription_id=str(ext_sub) if ext_sub else None,
            external_customer_id=str(ext_cust) if ext_cust else None,
            external_reference=str(ext_ref) if ext_ref else None,
            billing_type=str(billing_type) if billing_type else None,
            current_period_end=due_date,
            raw_status=str(raw_status) if raw_status else None,
        )

    async def ensure_customer(
        self,
        *,
        org_id: UUID,
        name: str,
        email: str,
        cpf_cnpj: str | None = None,
    ) -> str:
        async with self._client() as client:
            lookup = await client.get("/customers", params={"externalReference": str(org_id)})
            if lookup.status_code == 200:
                items = cast(list[dict[str, Any]], lookup.json().get("data") or [])
                if items and items[0].get("id"):
                    return str(items[0]["id"])

            payload: dict[str, Any] = {
                "name": name.strip()[:120],
                "email": email.strip(),
                "externalReference": str(org_id),
            }
            if cpf_cnpj:
                payload["cpfCnpj"] = "".join(ch for ch in cpf_cnpj if ch.isdigit())

            created = await client.post("/customers", json=payload)
            if created.status_code not in {200, 201}:
                raise BillingProviderError(f"Asaas customer error ({created.status_code})")
            cust_id = created.json().get("id")
            if not cust_id:
                raise BillingProviderError("Asaas não retornou customer id")
            return str(cust_id)

    async def create_subscription(
        self,
        *,
        org_id: UUID,
        customer_id: str,
        plan: PlanDefinition,
        billing_type: BillingType,
    ) -> CreatedSubscription:
        next_due = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
        payload = {
            "customer": customer_id,
            "billingType": billing_type,
            "value": round(plan.price_brl_cents / 100, 2),
            "cycle": plan.cycle,
            "nextDueDate": next_due,
            "description": f"{settings.app_name} — Plano {plan.name}",
            "externalReference": f"org:{org_id}:plan:{plan.code}",
        }
        async with self._client() as client:
            resp = await client.post("/subscriptions", json=payload)
            if resp.status_code not in {200, 201}:
                raise BillingProviderError(f"Asaas subscription error ({resp.status_code})")
            sub_data = cast(dict[str, Any], resp.json())
            sub_id = str(sub_data.get("id") or "")
            if not sub_id:
                raise BillingProviderError("Asaas não retornou subscription id")

            invoice_url: str | None = None
            pay_resp = await client.get(f"/subscriptions/{sub_id}/payments", params={"limit": 1})
            if pay_resp.status_code == 200:
                payments = cast(list[dict[str, Any]], pay_resp.json().get("data") or [])
                if payments and isinstance(payments[0].get("invoiceUrl"), str):
                    invoice_url = str(payments[0]["invoiceUrl"])

        return CreatedSubscription(
            external_customer_id=customer_id,
            external_subscription_id=sub_id,
            status=str(sub_data.get("status") or "ACTIVE"),
            invoice_url=invoice_url,
            billing_type=billing_type,
        )

    async def cancel_subscription(self, external_subscription_id: str) -> None:
        async with self._client() as client:
            resp = await client.delete(f"/subscriptions/{external_subscription_id}")
            if resp.status_code not in {200, 204, 404}:
                raise BillingProviderError(f"Asaas cancel error ({resp.status_code})")


class NoopBillingProvider:
    name = "none"

    def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> bool:
        del headers, raw_body
        return False

    def parse_webhook(self, raw_body: bytes) -> ParsedWebhookEvent:
        del raw_body
        raise BillingNotConfiguredError("billing provider not configured")

    async def ensure_customer(
        self,
        *,
        org_id: UUID,
        name: str,
        email: str,
        cpf_cnpj: str | None = None,
    ) -> str:
        del org_id, name, email, cpf_cnpj
        raise BillingNotConfiguredError("billing provider not configured")

    async def create_subscription(
        self,
        *,
        org_id: UUID,
        customer_id: str,
        plan: PlanDefinition,
        billing_type: BillingType,
    ) -> CreatedSubscription:
        del org_id, customer_id, plan, billing_type
        raise BillingNotConfiguredError("billing provider not configured")

    async def cancel_subscription(self, external_subscription_id: str) -> None:
        del external_subscription_id
        raise BillingNotConfiguredError("billing provider not configured")


def get_billing_provider(provider_name: str | None = None) -> BillingProvider:
    selected = (provider_name or settings.billing_provider).strip().lower()
    if selected == "asaas":
        if not settings.asaas_api_key:
            raise BillingNotConfiguredError("ASAAS_API_KEY não configurada")
        return AsaasProvider(
            api_key=settings.asaas_api_key,
            webhook_token=settings.asaas_webhook_token,
            environment=settings.asaas_environment,
            timeout_s=settings.asaas_timeout_seconds,
        )
    if selected in {"", "none"}:
        return NoopBillingProvider()
    raise BillingNotConfiguredError(f"provedor desconhecido: {selected}")
