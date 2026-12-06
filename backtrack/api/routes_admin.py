"""Health, tables and guardrail policies."""

from __future__ import annotations

from typing import Any, LiteralString

import psycopg
from fastapi import APIRouter, Depends, Request

from backtrack import install as inst
from backtrack import queries
from backtrack.api.common import ApiError, ExactJSONResponse, get_conn, ok
from backtrack.api.schemas import Health, PolicyUpdate, TrackRequest

router = APIRouter(prefix="/api", tags=["admin"])
Conn = psycopg.Connection[Any]


def scalar(conn: Conn, query: LiteralString) -> Any:
    row = conn.execute(query).fetchone()
    return row[0] if row else None


@router.get("/health", response_model=Health)
def health(request: Request) -> ExactJSONResponse:
    settings = request.app.state.settings
    llm = {"base_url": settings.llm_base_url, "model": settings.llm_model}
    try:
        with request.app.state.pool.connection(timeout=3) as conn:
            installed = inst.is_installed(conn)
            tracked = 0
            event_trigger = False
            if installed:
                tracked = int(scalar(conn, "select count(*) from backtrack.tracked_tables"))
                event_trigger = bool(
                    scalar(
                        conn,
                        "select exists (select 1 from pg_event_trigger"
                        " where evtname = 'backtrack_guard_ddl')",
                    )
                )
            version = conn.info.parameter_status("server_version")
    except Exception as e:  # report, don't crash: the UI shows this in the top bar
        return ok({"ok": False, "database": False, "installed": False, "llm": llm, "error": str(e)})
    return ok(
        {
            "ok": installed,
            "database": True,
            "installed": installed,
            "tracked_tables": tracked,
            "ddl_event_trigger": event_trigger,
            "server_version": version,
            "llm": llm,
        }
    )


@router.get("/tables")
def tables(conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Tracked tables, untracked tables with a primary key, and skipped tables (no PK)."""
    return ok(queries.tables(conn))


@router.post("/tables/track")
def track(body: TrackRequest, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Track one table ({schema, table}) or every table with a PK in a schema ({schema})."""
    try:
        if body.table:
            inst.track_table(conn, body.schema_name, body.table)
        else:
            inst.track_schema(conn, body.schema_name)  # no-PK tables appear under "skipped"
    except psycopg.errors.FeatureNotSupported as e:
        raise ApiError(422, "cannot_track", e.diag.message_primary or str(e)) from e
    except psycopg.errors.UndefinedTable as e:
        raise ApiError(404, "not_found", e.diag.message_primary or str(e)) from e
    return ok(queries.tables(conn))


@router.get("/guardrails")
def guardrails(conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Policies, agent roles with their effective policy, and recent blocked attempts."""
    return ok(queries.guardrails(conn))


@router.put("/guardrails/{role}")
def set_policy(role: str, body: PolicyUpdate, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    try:
        row = queries.set_policy(
            conn, role, body.max_rows_per_statement, body.allow_ddl, body.allow_truncate
        )
    except LookupError as e:
        raise ApiError(404, "not_found", str(e)) from e
    return ok(row)
