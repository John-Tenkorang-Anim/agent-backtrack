"""Timeline, transaction detail and sessions."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, Query

from backtrack import queries
from backtrack.api.common import ApiError, ExactJSONResponse, get_conn, ok
from backtrack.api.schemas import SessionOut, Timeline, TransactionDetail

router = APIRouter(prefix="/api", tags=["timeline"])
Conn = psycopg.Connection[Any]


@router.get("/timeline", response_model=Timeline)
def timeline(
    actor: str | None = None,
    kind: Literal["human", "app", "agent", "backtrack"] | None = None,
    session_id: str | None = None,
    table: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    flagged_only: bool = False,
    cursor: int | None = None,
    limit: int = Query(50, ge=1, le=500),
    conn: Conn = Depends(get_conn),
) -> ExactJSONResponse:
    """Transactions, newest first. Pass `next_cursor` back as `cursor` for the next page."""
    return ok(
        queries.timeline(
            conn,
            actor=actor,
            kind=kind,
            session_id=session_id,
            table=table,
            since=since,
            until=until,
            flagged_only=flagged_only,
            cursor=cursor,
            limit=limit,
        )
    )


@router.get("/transactions/{txid}", response_model=TransactionDetail)
def transaction(txid: int, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """All changes in one transaction, with field-level diffs."""
    tx = queries.transaction(conn, txid)
    if tx is None:
        raise ApiError(404, "not_found", f"No captured changes in transaction {txid}.")
    return ok(tx)


@router.get("/sessions", response_model=list[SessionOut])
def sessions(
    limit: int = Query(200, ge=1, le=1000), conn: Conn = Depends(get_conn)
) -> ExactJSONResponse:
    """Sessions with totals, flags, blocked attempts and undo status."""
    return ok(queries.sessions(conn, limit))
