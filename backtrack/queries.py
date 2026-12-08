"""Read-side queries shared by the API and the CLI: timeline, transactions, sessions, row
history, tables, guardrails, undos. Identifiers via psycopg.sql; values always as parameters."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from backtrack.db import fetch_all, fetch_one
from backtrack.flags import FLAGS_CTE
from backtrack.introspect import list_tables
from backtrack.undo.planner import dumps_exact

Conn = psycopg.Connection[Any]

# One row per transaction, over row changes and DDL log entries together (DDL ids come from the
# same sequence, so last_change_id still orders and pages the timeline). {where} filters
# events, {having} filters transactions. Row counts (n, inserts, ...) count row changes only.
_TX_CTE = """
tx as (
  select c.txid,
         min(c.tx_started_at) as started_at,
         max(c.changed_at) as ended_at,
         min(c.id) as first_change_id,
         max(c.id) as last_change_id,
         (array_agg(c.actor order by c.id))[1] as actor,
         (array_agg(c.actor_kind order by c.id))[1] as actor_kind,
         (array_agg(c.session_id order by c.id))[1] as session_id,
         (array_agg(c.db_role order by c.id))[1] as db_role,
         count(*) filter (where c.op <> 'DDL') as n,
         count(*) filter (where c.op = 'INSERT') as inserts,
         count(*) filter (where c.op = 'UPDATE') as updates,
         count(*) filter (where c.op = 'DELETE') as deletes,
         count(*) filter (where c.op = 'DDL') as ddl,
         count(*) filter (where c.via = 'TRUNCATE') as truncated,
         count(distinct (c.schema_name, c.table_name)) filter (where c.table_name is not null)
           as n_tables,
         coalesce(array_agg(distinct c.schema_name || '.' || c.table_name)
                    filter (where c.table_name is not null), '{{}}') as tables
    from (select id, txid, tx_started_at, changed_at, actor, actor_kind, session_id, db_role,
                 op, via, schema_name, table_name
            from backtrack.changes
          union all
          select id, txid, tx_started_at, at, actor, actor_kind, session_id, db_role,
                 'DDL', null, schema_name, null
            from backtrack.ddl_log) c
   where {where}
   group by c.txid
  having {having}
)
"""


def _tx_json(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "txid": r["txid"],
        "started_at": r["started_at"],
        "ended_at": r["ended_at"],
        "actor": r["actor"],
        "actor_kind": r["actor_kind"],
        "session_id": r["session_id"],
        "db_role": r["db_role"],
        "counts": {"insert": r["inserts"], "update": r["updates"], "delete": r["deletes"]},
        "change_count": r["n"],
        "ddl_count": r["ddl"],
        "truncated": r["truncated"],
        "tables": sorted(r["tables"]),
        "flags": r["flags"],
        "first_change_id": r["first_change_id"],
        "last_change_id": r["last_change_id"],
    }


def _flagged_tx_query(
    where: sql.Composable, having: sql.Composable, tail: sql.Composable
) -> sql.Composed:
    return sql.SQL("with {tx}, {flags} select * from flagged {tail}").format(
        tx=sql.SQL(_TX_CTE).format(where=where, having=having),
        flags=sql.SQL(FLAGS_CTE),
        tail=tail,
    )


def timeline(
    conn: Conn,
    *,
    actor: str | None = None,
    kind: str | None = None,
    session_id: str | None = None,
    table: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    flagged_only: bool = False,
    cursor: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Transactions newest first, paginated by the cursor (the last_change_id of the last item)."""
    having = sql.SQL(
        "(%(actor)s::text is null or bool_or(c.actor = %(actor)s))"
        " and (%(kind)s::text is null or bool_or(c.actor_kind = %(kind)s))"
        " and (%(session)s::text is null or bool_or(c.session_id = %(session)s))"
        " and (%(table)s::text is null or bool_or(c.table_name = %(table)s"
        "      or c.schema_name || '.' || c.table_name = %(table)s))"
        " and (%(since)s::timestamptz is null or min(c.tx_started_at) >= %(since)s)"
        " and (%(until)s::timestamptz is null or min(c.tx_started_at) < %(until)s)"
    )
    tail = sql.SQL(
        "where (not %(flagged_only)s or jsonb_array_length(flags) > 0)"
        " and (%(cursor)s::bigint is null or last_change_id < %(cursor)s)"
        " order by last_change_id desc limit %(limit)s"
    )
    params = {
        "actor": actor,
        "kind": kind,
        "session": session_id,
        "table": table,
        "since": since,
        "until": until,
        "flagged_only": flagged_only,
        "cursor": cursor,
        "limit": limit + 1,
    }
    rows = fetch_all(conn, _flagged_tx_query(sql.SQL("true"), having, tail), params)
    items = [_tx_json(r) for r in rows[:limit]]
    next_cursor = items[-1]["last_change_id"] if len(rows) > limit and items else None
    return {"transactions": items, "next_cursor": next_cursor}


