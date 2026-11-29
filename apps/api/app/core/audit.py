"""Auditoria transacional append-only (`audit_logs`) sem PII."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.observability import current_trace_id

_AUDIT_REDACT_KEYS = frozenset(
    {
        "body",
        "cpf",
        "current_password",
        "email",
        "full_name",
        "html",
        "new_password",
        "password",
        "password_hash",
        "phone",
        "secret",
        "text",
        "token",
        "totp_secret",
        "totp_secret_enc",
    }
)

_INSERT_AUDIT_SQL = text(
    """
    INSERT INTO audit_logs (entity_type, entity_id, action, actor_id, org_id, trace_id, metadata)
    VALUES (:entity_type, :entity_id, :action, :actor_id, :org_id, :trace_id, CAST(:metadata AS jsonb))
    """
)


def sanitize_audit_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Remove chaves com PII/segredos antes de gravar metadata em `audit_logs`."""
    if not metadata:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in metadata.items():
        if key.strip().lower() in _AUDIT_REDACT_KEYS:
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, Mapping):
            cleaned[key] = sanitize_audit_metadata(cast(Mapping[str, Any], value))
        else:
            cleaned[key] = value
    return cleaned


async def set_audit_actor(
    session: AsyncSession,
    actor_id: UUID | None,
    *,
    org_id: UUID | None = None,
) -> None:
    """Define GUCs locais (`SET LOCAL`) na transação para triggers `audit_row_changes()`."""
    if actor_id is not None:
        await session.execute(
            text("SELECT set_config('app.actor_id', :actor_id, true)"),
            {"actor_id": str(actor_id)},
        )
    if org_id is not None:
        await session.execute(
            text("SELECT set_config('app.org_id', :org_id, true)"),
            {"org_id": str(org_id)},
        )
    trace_id = current_trace_id()
    if trace_id is not None:
        await session.execute(
            text("SELECT set_config('app.trace_id', :trace_id, true)"),
            {"trace_id": trace_id},
        )


async def record_audit(
    session: AsyncSession,
    *,
    entity_type: str,
    action: str,
    entity_id: UUID | None = None,
    actor_id: UUID | None = None,
    org_id: UUID | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """Registra evento de auditoria append-only dentro da transação corrente."""
    safe_meta = sanitize_audit_metadata(metadata)
    await session.execute(
        _INSERT_AUDIT_SQL,
        {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "actor_id": actor_id,
            "org_id": org_id,
            "trace_id": current_trace_id(),
            "metadata": json.dumps(safe_meta, default=str),
        },
    )
