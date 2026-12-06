"""Validate LLM-generated SQL before it runs (SPEC 9.1 step 3).

Rules: exactly one statement; it must be a query (SELECT, set operations, CTEs); no DML or DDL
anywhere in the tree (including data-modifying CTEs and SELECT INTO); no row locks; no denied
functions. The result is wrapped as ``SELECT * FROM (<sql>) AS q LIMIT 200``.

This is one of two layers. The query then runs as backtrack_reader, whose role has no write
privileges, in a READ ONLY transaction with a statement timeout (see nl2sql.execute_readonly).
"""

from __future__ import annotations

import logging

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

ROW_LIMIT = 200
logging.getLogger("sqlglot").setLevel(logging.ERROR)  # unparseable input is rejected below anyway

DENIED_FUNCTIONS = frozenset(
    {
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_promote",
        "pg_switch_wal",
        "pg_create_restore_point",
        "pg_notify",
        "set_config",
        "nextval",
        "setval",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "cursor_to_xml",
        "table_to_xml",
        "database_to_xml",
        "schema_to_xml",
        "current_setting",
        "txid_current",
    }
)
DENIED_PREFIXES = (
    "dblink",
    "lo_",
    "pg_ls_",
    "pg_read_",
    "pg_advisory",
    "pg_try_advisory",
    "pg_file",
    "pg_logdir",
    "pg_replication",
    "pg_logical",
    "pg_drop_",
    "pg_create_",
)

_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    t
    for t in (
        getattr(exp, name, None)
        for name in (
            "Insert",
            "Update",
            "Delete",
            "Merge",
            "Create",
            "Drop",
            "Alter",
            "AlterTable",
            "TruncateTable",
            "Command",
            "Copy",
            "Grant",
            "Revoke",
            "Set",
            "Transaction",
            "Commit",
            "Rollback",
            "Into",
            "Lock",
            "LoadData",
            "Use",
            "Pragma",
            "Analyze",
        )
    )
    if isinstance(t, type)
)


class ValidationError(ValueError):
    pass


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def validate(query: str) -> exp.Query:
    """Parse and check one read-only query; return its AST. Raises ValidationError."""
    text = query.strip().rstrip(";").strip()
    if not text:
        raise ValidationError("empty query")
    try:
        statements = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except ParseError as e:
        raise ValidationError(f"could not parse SQL: {e}") from e
    if len(statements) != 1:
        raise ValidationError(f"expected exactly one statement, got {len(statements)}")
    stmt = statements[0]
    if not isinstance(stmt, exp.Query):
        raise ValidationError(f"only SELECT queries are allowed, got {stmt.key.upper()}")
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise ValidationError(f"{node.key.upper()} is not allowed in a read-only question")
        if isinstance(node, exp.Func):
            name = _function_name(node)
            if name in DENIED_FUNCTIONS or name.startswith(DENIED_PREFIXES):
                raise ValidationError(f"function {name}() is not allowed")
    if stmt.args.get("locks"):
        raise ValidationError("row locks (FOR UPDATE/SHARE) are not allowed")
    return stmt


def wrap_with_limit(stmt: exp.Query, limit: int = ROW_LIMIT) -> str:
    """SELECT * FROM (<sql>) AS q LIMIT <limit>, built on the AST (never by string pasting)."""
    sub = exp.Subquery(this=stmt.copy(), alias=exp.TableAlias(this=exp.to_identifier("q")))
    wrapped = exp.select("*").from_(sub).limit(limit)
    # comments=False: model-written comments never reach the server (defense in depth; sqlglot
    # already escapes "*/" inside them).
    return wrapped.sql(dialect="postgres", comments=False)


def validate_and_wrap(query: str, limit: int = ROW_LIMIT) -> str:
    return wrap_with_limit(validate(query), limit)
