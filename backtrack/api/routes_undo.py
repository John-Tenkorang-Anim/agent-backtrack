"""Undo preview/apply and past undos."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, Query, Request

from backtrack import queries
from backtrack.api.common import ApiError, ExactJSONResponse, get_conn, ok
from backtrack.undo import ApplyRequest, Selector, UndoPreview, UndoResult
from backtrack.undo import apply as undo_apply
from backtrack.undo import preview as undo_preview

router = APIRouter(prefix="/api", tags=["undo"])
Conn = psycopg.Connection[Any]


@router.post("/undo/preview", response_model=UndoPreview)
def preview(
    selector: Selector,
    offset: int = Query(0, ge=0),
    limit: int | None = Query(500, ge=1, description="Rows per page (counts and hash cover all)"),
    conn: Conn = Depends(get_conn),
) -> ExactJSONResponse:
    """Dry-run preview: per-row plan, conflicts, SQL, and the preview_hash apply needs."""
    return ok(undo_preview(conn, selector, offset=offset, limit=limit))


@router.post(
    "/undo/apply",
    response_model=UndoResult,
    responses={409: {"description": "Data changed since preview"}},
)
def apply(
    body: ApplyRequest, request: Request, conn: Conn = Depends(get_conn)
) -> ExactJSONResponse:
    """Apply atomically. 409 if the data changed since the preview."""
    created_by = request.headers.get("x-backtrack-user", "api")
    return ok(undo_apply(conn, body, created_by=created_by))


@router.get("/undos")
def undos(
    limit: int = Query(100, ge=1, le=1000), conn: Conn = Depends(get_conn)
) -> ExactJSONResponse:
    """Past undo operations (applied and failed), newest first."""
    return ok(queries.undos(conn, limit))


@router.get("/undos/{undo_id}")
def undo(undo_id: str, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    try:
        row = queries.undo(conn, undo_id)
    except psycopg.errors.InvalidTextRepresentation as e:
        raise ApiError(404, "not_found", f"No undo {undo_id}.") from e
    if row is None:
        raise ApiError(404, "not_found", f"No undo {undo_id}.")
    return ok(row)
