"""Testes de integração de LISTEN/NOTIFY com PostgreSQL 18 real."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.realtime import RealtimeBroker, publish_event

pytestmark = pytest.mark.integration


async def test_pg_notify_delivers_only_after_commit(
    db_session: AsyncSession,
    _migrated_test_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "database_url", _migrated_test_database)
    monkeypatch.setattr(settings, "sse_enabled", True)

    broker = RealtimeBroker(channel=settings.sse_channel, max_per_user=5)
    uid = uuid4()
    org_id = uuid4()
    await broker.start()
    try:
        # Aguarda o listener conectar
        for _ in range(40):
            if broker._conn is not None:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        async with broker.subscribe(user_id=uid, active_org_id=org_id) as queue:
            await publish_event(
                db_session,
                event_type="test.rolled_back",
                org_id=org_id,
                user_id=uid,
            )
            await db_session.rollback()
            await asyncio.sleep(0.15)
            assert queue.empty()

            entity_id = uuid4()
            await publish_event(
                db_session,
                event_type="file.uploaded",
                org_id=org_id,
                user_id=uid,
                entity_id=entity_id,
            )
            await db_session.commit()

            ev = await asyncio.wait_for(queue.get(), timeout=3.0)
            assert ev.type == "file.uploaded"
            assert ev.org_id == str(org_id)
            assert ev.entity_id == str(entity_id)
    finally:
        await broker.stop()
