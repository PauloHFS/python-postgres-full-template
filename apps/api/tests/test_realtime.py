"""Testes unitários do broker SSE em tempo real (`app/core/realtime.py`)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from app.api.v1.endpoints import events
from app.core.realtime import (
    RealtimeBroker,
    RealtimeEvent,
    TooManyConnectionsError,
    format_sse,
)


def test_realtime_event_serialization_and_matching() -> None:
    u1 = uuid4()
    u2 = uuid4()
    org1 = uuid4()
    org2 = uuid4()

    ev_org = RealtimeEvent(
        type="file.uploaded",
        ts="2026-12-02T00:00:00+00:00",
        org_id=str(org1),
        entity_id=str(uuid4()),
    )
    assert ev_org.matches(user_id=u1, active_org_id=org1) is True
    assert ev_org.matches(user_id=u1, active_org_id=org2) is False
    assert ev_org.matches(user_id=u1, active_org_id=None) is False

    ev_user = RealtimeEvent(
        type="session.revoked",
        ts="2026-12-02T00:00:00+00:00",
        user_id=str(u2),
    )
    assert ev_user.matches(user_id=u2, active_org_id=None) is True
    assert ev_user.matches(user_id=u1, active_org_id=org1) is False

    parsed = RealtimeEvent.from_json(ev_org.to_json())
    assert parsed == ev_org
    assert RealtimeEvent.from_json("invalid-json") is None
    assert RealtimeEvent.from_json(json.dumps({"ts": "now"})) is None


def test_format_sse_escapes_newlines() -> None:
    frame = format_sse("file.uploaded\n", '{"ok":true}\r\n')
    assert frame == 'event: file.uploaded\ndata: {"ok":true}\n\n'


async def test_broker_fanout_backpressure_and_connection_limit() -> None:
    broker = RealtimeBroker(channel="test_events", max_per_user=2)
    u1 = uuid4()
    u2 = uuid4()
    org1 = uuid4()

    async with (
        broker.subscribe(user_id=u1, active_org_id=org1) as q1,
        broker.subscribe(user_id=u1, active_org_id=org1) as q2,
        broker.subscribe(user_id=u2, active_org_id=uuid4()) as q_other,
    ):
        assert broker.subscriber_count == 3

        with pytest.raises(TooManyConnectionsError):
            async with broker.subscribe(user_id=u1, active_org_id=org1):
                pass

        broker._on_notify(  # pyright: ignore[reportPrivateUsage]
            None,
            1,
            "test_events",
            RealtimeEvent(
                type="org.member_changed",
                ts="2026-12-02T00:00:00+00:00",
                org_id=str(org1),
            ).to_json(),
        )

        assert q1.get_nowait().type == "org.member_changed"
        assert q2.get_nowait().type == "org.member_changed"
        assert q_other.empty()

        # Backpressure: fila cheia (64 itens) descarta o mais antigo sem travar
        for i in range(70):
            broker.publish_local(
                RealtimeEvent(type=f"ev.{i}", ts="2026-12-02T00:00:00+00:00", user_id=str(u1))
            )
        assert q1.qsize() == 64
        assert q1.get_nowait().type == "ev.6"

    assert broker.subscriber_count == 0


async def test_broker_stop_signals_sse_shutdown() -> None:
    broker = RealtimeBroker(channel="test_events")
    assert broker.is_stopping is False

    waiter = asyncio.create_task(broker.wait_stop())
    await asyncio.sleep(0)
    assert not waiter.done()

    await broker.stop()
    assert broker.is_stopping is True
    await asyncio.wait_for(waiter, timeout=1.0)


async def test_event_stream_reraises_cancelled_error_after_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = RealtimeBroker(channel="test_events")
    monkeypatch.setattr(events, "realtime_broker", broker)

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    ctx = SimpleNamespace(user=SimpleNamespace(id=uuid4()), active_org_id=None)
    stream = events._event_stream(  # pyright: ignore[reportPrivateUsage]
        cast("Any", _FakeRequest()),
        cast("Any", ctx),
        heartbeat_s=30,
    )

    first_frame = await anext(stream)
    assert first_frame.startswith("event: connected\n")
    assert broker.subscriber_count == 1

    async def _next_frame() -> str:
        return await anext(stream)

    next_task = asyncio.create_task(_next_frame())
    await asyncio.sleep(0)
    next_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await next_task

    assert broker.subscriber_count == 0
