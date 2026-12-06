"""Shared test helpers."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql

from backtrack.undo import ApplyRequest, Selector, UndoPreview, UndoResult, apply, preview

Conn = psycopg.Connection[Any]


def tag(conn: Conn, actor: str, kind: str = "human", session: str | None = None) -> None:
    """Connection-scoped tagging (what the SDK's agent_session does)."""
    conn.execute(
        "select set_config('backtrack.actor', %s, false), set_config('backtrack.actor_kind', %s, false),"
        " set_config('backtrack.session', coalesce(%s, ''), false)",
        [actor, kind, session],
    )


def snapshot(conn: Conn, tables: list[str]) -> dict[str, list[str]]:
    """Byte-level table contents: each row's text form, in primary-key order."""
    out = {}
    for t in tables:
        q = sql.SQL("select t::text from {} t order by 1").format(sql.Identifier(t))
        out[t] = [r[0] for r in conn.execute(q).fetchall()]
    return out


def row(conn: Conn, table: str, where: str, params: list[Any]) -> tuple[Any, ...] | None:
    q = sql.SQL("select * from {} where {}").format(sql.Identifier(table), sql.SQL(where))
    return conn.execute(q, params).fetchone()


def txids(conn: Conn, session: str) -> list[int]:
    return [
        r[0]
        for r in conn.execute(
            "select distinct txid from backtrack.changes where session_id = %s order by 1",
            [session],
        ).fetchall()
    ]


def undo(
    conn: Conn,
    selector: Selector,
    resolutions: dict[str, str] | None = None,
    allow_side_effects: bool = False,
) -> tuple[UndoPreview, UndoResult]:
    p = preview(conn, selector)
    r = apply(
        conn,
        ApplyRequest(
            selector=selector,
            resolutions=resolutions or {},
            preview_hash=p.preview_hash,
            allow_side_effects=allow_side_effects,
        ),
    )
    return p, r


SHOP_TABLES = ["customers", "products", "orders", "order_items", "typed", "pairs"]
