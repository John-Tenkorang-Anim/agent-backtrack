-- Agent Backtrack: roles and grants (SPEC Section 6). Idempotent.
-- backtrack_admin is the installing role (it owns the backtrack schema and, in the demo, the app
-- tables). The installer sets backtrack_reader's password from READER_DATABASE_URL afterwards.

do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'backtrack_reader') then
    create role backtrack_reader login password 'reader';
  end if;
  -- Group role: concrete agent logins (e.g. cleanup_agent) are members. Never an owner.
  if not exists (select 1 from pg_roles where rolname = 'backtrack_agent') then
    create role backtrack_agent nologin;
  end if;
end $$;

-- The Ask reader is read-only with a short timeout at the role level. The Ask executor also sets
-- READ ONLY + statement_timeout per transaction, so these are a second layer.
alter role backtrack_reader set default_transaction_read_only = on;
alter role backtrack_reader set statement_timeout = '5s';

grant usage on schema backtrack to backtrack_reader;
grant select on all tables in schema backtrack to backtrack_reader;

-- Agents get nothing in backtrack.*: no schema usage, no table or sequence privileges. History is
-- written only through the SECURITY DEFINER capture() trigger function.
revoke all on schema backtrack from backtrack_agent;
revoke all on all tables in schema backtrack from backtrack_agent;
revoke all on all sequences in schema backtrack from backtrack_agent;

-- Default policy for every agent login without its own row (SPEC Section 6, layer 4).
insert into backtrack.policies (role_name) values ('backtrack_agent') on conflict do nothing;
