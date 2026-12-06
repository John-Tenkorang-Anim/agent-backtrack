-- Agent Backtrack: guardrails for agent roles (SPEC Section 6). Idempotent.
--
-- Defense in depth:
--   1. Privileges (primary, sql/004 + track_table): agents never own app tables (so they can't
--      DROP/ALTER them) and have no TRUNCATE privilege.
--   2. An event trigger on ddl_command_start blocks DDL from agent roles (needs a superuser to
--      install; skipped with a warning otherwise).
--   3. A BEFORE TRUNCATE trigger on tracked tables blocks agents even if someone grants TRUNCATE.
--   4. A statement-level row-limit guard on UPDATE/DELETE (transition tables count the rows,
--      including rows reached through ON DELETE CASCADE).
-- Blocked statements raise insufficient_privilege (42501) with a "Blocked by Agent Backtrack:"
-- prefix and roll back. Postgres checks privileges before firing TRUNCATE triggers, so an agent
-- without the privilege gets Postgres' own "permission denied" from layer 1 instead.

-- Effective policy for a role: its own row, else the backtrack_agent default row, else defaults.
create or replace function backtrack.agent_policy(
  r name,
  out max_rows integer,
  out allow_ddl boolean,
  out allow_truncate boolean
)
language sql stable
security definer
set search_path = pg_catalog, backtrack
as $$
  select coalesce(p.max_rows_per_statement, g.max_rows_per_statement, 100),
         coalesce(p.allow_ddl, g.allow_ddl, false),
         coalesce(p.allow_truncate, g.allow_truncate, false)
    from (select 1) one
    left join backtrack.policies p on p.role_name = r
    left join backtrack.policies g on g.role_name = 'backtrack_agent'
$$;

create or replace function backtrack.guard_row_limit() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
declare
  n     bigint;
  limit_ integer;
begin
  if not backtrack.is_agent(session_user) then
    return null;
  end if;
  select max_rows into limit_ from backtrack.agent_policy(session_user);
  select count(*) into n from old_rows;
  if n > limit_ then
    raise exception 'Blocked by Agent Backtrack: statement affected % rows (limit %) for agent role "%".',
      n, limit_, session_user
      using errcode = 'insufficient_privilege',
            detail = format('%s on %I.%I', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME),
            hint = 'Batch the change, or raise max_rows_per_statement for this role in backtrack.policies.';
  end if;
  return null;
end $$;

create or replace function backtrack.guard_truncate() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
begin
  if backtrack.is_agent(session_user) then
    if not (select allow_truncate from backtrack.agent_policy(session_user)) then
      raise exception 'Blocked by Agent Backtrack: TRUNCATE from agent role "%" requires approval.', session_user
        using errcode = 'insufficient_privilege',
              detail = format('TRUNCATE on %I.%I', TG_TABLE_SCHEMA, TG_TABLE_NAME);
    end if;
  else
    raise warning 'Agent Backtrack: TRUNCATE on %.% by "%" is not captured and cannot be undone.',
      TG_TABLE_SCHEMA, TG_TABLE_NAME, session_user;
  end if;
  return null;
end $$;

create or replace function backtrack.guard_ddl() returns event_trigger
language plpgsql
security definer
set search_path = pg_catalog, backtrack
as $$
begin
  if backtrack.is_agent(session_user)
     and not (select allow_ddl from backtrack.agent_policy(session_user)) then
    raise exception 'Blocked by Agent Backtrack: % from agent role "%" requires approval.', tg_tag, session_user
      using errcode = 'insufficient_privilege';
  end if;
end $$;

-- Called by track_table(). Transition tables need one trigger per event.
create or replace function backtrack.attach_guards(target regclass) returns void
language plpgsql
set search_path = pg_catalog, backtrack
as $$
declare
  q text;
begin
  select format('%I.%I', n.nspname, c.relname) into q
    from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.oid = target;
  execute format('drop trigger if exists backtrack_guard_truncate on %s', q);
  execute format('create trigger backtrack_guard_truncate before truncate on %s '
                 'for each statement execute function backtrack.guard_truncate()', q);
  execute format('drop trigger if exists backtrack_guard_update_limit on %s', q);
  execute format('create trigger backtrack_guard_update_limit after update on %s '
                 'referencing old table as old_rows '
                 'for each statement execute function backtrack.guard_row_limit()', q);
  execute format('drop trigger if exists backtrack_guard_delete_limit on %s', q);
  execute format('create trigger backtrack_guard_delete_limit after delete on %s '
                 'referencing old table as old_rows '
                 'for each statement execute function backtrack.guard_row_limit()', q);
end $$;

-- Tables tracked before this file was installed get their guards now.
do $$
declare
  r record;
begin
  for r in select to_regclass(format('%I.%I', schema_name, table_name)) as oid
             from backtrack.tracked_tables
  loop
    if r.oid is not null then
      perform backtrack.attach_guards(r.oid);
    end if;
  end loop;
end $$;

-- Layer 2 needs a superuser. On hosted Postgres without one, install continues with layer 1.
do $$
begin
  if (select rolsuper from pg_roles where rolname = current_user) then
    drop event trigger if exists backtrack_guard_ddl;
    create event trigger backtrack_guard_ddl on ddl_command_start
      execute function backtrack.guard_ddl();
  else
    raise warning 'Agent Backtrack: not a superuser, so the DDL event trigger (guardrail layer 2) was not installed. Privileges (layer 1) still stop agents from altering tables they do not own.';
  end if;
end $$;

revoke execute on all functions in schema backtrack from public;
