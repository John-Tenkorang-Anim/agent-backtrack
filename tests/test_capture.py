"""M1: capture semantics (SPEC Section 5)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg import sql

from backtrack import install as inst
from backtrack.db import fetch_all
from tests.conftest import TestDB, server_user


def changes(conn: psycopg.Connection[Any], where: str = "true") -> list[dict[str, Any]]:
    query = sql.SQL("select * from backtrack.changes where {} order by id").format(sql.SQL(where))
    return fetch_all(conn, query)


def tag(conn: psycopg.Connection[Any], actor: str, kind: str, session: str | None = None) -> None:
    conn.execute(
        "select set_config('backtrack.actor', %s, false), set_config('backtrack.actor_kind', %s, false),"
        " set_config('backtrack.session', coalesce(%s, ''), false)",
        [actor, kind, session],
    )


def test_insert_update_delete_recorded(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into products values (1, 'Mug', 9.50, 3)")
        c.execute("update products set price = 10.25, stock = 4 where id = 1")
        c.execute("delete from products where id = 1")
        rows = changes(c)
    assert [r["op"] for r in rows] == ["INSERT", "UPDATE", "DELETE"]
    ins, upd, dele = rows
    assert ins["pk"] == {"id": 1} and ins["old_row"] is None
    assert ins["new_row"] == {"id": 1, "name": "Mug", "price": Decimal("9.50"), "stock": 3}
    assert upd["old_row"]["price"] == Decimal("9.50") and upd["new_row"]["price"] == Decimal(
        "10.25"
    )
    assert upd["changed_cols"] == ["price", "stock"]
    assert upd["old_pk"] is None
    assert dele["pk"] == {"id": 1} and dele["new_row"] is None
    assert dele["old_row"]["stock"] == 4
    assert ins["changed_cols"] is None and dele["changed_cols"] is None
    assert len({r["txid"] for r in rows}) == 3  # autocommit: one transaction each
    assert all(r["schema_name"] == "public" and r["table_name"] == "products" for r in rows)


def test_noop_update_not_recorded(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into products values (1, 'Mug', 9.50, 3)")
        c.execute("update products set price = 9.50 where id = 1")
        c.execute("update products set name = name")
        assert [r["op"] for r in changes(c)] == ["INSERT"]


def test_default_actor_is_session_user_and_human(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        (r,) = changes(c)
    assert r["actor"] == server_user()
    assert r["actor_kind"] == "human"
    assert r["session_id"] is None
    assert r["db_role"] == server_user()


def test_actor_and_session_tagging(shop: TestDB) -> None:
    with shop.connect("bt_human") as c:
        tag(c, "orders-api", "app", "req-42")
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        tag(c, "alice", "human", None)
        c.execute("insert into products values (2, 'Cup', 1, 1)")
        with c.transaction():
            # SET LOCAL-style tagging applies to one transaction only.
            c.execute("select set_config('backtrack.actor', 'batch-job', true)")
            c.execute("update products set stock = 5")
    with shop.admin() as c:
        rows = changes(c)
    assert [(r["actor"], r["actor_kind"], r["session_id"]) for r in rows] == [
        ("orders-api", "app", "req-42"),
        ("alice", "human", None),
        ("batch-job", "human", None),
        ("batch-job", "human", None),
    ]
    assert {r["db_role"] for r in rows} == {"bt_human"}


def test_agent_members_are_forced_to_agent_kind(shop: TestDB) -> None:
    with shop.connect("bt_agent") as c:
        tag(c, "alice", "human", "sneaky")  # an agent pretending to be a human
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        tag(c, "x", "app")
        c.execute("update products set stock = 2")
    with shop.admin() as c:
        rows = changes(c)
    assert [r["actor_kind"] for r in rows] == ["agent", "agent"]
    assert rows[0]["db_role"] == "bt_agent"


def test_superuser_admin_is_not_treated_as_agent(shop: TestDB) -> None:
    # pg_has_role() says superusers are members of every role; our check must not.
    with shop.admin() as c:
        assert c.execute("select backtrack.is_agent(session_user)").fetchone() == (False,)
        assert c.execute("select backtrack.is_agent('bt_agent')").fetchone() == (True,)
        assert c.execute("select backtrack.is_agent('bt_human')").fetchone() == (False,)


def test_invalid_actor_kind_falls_back_to_human(shop: TestDB) -> None:
    with shop.admin() as c:
        tag(c, "x", "backtrack-ish")
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        assert changes(c)[0]["actor_kind"] == "human"


def test_cascaded_deletes_share_txid(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        cid = c.execute("insert into customers (name) values ('Ann') returning id").fetchone()[0]
        oid = c.execute(
            "insert into orders (customer_id) values (%s) returning id", [cid]
        ).fetchone()[0]
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (%s, 1, 2, 3)",
            [oid],
        )
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (%s, 1, 1, 5)",
            [oid],
        )
        c.execute("delete from customers where id = %s", [cid])
        rows = changes(c, "op = 'DELETE'")
    assert sorted(r["table_name"] for r in rows) == [
        "customers",
        "order_items",
        "order_items",
        "orders",
    ]
    assert len({r["txid"] for r in rows}) == 1


def test_pk_changing_update_sets_old_pk(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into pairs values (1, 'a', 10)")
        c.execute("update pairs set b = 'b' where a = 1")
        c.execute("update pairs set v = 11")
        rows = changes(c)
    assert rows[1]["pk"] == {"a": 1, "b": "b"}
    assert rows[1]["old_pk"] == {"a": 1, "b": "a"}
    assert rows[2]["old_pk"] is None and rows[2]["pk"] == {"a": 1, "b": "b"}


def test_composite_pk_and_generated_columns_captured(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        cid = c.execute("insert into customers (name) values ('Ann') returning id").fetchone()[0]
        oid = c.execute(
            "insert into orders (customer_id) values (%s) returning id", [cid]
        ).fetchone()[0]
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (%s, 1, 3, 2.5)",
            [oid],
        )
        (item,) = changes(c, "table_name = 'order_items'")
    assert item["new_row"]["line_total"] == Decimal("7.50")


def test_tables_without_pk_are_skipped(db: TestDB) -> None:
    with db.admin() as c:
        c.execute("create table t1 (id int primary key)")
        c.execute("create table t2 (x int)")
        skipped = inst.track_schema(c, "public")
        tracked = c.execute("select table_name from backtrack.tracked_tables").fetchall()
        with pytest.raises(psycopg.errors.FeatureNotSupported, match="no primary key"):
            inst.track_table(c, "public", "t2")
    assert skipped == ["public.t2"]
    assert tracked == [("t1",)]


def test_untrack_stops_capture(shop: TestDB) -> None:
    with shop.admin() as c:
        inst.untrack_table(c, "public", "products")
        c.execute("insert into products values (1, 'Mug', 1, 1)")
        assert changes(c) == []
        assert c.execute(
            "select count(*) from backtrack.tracked_tables where table_name = 'products'"
        ).fetchone() == (0,)


def test_type_fidelity_in_capture(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute(
            "insert into typed values (1, array['a','b''c'], 'sad', 12345678901234567890.0123456789,"
            " '2026-12-06 10:00:00.123456+00', '{\"k\": [1, 2.50]}', '\\xdeadbeef', 0.1, '2026-12-06',"
            " 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '1 day 02:03:04')"
        )
        (r,) = changes(c)
    row = r["new_row"]
    assert row["n"] == Decimal("12345678901234567890.0123456789")  # no float rounding
    assert row["tags"] == ["a", "b'c"]
    assert row["m"] == "sad"
    assert row["doc"] == {"k": [1, Decimal("2.50")]}


def test_agents_cannot_write_or_read_history(shop: TestDB) -> None:
    with shop.connect("bt_agent") as c:
        for stmt in (
            "insert into backtrack.changes (txid, actor, actor_kind, schema_name, table_name, op, pk)"
            " values (1, 'x', 'human', 'public', 'products', 'INSERT', '{}')",
            "delete from backtrack.changes",
            "select * from backtrack.changes",
            "update backtrack.policies set max_rows_per_statement = 100000",
            "select backtrack.track_table('public.products')",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(stmt)


def test_notify_once_per_transaction(shop: TestDB) -> None:
    with shop.admin() as listener, shop.admin() as writer:
        listener.execute("listen backtrack_changes")
        with writer.transaction():
            writer.execute("insert into products select g, 'p', 1, 1 from generate_series(1, 5) g")
            writer.execute("update products set stock = 2")
        notes = list(listener.notifies(timeout=1.0, stop_after=5))
    assert len(notes) == 1
    assert int(notes[0].payload) > 0
