"""Alice (a human, via an admin tool) marks one order the agent zeroed as refunded.

That later edit is what makes the undo preview show exactly one conflict: the undo must not
silently overwrite Alice's work.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

from backtrack.config import get_settings  # noqa: E402
from backtrack.sdk import tag_transaction  # noqa: E402
from demo.buggy_agent import SESSION_ID, role_dsn  # noqa: E402

ROLE, PASSWORD = "alice", "alice"


def run(alice_dsn: str) -> int:
    with psycopg.connect(alice_dsn) as conn, conn.transaction():
        tag_transaction(conn, actor="alice", kind="human", session_id="support-desk")
        row = conn.execute(
            # The lowest-id order the cleanup agent zeroed. alice can't read backtrack.*, so
            # "zeroed by the agent" is: discounted, total 0, and not refunded yet.
            "select id from public.orders where discount > 0 and total = 0"
            " and status <> 'refunded' order by id limit 1"
        ).fetchone()
        if row is None:
            raise SystemExit("No zeroed order found: run demo/buggy_agent.py first.")
        order_id = int(row[0])
        conn.execute("update public.orders set status = 'refunded' where id = %s", [order_id])
    print(f"[alice] Marked order {order_id} as refunded (after {SESSION_ID} zeroed it)")
    return order_id


if __name__ == "__main__":
    run(role_dsn(get_settings().database_url, ROLE, PASSWORD))
