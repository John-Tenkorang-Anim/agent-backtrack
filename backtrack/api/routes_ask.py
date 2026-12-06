"""Ask: plain-English questions answered with validated, read-only SQL."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends

from backtrack.api.common import (
    ApiError,
    ExactJSONResponse,
    get_conn,
    get_llm,
    get_settings_dep,
    ok,
)
from backtrack.api.schemas import AskRequest, AskResponse
from backtrack.ask.llm import LLM
from backtrack.ask.nl2sql import AskError, ask
from backtrack.ask.schema_context import schema_context
from backtrack.config import Settings

router = APIRouter(prefix="/api", tags=["ask"])


@router.post("/ask", response_model=AskResponse)
def ask_endpoint(
    body: AskRequest,
    conn: psycopg.Connection[Any] = Depends(get_conn),
    llm: LLM = Depends(get_llm),
    settings: Settings = Depends(get_settings_dep),
) -> ExactJSONResponse:
    try:
        result = ask(llm, schema_context(conn), settings.reader_database_url, body.question)
    except AskError as e:
        raise ApiError(422, "ask_failed", e.message, {"sql": e.sql, "attempts": e.attempts}) from e
    return ok(
        {
            "question": result.question,
            "sql": result.sql,
            "executed_sql": result.executed_sql,
            "reasoning": result.reasoning,
            "columns": result.columns,
            "rows": result.rows,
            "answer": result.answer,
            "attempts": result.attempts,
            "truncated": result.truncated,
        }
    )
