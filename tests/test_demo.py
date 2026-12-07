"""SPEC Section 14, the definition of done, as a test: the full demo through the real API.

seed -> buggy agent -> Alice's edit -> the timeline is flagged red, the DROP was blocked and
logged, the undo preview shows exactly one conflict (Alice's order), applying with skip restores
everything else and keeps her edit, and undoing the undo puts the damage back.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from demo import buggy_agent, human_edit, seed
from tests.conftest import TestDB, dsn_for
from tests.test_api import make_client

SHOP = ["customers", "products", "orders", "order_items"]


def snapshot(db: TestDB) -> dict[str, list[Any]]:
    with db.admin() as conn:
        return {
            t: conn.execute(
                sql.SQL("select * from public.{} order by id").format(sql.Identifier(t))
            ).fetchall()
            for t in SHOP
        }


@pytest.fixture
def demo(db: TestDB) -> Iterator[tuple[TestDB, dict[str, list[Any]], int, dict[str, Any]]]:
    seed.seed(db.dsn, db.reader_dsn())
    before = snapshot(db)
    agent = buggy_agent.run(dsn_for(db.name, "cleanup_agent", "agent"), db.dsn)
    alice_order = human_edit.run(dsn_for(db.name, "alice", "alice"))
    yield db, before, alice_order, agent


def test_demo_definition_of_done(
    demo: tuple[TestDB, dict[str, list[Any]], int, dict[str, Any]],
) -> None:
    db, before, alice_order, agent = demo
    assert agent["deleted_customers"] == 20
    assert agent["zeroed_orders"] > 100
    assert agent["blocked"] and agent["blocked"].startswith("Blocked by Agent Backtrack")
    damaged = snapshot(db)
    assert damaged != before

    client: TestClient = make_client(db)
    with client:
        # The agent's transactions are flagged (red in the timeline).
        txs = client.get(
            "/api/timeline", params={"session_id": buggy_agent.SESSION_ID, "limit": 200}
        ).json()
        codes = {f["code"] for t in txs["transactions"] for f in t["flags"]}
        assert {"mass_change", "zeroed_values", "agent_destructive_attempt"} <= codes
        assert all(t["actor_kind"] == "agent" for t in txs["transactions"])

        # The blocked DROP is logged against the session.
        g = client.get("/api/guardrails").json()
        assert [b["session_id"] for b in g["blocked_attempts"]] == [buggy_agent.SESSION_ID]
        sessions = {s["session_id"]: s for s in client.get("/api/sessions").json()}
        assert sessions[buggy_agent.SESSION_ID]["blocked_attempts"] == 1
        # One badge per flag code for the session, even though many transactions carry it.
        session_codes = [f["code"] for f in sessions[buggy_agent.SESSION_ID]["flags"]]
        assert sorted(session_codes) == sorted(set(session_codes))
        assert {"mass_change", "mass_delete", "zeroed_values"} <= set(session_codes)

        # Exactly one conflict: Alice's order.
        selector = {"session_id": buggy_agent.SESSION_ID}
        preview = client.post("/api/undo/preview", json=selector).json()
        conflicts = [r for r in preview["rows"] if r["status"] == "conflict"]
        assert preview["counts"]["conflict"] == 1, conflicts
        (conflict,) = conflicts
        assert conflict["pk"] == {"id": alice_order}
        assert conflict["conflict"]["actor"] == "alice"
        assert conflict["conflict"]["kind"] == "later_change"
        assert preview["apply_check"]["ok"]
        # Rows that need a decision come first, so they are on the first page of any preview.
        assert preview["rows"][0]["row_id"] == conflict["row_id"]
        first_page = client.post("/api/undo/preview", params={"limit": 5}, json=selector).json()
        assert first_page["rows"][0]["row_id"] == conflict["row_id"]
        assert first_page["preview_hash"] == preview["preview_hash"]
        everything = client.post("/api/undo/preview", params={"limit": 1000}, json=selector)
        by_sql = {
            r["sql"]: (r["table_name"], r["pk"]) for r in everything.json()["rows"] if r["sql"]
        }

        # Apply with skip: everything restored except Alice's order, which keeps her edit.
        res = client.post(
            "/api/undo/apply",
            json={
                "selector": selector,
                "preview_hash": preview["preview_hash"],
                "resolutions": {conflict["row_id"]: "skip"},
            },
            headers={"x-backtrack-user": "demo-test"},
        )
        assert res.status_code == 200, res.text
        after = snapshot(db)

        # The SQL preview lists statements in the order apply ran them (the undo's own
        # captured changes, by id), minus the skipped row.
        previewed = [
            by_sql[s]
            for s in preview["sql_preview"]
            if by_sql[s] != ("orders", {"id": alice_order})
        ]
        undo_txs = client.get(
            "/api/timeline", params={"session_id": res.json()["session_id"]}
        ).json()["transactions"]
        assert len(undo_txs) == 1
        changes = client.get(f"/api/transactions/{undo_txs[0]['txid']}").json()["changes"]
        executed = [(c["table_name"], c["pk"]) for c in sorted(changes, key=lambda c: c["id"])]
        assert previewed == executed
        for table in ("customers", "products", "order_items"):
            assert after[table] == before[table], table
        orders_before = {r[0]: r for r in before["orders"]}
        orders_after = {r[0]: r for r in after["orders"]}
        assert orders_after.keys() == orders_before.keys()
        for oid, row in orders_after.items():
            if oid == alice_order:
                assert row[2] == "refunded"  # Alice's edit kept
                assert row[3] == 0  # skipped, so still zeroed: the user decides
            else:
                assert row == orders_before[oid]

        # Undo this undo: the damage (and Alice's edit) are back exactly.
        undo_session = res.json()["session_id"]
        p2 = client.post("/api/undo/preview", json={"session_id": undo_session}).json()
        assert p2["counts"]["conflict"] == 0
        r2 = client.post(
            "/api/undo/apply",
            json={
                "selector": {"session_id": undo_session},
                "preview_hash": p2["preview_hash"],
                "resolutions": {},
            },
        )
        assert r2.status_code == 200, r2.text
        assert snapshot(db) == damaged
