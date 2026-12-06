"""Row history and story."""

from __future__ import annotations

import json
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, Query

from backtrack import queries
from backtrack.api.common import ApiError, ExactJSONResponse, get_conn, get_llm, ok
from backtrack.api.schemas import RowHistory, Story
from backtrack.ask.llm import LLM
from backtrack.ask.story import story as tell_story

router = APIRouter(prefix="/api/rows", tags=["rows"])
Conn = psycopg.Connection[Any]

PK_HELP = 'Primary key as JSON, e.g. {"id": 812}'


def _history(conn: Conn, schema: str, table: str, pk: str) -> dict[str, Any]:
    try:
        parsed = json.loads(pk)
    except json.JSONDecodeError as e:
        raise ApiError(422, "invalid_pk", f"pk must be a JSON object: {e}") from e
    if not isinstance(parsed, dict) or not parsed:
        raise ApiError(422, "invalid_pk", "pk must be a non-empty JSON object")
    history = queries.row_history(conn, schema, table, pk)
    if history is None:
        raise ApiError(404, "not_found", f"No row or history for {schema}.{table} {pk}.")
    return history


@router.get("/{schema}/{table}/history", response_model=RowHistory)
def history(
    schema: str,
    table: str,
    pk: str = Query(..., description=PK_HELP),
    conn: Conn = Depends(get_conn),
) -> ExactJSONResponse:
    """Every version of one row, following primary-key changes."""
    return ok(_history(conn, schema, table, pk))


@router.get("/{schema}/{table}/story", response_model=Story)
def story(
    schema: str,
    table: str,
    pk: str = Query(..., description=PK_HELP),
    conn: Conn = Depends(get_conn),
    llm: LLM = Depends(get_llm),
) -> ExactJSONResponse:
    """A short narrative of the row's history (LLM, with a template fallback) + the events."""
    return ok(tell_story(llm, _history(conn, schema, table, pk)))
