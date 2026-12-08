"""Schema description for LLM prompts (SPEC 9.1 step 1): the history tables with column
descriptions, plus the tracked app tables (introspected). Cached for 60 seconds."""

from __future__ import annotations

import time
from typing import Any

import psycopg

from backtrack.introspect import list_tables

CACHE_SECONDS = 60.0
_cache: dict[str, tuple[float, str]] = {}

HISTORY_DOC = """\
Table backtrack.changes: one row per captured INSERT/UPDATE/DELETE on a tracked table.
  id bigint            -- change id; global order of changes
  txid bigint          -- transaction id; all changes of one transaction share it
  tx_started_at timestamptz -- when the transaction started
  changed_at timestamptz    -- when this row changed
  db_role text         -- the Postgres login that made the change (e.g. cleanup_agent, alice)
  actor text           -- who: e.g. 'cleanup-agent', 'alice', 'orders-api', 'agent-backtrack' (undo)
  actor_kind text      -- 'human' | 'app' | 'agent' | 'backtrack' (backtrack = an undo)
  session_id text      -- agent/app session, e.g. 'cleanup-2026-12-06'; undos use 'undo:<uuid>'
  schema_name text, table_name text -- the changed table, e.g. 'public', 'orders'
  op text              -- 'INSERT' | 'UPDATE' | 'DELETE'
  pk jsonb             -- primary key of the row, e.g. '{"id": 812}' (before the change for DELETE)
  old_pk jsonb         -- previous primary key, only when an UPDATE changed it
  old_row jsonb        -- full row before the change (null for INSERT)
  new_row jsonb        -- full row after the change (null for DELETE)
  changed_cols text[]  -- columns an UPDATE changed, e.g. '{status,total}'
  via text             -- 'TRUNCATE' when the DELETE was recorded from a TRUNCATE, else null

Table backtrack.undos: undo operations.
  id uuid, selector jsonb (e.g. '{"session_id": "cleanup-2026-12-06"}'), resolutions jsonb,
  created_by text, created_at timestamptz, status text ('applied' | 'failed'),
  summary jsonb (counts, skipped rows). The undo's own changes have session_id = 'undo:' || id.

Table backtrack.blocked_attempts: statements the guardrails blocked.
  id bigint, at timestamptz, db_role text, actor text, session_id text, sqlstate text,
  message text, statement text

Tips:
- Find one row's history with pk = jsonb_build_object('id', 812).
- Read values from rows with ->> and cast before comparing numbers: ->> returns text such as
  '0.00', so write (new_row ->> 'total')::numeric = 0, never new_row ->> 'total' = '0'.
- A column changed by an UPDATE: 'total' = any(changed_cols).
- "What was X before a change" reads old_row (the row BEFORE that change); "what did it become"
  reads new_row (AFTER). Example: a product's price before an edit is old_row ->> 'price'.
- "Today" means changed_at >= date_trunc('day', now()).
"""


def _key(conn: psycopg.Connection[Any]) -> str:
    info = conn.info
    return f"{info.host}:{info.port}/{info.dbname}"


def schema_context(conn: psycopg.Connection[Any], *, refresh: bool = False) -> str:
    key = _key(conn)
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and not refresh and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    lines = [HISTORY_DOC, "App tables (current state):"]
    for t in list_tables(conn):
        if not t.tracked:
            continue
        fks = {
            col: f"{fk['ref_schema']}.{fk['ref_table']}.{ref}"
            for fk in t.foreign_keys
            for col, ref in zip(fk["cols"], fk["ref_cols"], strict=True)
        }
        cols = []
        for c in t.columns:
            notes = []
            if c.name in t.pk_cols:
                notes.append("PK")
            if c.name in fks:
                notes.append(f"FK -> {fks[c.name]}")
            if c.generated:
                notes.append("generated")
            cols.append(f"{c.name} {c.type}" + (f" ({', '.join(notes)})" if notes else ""))
        lines.append(f"  {t.schema}.{t.name}({', '.join(cols)})")
    text = "\n".join(lines)
    _cache[key] = (now, text)
    return text
