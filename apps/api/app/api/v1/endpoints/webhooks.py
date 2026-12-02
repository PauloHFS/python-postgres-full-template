"""Endpoint de ingestão idempotente de webhooks externos."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.api.deps import DB
from app.core.ratelimit import rate_limit
from app.services import webhooks as webhooks_service

router = APIRouter()


class WebhookAckOut(BaseModel):
    received: bool
    duplicate: bool = False


@router.post(
    "/{provider}",
    response_model=WebhookAckOut,
    dependencies=[Depends(rate_limit("webhooks.ingest", limit=120, window_s=60))],
)
async def ingest_webhook(provider: str, request: Request, session: DB) -> WebhookAckOut:
    raw_body = await request.body()
    headers = {k: v for k, v in request.headers.items()}
    duplicate, _ = await webhooks_service.ingest_webhook(
        session,
        provider_name=provider,
        headers=headers,
        raw_body=raw_body,
    )
    return WebhookAckOut(received=True, duplicate=duplicate)
