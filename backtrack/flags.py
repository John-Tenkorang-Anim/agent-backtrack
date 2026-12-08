"""Suspicious-transaction flags (SPEC 9.3): rule-based, computed per transaction in SQL.

The flags CTE is shared by the timeline, the transaction drawer and the sessions list. Every flag
carries a one-line reason, shown on the timeline (flagged transactions are red). Thresholds:

- mass_change: > 50 rows, or > 5x the actor's median transaction size (once it has 5 transactions)
- mass_delete: > 20 deletes
- zeroed_values: >= 10 numeric values set from non-zero to 0 or NULL
- many_tables: > 5 tables
- agent_destructive_attempt: the SDK recorded a blocked attempt in this session
- truncate: a TRUNCATE was recorded (every row as a delete)
- agent_schema_change: an agent ran DDL (only possible when its policy allows DDL)
"""

from __future__ import annotations

from typing import LiteralString

# Expects a CTE named `tx` with one row per transaction: txid, actor, actor_kind, session_id, n,
# deletes, ddl, truncated, n_tables. Adds `flags` (a jsonb array of {code, reason}). `%` is
# doubled because the CTE is always executed with bind parameters (psycopg would read `%s` in a
# literal as a placeholder).
FLAGS_CTE: LiteralString = """
actor_tx as (
  select (array_agg(actor order by id))[1] as actor, txid, count(*) as n
    from backtrack.changes group by txid
),
actor_median as (
  select actor, percentile_cont(0.5) within group (order by n) as median, count(*) as txs
    from actor_tx group by actor
),
zeroed as (
  select c.txid, count(*) as zeroed
    from backtrack.changes c
    cross join lateral unnest(c.changed_cols) col
   where c.op = 'UPDATE'
     and c.txid in (select txid from tx)
     and jsonb_typeof(c.old_row -> col) = 'number'
     and (c.old_row ->> col)::numeric <> 0
     and (jsonb_typeof(c.new_row -> col) = 'null'
          or (jsonb_typeof(c.new_row -> col) = 'number' and (c.new_row ->> col)::numeric = 0))
   group by c.txid
),
blocked as (
  select session_id, count(*) as attempts,
         (array_agg(message order by id desc))[1] as last_message
    from backtrack.blocked_attempts where session_id is not null group by session_id
),
flagged as (
  select tx.*,
         coalesce((
           select jsonb_agg(f) from (values
             (case when tx.n > 50 then jsonb_build_object('code', 'mass_change', 'reason',
                     format('%%s rows changed in one transaction (threshold 50)', tx.n))
                   when am.txs >= 5 and tx.n > 5 * am.median then jsonb_build_object('code', 'mass_change',
                     'reason', format('%%s rows changed: more than 5x this actor''s median of %%s', tx.n, am.median))
              end),
             (case when tx.deletes > 20 then jsonb_build_object('code', 'mass_delete', 'reason',
                     format('%%s rows deleted in one transaction (threshold 20)', tx.deletes)) end),
             (case when coalesce(z.zeroed, 0) >= 10 then jsonb_build_object('code', 'zeroed_values',
                     'reason', format('%%s numeric values set from non-zero to 0 or NULL', z.zeroed)) end),
             (case when tx.n_tables > 5 then jsonb_build_object('code', 'many_tables', 'reason',
                     format('touched %%s tables in one transaction (threshold 5)', tx.n_tables)) end),
             (case when tx.truncated > 0 then jsonb_build_object('code', 'truncate', 'reason',
                     format('TRUNCATE: %%s rows recorded as deletes', tx.truncated)) end),
             (case when tx.ddl > 0 and tx.actor_kind = 'agent' then jsonb_build_object('code',
                     'agent_schema_change', 'reason',
                     format('agent ran %%s schema change(s)', tx.ddl)) end),
             (case when b.attempts > 0 then jsonb_build_object('code', 'agent_destructive_attempt',
                     'reason', format('%%s blocked attempt(s) in this session, e.g. "%%s"', b.attempts,
                                      b.last_message)) end)
           ) v(f) where f is not null
         ), '[]'::jsonb) as flags
    from tx
    left join actor_median am on am.actor = tx.actor
    left join zeroed z on z.txid = tx.txid
    left join blocked b on b.session_id = tx.session_id
)
"""
