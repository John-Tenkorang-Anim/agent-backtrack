"""Health, tables and guardrail policies."""

from __future__ import annotations

from typing import Any, LiteralString

import psycopg
from fastapi import APIRouter, Depends, Query, Request

from backtrack import install as inst
from backtrack import queries, retention
from backtrack.api.common import ApiError, ExactJSONResponse, get_conn, ok
from backtrack.api.schemas import DdlEntry, Health, PolicyUpdate, PruneRequest, TrackRequest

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
            ddl_log = False
            if installed:
                tracked = int(scalar(conn, "select count(*) from backtrack.tracked_tables"))
                event_trigger = bool(
                    scalar(
                        conn,
                        "select exists (select 1 from pg_event_trigger"
                        " where evtname = 'backtrack_guard_ddl')",
                    )
                )
                ddl_log = bool(
                    scalar(
                        conn,
                        "select exists (select 1 from pg_event_trigger"
                        " where evtname = 'backtrack_log_ddl')",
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
            "ddl_log": ddl_log,
            "server_version": version,
            "llm": llm,
        }
    )


@router.get("/tables")
def tables(conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Tracked tables, untracked tables with a row key, and skipped tables (no usable key)."""
    return ok(queries.tables(conn))


@router.post("/tables/track")
def track(body: TrackRequest, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Track one table ({schema, table}) or every table with a row key in a schema ({schema})."""
    try:
        if body.table:
            inst.track_table(conn, body.schema_name, body.table)
        else:
            inst.track_schema(conn, body.schema_name)  # keyless tables appear under "skipped"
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


@router.get("/ddl", response_model=list[DdlEntry])
def ddl(
    limit: int = Query(200, ge=1, le=1000), conn: Conn = Depends(get_conn)
) -> ExactJSONResponse:
    """Recorded schema changes (DDL), newest first. Recorded only: undo never reverses DDL."""
    return ok(queries.ddl_entries(conn, limit=limit))


@router.post("/admin/prune", response_model=retention.PruneResult)
def prune(body: PruneRequest, conn: Conn = Depends(get_conn)) -> ExactJSONResponse:
    """Delete history older than `older_than`, keeping every session that is still undoable.

    Dry run by default: send `dry_run: false` to delete.
    """
    try:
        age = retention.parse_age(body.older_than)
    except ValueError as e:
        raise ApiError(422, "bad_age", str(e)) from e
    return ok(retention.prune(conn, age, dry_run=body.dry_run).model_dump())
