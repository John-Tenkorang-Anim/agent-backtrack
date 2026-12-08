-- Agent Backtrack: capture trigger and tracking helpers (SPEC Section 5). Idempotent.

-- True when `r` is (transitively) a member of backtrack_agent.
-- We deliberately do NOT use pg_has_role(r, 'backtrack_agent', 'member'): it returns true for
-- every superuser, and the bootstrap admin (backtrack_admin in docker-compose) is a superuser,
-- so every admin change would be recorded as an agent change and hit the agent row limit.
-- Walking pg_auth_members gives real membership only.
-- plpgsql rather than SQL on purpose: it runs once per captured row, and Postgres 16 re-plans a
-- non-inlinable SQL function's body on every call, while plpgsql caches the plan per session.
-- That alone was ~70% of the capture overhead (bench/write_overhead.py).
create or replace function backtrack.is_agent(r name default session_user) returns boolean
language plpgsql stable
security definer
set search_path = pg_catalog
as $$
begin
  return exists (
    with recursive up(oid) as (
      select m.roleid from pg_auth_members m join pg_roles me on me.oid = m.member
       where me.rolname = r
      union
      select m.roleid from pg_auth_members m join up on m.member = up.oid
    )
    select 1 from up join pg_roles g on g.oid = up.oid where g.rolname = 'backtrack_agent'
  );
end $$;

-- The SET clauses pin how to_jsonb() renders session-dependent types (timestamptz offsets,
-- intervals, floats, bytea). Without them, a row written by a session in another time zone would
-- serialize differently from the same row read later, and undo would report false "drift".
-- backtrack.normalize_session() applies the same settings when undo reads current rows.
create or replace function backtrack.capture() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
set timezone = 'UTC'
set intervalstyle = 'postgres'
set extra_float_digits = 3
set bytea_output = 'hex'
as $$
declare
  pk_cols  text[] := TG_ARGV;   -- primary key column names, passed when the trigger is attached
  old_j    jsonb;
  new_j    jsonb;
  pk_j     jsonb;
  old_pk_j jsonb;
  cols     text[];
  v_actor  text;
  v_kind   text;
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
  if v_kind not in ('human', 'app', 'agent', 'backtrack') then
    v_kind := 'human';
  end if;
  -- Anti-spoofing: members of backtrack_agent are ALWAYS recorded as agents, whatever they
  -- put in backtrack.actor_kind.
  if backtrack.is_agent(session_user) then
    v_kind := 'agent';
  end if;

  insert into backtrack.changes
    (txid, actor, actor_kind, session_id, schema_name, table_name, op, pk, old_pk, old_row, new_row, changed_cols)
  values
    (txid_current(), v_actor, v_kind, nullif(current_setting('backtrack.session', true), ''),
     TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP, pk_j, old_pk_j, old_j, new_j, cols);

  -- Identical payloads in one transaction are collapsed by Postgres: one notify per transaction.
  perform pg_notify('backtrack_changes', txid_current()::text);
  return null;
end $$;

-- Primary key columns of a table, in key order (null if it has none). Capture and undo use
-- key_columns below, which falls back to a unique index.
create or replace function backtrack.pk_columns(target regclass) returns text[]
language sql stable
set search_path = pg_catalog
as $$
  select array_agg(a.attname::text order by k.ord)
    from pg_index i
   cross join lateral unnest(i.indkey::int2[]) with ordinality as k(attnum, ord)
    join pg_attribute a on a.attrelid = i.indrelid and a.attnum = k.attnum
   where i.indrelid = target and i.indisprimary and k.ord <= i.indnkeyatts
$$;

-- The index that identifies a table's rows for capture and undo: the primary key, or else a
-- UNIQUE index whose key columns are all NOT NULL (so no two rows can share a key). Partial,
-- expression and not-yet-valid indexes don't qualify: they don't cover every row. A deferrable
-- unique index doesn't either, because rows may share a key mid-transaction. Among several, the
-- one with the fewest columns wins, then the name, so the choice is stable. Null: no usable key.
create or replace function backtrack.key_index(target regclass) returns regclass
language sql stable
set search_path = pg_catalog
as $$
  select i.indexrelid::regclass
    from pg_index i join pg_class ic on ic.oid = i.indexrelid
   where i.indrelid = target
     and (i.indisprimary
          or (i.indisunique and i.indimmediate and i.indisvalid
              and i.indpred is null and i.indexprs is null
              and not exists (
                select 1 from unnest(i.indkey::int2[]) with ordinality k(attnum, ord)
                  join pg_attribute a on a.attrelid = i.indrelid and a.attnum = k.attnum
                 where k.ord <= i.indnkeyatts and not a.attnotnull)))
   order by i.indisprimary desc, i.indnkeyatts, ic.relname
   limit 1
$$;

