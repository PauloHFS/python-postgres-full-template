"""Modelos ORM de Webhooks idempotentes (`WebhookEvent`) e Assinaturas (`OrgSubscription`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UpdatedAt, UuidPK


class WebhookEvent(Base):
    """Registro idempotente de eventos de webhook recebidos de gateways externos."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_webhook_events_provider_event"),
        CheckConstraint(
            "status IN ('pending', 'processed', 'failed', 'ignored')",
            name="ck_webhook_events_status",
        ),
        Index("ix_webhook_events_status_received", "status", "received_at"),
    )

    id: Mapped[UuidPK]
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    event_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrgSubscription(Base):
    """Assinatura e entitlements efetivos por organização."""

    __tablename__ = "org_subscriptions"
    __table_args__ = (
        UniqueConstraint("org_id", name="uq_org_subscriptions_org_id"),
        CheckConstraint(
            "status IN ('trialing', 'active', 'past_due', 'canceled', 'unpaid')",
            name="ck_org_subscriptions_status",
        ),
        Index(
            "ix_org_subscriptions_ext_sub",
            "external_subscription_id",
            unique=True,
            postgresql_where=text("external_subscription_id IS NOT NULL"),
        ),
        Index(
            "ix_org_subscriptions_ext_cust",
            "external_customer_id",
            unique=True,
            postgresql_where=text("external_customer_id IS NOT NULL"),
        ),
    )

    id: Mapped[UuidPK]
    org_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(
        Text, nullable=False, default="manual", server_default="manual"
    )
    external_customer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_subscription_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_code: Mapped[str] = mapped_column(
        Text, nullable=False, default="free", server_default="free"
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="active", server_default="active"
    )
    billing_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    entitlement_overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
