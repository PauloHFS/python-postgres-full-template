"""Endpoint SSE (`/api/v1/events/stream`) para atualizações em tempo real."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.api.deps import SessionContext, get_session_context
from app.core.config import settings
from app.core.realtime import TooManyConnectionsError, format_sse, realtime_broker
from app.db.session import SessionLocal

router = APIRouter()


async def _authenticate_for_sse(request: Request) -> SessionContext:
    """Autentica e libera a conexão do pool ANTES de abrir o `StreamingResponse`."""
    async with SessionLocal() as session:
        return await get_session_context(request, session)


SseSession = Annotated[SessionContext, Depends(_authenticate_for_sse)]


async def _event_stream(
    request: Request,
    ctx: SessionContext,
    heartbeat_s: int,
) -> AsyncIterator[str]:
    try:
        async with realtime_broker.subscribe(
            user_id=ctx.user.id,
            active_org_id=ctx.active_org_id,
        ) as queue:
            yield format_sse(
                "connected",
                json.dumps(
                    {
                        "user_id": str(ctx.user.id),
                        "org_id": str(ctx.active_org_id) if ctx.active_org_id else None,
                    }
                ),
            )
            while not realtime_broker.is_stopping:
                if await request.is_disconnected():
                    break
                get_task = asyncio.create_task(queue.get())
                stop_task = asyncio.create_task(realtime_broker.wait_stop())
                try:
                    done, pending = await asyncio.wait(
                        {get_task, stop_task},
                        timeout=float(heartbeat_s),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                    if stop_task in done:
                        break
                    if get_task in done:
                        event = get_task.result()
                        yield format_sse(event.type, event.to_json())
                    else:
                        yield ": ping\n\n"
                except asyncio.CancelledError:
                    for task in (get_task, stop_task):
                        if not task.done():
                            task.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await task
                    raise
    except TooManyConnectionsError:
        yield format_sse("error", json.dumps({"detail": "too many sse connections"}))


@router.get(
    "/stream",
    response_model=None,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events stream",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def stream_events(request: Request, ctx: SseSession) -> StreamingResponse:
    """Abre um canal Server-Sent Events autenticado para o usuário/org ativa."""
    if not settings.sse_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="realtime events disabled",
        )
    if (
        realtime_broker._user_counts.get(ctx.user.id, 0)  # pyright: ignore[reportPrivateUsage]
        >= settings.sse_max_connections_per_user
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many sse connections",
        )
    return StreamingResponse(
        _event_stream(request, ctx, settings.sse_heartbeat_seconds),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