-- Columns of the row key (see key_index), in index order; null if the table has none.
-- INCLUDE columns are not part of the key.
create or replace function backtrack.key_columns(target regclass) returns text[]
language sql stable
set search_path = pg_catalog
as $$
  select array_agg(a.attname::text order by k.ord)
    from pg_index i
   cross join lateral unnest(i.indkey::int2[]) with ordinality as k(attnum, ord)
    join pg_attribute a on a.attrelid = i.indrelid and a.attnum = k.attnum
   where i.indexrelid = backtrack.key_index(target) and k.ord <= i.indnkeyatts
$$;

-- TRUNCATE fires no row triggers, so a statement-level BEFORE TRUNCATE trigger records every
-- row as a DELETE (via = 'TRUNCATE') while the rows still exist. Undo then re-inserts them like
-- any other deleted rows. It costs one history row per truncated row. Agents without
-- allow_truncate never get here: backtrack_guard_truncate fires first (same-event triggers fire
-- in name order) and raises. TRUNCATE ... CASCADE fires this for every truncated table.
create or replace function backtrack.capture_truncate() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
set timezone = 'UTC'
set intervalstyle = 'postgres'
set extra_float_digits = 3
set bytea_output = 'hex'
as $$
declare
  key_cols text[] := TG_ARGV;   -- row key columns, passed when the trigger is attached
  v_actor  text;
  v_kind   text;
  n        bigint;
begin
  v_actor := coalesce(nullif(current_setting('backtrack.actor', true), ''), session_user);
  v_kind  := coalesce(nullif(current_setting('backtrack.actor_kind', true), ''), 'human');
  if v_kind not in ('human', 'app', 'agent', 'backtrack') then
    v_kind := 'human';
  end if;
  if backtrack.is_agent(session_user) then
    v_kind := 'agent';
  end if;

  -- Rows go in key order so ids are deterministic; undo orders re-inserts by foreign keys.
  execute format(
    'insert into backtrack.changes'
    ' (txid, actor, actor_kind, session_id, schema_name, table_name, op, pk, old_row, via)'
    ' select txid_current(), $1, $2, $3, $4, $5, %L, k.pk, r.j, %L'
    '   from (select to_jsonb(t) as j from %I.%I t) r'
    '  cross join lateral (select jsonb_object_agg(c, r.j -> c) as pk,'
    '                             jsonb_agg(r.j -> c order by o) as ord'
    '                        from unnest($6::text[]) with ordinality u(c, o)) k'
    '  order by k.ord',
    'DELETE', 'TRUNCATE', TG_TABLE_SCHEMA, TG_TABLE_NAME)
  using v_actor, v_kind, nullif(current_setting('backtrack.session', true), ''),
        TG_TABLE_SCHEMA, TG_TABLE_NAME, key_cols;
  get diagnostics n = row_count;

  if n > 0 then
    perform pg_notify('backtrack_changes', txid_current()::text);
  end if;
  raise notice 'Agent Backtrack: TRUNCATE of %.% recorded % row(s); it can be undone.',
    TG_TABLE_SCHEMA, TG_TABLE_NAME, n;
  return null;
end $$;

-- Attach the capture trigger (and, once 003 is installed, the guardrail triggers).
create or replace function backtrack.track_table(target regclass) returns void
language plpgsql
set search_path = pg_catalog, backtrack
as $$
declare
  v_schema text;
  v_table  text;
  v_kind   "char";
  v_pk     text[];
  v_args   text;
  v_qual   text;
  v_seq    text;
