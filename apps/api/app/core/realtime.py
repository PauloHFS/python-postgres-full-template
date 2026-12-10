"""Broker SSE em tempo real apoiado por PostgreSQL LISTEN/NOTIFY.

Mantém uma única conexão `asyncpg` direta por processo Uvicorn (nunca via pooler
em transaction mode) e faz fan-out em memória para os assinantes SSE filtrados
por `user_id` / `org_id`. Payloads nunca carregam PII.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from uuid import UUID

import asyncpg
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import split_asyncpg_dsn_and_ssl

log = get_logger("realtime")

_QUEUE_MAXSIZE = 64


class TooManyConnectionsError(RuntimeError):
    """Levantada quando o usuário excede o limite de streams SSE simultâneos."""


class _AsyncpgConn(Protocol):
    async def add_listener(self, channel: str, callback: Callable[..., Any]) -> None: ...
    async def remove_listener(self, channel: str, callback: Callable[..., Any]) -> None: ...
    async def execute(self, query: str) -> str: ...
    async def close(self) -> None: ...
    def is_closed(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class RealtimeEvent:
    """Evento não-PII propagado via `pg_notify` e entregue em `text/event-stream`."""

    type: str
    ts: str
    org_id: str | None = None
    user_id: str | None = None
    entity_id: str | None = None

    def matches(self, *, user_id: UUID, active_org_id: UUID | None) -> bool:
        uid = str(user_id)
        if self.user_id is not None and self.user_id == uid:
            return True
        if self.org_id is not None and active_org_id is not None:
            return self.org_id == str(active_org_id)
        return False

    def to_json(self) -> str:
        payload: dict[str, str] = {"type": self.type, "ts": self.ts}
        if self.org_id is not None:
            payload["org_id"] = self.org_id
        if self.user_id is not None:
            payload["user_id"] = self.user_id
        if self.entity_id is not None:
            payload["entity_id"] = self.entity_id
        return json.dumps(payload, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> RealtimeEvent | None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        typed = cast(dict[str, Any], data)
        event_type = typed.get("type")
        ts = typed.get("ts")
        if not isinstance(event_type, str) or not event_type:
            return None
        if not isinstance(ts, str) or not ts:
            ts = datetime.now(UTC).isoformat()
        return cls(
            type=event_type,
            ts=ts,
            org_id=typed["org_id"] if isinstance(typed.get("org_id"), str) else None,
            user_id=typed["user_id"] if isinstance(typed.get("user_id"), str) else None,
            entity_id=typed["entity_id"] if isinstance(typed.get("entity_id"), str) else None,
        )


def format_sse(event_name: str, data: str) -> str:
    """Formata um frame SSE válido (`event:` + `data:` + linha em branco)."""
    safe_name = event_name.replace("\n", "").replace("\r", "")
    safe_data = data.replace("\n", "").replace("\r", "")
    return f"event: {safe_name}\ndata: {safe_data}\n\n"


@dataclass(slots=True, eq=False)
class _Subscriber:
    user_id: UUID
    active_org_id: UUID | None
    queue: asyncio.Queue[RealtimeEvent]


def _direct_asyncpg_dsn_and_args() -> tuple[str, dict[str, Any]]:
    # LISTEN/NOTIFY requer conexão direta (poolers em transaction mode quebram).
    clean_dsn, connect_args = split_asyncpg_dsn_and_ssl(
        settings.database_url_async,
        settings.db_sslmode,
    )
    raw_dsn = clean_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    # asyncpg.connect() aceita `ssl`, mas não `statement_cache_size`/`prepared_statement_cache_size`
    # de SQLAlchemy; filtramos só kwargs válidos para asyncpg.connect.
    allowed = {k: v for k, v in connect_args.items() if k in {"ssl", "statement_cache_size"}}
    return raw_dsn, allowed


class RealtimeBroker:
    """Fan-out em memória alimentado por um listener único de PostgreSQL."""

    def __init__(self, *, channel: str | None = None, max_per_user: int | None = None) -> None:
        self._channel = channel or settings.sse_channel
        self._max_per_user = max_per_user or settings.sse_max_connections_per_user
        self._subscribers: set[_Subscriber] = set()
        self._user_counts: dict[UUID, int] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._conn: _AsyncpgConn | None = None

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def is_stopping(self) -> bool:
        """`True` quando o broker já recebeu sinal de shutdown."""
        return self._stop_event.is_set()

    async def wait_stop(self) -> None:
        """Aguarda o sinal de shutdown; usado pelos streams SSE para encerrar sem esperar heartbeat."""
        await self._stop_event.wait()

    def publish_local(self, event: RealtimeEvent) -> int:
        """Entrega um evento diretamente aos assinantes compatíveis deste processo."""
        delivered = 0
        for sub in list(self._subscribers):
            if not event.matches(user_id=sub.user_id, active_org_id=sub.active_org_id):
                continue
            if sub.queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    sub.queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                sub.queue.put_nowait(event)
                delivered += 1
        return delivered

    def _on_notify(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        event = RealtimeEvent.from_json(payload)
        if event is None:
            log.warning("realtime.invalid_payload")
            return
        self.publish_local(event)

    @contextlib.asynccontextmanager
    async def subscribe(
        self,
        *,
        user_id: UUID,
        active_org_id: UUID | None,
    ) -> AsyncGenerator[asyncio.Queue[RealtimeEvent]]:
        current = self._user_counts.get(user_id, 0)
        if current >= self._max_per_user:
            raise TooManyConnectionsError("too many sse connections")

        sub = _Subscriber(
            user_id=user_id,
            active_org_id=active_org_id,
            queue=asyncio.Queue(maxsize=_QUEUE_MAXSIZE),
        )
        self._subscribers.add(sub)
        self._user_counts[user_id] = current + 1
        try:
            yield sub.queue
        finally:
            self._subscribers.discard(sub)
            remaining = self._user_counts.get(user_id, 1) - 1
            if remaining <= 0:
                self._user_counts.pop(user_id, None)
            else:
                self._user_counts[user_id] = remaining

    async def _listen_once(self) -> None:
        dsn, connect_args = _direct_asyncpg_dsn_and_args()
        conn_raw = await asyncpg.connect(dsn, **connect_args)  # type: ignore[arg-type]
        conn = cast(_AsyncpgConn, conn_raw)
        self._conn = conn
        try:
            await conn.add_listener(self._channel, self._on_notify)
            log.info("realtime.listening", channel=self._channel)
            while not self._stop_event.is_set() and not conn.is_closed():
                # Ping leve mantém o socket vivo e detecta queda do Postgres.
                await asyncio.sleep(15.0)
                if not self._stop_event.is_set():
                    await conn.execute("SELECT 1")
        finally:
            with contextlib.suppress(Exception):
                await conn.remove_listener(self._channel, self._on_notify)
            with contextlib.suppress(Exception):
                await conn.close()
            self._conn = None

    async def _listen_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                await self._listen_once()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — reconexão resiliente em background
                if self._stop_event.is_set():
                    break
                log.warning("realtime.listener_error", error=str(exc), retry_in_s=backoff)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def start(self) -> None:
        if not settings.sse_enabled or self._task is not None:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._listen_loop(), name="realtime-pg-listener")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._conn is not None:
            with contextlib.suppress(Exception):
                await self._conn.close()
            self._conn = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


realtime_broker = RealtimeBroker()


async def publish_event(
    session: AsyncSession,
    *,
    event_type: str,
    org_id: UUID | None = None,
    user_id: UUID | None = None,
    entity_id: UUID | None = None,
) -> None:
    """Emite `pg_notify` dentro da transação SQL corrente (só entrega pós-commit)."""
    if not settings.sse_enabled:
        return
    event = RealtimeEvent(
        type=event_type,
        ts=datetime.now(UTC).isoformat(),
        org_id=str(org_id) if org_id is not None else None,
        user_id=str(user_id) if user_id is not None else None,
        entity_id=str(entity_id) if entity_id is not None else None,
    )
    await session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": settings.sse_channel, "payload": event.to_json()},
    )
