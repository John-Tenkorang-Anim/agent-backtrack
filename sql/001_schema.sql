-- Agent Backtrack: history schema (SPEC Section 4). Idempotent: safe to re-run.
create schema if not exists backtrack;

-- Ordering note: for the *same row*, changes.id order equals the true modification order.
-- Row-level locks serialize writers, and the AFTER ROW capture trigger calls nextval only
-- after the row lock is held. Across *different* rows, ids from concurrent transactions may
-- interleave, which is fine: undo conflicts are evaluated per row.
create table if not exists backtrack.changes (
  id            bigserial primary key,
  txid          bigint      not null,
  tx_started_at timestamptz not null default transaction_timestamp(),
  changed_at    timestamptz not null default clock_timestamp(),
  db_role       text        not null default session_user,
  actor         text        not null,
  actor_kind    text        not null check (actor_kind in ('human','app','agent','backtrack')),
  session_id    text,
  schema_name   text        not null,
  table_name    text        not null,
  op            text        not null check (op in ('INSERT','UPDATE','DELETE')),
  pk            jsonb       not null,   -- primary key AFTER the change (BEFORE for DELETE)
  old_pk        jsonb,                  -- set only when an UPDATE changed the primary key
  old_row       jsonb,                  -- null for INSERT
  new_row       jsonb,                  -- null for DELETE
  changed_cols  text[]                  -- UPDATE only
);

create index if not exists changes_txid_idx       on backtrack.changes (txid);
create index if not exists changes_session_idx    on backtrack.changes (session_id);
create index if not exists changes_row_idx        on backtrack.changes (schema_name, table_name, pk);
-- Row-lineage lookups follow PK-changing updates through old_pk (undo planner, row history).
create index if not exists changes_old_pk_idx     on backtrack.changes (schema_name, table_name, old_pk)
  where old_pk is not null;
create index if not exists changes_changed_at_idx on backtrack.changes (changed_at);
create index if not exists changes_actor_idx      on backtrack.changes (actor, changed_at);

create table if not exists backtrack.tracked_tables (
  schema_name text not null,
  table_name  text not null,
  pk_cols     text[] not null,
  tracked_at  timestamptz not null default now(),
  primary key (schema_name, table_name)
);

create table if not exists backtrack.undos (
  id          uuid primary key,
  selector    jsonb not null,
  resolutions jsonb not null default '{}',
  created_by  text  not null,
  created_at  timestamptz not null default now(),
  status      text  not null check (status in ('applied','failed')),
  summary     jsonb not null
);

create table if not exists backtrack.policies (
  role_name                text primary key,
  max_rows_per_statement   integer not null default 100 check (max_rows_per_statement > 0),
  allow_ddl                boolean not null default false,
  allow_truncate           boolean not null default false
);

-- Guardrail violations roll back with the offending transaction, so the SDK records them
-- here afterwards through a separate admin connection (SPEC Section 6).
create table if not exists backtrack.blocked_attempts (
  id         bigserial primary key,
  at         timestamptz not null default now(),
  db_role    text not null,
  actor      text,
  session_id text,
  sqlstate   text,
  message    text not null,
  statement  text
);
create index if not exists blocked_attempts_session_idx on backtrack.blocked_attempts (session_id);

-- Nobody but the owner (the installing admin) may touch the history directly.
revoke all on schema backtrack from public;
revoke all on all tables in schema backtrack from public;
revoke all on all sequences in schema backtrack from public;