begin
  -- Marks the DDL below as Backtrack's own, so the DDL log (sql/005) skips it.
  perform set_config('backtrack.internal', 'on', true);
  select n.nspname, c.relname, c.relkind into v_schema, v_table, v_kind
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where c.oid = target;
  if v_schema = 'backtrack' then
    raise exception 'Agent Backtrack: refusing to track its own table %.%', v_schema, v_table;
  end if;
  if v_kind <> 'r' then
    raise exception 'Agent Backtrack: %.% is not an ordinary table', v_schema, v_table
      using errcode = 'feature_not_supported';
  end if;
  v_pk := backtrack.key_columns(target);
  if v_pk is null then
    raise exception 'Agent Backtrack: table %.% has no primary key or usable unique index, so it cannot be tracked', v_schema, v_table
      using errcode = 'feature_not_supported',
            hint = 'Add a primary key, or a UNIQUE index on NOT NULL columns; undo needs a stable row identity.';
  end if;

  v_qual := format('%I.%I', v_schema, v_table);
  select string_agg(quote_literal(c), ', ') into v_args from unnest(v_pk) c;

  -- The trigger name matters: same-event AFTER ROW triggers fire in name order (C collation),
  -- so "backtrack_capture" fires after the "RI_ConstraintTrigger_*" cascade triggers. A cascaded
  -- DELETE therefore records the children before the parent, and undo (which replays in
  -- descending id order) re-inserts the parent before its children.
  execute format('drop trigger if exists backtrack_capture on %s', v_qual);
  execute format(
    'create trigger backtrack_capture after insert or update or delete on %s '
    'for each row execute function backtrack.capture(%s)', v_qual, v_args);
  -- Named to sort after backtrack_guard_truncate, which must reject agents first.
  execute format('drop trigger if exists backtrack_truncate_capture on %s', v_qual);
  execute format(
    'create trigger backtrack_truncate_capture before truncate on %s '
    'for each statement execute function backtrack.capture_truncate(%s)', v_qual, v_args);

  if to_regprocedure('backtrack.attach_guards(regclass)') is not null then
    execute 'select backtrack.attach_guards($1)' using target;
  end if;

  -- Access for the built-in roles (SPEC Section 6): agents get DML on app tables only (never
  -- ownership, never TRUNCATE); the Ask reader gets SELECT.
  if exists (select 1 from pg_roles where rolname = 'backtrack_agent') then
    execute format('grant usage on schema %I to backtrack_agent, backtrack_reader', v_schema);
    execute format('grant select, insert, update, delete on %s to backtrack_agent', v_qual);
    execute format('grant select on %s to backtrack_reader', v_qual);
    for v_seq in
      select pg_get_serial_sequence(v_qual, a.attname)
        from pg_attribute a
       where a.attrelid = target and a.attnum > 0 and not a.attisdropped
         and pg_get_serial_sequence(v_qual, a.attname) is not null
    loop
      execute format('grant usage, select on sequence %s to backtrack_agent', v_seq);
    end loop;
  end if;

  insert into backtrack.tracked_tables (schema_name, table_name, pk_cols, key_index)
  select v_schema, v_table, v_pk,
         case when i.indisprimary then null else (select relname::text from pg_class where oid = i.indexrelid) end
    from pg_index i where i.indexrelid = backtrack.key_index(target)
  on conflict (schema_name, table_name)
  do update set pk_cols = excluded.pk_cols, key_index = excluded.key_index;
  perform set_config('backtrack.internal', '', true);
end $$;

create or replace function backtrack.untrack_table(target regclass) returns void
language plpgsql
set search_path = pg_catalog, backtrack
as $$
declare
  v_schema text;
  v_table  text;
  v_qual   text;
  v_trg    text;
begin
  perform set_config('backtrack.internal', 'on', true);
  select n.nspname, c.relname into v_schema, v_table
    from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.oid = target;
  v_qual := format('%I.%I', v_schema, v_table);
  foreach v_trg in array array['backtrack_capture', 'backtrack_truncate_capture',
                               'backtrack_guard_truncate',
                               'backtrack_guard_update_limit', 'backtrack_guard_delete_limit']
  loop
    execute format('drop trigger if exists %I on %s', v_trg, v_qual);
  end loop;
  delete from backtrack.tracked_tables where schema_name = v_schema and table_name = v_table;
  perform set_config('backtrack.internal', '', true);
end $$;

-- Track every ordinary table with a row key (primary key or usable unique index) in a schema.
-- Returns the skipped tables so callers can show them; they are never silently left untracked.
create or replace function backtrack.track_schema(p_schema text) returns text[]
language plpgsql
set search_path = pg_catalog, backtrack
as $$
declare
  r record;
  skipped text[] := '{}';
begin
  if p_schema = 'backtrack' then
    raise exception 'Agent Backtrack: refusing to track its own schema';
  end if;
  for r in
    select c.oid, c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = p_schema and c.relkind = 'r'
     order by c.relname
  loop
    if backtrack.key_columns(r.oid) is null then
      skipped := skipped || format('%I.%I', p_schema, r.relname);
      raise warning 'Agent Backtrack: skipping %.% (no primary key or usable unique index)', p_schema, r.relname;
    else
      perform backtrack.track_table(r.oid);
    end if;
  end loop;
  return skipped;
end $$;

-- Tables tracked by an earlier version get the TRUNCATE capture trigger now.
do $$
declare
  r record;
begin
  for r in select to_regclass(format('%I.%I', schema_name, table_name)) as oid, pk_cols
             from backtrack.tracked_tables
  loop
    if r.oid is not null then
      execute format('drop trigger if exists backtrack_truncate_capture on %s', r.oid);
      execute format(
        'create trigger backtrack_truncate_capture before truncate on %s '
        'for each statement execute function backtrack.capture_truncate(%s)',
        r.oid, (select string_agg(quote_literal(c), ', ') from unnest(r.pk_cols) c));
    end if;
  end loop;
end $$;

-- Only the owner (the installing admin) may call these. Trigger firing does not need EXECUTE.
revoke execute on all functions in schema backtrack from public;
