# Agent Backtrack — Build Spec (v0)

> **Ctrl+Z for your database and the AI agents touching it.**
> Record every Postgres change with who made it (human, app or AI agent session), explain how any row got into its current state in plain English, and selectively undo one transaction or one agent session, with a preview, conflict checks and guardrails that stop agents from doing destructive things in the first place.

This document is the source of truth for v0. Build in the milestone order in Section 12. Each milestone has acceptance criteria. Don't start the next milestone until the current one passes its tests.

---

## 1. Goals and non-goals

**Goals (v0)**
1. Capture every INSERT/UPDATE/DELETE on tracked tables into a history table, tagged with transaction id, actor, actor kind and session.
2. Selective undo of a **transaction**, an **agent session** or a **set of change ids**, with a dry-run preview, per-row conflict detection, per-row conflict resolution (skip/force), and atomic apply. Undo is itself recorded and undoable.
3. Guardrails for agent roles: no DROP/ALTER/TRUNCATE, and a per-statement row limit for UPDATE/DELETE.
4. "Ask": plain-English questions answered by LLM-generated **read-only** SQL over the history and app tables; "Story": a narrated history of any row; suspicious-transaction flags.
5. A web UI: timeline, transaction detail, row history, undo preview/apply, ask, sessions, guardrails.
6. A Python SDK + CLI so apps and agents tag their sessions, and a demo that tells the whole story in 2 minutes.

