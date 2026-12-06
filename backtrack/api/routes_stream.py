"""Server-sent events: one `tx` event per committed transaction (LISTEN backtrack_changes)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api", tags=["stream"])

KEEPALIVE_SECONDS = 15.0


async def tx_events(dsn: str, request: Request | None = None) -> AsyncIterator[str]:
    """NOTIFY is delivered only on commit, and capture() sends one per transaction."""
    conn = await psycopg.AsyncConnection.connect(dsn, autocommit=True)
    try:
        await conn.execute("listen backtrack_changes")
        yield "event: ready\ndata: {}\n\n"
        while request is None or not await request.is_disconnected():
            async for note in conn.notifies(timeout=KEEPALIVE_SECONDS):
                try:
                    txid = int(note.payload)
                except ValueError:
                    continue
                yield f"event: tx\ndata: {json.dumps({'txid': txid})}\n\n"
            yield ": keepalive\n\n"
    finally:
        await conn.close()


@router.get("/stream")
async def stream(request: Request) -> StreamingResponse:
    return StreamingResponse(
        tx_events(request.app.state.settings.database_url, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
