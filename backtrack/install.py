"""Install the backtrack schema (sql/*.sql, in order) and track tables."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from backtrack.config import get_settings

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def sql_files() -> list[Path]:
    return sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def install(conn: psycopg.Connection[Any], reader_dsn: str | None = None) -> list[str]:
    """Apply every sql/NNN_*.sql file in order, each in its own transaction (all idempotent).

    Returns the warnings Postgres raised (e.g. the DDL event trigger needs a superuser).
    """
    notices: list[str] = []

    def on_notice(diag: psycopg.errors.Diagnostic) -> None:
        msg = diag.message_primary
        if diag.severity in ("WARNING", "NOTICE") and msg and "already exists" not in msg:
            notices.append(msg)

    conn.add_notice_handler(on_notice)
    try:
        for path in sql_files():
            with conn.transaction():
                # The DDL log (sql/005) skips Backtrack's own install, like track_table's DDL.
                conn.execute("select set_config('backtrack.internal', 'on', true)")
                conn.execute(path.read_text())  # trusted, static file
        _set_reader_password(conn, reader_dsn or get_settings().reader_database_url)
    finally:
        conn.remove_notice_handler(on_notice)
    return notices


def _set_reader_password(conn: psycopg.Connection[Any], reader_dsn: str) -> None:
    info = conninfo_to_dict(reader_dsn)
    password = info.get("password")
    if info.get("user") != "backtrack_reader" or not password:
        return
    # ALTER ROLE takes no bind parameters, so the value is quoted by psycopg's sql.Literal.
    with conn.transaction():
        conn.execute(
            sql.SQL("alter role backtrack_reader password {}").format(sql.Literal(str(password)))
        )


def is_installed(conn: psycopg.Connection[Any]) -> bool:
    row = conn.execute("select to_regprocedure('backtrack.capture()') is not null").fetchone()
    return bool(row and row[0])


def track_schema(conn: psycopg.Connection[Any], schema: str) -> list[str]:
    """Track all tables with a row key in `schema`; return the skipped tables (no usable key)."""
    with conn.transaction():
        row = conn.execute("select backtrack.track_schema(%s)", [schema]).fetchone()
    return list(row[0]) if row and row[0] else []


def track_table(conn: psycopg.Connection[Any], schema: str, table: str) -> None:
    target = sql.Identifier(schema, table).as_string(conn)
    with conn.transaction():
        conn.execute("select backtrack.track_table(%s::regclass)", [target])


def untrack_table(conn: psycopg.Connection[Any], schema: str, table: str) -> None:
    target = sql.Identifier(schema, table).as_string(conn)
    with conn.transaction():
        conn.execute("select backtrack.untrack_table(%s::regclass)", [target])