def field_diff(
    op: str, old: dict[str, Any] | None, new: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Every column with before/after; `changed` marks what this change did."""
    old, new = old or {}, new or {}
    cols = list(dict.fromkeys([*old.keys(), *new.keys()]))
    out = []
    for c in cols:
        before, after = old.get(c), new.get(c)
        changed = op != "UPDATE" or dumps_exact(before) != dumps_exact(after)
        out.append(
            {
                "column": c,
                "before": before if op != "INSERT" else None,
                "after": after if op != "DELETE" else None,
                "changed": changed,
            }
        )
    return out


def _change_json(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "txid": r["txid"],
        "changed_at": r["changed_at"],
        "actor": r["actor"],
        "actor_kind": r["actor_kind"],
        "session_id": r["session_id"],
        "db_role": r["db_role"],
        "schema_name": r["schema_name"],
        "table_name": r["table_name"],
        "op": r["op"],
        "pk": r["pk"],
        "old_pk": r["old_pk"],
        "old_row": r["old_row"],
        "new_row": r["new_row"],
        "changed_cols": r["changed_cols"],
        "via": r.get("via"),
        "diff": field_diff(r["op"], r["old_row"], r["new_row"]),
    }


def transaction(conn: Conn, txid: int) -> dict[str, Any] | None:
    rows = fetch_all(
        conn,
        _flagged_tx_query(sql.SQL("c.txid = %(txid)s"), sql.SQL("true"), sql.SQL("")),
        {"txid": txid},
    )
    if not rows:
        return None
    changes = fetch_all(conn, "select * from backtrack.changes where txid = %s order by id", [txid])
    out = _tx_json(rows[0])
    out["changes"] = [_change_json(c) for c in changes]
    out["ddl"] = ddl_entries(conn, txid=txid)
    return out


def ddl_entries(conn: Conn, *, txid: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Schema changes from the DDL log, newest first (or all of one transaction, in order)."""
    return fetch_all(
        conn,
        "select id, txid, at, db_role, actor, actor_kind, session_id, command_tag, object_type,"
        " schema_name, object_identity, statement from backtrack.ddl_log"
        " where %(txid)s::bigint is null or txid = %(txid)s"
        " order by case when %(txid)s::bigint is null then -id else id end limit %(limit)s",
        {"txid": txid, "limit": limit},
    )


def sessions(conn: Conn, limit: int = 200) -> list[dict[str, Any]]:
    tail = sql.SQL("")
    query = sql.SQL(
        "with {tx}, {flags},"
        " s as (select session_id,"
        "   (array_agg(actor order by first_change_id))[1] as actor,"
        "   (array_agg(actor_kind order by first_change_id))[1] as actor_kind,"
        "   min(started_at) as first_seen, max(ended_at) as last_seen, count(*) as transactions,"
        "   sum(inserts) as inserts, sum(updates) as updates, sum(deletes) as deletes,"
        "   max(last_change_id) as last_change_id"
        "   from flagged group by session_id)"
        " select s.*,"
        # One flag per code for the session: each transaction's reason differs ("61 rows",
        # "100 rows"), so distinct on the whole object would repeat codes. Keep the reason
        # from the session's first flagged transaction.
        "  (select coalesce(jsonb_agg(d.f order by d.f ->> 'code'), '[]'::jsonb) from ("
        "     select distinct on (f ->> 'code') f from flagged f2,"
        "       jsonb_array_elements(f2.flags) f where f2.session_id = s.session_id"
        "     order by f ->> 'code', f2.first_change_id) d) as flags,"
        "  (select count(*) from backtrack.blocked_attempts b where b.session_id = s.session_id)"
        "     as blocked_attempts,"
        "  (select jsonb_build_object('undo_id', u.id, 'at', u.created_at,"
        "          'session_id', 'undo:' || u.id::text)"
        "     from backtrack.undos u where u.status = 'applied'"
        "      and u.selector ->> 'session_id' = s.session_id order by u.created_at desc limit 1)"
        "     as undone_by"
        " from s order by s.last_change_id desc limit %(limit)s {tail}"
    ).format(
        tx=sql.SQL(_TX_CTE).format(
            where=sql.SQL("c.session_id is not null"), having=sql.SQL("true")
        ),
        flags=sql.SQL(FLAGS_CTE),
        tail=tail,
    )
    out = []
    for r in fetch_all(conn, query, {"limit": limit}):
        out.append(
            {
                "session_id": r["session_id"],
                "actor": r["actor"],
                "actor_kind": r["actor_kind"],
                "first_seen": r["first_seen"],
                "last_seen": r["last_seen"],
                "transactions": r["transactions"],
                "counts": {
                    "insert": int(r["inserts"]),
                    "update": int(r["updates"]),
                    "delete": int(r["deletes"]),
                },
                "flags": r["flags"],
                "blocked_attempts": r["blocked_attempts"],
                "undone_by": r["undone_by"],
                "is_undo": str(r["session_id"]).startswith("undo:"),
            }
        )
    return out


def canonical_pk(conn: Conn, pk: str | dict[str, Any]) -> str:
    """Postgres' canonical jsonb text for a primary key given as JSON text or a dict."""
    value = pk if isinstance(pk, str) else dumps_exact(pk)
    row = conn.execute("select %s::jsonb::text", [value]).fetchone()
    assert row is not None
    return str(row[0])


def row_history(
    conn: Conn, schema: str, table: str, pk: str | dict[str, Any]
) -> dict[str, Any] | None:
    """All versions of one row, following primary-key changes in both directions."""
    key = canonical_pk(conn, pk)
    keys = {key}
    found: dict[int, dict[str, Any]] = {}
    pending = {key}
    while pending:
        rows = fetch_all(
            conn,
            "select c.*, c.pk::text as pk_text, c.old_pk::text as old_pk_text,"
            " (select count(*) from backtrack.changes t where t.txid = c.txid) as tx_size,"
            " (select array_agg(distinct t.table_name) from backtrack.changes t where t.txid = c.txid)"
            "   as tx_tables"
            " from backtrack.changes c where c.schema_name = %s and c.table_name = %s"
            " and (c.pk = any(%s::text[]::jsonb[]) or c.old_pk = any(%s::text[]::jsonb[]))",
            [schema, table, sorted(pending), sorted(pending)],
        )
        pending = set()
        for r in rows:
            found[r["id"]] = r
            for k in (r["pk_text"], r["old_pk_text"]):
                if k and k not in keys:
                    keys.add(k)
                    pending.add(k)
    versions = []
    for r in sorted(found.values(), key=lambda r: r["id"]):
        v = _change_json(r)
        v["tx_size"] = r["tx_size"]
        v["tx_tables"] = sorted(r["tx_tables"] or [])
        versions.append(v)
    current = None
    if versions and versions[-1]["op"] != "DELETE":
        current = _current_row(conn, schema, table, versions[-1]["pk"])
    elif not versions:
        current = _current_row(conn, schema, table, key)
        if current is None:
            return None
    return {
        "schema_name": schema,
        "table_name": table,
        "pk": versions[-1]["pk"]
        if versions
        else conn.execute("select %s::jsonb", [key]).fetchone()[0],  # type: ignore[index]
        "keys": sorted(keys),
        "current": current,
        "exists": current is not None,
        "versions": versions,
    }


def _current_row(conn: Conn, schema: str, table: str, pk: Any) -> dict[str, Any] | None:
    info = next(iter(list_tables(conn, schema, table)), None)
    if info is None or not info.pk_cols:
        return None
    tbl = sql.Identifier(schema, table)
    pkc = sql.SQL(", ").join(sql.Identifier(c) for c in info.pk_cols)
    query = sql.SQL(
        "select to_jsonb(t) as r from {tbl} t"
        " where ({pkc}) = (select {pkc} from jsonb_populate_record(null::{tbl}, %s::jsonb))"
    ).format(tbl=tbl, pkc=pkc)
    value = pk if isinstance(pk, str) else dumps_exact(pk)
    row = fetch_one(conn, query, [value])
    return row["r"] if row else None


def tables(conn: Conn) -> dict[str, Any]:
    infos = list_tables(conn)
    counts = {
        (r["schema_name"], r["table_name"]): r
        for r in fetch_all(
            conn,
            "select schema_name, table_name, count(*) as changes, max(changed_at) as last_change"
            " from backtrack.changes group by 1, 2",
        )
    }
    estimates = {
        (r["schema"], r["name"]): r["estimate"]
        for r in fetch_all(
            conn,
            "select n.nspname as schema, c.relname as name, greatest(c.reltuples, 0)::bigint as estimate"
            " from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind = 'r'",
        )
    }
    tracked, trackable, skipped = [], [], []
    for t in infos:
        item = {
            "schema_name": t.schema,
            "table_name": t.name,
            "pk_cols": list(t.pk_cols),
            "key_index": t.key_index,
            "columns": [c.name for c in t.columns],
            "row_estimate": estimates.get((t.schema, t.name), 0),
        }
        if t.tracked:
            stats = counts.get((t.schema, t.name), {})
            item["changes"] = stats.get("changes", 0)
            item["last_change"] = stats.get("last_change")
            tracked.append(item)
        elif t.pk_cols:
            trackable.append(item)
        else:
            item["reason"] = "no primary key or usable unique index"
            skipped.append(item)
    return {"tracked": tracked, "untracked": trackable, "skipped": skipped}


def guardrails(conn: Conn, limit: int = 100) -> dict[str, Any]:
    policies = fetch_all(conn, "select * from backtrack.policies order by role_name")
    agents = fetch_all(
        conn,
        "select r.rolname as role, p.max_rows, p.allow_ddl, p.allow_truncate,"
        " exists (select 1 from backtrack.policies x where x.role_name = r.rolname) as has_own_policy"
        " from pg_roles r cross join lateral backtrack.agent_policy(r.rolname) p"
        " where backtrack.is_agent(r.rolname) order by r.rolname",
    )
    attempts = fetch_all(
        conn, "select * from backtrack.blocked_attempts order by id desc limit %s", [limit]
    )
    event_trigger = conn.execute(
        "select exists (select 1 from pg_event_trigger where evtname = 'backtrack_guard_ddl'"
        " and evtenabled <> 'D')"
    ).fetchone()
    return {
        "policies": policies,
        "agent_roles": agents,
        "blocked_attempts": attempts,
        "ddl_event_trigger": bool(event_trigger and event_trigger[0]),
    }


def set_policy(
    conn: Conn, role: str, max_rows_per_statement: int, allow_ddl: bool, allow_truncate: bool
) -> dict[str, Any]:
    exists = conn.execute("select 1 from pg_roles where rolname = %s", [role]).fetchone()
    if not exists:
        raise LookupError(f"role {role!r} does not exist")
    with conn.transaction():
        row = fetch_one(
            conn,
            "insert into backtrack.policies (role_name, max_rows_per_statement, allow_ddl, allow_truncate)"
            " values (%s, %s, %s, %s) on conflict (role_name) do update set"
            " max_rows_per_statement = excluded.max_rows_per_statement,"
            " allow_ddl = excluded.allow_ddl, allow_truncate = excluded.allow_truncate returning *",
            [role, max_rows_per_statement, allow_ddl, allow_truncate],
        )
    assert row is not None
    return row


def undos(conn: Conn, limit: int = 100) -> list[dict[str, Any]]:
    rows = fetch_all(
        conn,
        "select u.*, 'undo:' || u.id::text as session_id,"
        " (select v.id from backtrack.undos v where v.status = 'applied'"
        "   and v.selector ->> 'session_id' = 'undo:' || u.id::text"
        "   order by v.created_at desc limit 1) as undone_by"
        " from backtrack.undos u order by u.created_at desc limit %s",
        [limit],
    )
    return rows


def undo(conn: Conn, undo_id: str) -> dict[str, Any] | None:
    row = fetch_one(
        conn,
        "select u.*, 'undo:' || u.id::text as session_id from backtrack.undos u where u.id = %s",
        [undo_id],
    )
    return row


def to_jsonb(value: Any) -> Jsonb:
    return Jsonb(value, dumps=dumps_exact)
