"""Session tagging for apps and agents (SPEC Section 7).

    from backtrack.sdk import agent_session

    with psycopg.connect(AGENT_DSN, autocommit=True) as conn:
        with agent_session(conn, actor="cleanup-agent", session_id="cleanup-2026-12-06"):
            conn.execute("update orders set ...")

Every change made on the connection inside the block is recorded with that actor and session.
Guardrail blocks (DDL, TRUNCATE, row limits) roll back with the offending transaction, so the SDK
logs them afterwards in backtrack.blocked_attempts through a separate admin connection, then
re-raises. Agent logins are always recorded as actor_kind='agent', whatever `kind` says.
"""

from __future__ import annotations

import contextlib
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg import pq, sql

from backtrack.config import get_settings

GUARDRAIL_PREFIX = "Blocked by Agent Backtrack:"
GUARDRAIL_SQLSTATE = "42501"  # insufficient_privilege: our guards and Postgres' own denials

_last_query: weakref.WeakKeyDictionary[psycopg.Connection[Any], str] = weakref.WeakKeyDictionary()
_SETTINGS = ("backtrack.actor", "backtrack.actor_kind", "backtrack.session")


def is_guardrail_error(err: BaseException) -> bool:
    """A Backtrack guardrail block, or a privilege denial (guardrail layer 1)."""
    if not isinstance(err, psycopg.Error):
        return False
    message = (err.diag.message_primary or "") if err.diag else ""
    return message.startswith(GUARDRAIL_PREFIX) or err.sqlstate == GUARDRAIL_SQLSTATE


def _in_own_transaction(conn: psycopg.Connection[Any]) -> bool:
    return not conn.autocommit and conn.info.transaction_status == pq.TransactionStatus.IDLE


def _set_tags(conn: psycopg.Connection[Any], values: dict[str, str]) -> None:
    """Connection-scoped set_config(..., false). A session-level SET is reverted if its
    transaction rolls back, so on a non-autocommit connection we commit our own transaction."""
    own = _in_own_transaction(conn)
    conn.execute(
        "select set_config(%s, %s, false), set_config(%s, %s, false), set_config(%s, %s, false)",
        [x for k in _SETTINGS for x in (k, values.get(k, ""))],
    )
    if own:
        conn.commit()


def _get_tags(conn: psycopg.Connection[Any]) -> dict[str, str]:
    own = _in_own_transaction(conn)
    row = conn.execute(
        "select coalesce(current_setting(%s, true), ''), coalesce(current_setting(%s, true), ''),"
        " coalesce(current_setting(%s, true), '')",
        list(_SETTINGS),
    ).fetchone()
    if own:
        conn.commit()
    assert row is not None
    return dict(zip(_SETTINGS, row, strict=True))


def _query_text(conn: psycopg.Connection[Any], query: Any) -> str:
    if isinstance(query, sql.Composable):
        return query.as_string(conn)
    if isinstance(query, bytes):
        return query.decode(errors="replace")
    return str(query)


def _recording_factory(
    conn: psycopg.Connection[Any], base: type[Any], log: Callable[[psycopg.Error], None]
) -> type[Any]:
    """A subclass of the connection's cursor class that logs guardrail errors where they're
    raised, so they're recorded even when the agent's own code catches them."""

    def wrap(method: str) -> Callable[..., Any]:
        original = getattr(base, method)

        def run(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
            with contextlib.suppress(Exception):  # bookkeeping must never break the query
                _last_query[conn] = _query_text(conn, query)
            try:
                return original(self, query, *args, **kwargs)
            except psycopg.Error as err:
                log(err)
                raise

        return run

    return type(
        f"BacktrackRecording{base.__name__}",
        (base,),
        {"execute": wrap("execute"), "executemany": wrap("executemany")},
    )


def record_blocked_attempt(
    *,
    db_role: str,
    actor: str | None,
    session_id: str | None,
    sqlstate: str | None,
    message: str,
    statement: str | None,
    admin_dsn: str | None = None,
) -> None:
    with psycopg.connect(admin_dsn or get_settings().database_url, autocommit=True) as admin:
        admin.execute(
            "insert into backtrack.blocked_attempts"
            " (db_role, actor, session_id, sqlstate, message, statement)"
            " values (%s, %s, %s, %s, %s, %s)",
            [db_role, actor, session_id, sqlstate, message, statement],
        )


@contextmanager
def agent_session(
    conn: psycopg.Connection[Any],
    actor: str,
    session_id: str | None = None,
    kind: str = "agent",
    *,
    admin_dsn: str | None = None,
) -> Iterator[str]:
    """Tag all changes on this connection with actor/session until exit; yields the session id.

    Uses set_config(..., false) (connection-scoped) and restores the previous values on exit.
    Catches Backtrack guardrail errors, records them in backtrack.blocked_attempts via a
    separate admin connection, then re-raises.
    """
    session_id = session_id or f"{actor}-{uuid.uuid4().hex[:8]}"

    def log(err: BaseException) -> None:
        if not isinstance(err, psycopg.Error) or not is_guardrail_error(err):
            return
        if getattr(err, "_backtrack_logged", False):
            return
        err._backtrack_logged = True  # type: ignore[attr-defined]
        # Logging is best effort; the original error is what matters.
        with contextlib.suppress(psycopg.Error):
            record_blocked_attempt(
                db_role=conn.info.user,
                actor=actor,
                session_id=session_id,
                sqlstate=err.sqlstate,
                message=(err.diag.message_primary or str(err)),
                statement=_last_query.get(conn),
                admin_dsn=admin_dsn,
            )

    previous = _get_tags(conn)
    _set_tags(
        conn,
        {"backtrack.actor": actor, "backtrack.actor_kind": kind, "backtrack.session": session_id},
    )
    base_factory = conn.cursor_factory
    conn.cursor_factory = _recording_factory(conn, base_factory, log)
    try:
        yield session_id
    except psycopg.Error as err:
        log(err)  # e.g. raised by commit() rather than a cursor
        raise
    finally:
        conn.cursor_factory = base_factory
        if not conn.closed:
            if conn.info.transaction_status == pq.TransactionStatus.INERROR:
                conn.rollback()  # the failed transaction can't commit anyway
            _set_tags(conn, previous)


def tag_transaction(
    conn: psycopg.Connection[Any], actor: str, kind: str = "app", session_id: str | None = None
) -> None:
    """SET LOCAL equivalents for the current transaction only (for web apps, poolers).

    Call it inside a transaction: ``with conn.transaction(): tag_transaction(conn, ...); ...``.
    """
    if conn.autocommit and conn.info.transaction_status == pq.TransactionStatus.IDLE:
        raise RuntimeError("tag_transaction() must be called inside a transaction")
    conn.execute(
        "select set_config('backtrack.actor', %s, true), set_config('backtrack.actor_kind', %s, true),"
        " set_config('backtrack.session', coalesce(%s, ''), true)",
        [actor, kind, session_id],
    )
