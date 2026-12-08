"""Retention: delete old history without breaking any undo that can still be run.

Pruning removes a *prefix* of history, never rows from the middle. The planner judges an undo by
the selected changes and every later change to the same rows (later_change, interleaved_change,
drift), so as long as everything from a session's first change onward survives, its undo is
exactly as safe as before. So:

1. The cutoff is a time: changes from transactions that started before it are candidates.
2. A session with any change at or after the cutoff is kept whole, and so is everything recorded
   after that session's first change (and, in turn, any session that has a change in there). Otherwise a long-running agent session would lose its
   start, and its undo would restore a half-way state; or a change interleaved with it would
   vanish and the conflict check would miss it.
3. Transactions are never split: a transaction with any change past the boundary is kept.

The boundary is one change id (`keep_from`); DDL log entries share the change sequence and are
cut at the same id. Blocked attempts are cut by time, except those of kept sessions.

Deletes run in batches, each in its own short transaction, so pruning a large history doesn't
hold long locks or one huge transaction. An interrupted prune is safe to re-run.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg import sql
from pydantic import BaseModel

Conn = psycopg.Connection[Any]

DEFAULT_BATCH = 5000


class PruneResult(BaseModel):
    cutoff: datetime
    dry_run: bool
    keep_from_change_id: int | None  # everything from this id on is kept; None: nothing kept
    changes: int
    transactions: int
    sessions: int
    ddl_entries: int
    blocked_attempts: int
    # Sessions that started before the cutoff but are kept whole: they continue past it, or
    # overlap a session that does.
    kept_older_sessions: list[str]


def parse_age(text: str) -> timedelta:
    """'30d', '12h', '2w', '90m' -> timedelta. Bare numbers are days."""
    t = text.strip().lower()
    units = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
    unit = t[-1] if t and t[-1] in units else "d"
    number = t[:-1] if t and t[-1] in units else t
    try:
        value = float(number)
    except ValueError:
        raise ValueError(f"can't read {text!r} as an age; use e.g. 30d, 12h or 2w") from None
    if value <= 0:
        raise ValueError("the age must be positive")
    return timedelta(**{units[unit]: value})


def _boundary(conn: Conn, cutoff: datetime) -> tuple[int | None, list[str]]:
    """The first change id to keep, and the sessions that started before the cutoff but are
    kept (see PruneResult.kept_older_sessions)."""
    row = conn.execute(
        "select least((select min(id) from backtrack.changes where tx_started_at >= %(c)s),"
        "             (select min(id) from backtrack.ddl_log where tx_started_at >= %(c)s))",
        {"c": cutoff},
    ).fetchone()
    keep_from: int | None = row[0] if row else None
    if keep_from is None:
        return None, []
    # Move the boundary back until nothing kept belongs to a transaction or session that also
    # has an earlier change: a session is kept from its first change, a transaction whole
    # (concurrent transactions interleave ids). Each pass only moves it back, so this ends.
    while True:
        r = conn.execute(
            """
            with kept as (
              select txid, session_id from backtrack.changes where id >= %(k)s
              union
              select txid, session_id from backtrack.ddl_log where id >= %(k)s
            )
            select least(
              (select min(id) from backtrack.changes where txid in (select txid from kept)
                 or session_id in (select session_id from kept where session_id is not null)),
              (select min(id) from backtrack.ddl_log where txid in (select txid from kept)
                 or session_id in (select session_id from kept where session_id is not null)))
            """,
            {"k": keep_from},
        ).fetchone()
        earlier = r[0] if r else None
        if earlier is None or earlier >= keep_from:
            break
        keep_from = earlier
    spanning = conn.execute(
        "select coalesce(array_agg(session_id order by first_id), '{}') from ("
        "  select session_id, min(id) as first_id, min(tx_started_at) as started"
        "    from backtrack.changes where id >= %(k)s and session_id is not null"
        "   group by session_id) s where started < %(c)s",
        {"k": keep_from, "c": cutoff},
    ).fetchone()
    return keep_from, list(spanning[0]) if spanning else []


def prune(
    conn: Conn,
    older_than: timedelta,
    *,
    dry_run: bool = True,
    batch_size: int = DEFAULT_BATCH,
) -> PruneResult:
    """Delete history older than `older_than` (see the module docstring for what is kept).

    With dry_run (the default), nothing is deleted and the counts say what would be.
    """
    # Reads in one transaction (one snapshot); each delete batch then commits on its own, so
    # this works on autocommit and non-autocommit connections alike.
    with conn.transaction():
        row = conn.execute("select now() - %s::interval", [older_than]).fetchone()
        assert row is not None
        cutoff: datetime = row[0]
        keep_from, spanning = _boundary(conn, cutoff)
        # No change at or after the cutoff: everything recorded so far is older, so all of it goes.
        bound = keep_from if keep_from is not None else _next_id(conn)

        counts = conn.execute(
            "select count(*), count(distinct txid), count(distinct session_id)"
            " from backtrack.changes where id < %s",
            [bound],
        ).fetchone()
        ddl = conn.execute(
            "select count(*) from backtrack.ddl_log where id < %s", [bound]
        ).fetchone()
        blocked_where = (
            "at < %(cutoff)s and (session_id is null or session_id not in"
            " (select distinct session_id from backtrack.changes"
            "   where id >= %(bound)s and session_id is not null))"
        )
        blocked = conn.execute(
            "select count(*) from backtrack.blocked_attempts where " + blocked_where,
            {"cutoff": cutoff, "bound": bound},
        ).fetchone()
        assert counts is not None and ddl is not None and blocked is not None
        result = PruneResult(
            cutoff=cutoff,
            dry_run=dry_run,
            keep_from_change_id=keep_from,
            changes=counts[0],
            transactions=counts[1],
            sessions=counts[2],
            ddl_entries=ddl[0],
            blocked_attempts=blocked[0],
            kept_older_sessions=spanning,
        )
    if dry_run:
        return result

    for table in ("changes", "ddl_log"):
        _delete_in_batches(conn, table, bound, batch_size)
    with conn.transaction():
        conn.execute(
            "delete from backtrack.blocked_attempts where " + blocked_where,
            {"cutoff": cutoff, "bound": bound},
        )
    return result


def _next_id(conn: Conn) -> int:
    """One past the highest id handed out so far (changes and DDL log share the sequence)."""
    row = conn.execute(
        "select greatest((select max(id) from backtrack.changes),"
        " (select max(id) from backtrack.ddl_log))"
    ).fetchone()
    return (row[0] if row and row[0] is not None else 0) + 1


def _delete_in_batches(conn: Conn, table: str, bound: int, batch_size: int) -> None:
    query = sql.SQL(
        "delete from {t} where id in (select id from {t} where id < %s order by id limit %s)"
    ).format(t=sql.Identifier("backtrack", table))
    while True:
        with conn.transaction():
            n = conn.execute(query, [bound, batch_size]).rowcount
        if n < batch_size:
            break