**Non-goals (v0)**
- Undoing schema changes (DDL) or TRUNCATE (we block them for agents and log them for others).
- Logical-replication-based capture (trigger-based in v0; logical replication is v1).
- Tables without a primary key (skipped with a warning).
- Multi-database support beyond Postgres 14+ (develop on 16).
- An MCP server (v1; design the SDK so it's easy to add).

---

## 2. Stack

| Layer | Choice |
|---|---|
| Database | PostgreSQL 16 (Docker) |
| Backend | Python 3.12, FastAPI, psycopg 3 (sync + async), pydantic v2 |
| SQL safety | `psycopg.sql` composition for identifiers (**never** f-string identifiers or values); `sqlglot` for validating Ask SQL |
| LLM | OpenAI-compatible HTTP client, provider set by env vars (works with local models via Ollama or any compatible endpoint) |
| CLI | Typer |
| Frontend | React + TypeScript + Vite, Tailwind CSS, TanStack Query, a small diff component |
| Tests | pytest, hypothesis (property tests), testcontainers or the docker-compose Postgres |
| Lint/format | ruff, mypy (strict on `backtrack/undo` and `backtrack/ask`), eslint + prettier |

Environment variables (`.env.example`):
```
DATABASE_URL=postgresql://backtrack_admin:backtrack@localhost:5432/shop
READER_DATABASE_URL=postgresql://backtrack_reader:reader@localhost:5432/shop
BACKTRACK_LLM_BASE_URL=http://localhost:11434/v1
BACKTRACK_LLM_API_KEY=
BACKTRACK_LLM_MODEL=qwen2.5:7b-instruct
```

---

## 3. Repository layout

```
agent-backtrack/
├── README.md
├── CLAUDE.md
├── SPEC.md
├── docker-compose.yml          # postgres:16 (+ api, web later)
├── .env.example
├── sql/
│   ├── 001_schema.sql          # backtrack schema, tables, indexes
│   ├── 002_capture.sql         # capture trigger function, track/untrack helpers
│   ├── 003_guardrails.sql      # roles, policies, truncate/ddl/row-limit guards
│   └── 004_roles.sql           # backtrack_admin, backtrack_reader, backtrack_agent, grants
├── backtrack/
│   ├── __init__.py
│   ├── config.py
│   ├── db.py                   # connection helpers (admin, reader)
│   ├── install.py              # apply sql/, track tables, introspection
│   ├── introspect.py           # pk columns, generated/identity columns, FKs
│   ├── sdk.py                  # session tagging helpers for apps/agents
│   ├── flags.py                # suspicious-transaction rules
│   ├── undo/
│   │   ├── models.py           # Selector, RowPlan, Conflict, UndoPreview, UndoResult
│   │   ├── planner.py          # build per-row net restore plans + conflicts
│   │   └── apply.py            # atomic apply with locks + preview hash check
│   ├── ask/
│   │   ├── llm.py              # OpenAI-compatible client
│   │   ├── schema_context.py   # schema description for prompts
│   │   ├── nl2sql.py           # question -> SQL
│   │   ├── validator.py        # sqlglot validation + LIMIT wrapping
│   │   └── story.py            # row history narration
│   ├── api/
│   │   ├── main.py
│   │   ├── routes_timeline.py
│   │   ├── routes_rows.py
│   │   ├── routes_undo.py
│   │   ├── routes_ask.py
│   │   └── routes_stream.py    # SSE via LISTEN/NOTIFY
│   └── cli.py                  # backtrack install | track | timeline | undo | ask
├── web/                        # React app
├── demo/
│   ├── seed.py                 # shop schema + fake data
│   ├── buggy_agent.py          # the "cleanup agent" that causes damage
│   ├── human_edit.py           # a later human edit -> creates a conflict
│   └── run_demo.sh
├── tests/
│   ├── conftest.py             # fresh DB per test (template DB or schema reset)
│   ├── test_capture.py
│   ├── test_guardrails.py
│   ├── test_undo_basic.py
│   ├── test_undo_conflicts.py
│   ├── test_undo_property.py   # hypothesis
│   ├── test_ask_validator.py
│   └── test_api.py
└── bench/
    └── write_overhead.py
```

---

## 4. Data model (`sql/001_schema.sql`)

```sql
create schema if not exists backtrack;

create table backtrack.changes (
  id            bigserial primary key,          -- global order of captured changes
  txid          bigint      not null,           -- txid_current()
  tx_started_at timestamptz not null default transaction_timestamp(),
  changed_at    timestamptz not null default clock_timestamp(),
  db_role       text        not null default session_user,
  actor         text        not null,           -- e.g. 'cleanup-agent', 'alice', 'orders-api'
  actor_kind    text        not null check (actor_kind in ('human','app','agent','backtrack')),
  session_id    text,                           -- agent/app session; 'undo:<uuid>' for undo applies
  schema_name   text        not null,
  table_name    text        not null,
  op            text        not null check (op in ('INSERT','UPDATE','DELETE')),
  pk            jsonb       not null,           -- primary key of the row AFTER the change (BEFORE for DELETE)
  old_pk        jsonb,                          -- set only when an UPDATE changed the primary key
  old_row       jsonb,                          -- null for INSERT
  new_row       jsonb,                          -- null for DELETE
  changed_cols  text[]                          -- UPDATE only
);

create index on backtrack.changes (txid);
create index on backtrack.changes (session_id);
create index on backtrack.changes (schema_name, table_name, pk);
create index on backtrack.changes (changed_at);
create index on backtrack.changes (actor, changed_at);

create table backtrack.tracked_tables (
  schema_name text not null,
  table_name  text not null,
  pk_cols     text[] not null,
  tracked_at  timestamptz not null default now(),
  primary key (schema_name, table_name)
);

create table backtrack.undos (
  id          uuid primary key,
  selector    jsonb not null,           -- what was undone
  resolutions jsonb not null default '{}',
  created_by  text  not null,
  created_at  timestamptz not null default now(),
  status      text  not null check (status in ('applied','failed')),
  summary     jsonb not null            -- counts, skipped rows, conflicts
);

create table backtrack.policies (
  role_name                text primary key,
  max_rows_per_statement   integer not null default 100,
  allow_ddl                boolean not null default false,
  allow_truncate           boolean not null default false
);
```

**Ordering note (put this in code comments too):** for the *same row*, `changes.id` order equals the true modification order. Row-level locks serialize writers, and the AFTER ROW trigger calls `nextval` only after the lock is held. Across *different* rows, ids from concurrent transactions may interleave, which is fine: conflicts are evaluated per row.

---

## 5. Capture (`sql/002_capture.sql`)

Reference implementation. Keep the semantics; improve if needed.

```sql
create or replace function backtrack.capture() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
declare
  pk_cols text[] := TG_ARGV;            -- primary key column names, passed when the trigger is attached
  old_j jsonb;
  new_j jsonb;
  pk_j  jsonb;
  old_pk_j jsonb;
  cols  text[];
  v_actor text;
  v_kind  text;
begin
  if TG_OP = 'INSERT' then
    new_j := to_jsonb(NEW);
  elsif TG_OP = 'DELETE' then
    old_j := to_jsonb(OLD);
  else
    old_j := to_jsonb(OLD);
    new_j := to_jsonb(NEW);
    if old_j = new_j then
      return null;                      -- no-op update: don't record
    end if;
    select array_agg(n.key order by n.key) into cols
      from jsonb_each(new_j) n
     where n.value is distinct from old_j -> n.key;
  end if;

  select jsonb_object_agg(c, coalesce(new_j, old_j) -> c) into pk_j from unnest(pk_cols) c;
  if TG_OP = 'UPDATE' then
    select jsonb_object_agg(c, old_j -> c) into old_pk_j from unnest(pk_cols) c;
    if old_pk_j = pk_j then old_pk_j := null; end if;
  end if;

  v_actor := coalesce(nullif(current_setting('backtrack.actor', true), ''), session_user);
  v_kind  := coalesce(nullif(current_setting('backtrack.actor_kind', true), ''), 'human');
  -- Anti-spoofing: members of backtrack_agent are ALWAYS recorded as agents.
  if pg_has_role(session_user, 'backtrack_agent', 'member') then
    v_kind := 'agent';
  end if;

  insert into backtrack.changes
    (txid, actor, actor_kind, session_id, schema_name, table_name, op, pk, old_pk, old_row, new_row, changed_cols)
  values
    (txid_current(), v_actor, v_kind, nullif(current_setting('backtrack.session', true), ''),
     TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP, pk_j, old_pk_j, old_j, new_j, cols);

  -- Identical payloads in one transaction are collapsed by Postgres, so this is one notify per transaction.
  perform pg_notify('backtrack_changes', txid_current()::text);
  return null;
end $$;
```

Helpers (also in `002_capture.sql`):
- `backtrack.track_table(target regclass)`: looks up primary key columns from `pg_index`. If none, it raises a clear error. Otherwise it creates `AFTER INSERT OR UPDATE OR DELETE ... FOR EACH ROW EXECUTE FUNCTION backtrack.capture(<pk cols as args>)` named `backtrack_capture`, and upserts into `tracked_tables`.
- `backtrack.untrack_table(target regclass)`.
- `backtrack.track_schema(schema_name text)`: tracks all ordinary tables with a PK, and returns the list of skipped tables (no PK).

`backtrack.changes` must be writable **only** via the security-definer function. Revoke all direct privileges from agent/app roles.

---

## 6. Roles and guardrails (`sql/003_guardrails.sql`, `sql/004_roles.sql`)

**Roles**
- `backtrack_admin`: owns app tables in the demo, runs install and undo.
- `backtrack_reader`: `SELECT` only on app tables and `backtrack.*`; `default_transaction_read_only = on`; `statement_timeout = '5s'`. Used by Ask.
- `backtrack_agent`: a group role. Concrete agent logins (e.g., `cleanup_agent`) are members. Gets `SELECT, INSERT, UPDATE, DELETE` on app tables only. **Never owner, no TRUNCATE privilege.**

**Guardrail layers (defense in depth)**
1. **Privileges** (primary): agents aren't owners, so they can't DROP/ALTER, and they have no TRUNCATE privilege.
2. **Event trigger** on `ddl_command_start`: if `pg_has_role(session_user, 'backtrack_agent', 'member')` and the policy doesn't allow DDL, raise `insufficient_privilege` with the message `Blocked by Agent Backtrack: <command tag> from agent role "<role>" requires approval.` (Event triggers need superuser to create. If unavailable on a hosted provider, install continues with layer 1 and prints a warning.)
3. **BEFORE TRUNCATE trigger** on tracked tables: same check and message; for non-agents, allowed (logged as a non-undoable warning in v0 server logs).
4. **Row-limit guard**: a statement-level `AFTER UPDATE` and `AFTER DELETE` trigger with transition tables (`REFERENCING OLD TABLE AS old_rows`) counts affected rows. If the session user is an agent and `count > policies.max_rows_per_statement` for that role (default 100), raise `Blocked by Agent Backtrack: statement affected N rows (limit M) for agent role "<role>".` The whole statement rolls back.

Blocked attempts roll back, including any logging inside the transaction. In v0, the **SDK** catches Backtrack errors (match the message prefix / SQLSTATE) and logs them through a separate admin connection into `backtrack.blocked_attempts(id, at, db_role, actor, session_id, sqlstate, message, statement)`. Create that table in `001_schema.sql`.

---

## 7. SDK and CLI

`backtrack/sdk.py`:
```python
@contextmanager
def agent_session(conn, actor: str, session_id: str | None = None, kind: str = "agent"):
    """Tag all changes on this connection with actor/session until exit.
    Uses set_config(..., false) (connection-scoped). Restores previous values on exit.
    Catches Backtrack guardrail errors, records them in backtrack.blocked_attempts
    via a separate admin connection, then re-raises."""


def tag_transaction(conn, actor: str, kind: str = "app", session_id: str | None = None):
    """SET LOCAL equivalents for a single transaction (for web apps)."""
```

CLI (`backtrack`):
```
backtrack install            # apply sql/*.sql in order, idempotently
backtrack track --schema public
backtrack timeline [--actor X] [--session S] [--limit 50]
backtrack history <schema.table> --pk '{"id": 812}'
backtrack undo --session cleanup-agent-01 [--tx 12345] [--apply] [--force-row '<table>:<pkjson>']
backtrack ask "What did cleanup-agent do?"
```
`undo` without `--apply` prints the preview (table of rows, statuses and the SQL).

---

## 8. Undo engine (the core)

### 8.1 Selector
```python
class Selector(BaseModel):
    txids: list[int] | None = None
    session_id: str | None = None
    change_ids: list[int] | None = None
```
Exactly one field must be set. Resolve it to the change set **S** (ordered by `id`).

### 8.2 Row identity
A row key is `(schema, table, pk_json)`. If an UPDATE in history changed the PK (`old_pk` is set), link the old and new keys into one **row lineage**. v0: support a single PK change per row within S; if a lineage has multiple PK changes, mark it `unsupported` (shown in the preview, skipped on apply).

### 8.3 Per-row net plan
For each row lineage `r` touched by S:
- `S_r` = changes in S on r, in id order; `first = S_r[0]`, `last = S_r[-1]`.
- **Target state** (what the row should look like after undo) = the state before `first`:
  - `first.op == 'INSERT'` → the row should **not exist**.
  - otherwise → the row should equal `first.old_row` (with `first.old_pk` if the PK changed).
- **Expected current state** (if nothing else touched the row since S) = the state after `last`:
  - `last.op == 'DELETE'` → the row should not exist.
  - otherwise → the row equals `last.new_row`.
- **Action:**
  - expected exists, target doesn't → `DELETE`
  - expected doesn't exist, target exists → `INSERT`
  - both exist → `UPDATE` (only the columns that differ; restore the PK if it changed)
  - neither exists (insert then delete within S) → `NOOP`

### 8.4 Conflicts
For each row lineage, run these checks in order. The first match wins.
1. **`later_change`:** a change on this row with `id > last.id` that is **not** in S. Report the latest such change (actor, kind, time, changed columns).
2. **`interleaved_change`:** a change on this row between `first.id` and `last.id` that is not in S.
3. **`drift`:** the actual current row (read with `SELECT ... FOR UPDATE`) doesn't match the expected current state. This happens when changes weren't captured (e.g., a trigger was missing).
4. Otherwise the status is **`ok`**.

Compare row states as JSON, **excluding generated columns**. Normalize both sides through `to_jsonb` of the actual row so types compare correctly.

Resolutions per row: `skip` (default for conflicts) or `force` (apply the target state anyway, overwriting later changes). `ok` rows are always applied unless explicitly skipped.

### 8.5 Ordering (foreign keys)
Apply row actions in **descending order of `last.id`**. That reverses the original operation order and keeps FK constraints satisfied in the normal cases: a child inserted after its parent is deleted first, and a parent deleted after its child is re-inserted first. If an FK violation still happens, abort the whole apply and return the violated constraint and row in the error.

### 8.6 SQL generation (type-safe)
Use `jsonb_populate_record` so Postgres does every type conversion:
- **INSERT:** `INSERT INTO {t} ({cols}) OVERRIDING SYSTEM VALUE SELECT {cols} FROM jsonb_populate_record(NULL::{t}, %s)`. Exclude generated columns; `OVERRIDING SYSTEM VALUE` handles identity columns.
- **UPDATE:** `UPDATE {t} SET ({cols}) = (SELECT {cols} FROM jsonb_populate_record(NULL::{t}, %s)) WHERE ({pkcols}) = (SELECT {pkcols} FROM jsonb_populate_record(NULL::{t}, %s))`
- **DELETE:** `DELETE FROM {t} WHERE ({pkcols}) = (SELECT {pkcols} FROM jsonb_populate_record(NULL::{t}, %s))`

All identifiers are built with `psycopg.sql.Identifier`. The preview also returns a **human-readable rendering** of each statement (values inlined for display only; never executed).

### 8.7 Preview and apply
- `preview(selector) -> UndoPreview`: rows (key, action, status, conflict details, before/current/target JSON), counts, `sql_preview`, and **`preview_hash`** = hash of (sorted affected row keys + max change id per row at preview time).
- `apply(selector, resolutions, preview_hash) -> UndoResult`, in **one transaction**:
  1. `SET LOCAL backtrack.actor = 'agent-backtrack'`, `backtrack.actor_kind = 'backtrack'`, `backtrack.session = 'undo:<uuid>'`.
  2. Lock the affected rows (`SELECT ... FOR UPDATE` by PK, in a deterministic order to avoid deadlocks).
  3. Recompute the plan; if the recomputed `preview_hash` differs, abort with **409 Conflict** ("data changed since preview").
  4. Execute the actions in the Section 8.5 order, honoring resolutions.
  5. Insert a row into `backtrack.undos` with the summary.
  6. Commit.
- Because the undo's own changes are captured under `session_id = 'undo:<uuid>'`, **undoing the undo** is just another session undo.

### 8.8 Correctness properties (must be tested)
1. **Restore property:** after undoing S with no conflicts, every row touched by S equals its target state, and **every row not touched by S is byte-identical to before the undo**.
2. **Round trip:** undo(S) followed by undo(undo-session) returns the database to its pre-undo state.
3. **Disjoint replay equivalence:** if the rows touched by S are disjoint from rows touched by all other actors, then the result of undoing S equals replaying all non-S transactions from the initial snapshot.
   (In general, undo ≠ "history without S", because other actors' operations can depend on S's effects. A statement that matched zero rows because S deleted them leaves no trace. That's why property 3 is restricted to disjoint rows.)
4. **Conflict soundness:** whenever another actor changed a row after S, the preview reports a conflict for that row, and `skip` leaves that row exactly as it was.

---

## 9. Ask, Story and Flags

### 9.1 Ask (`POST /api/ask`)
1. Build the schema context: the `backtrack.changes` columns with descriptions, plus the app tables and columns (introspected, cached for 60 s).
2. Prompt the LLM to return **only** one PostgreSQL `SELECT` (JSON output: `{"sql": "...", "reasoning": "..."}`). Include 6–8 few-shot examples ("What did cleanup-agent do?", "Who changed order 812's total?", "Which agent sessions deleted rows today?", "Show the history of customer 42").
3. **Validate with sqlglot:** exactly one statement; it must be a SELECT (CTEs allowed); no DML/DDL anywhere in the tree; no references to `pg_catalog` functions in a deny list (`pg_read_file`, `pg_ls_dir`, `dblink*`, `lo_*`, `pg_sleep`). Wrap it as `SELECT * FROM (<sql>) q LIMIT 200`.
4. Execute as `backtrack_reader` (a read-only transaction with a 5 s timeout).
5. Second LLM call: summarize the rows into a short answer that references specific change ids and transactions. Return `{question, sql, columns, rows, answer}`.
6. On validation or execution failure, retry once with the error message, then return the error to the UI. Never execute unvalidated SQL.

### 9.2 Story (`GET /api/rows/{schema}/{table}/story?pk=`)
Fetch the full lineage history of the row and ask the LLM for a short chronological narrative: who created it, each change (with field before → after), transactions shared with other rows ("in the same transaction, 37 other orders were changed"), and current status. Return the narrative plus the structured events.

### 9.3 Flags (`backtrack/flags.py`)
Rule-based in v0, computed per transaction in SQL:
- `mass_change`: rows affected > 50, or > 5× the actor's median transaction size (when there's history).
- `mass_delete`: deletes > 20.
- `zeroed_values`: ≥ 10 numeric columns set from non-zero to 0 or NULL in one transaction.
- `many_tables`: touches > 5 tables.
- `agent_destructive_attempt`: the SDK recorded a blocked attempt in this session.

Each flag carries a one-line reason. The timeline shows flagged transactions in red.

---

## 10. API (FastAPI)

All responses are JSON. Use pydantic models. Errors are `{error: {code, message, details}}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | DB connectivity + install status |
| GET | `/api/tables` | Tracked tables + skipped tables (no PK) |
| POST | `/api/tables/track` | `{schema}` or `{schema, table}` |
| GET | `/api/timeline` | Query: `actor, kind, session_id, table, since, until, flagged_only, cursor, limit`. Returns transactions: `{txid, started_at, actor, actor_kind, session_id, counts:{insert,update,delete}, tables:[...], flags:[{code,reason}]}`, newest first, cursor-paginated |
| GET | `/api/transactions/{txid}` | All changes in the transaction with field diffs |
| GET | `/api/sessions` | Sessions with actor, kind, first/last seen, counts, flags, undo status |
| GET | `/api/rows/{schema}/{table}/history?pk=<json>` | Versions of one row (lineage-aware) |
| GET | `/api/rows/{schema}/{table}/story?pk=<json>` | LLM narrative + events |
| POST | `/api/undo/preview` | Body: `Selector` → `UndoPreview` |
| POST | `/api/undo/apply` | Body: `{selector, resolutions, preview_hash}` → `UndoResult` (409 if the data changed) |
| GET | `/api/undos` | Past undo operations |
| GET | `/api/guardrails` | Policies + recent blocked attempts |
| PUT | `/api/guardrails/{role}` | Update a policy |
| POST | `/api/ask` | `{question}` → `{sql, columns, rows, answer}` |
| GET | `/api/stream` | SSE: `event: tx` with `{txid}` for each committed transaction (via `LISTEN backtrack_changes`) |

---

## 11. Web UI (React)

**Layout:** a left sidebar (Timeline, Sessions, Tables, Ask, Undo history, Guardrails), with a top bar showing the connection status and a live indicator.

**Color language:** human = blue, app = slate, agent = violet, backtrack (undo) = emerald, flagged = red border + badge.

**Pages and components**
1. **Timeline:** live list of transaction cards (actor chip, kind color, time, counts, tables, flag badges). Filters at the top. New transactions slide in via SSE. Clicking opens the **TransactionDrawer**.
2. **TransactionDrawer:** a changes table (table, PK, op) with expandable field-level diffs (before → after, changed fields highlighted), plus buttons **Undo this transaction** and **Undo entire session**.
3. **Sessions:** one row per session with totals, flags and an "Undo session" action; undone sessions show a badge linking to the undo record.
4. **Row history:** a vertical version timeline with diffs per version and a **Tell me the story** button (renders the narrative).
5. **UndoPreviewModal:** summary ("Restore 34 rows: 12 inserts, 20 updates, 2 deletes · 1 conflict"); a per-row list with status chips (ok / conflict / unsupported). Conflict rows show who changed them later and when, with a **Skip / Force** toggle. There's a collapsible **SQL preview** and an **Apply undo** button (disabled while loading; a 409 shows "Data changed since preview, refresh"). On success: a toast + link to the undo record + an **Undo this undo** button.
6. **Ask:** a question box with suggested questions, the answer card, the SQL in a code block (copy button), and the results table.
7. **Guardrails:** per-role policy editor (row limit, allow DDL, allow TRUNCATE) and a blocked-attempts list.
8. **Tables:** tracked vs skipped (no PK) tables, with a "Track" button.

Empty states should explain what to do next (e.g., "No changes yet. Run `python demo/seed.py`").

---

## 12. Milestones (build in this order)

### M1 — Environment + capture
- docker-compose with Postgres 16; `.env.example`; `backtrack install`; `sql/001`, `002`, `004`; `track_schema`.
- `demo/seed.py`: tables `customers(id identity pk, name, email unique, city, created_at)`, `products(id, name, price numeric(10,2), stock int)`, `orders(id, customer_id fk on delete cascade, status, total numeric(10,2), discount numeric(5,2), created_at)`, `order_items(id, order_id fk on delete cascade, product_id fk, qty, unit_price)`. Seed ~200 customers, 50 products, 1,000 orders.
- **Tests (`test_capture.py`):** insert/update/delete are recorded with the right op, PK, old/new rows and changed_cols; no-op updates aren't recorded; actor/session tagging works; agent role members are forced to `actor_kind='agent'`; cascaded deletes are captured with the same txid; PK-changing updates set `old_pk`; tables without a PK are reported as skipped.
- ✅ All tests pass.

### M2 — Undo engine
- `undo/models.py`, `planner.py`, `apply.py` per Section 8; CLI `undo`.
- **Tests:** `test_undo_basic.py` (undo insert, update, delete, mixed; undo a transaction vs a session; FK ordering with cascades; identity + generated columns; undo of undo), `test_undo_conflicts.py` (later_change, interleaved_change, drift; skip vs force; 409 on a stale preview_hash), `test_undo_property.py` (hypothesis: random interleavings of actors A, B and agent X over 2–3 related tables; check all four properties from Section 8.8; at least 200 examples in CI mode).
- ✅ All tests pass, including the property tests.

### M3 — Guardrails
- `sql/003_guardrails.sql`, the `policies` and `blocked_attempts` tables, SDK error capture.
- **Tests:** an agent can't DROP/ALTER/TRUNCATE (the messages match); an agent UPDATE/DELETE over the limit is blocked and rolled back; the same statements succeed for the admin; blocked attempts are logged via the SDK.
- ✅ All tests pass.

### M4 — API
- All Section 10 endpoints; SSE stream; flags.
- **Tests (`test_api.py`):** happy paths for the timeline, transaction detail, row history, undo preview/apply/409, guardrails, ask (with the LLM mocked).
- ✅ All tests pass; OpenAPI docs render at `/docs`.

### M5 — Web UI
- All Section 11 pages and components against the real API.
- ✅ Manual check: the whole demo flow works in the browser; no console errors.

### M6 — Ask, Story, Flags polish
- nl2sql + validator + reader-role execution; the story endpoint; flags shown in the UI.
- **Tests (`test_ask_validator.py`):** rejects INSERT/UPDATE/DELETE/DDL, multiple statements and denied functions; accepts SELECT/CTE; wraps with LIMIT.
- A golden set of 15 demo questions with expected facts: ≥ 12 correct with a local or hosted model.
- ✅ Validator tests pass; golden set ≥ 12/15.

### M7 — Demo, README, benchmark
- `demo/buggy_agent.py`: connects as `cleanup_agent` (a member of `backtrack_agent`) with `agent_session(actor="cleanup-agent", session_id="cleanup-2026-12-06")`. Then:
  1. "Deduplicate customers": deletes customers sharing a last name, under the row limit by batching, which cascades into orders and items.
  2. "Normalize discounts": sets `total = 0` for discounted orders (the bug).
  3. Tries `DROP TABLE orders`, which is blocked.
- `demo/human_edit.py`: as `alice`, updates the status of one order the agent zeroed (to create a conflict).
- `demo/run_demo.sh`: reset → seed → buggy agent → human edit → prints "Open http://localhost:5173".
- README: the problem (with links to real incidents), a GIF, quickstart (3 commands), how it works (capture → plan → conflicts → apply), guardrails, correctness properties, limitations, roadmap.
- `bench/write_overhead.py`: 10,000 single-row inserts and updates with and without the capture trigger; print the overhead %.
- ✅ The demo runs end to end from a clean clone in under 5 minutes.

---

## 13. Edge cases checklist

- [ ] Table without a PK → skipped and listed; never silently untracked.
- [ ] Composite primary keys.
- [ ] PK-changing UPDATE (single change supported; multiple → `unsupported`).
- [ ] Identity columns (`OVERRIDING SYSTEM VALUE`), generated stored columns (excluded from writes and comparisons).
- [ ] Arrays, enums, numeric, timestamptz, jsonb, bytea round-trip through JSON correctly (test each).
- [ ] Cascaded deletes are captured and restored in FK-safe order.
- [ ] Columns added/dropped after capture: `jsonb_populate_record` ignores unknown keys; missing keys become NULL. Show a "schema drift" warning in the preview when keys don't match the current columns.
- [ ] App-level triggers on restored tables will fire during undo; document this.
- [ ] Sequences are not rewound (re-inserted rows keep their original ids; new ids continue).
- [ ] Very large sessions (10k+ rows): preview pagination; apply in one transaction; time it.
- [ ] Concurrent writes during apply: row locks + preview_hash → 409 instead of silently wrong results.
- [ ] Undo of an undo; undo of a partially conflicted undo.
- [ ] Spoofing: an agent setting `backtrack.actor_kind='human'` is still recorded as `agent`; agents can't write to `backtrack.*`.

---

## 14. Definition of done for v0

- `docker compose up` + `python demo/run_demo.sh` → the browser shows the damaged timeline in red, Ask explains what the agent did, the undo preview shows exactly one conflict, applying restores the data and keeps Alice's edit, and "Undo this undo" works.
- All tests pass, including ≥ 200 hypothesis examples for the undo properties.
- README with a GIF, correctness properties, a write-overhead number and honest limitations.
