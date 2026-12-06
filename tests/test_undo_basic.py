"""M2: undo basics (SPEC Section 8)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from backtrack.undo import ApplyRequest, Selector, UndoAborted, apply, preview
from tests.conftest import TestDB
from tests.helpers import SHOP_TABLES, snapshot, tag, txids, undo

S = Selector(session_id="X")


def seed_basic(c: psycopg.Connection[Any]) -> None:
    """Untagged base data: 2 products, 2 customers with an order and items each."""
    c.execute("insert into products values (1, 'Mug', 9.50, 10), (2, 'Pen', 1.25, 100)")
    c.execute(
        "insert into customers (name, email, city) values"
        " ('Ann Lee', 'ann@x.io', 'Accra'), ('Bo Lee', 'bo@x.io', 'Lagos')"
    )
    c.execute(
        "insert into orders (customer_id, status, total, discount) values"
        " (1, 'paid', 21.50, 0), (2, 'new', 10.00, 10)"
    )
    c.execute(
        "insert into order_items (order_id, product_id, qty, unit_price) values"
        " (1, 1, 2, 9.50), (1, 2, 2, 1.25), (2, 1, 1, 9.50)"
    )


@pytest.fixture
def base(shop: TestDB) -> TestDB:
    with shop.admin() as c:
        seed_basic(c)
    return shop


def test_undo_insert(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute("insert into products values (3, 'Lamp', 30, 1)")
        p, r = undo(c, S)
        assert p.counts.delete == 1 and p.counts.ok == 1
        assert snapshot(c, SHOP_TABLES) == before
        assert r.applied == 1


def test_undo_update(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 0, stock = 0 where id = 1")
        c.execute("update products set name = 'MUG' where id = 1")
        p, _ = undo(c, S)
        (plan,) = p.rows
        assert plan.action == "UPDATE" and plan.update_cols == ["name", "price", "stock"]
        assert snapshot(c, SHOP_TABLES) == before


def test_undo_delete(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute("delete from order_items where id = 2")
        undo(c, S)
        assert snapshot(c, SHOP_TABLES) == before


def test_undo_mixed_across_tables(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        with c.transaction():
            c.execute("insert into products values (3, 'Lamp', 30, 1)")
            c.execute("update orders set total = 0")
            c.execute(
                "insert into order_items (order_id, product_id, qty, unit_price) values (2, 3, 1, 30)"
            )
        c.execute("delete from order_items where id = 1")
        c.execute("update products set stock = stock - 1 where id = 3")
        p, _ = undo(c, S)
        assert (p.counts.insert, p.counts.update, p.counts.delete) == (1, 2, 2)
        assert snapshot(c, SHOP_TABLES) == before


def test_undo_one_transaction_vs_whole_session(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 1 where id = 1")
        c.execute("update products set price = 2 where id = 2")
        tx1, tx2 = txids(c, "X")
        undo(c, Selector(txids=[tx1]))
        assert c.execute("select id, price::text from products order by id").fetchall() == [
            (1, "9.50"),
            (2, "2.00"),
        ]
        undo(c, S)  # the rest of the session (row 1 now has a later undo change -> conflict)
        assert c.execute("select price::text from products where id = 2").fetchone() == ("1.25",)


def test_undo_by_change_ids(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 1")
        ids = [
            r[0]
            for r in c.execute(
                "select id from backtrack.changes where session_id = 'X' and table_name = 'products'"
                " and pk = '{\"id\": 2}'"
            ).fetchall()
        ]
        undo(c, Selector(change_ids=ids))
        assert c.execute("select id, price::text from products order by id").fetchall() == [
            (1, "1.00"),
            (2, "1.25"),
        ]


def test_cascaded_delete_restored_in_fk_safe_order(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute("delete from customers where id = 1")  # cascades into orders + order_items
        assert c.execute("select count(*) from order_items").fetchone() == (1,)
        p, r = undo(c, S)
        assert p.apply_check is not None and p.apply_check.ok
        assert p.counts.insert == 4
        # the parent is re-inserted before the children that reference it
        tables = [row.table_name for row in p.rows]
        assert tables.index("customers") < tables.index("orders") < tables.index("order_items")
        assert snapshot(c, SHOP_TABLES) == before


def test_undo_inserted_tree_deletes_children_first(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        cid = c.execute(
            "insert into customers (name, email) values ('New', 'n@x.io') returning id"
        ).fetchone()[0]
        oid = c.execute(
            "insert into orders (customer_id, total) values (%s, 5) returning id", [cid]
        ).fetchone()[0]
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (%s, 1, 1, 5)",
            [oid],
        )
        _, r = undo(c, S)
        assert r.side_effects == []
        assert snapshot(c, SHOP_TABLES) == before


def test_identity_and_generated_columns(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute(
            "delete from customers where id = 2"
        )  # identity ALWAYS id, cascades items with a generated column
        undo(c, S)
        assert snapshot(c, SHOP_TABLES) == before  # same ids, recomputed line_total
        tag(c, "y", "human")
        # sequences are not rewound: a new customer gets a fresh id
        assert c.execute("insert into customers (name) values ('Cy') returning id").fetchone() == (
            3,
        )


def test_undo_of_undo_round_trip(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("delete from customers where id = 1")
        c.execute("update products set price = 0")
        c.execute("insert into products values (9, 'Gizmo', 5, 5)")
        damaged = snapshot(c, SHOP_TABLES)
        _, r = undo(c, S)
        assert snapshot(c, SHOP_TABLES) != damaged
        undo(c, Selector(session_id=r.session_id))
        assert snapshot(c, SHOP_TABLES) == damaged


def test_type_round_trip(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute(
            "insert into typed values (1, array['a','b''c', null], 'sad', 12345678901234567890.0123456789,"
            ' \'2026-12-06 10:00:00.123456+05:30\', \'{"k": [1, 2.50, true, null], "s": "x"}\','
            " '\\xdeadbeef00', 0.1, '2026-12-06', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '1 day 02:03:04.5')"
        )
        c.execute("insert into typed (id, f, n) values (2, 1e300, -0.0000000001)")
        before = snapshot(c, ["typed"])
        tag(c, "x", "agent", "X")
        c.execute("set timezone = 'Pacific/Chatham'")  # odd offset: must not matter
        c.execute("set intervalstyle = 'iso_8601'")
        c.execute("set extra_float_digits = 0")  # lossy float text: must not matter
        c.execute(
            "update typed set tags = null, m = 'happy', n = 0, ts = now(), doc = '[]', b = null,"
            " f = 3.3, d = null, u = null, iv = '1 year'"
        )
        c.execute("delete from typed where id = 2")
        c.execute("reset all")
        p, _ = undo(c, S)
        assert p.counts.ok == 2
        assert snapshot(c, ["typed"]) == before


def test_composite_pk_change_undone(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into pairs values (1, 'a', 10), (2, 'b', 20)")
        before = snapshot(c, ["pairs"])
        tag(c, "x", "agent", "X")
        c.execute("update pairs set b = 'z', v = 11 where a = 1")
        c.execute("update pairs set v = 12 where a = 1")
        p, _ = undo(c, S)
        (plan,) = p.rows
        assert plan.status == "ok" and plan.action == "UPDATE"
        assert set(plan.update_cols) == {"b", "v"}
        assert snapshot(c, ["pairs"]) == before


def test_multiple_pk_changes_restored(shop: TestDB) -> None:
    # SPEC 8.2 allowed marking this unsupported; the single-row net plan handles it exactly:
    # one UPDATE from the current key back to the original one.
    with shop.admin() as c:
        c.execute("insert into pairs values (1, 'a', 10)")
        before = snapshot(c, ["pairs"])
        tag(c, "x", "agent", "X")
        c.execute("update pairs set b = 'b' where a = 1")
        c.execute("update pairs set b = 'c', v = 3 where a = 1")
        p, r = undo(c, S)
        (plan,) = p.rows
        assert plan.status == "ok" and not plan.multi_row
        assert plan.action == "UPDATE" and plan.current_key == '{"a": 1, "b": "c"}'
        assert snapshot(c, ["pairs"]) == before


def test_key_reuse_restored_slot_by_slot(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into pairs values (1, 'a', 10)")
        before = snapshot(c, ["pairs"])
        tag(c, "x", "agent", "X")
        c.execute("update pairs set b = 'b' where a = 1")  # move the row away from (1,a)
        c.execute("insert into pairs values (1, 'a', 99)")  # and put a new row at (1,a)
        p, r = undo(c, S)
        (plan,) = p.rows
        assert plan.status == "ok" and plan.multi_row and plan.action == "MULTI"
        assert sorted(st.action for st in plan.steps) == ["DELETE", "UPDATE"]
        assert p.counts.update == 1 and p.counts.delete == 1
        assert snapshot(c, ["pairs"]) == before
        undo(c, Selector(session_id=r.session_id))  # and back
        assert snapshot(c, ["pairs"])["pairs"] == ["(1,a,99)", "(1,b,10)"]


def test_multi_row_lineage_conflict_is_all_or_nothing(shop: TestDB) -> None:
    with shop.admin() as c:
        c.execute("insert into pairs values (1, 'a', 10)")
        tag(c, "x", "agent", "X")
        c.execute("update pairs set b = 'b' where a = 1")
        c.execute("insert into pairs values (1, 'a', 99)")
        tag(c, "alice", "human")
        c.execute("update pairs set v = 100 where b = 'b'")
        before = snapshot(c, ["pairs"])
        p, r = undo(c, S)
        (plan,) = p.rows
        assert plan.status == "conflict" and plan.multi_row
        assert snapshot(c, ["pairs"]) == before  # neither slot was touched


def test_insert_then_delete_is_noop(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("insert into products values (3, 'Lamp', 30, 1)")
        c.execute("delete from products where id = 3")
        c.execute("update products set price = 1 where id = 1")
        c.execute("update products set price = 9.50 where id = 1")
        p, r = undo(c, S)
        assert sorted(row.action for row in p.rows) == ["NOOP", "NOOP"]
        assert r.applied == 0


def test_unique_key_reuse_ordering(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "x", "agent", "X")
        c.execute("delete from customers where id = 2")
        c.execute(
            "insert into customers (name, email) values ('Bo Lee 2', 'bo@x.io')"
        )  # reuses the email
        undo(c, S)  # must delete the new row before re-inserting the old one
        assert snapshot(c, SHOP_TABLES) == before


def test_cascade_into_other_actors_rows_aborts_atomically(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        cid = c.execute(
            "insert into customers (name, email) values ('New', 'n@x.io') returning id"
        ).fetchone()[0]
        tag(c, "alice", "human")
        c.execute("insert into orders (customer_id, total) values (%s, 99)", [cid])
        before = snapshot(c, SHOP_TABLES)
        p = preview(c, S)
        assert p.counts.ok == 1  # the customer row itself has no conflict...
        assert (
            p.apply_check is not None and p.apply_check.code == "side_effects"
        )  # ...but deleting it would cascade
        with pytest.raises(UndoAborted) as err:
            apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))
        assert err.value.code == "side_effects"
        assert err.value.details["side_effects"][0]["table"] == "public.orders"
        assert snapshot(c, SHOP_TABLES) == before
        status = c.execute("select status from backtrack.undos").fetchall()
        assert status == [("failed",)]
        # Accepting side effects applies it, and they're recorded in the undo session.
        r = apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash, allow_side_effects=True))
        assert len(r.side_effects) == 1
        assert c.execute(
            "select count(*) from orders where customer_id = %s", [cid]
        ).fetchone() == (0,)
        undo(c, Selector(session_id=r.session_id))
        assert snapshot(c, SHOP_TABLES) == before


def test_fk_violation_aborts_with_constraint(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("insert into products values (3, 'Lamp', 30, 1)")
        tag(c, "alice", "human")
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (1, 3, 1, 30)"
        )
        before = snapshot(c, SHOP_TABLES)
        p = preview(c, S)
        assert p.apply_check is not None and p.apply_check.code == "constraint_violation"
        with pytest.raises(UndoAborted) as err:
            apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))
        assert err.value.details["constraint"] == "order_items_product_id_fkey"
        assert err.value.details["row_id"] == 'public.products:{"id": 3}'
        assert snapshot(c, SHOP_TABLES) == before


def test_undo_is_recorded_and_tagged(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 0")
        _, r = undo(c, S)
        rows = c.execute(
            "select actor, actor_kind, session_id from backtrack.changes where session_id like 'undo:%%'"
        ).fetchall()
        assert rows == [("agent-backtrack", "backtrack", r.session_id)] * 2
        undo_row = c.execute("select status, selector, summary from backtrack.undos").fetchone()
        assert undo_row[0] == "applied" and undo_row[1] == {"session_id": "X"}
        assert undo_row[2]["applied"] == 2 and undo_row[2]["session_id"] == r.session_id


def test_schema_drift_warning(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 0 where id = 1")
        c.execute("alter table products add column color text default 'red'")
        p, _ = undo(c, S)
        assert any("columns added since capture" in w for w in p.warnings)
        assert c.execute("select price::text, color from products where id = 1").fetchone() == (
            "9.50",
            "red",
        )


def test_empty_selector(base: TestDB) -> None:
    with base.admin() as c:
        p = preview(c, Selector(session_id="nobody"))
        assert p.counts.rows == 0 and "No captured changes" in p.warnings[0]


@pytest.mark.parametrize("kwargs", [{}, {"session_id": "a", "txids": [1]}, {"txids": []}])
def test_selector_needs_exactly_one(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Selector(**kwargs)


def test_agent_connection_in_other_timezone(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
    with base.connect("bt_agent") as a:
        a.execute("set timezone = 'Asia/Kathmandu'")
        tag(a, "x", "agent", "X")
        a.execute("update orders set total = 0, created_at = created_at + interval '1 hour'")
    with base.admin() as c:
        p, _ = undo(c, S)
        assert p.counts.ok == p.counts.rows == 2
        assert snapshot(c, SHOP_TABLES) == before
