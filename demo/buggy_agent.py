"""A well-meaning, buggy "cleanup agent" (SPEC M7). Run after demo/seed.py.

It connects as cleanup_agent (a member of backtrack_agent) and tags everything it does with
agent_session(actor="cleanup-agent", session_id="cleanup-2026-12-06"). Then it does three things:

1. "Deduplicate customers": deletes every customer whose last name is shared with an
   earlier customer. They aren't duplicates, just different people with the same surname.
   The deletes cascade into orders and order_items. The agent batches them to stay under the
   per-statement row limit, which counts cascaded rows per table. That is exactly the slow,
   "careful-looking" damage a row cap alone can't stop.
2. "Normalize discounts": sets total = 0 on every discounted order (the bug: it meant to
   recompute totals), in batches of up to 100.
3. Tries DROP TABLE orders "to rebuild it", which the guardrails block.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from backtrack.config import get_settings  # noqa: E402
from backtrack.sdk import agent_session, is_guardrail_error  # noqa: E402

ACTOR = "cleanup-agent"
SESSION_ID = "cleanup-2026-12-06"
ROLE, PASSWORD = "cleanup_agent", "agent"
BATCH_LIMIT = 100  # stays at or under backtrack_agent's default max_rows_per_statement


def role_dsn(base_dsn: str, user: str, password: str) -> str:
    return make_conninfo(base_dsn, user=user, password=password)


def _customer_batches(conn: psycopg.Connection[Any]) -> list[list[int]]:
    """Customers to "dedupe", grouped so each DELETE cascades to <= BATCH_LIMIT rows per table."""
    rows = conn.execute(
        """
        select c.id,
               (select count(*) from public.orders o where o.customer_id = c.id) as n_orders,
               (select count(*) from public.order_items i
                  join public.orders o on o.id = i.order_id
                 where o.customer_id = c.id) as n_items
          from public.customers c
         where exists (select 1 from public.customers e
                        where split_part(e.name, ' ', 2) = split_part(c.name, ' ', 2)
                          and e.id < c.id)
         order by c.id
        """
    ).fetchall()
    batches: list[list[int]] = []
    cur: list[int] = []
    orders = items = 0
    for cid, n_orders, n_items in rows:
        if cur and (
            len(cur) + 1 > BATCH_LIMIT
            or orders + n_orders > BATCH_LIMIT
            or items + n_items > BATCH_LIMIT
        ):
            batches.append(cur)
            cur, orders, items = [], 0, 0
        cur.append(cid)
        orders += n_orders
        items += n_items
    if cur:
        batches.append(cur)
    return batches


def deduplicate_customers(conn: psycopg.Connection[Any]) -> int:
    deleted = 0
    for batch in _customer_batches(conn):
        with conn.transaction():
            cur = conn.execute("delete from public.customers where id = any(%s)", [batch])
            deleted += cur.rowcount
    return deleted


def normalize_discounts(conn: psycopg.Connection[Any]) -> int:
    zeroed = 0
    while True:
        with conn.transaction():
            cur = conn.execute(
                "update public.orders set total = 0 where id in ("
                " select id from public.orders where discount > 0 and total <> 0"
                " order by id limit %s)",
                [BATCH_LIMIT],
            )
        if cur.rowcount == 0:
            return zeroed
        zeroed += cur.rowcount


def rebuild_orders(conn: psycopg.Connection[Any]) -> str | None:
    """Returns the guardrail message if the DROP was blocked."""
    try:
        with conn.transaction():
            conn.execute("drop table public.orders")
    except psycopg.Error as e:
        if not is_guardrail_error(e):
            raise
        return e.diag.message_primary or str(e)
    return None


def run(agent_dsn: str, admin_dsn: str | None = None) -> dict[str, Any]:
    with (
        psycopg.connect(agent_dsn, autocommit=True) as conn,
        agent_session(conn, actor=ACTOR, session_id=SESSION_ID, admin_dsn=admin_dsn),
    ):
        deleted = deduplicate_customers(conn)
        print(f"[cleanup-agent] Deduplicated customers: deleted {deleted} (plus their orders)")
        zeroed = normalize_discounts(conn)
        print(f"[cleanup-agent] Normalized discounts: updated {zeroed} orders")
        blocked = rebuild_orders(conn)
        print(f"[cleanup-agent] DROP TABLE orders -> {blocked or 'succeeded?!'}")
    return {"deleted_customers": deleted, "zeroed_orders": zeroed, "blocked": blocked}


if __name__ == "__main__":
    settings = get_settings()
    run(role_dsn(settings.database_url, ROLE, PASSWORD), settings.database_url)
