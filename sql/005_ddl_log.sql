-- Agent Backtrack: DDL audit log. Idempotent.
--
-- Two event triggers record schema changes into backtrack.ddl_log, in the same transaction as
-- the DDL (a rolled-back ALTER leaves no entry). They are a record only: undo never reverses
-- DDL. DDL that guardrail layer 2 blocks for an agent never runs, so it shows up in
-- backtrack.blocked_attempts instead.
--
-- Skipped: Backtrack's own objects and installs (the backtrack schema, backtrack_* triggers and
-- anything run while backtrack.internal is set, e.g. track_table's triggers and grants),
-- temporary objects and objects created by extensions.

-- The statement text, except for commands whose options can hold credentials (the Ask reader
-- can read this table).
create or replace function backtrack.ddl_statement(tag text) returns text
language sql stable
set search_path = pg_catalog
as $$
  select case when tag ~ '(USER MAPPING|SERVER|SUBSCRIPTION)$' then null
              else left(current_query(), 4000) end
$$;

-- Who is acting, with the same rules as backtrack.capture() (agents can't pose as humans).
create or replace function backtrack.current_actor(out actor text, out actor_kind text, out session_id text)
language plpgsql stable
security definer
set search_path = pg_catalog, backtrack
as $$
begin
  actor := coalesce(nullif(current_setting('backtrack.actor', true), ''), session_user);
  actor_kind := coalesce(nullif(current_setting('backtrack.actor_kind', true), ''), 'human');
  if actor_kind not in ('human', 'app', 'agent', 'backtrack') then
    actor_kind := 'human';
  end if;
  if backtrack.is_agent(session_user) then
    actor_kind := 'agent';
  end if;
  session_id := nullif(current_setting('backtrack.session', true), '');
end $$;

create or replace function backtrack.log_ddl() returns event_trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
declare
  r  record;
  me record;
  creates_table boolean;
begin
  if coalesce(current_setting('backtrack.internal', true), '') = 'on' then
    return;
  end if;
  me := backtrack.current_actor();
  -- One call covers one statement. CREATE TABLE also reports the indexes and sequences it makes
  -- for its constraints and serial columns; the table entry stands for them.
  creates_table := exists (select 1 from pg_event_trigger_ddl_commands()
                            where command_tag in ('CREATE TABLE', 'CREATE TABLE AS'));
  -- A GRANT on several tables reports one entry per table, all without an identity: log the
  -- distinct entries, in the order Postgres reported them.
  for r in
    select d.command_tag, d.object_type, d.schema_name, d.object_identity,
           bool_or(d.in_extension) as in_extension
      from pg_event_trigger_ddl_commands() with ordinality d
     group by 1, 2, 3, 4
     order by min(d.ordinality)
  loop
    continue when creates_table and r.object_type in ('index', 'sequence');
    continue when r.in_extension
      or r.schema_name = 'backtrack' or r.schema_name like 'pg\_temp%'
      or (r.object_type = 'schema' and r.object_identity = 'backtrack')
      or (r.object_type = 'trigger' and r.object_identity like 'backtrack\_%');
    insert into backtrack.ddl_log
      (actor, actor_kind, session_id, command_tag, object_type, schema_name, object_identity, statement)
    values
      (me.actor, me.actor_kind, me.session_id, r.command_tag, r.object_type, r.schema_name,
       r.object_identity, backtrack.ddl_statement(r.command_tag));
  end loop;
end $$;

-- DROP reports its objects only here (ddl_command_end lists nothing for it). `original` keeps
-- the objects named in the statement and leaves out dependents (a table's indexes, its type).
-- A dropped tracked table also leaves backtrack.tracked_tables; its history stays.
create or replace function backtrack.log_drop() returns event_trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
declare
  r  record;
  me record;
  internal boolean := coalesce(current_setting('backtrack.internal', true), '') = 'on';
begin
  me := backtrack.current_actor();
  for r in select * from pg_event_trigger_dropped_objects() loop
    if r.object_type = 'table' then
      delete from backtrack.tracked_tables
       where schema_name = r.schema_name and table_name = r.object_name;
    end if;
    continue when internal or not r.original or r.is_temporary
      or r.schema_name = 'backtrack'
      or (r.object_type = 'schema' and r.object_identity = 'backtrack')
      or (r.object_type = 'trigger' and r.object_identity like 'backtrack\_%');
    insert into backtrack.ddl_log
      (actor, actor_kind, session_id, command_tag, object_type, schema_name, object_identity, statement)
    values
      (me.actor, me.actor_kind, me.session_id, tg_tag, r.object_type, r.schema_name,
       r.object_identity, backtrack.ddl_statement(tg_tag));
  end loop;
end $$;

-- Event triggers need a superuser, like guardrail layer 2. Without one, install continues
-- without the DDL log.
do $$
begin
  if (select rolsuper from pg_roles where rolname = current_user) then
    drop event trigger if exists backtrack_log_ddl;
    create event trigger backtrack_log_ddl on ddl_command_end
      execute function backtrack.log_ddl();
    drop event trigger if exists backtrack_log_drop;
    create event trigger backtrack_log_drop on sql_drop
      execute function backtrack.log_drop();
  else
    raise warning 'Agent Backtrack: not a superuser, so the DDL log event triggers were not installed.';
  end if;
end $$;

revoke execute on all functions in schema backtrack from public;
grant select on backtrack.ddl_log to backtrack_reader;
