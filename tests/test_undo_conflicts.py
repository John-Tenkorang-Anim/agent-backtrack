"""M2: conflict detection and resolution (SPEC 8.4, 8.7)."""

from __future__ import annotations

import threading
from typing import Any

import psycopg
import pytest

from backtrack.undo import ApplyRequest, Selector, StalePreview, UndoError, apply, preview
from tests.conftest import TestDB
from tests.helpers import SHOP_TABLES, snapshot, tag, undo
from tests.test_undo_basic import seed_basic

S = Selector(session_id="X")
ORDER1 = 'public.orders:{"id": 1}'
ORDER2 = 'public.orders:{"id": 2}'


@pytest.fixture
def base(shop: TestDB) -> TestDB:
    with shop.admin() as c:
        seed_basic(c)
    return shop


def agent_zeroes_totals(c: psycopg.Connection[Any]) -> None:
    tag(c, "cleanup-agent", "agent", "X")
    c.execute("update orders set total = 0")


def test_later_change_conflict_and_skip(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        tag(c, "alice", "human")
        c.execute("update orders set status = 'refunded' where id = 1")
        p = preview(c, S)
        by_id = {r.row_id: r for r in p.rows}
        conflict = by_id[ORDER1].conflict
        assert by_id[ORDER1].status == "conflict" and conflict is not None
        assert conflict.kind == "later_change"
        assert (conflict.actor, conflict.actor_kind, conflict.changed_cols) == (
            "alice",
            "human",
            ["status"],
        )
        assert by_id[ORDER2].status == "ok"
        assert p.counts.conflict == 1 and p.counts.ok == 1
        r = apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))
        assert [s.row_id for s in r.skipped] == [ORDER1]
        rows = c.execute("select id, status, total::text from orders order by id").fetchall()
        assert rows == [(1, "refunded", "0.00"), (2, "new", "10.00")]  # skip left Alice's row alone


def test_force_overwrites_later_change(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        tag(c, "alice", "human")
        c.execute("update orders set status = 'refunded' where id = 1")
        _, r = undo(c, S, {ORDER1: "force"})
        assert r.forced == [ORDER1]
        assert c.execute("select status, total::text from orders where id = 1").fetchone() == (
            "paid",
            "21.50",
        )


def test_force_when_row_was_deleted_later(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, ["orders"])
        agent_zeroes_totals(c)
        tag(c, "alice", "human")
        c.execute("delete from order_items where order_id = 2")
        c.execute("delete from orders where id = 2")
        p = preview(c, S)
        plan = next(r for r in p.rows if r.row_id == ORDER2)
        assert plan.status == "conflict" and plan.action == "INSERT"
        undo(c, S, {ORDER2: "force"})
        assert snapshot(c, ["orders"]) == before


def test_interleaved_change_conflict(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 1 where id = 1")
        tag(c, "bob", "human")
        c.execute("update products set stock = 7 where id = 1")
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 2 where id = 1")
        (plan,) = preview(c, S).rows
        assert plan.status == "conflict" and plan.conflict is not None
        assert plan.conflict.kind == "interleaved_change" and plan.conflict.actor == "bob"


def test_later_change_wins_over_interleaved(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 1 where id = 1")
        tag(c, "bob", "human")
        c.execute("update products set stock = 7 where id = 1")
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 2 where id = 1")
        tag(c, "carol", "human")
        c.execute("update products set stock = 8 where id = 1")
        (plan,) = preview(c, S).rows
        assert plan.conflict is not None
        assert (plan.conflict.kind, plan.conflict.actor) == ("later_change", "carol")


def test_drift_from_uncaptured_write(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        c.execute("alter table orders disable trigger backtrack_capture")
        c.execute("update orders set discount = 50 where id = 2")
        c.execute("alter table orders enable trigger backtrack_capture")
        p = preview(c, S)
        plan = next(r for r in p.rows if r.row_id == ORDER2)
        assert plan.status == "conflict" and plan.conflict is not None
        assert plan.conflict.kind == "drift" and "discount" in plan.conflict.message
        r = apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))
        assert ORDER2 in [s.row_id for s in r.skipped]
        assert c.execute(
            "select total::text, discount::text from orders where id = 2"
        ).fetchone() == ("0.00", "50.00")


def test_drift_missing_row(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("insert into products values (3, 'Lamp', 30, 1)")  # unreferenced
        tag(c, "x", "agent", "X")
        c.execute("update products set price = 1 where id = 3")
        c.execute("alter table products disable trigger backtrack_capture")
        c.execute("delete from products where id = 3")
        c.execute("alter table products enable trigger backtrack_capture")
        (plan,) = preview(c, S).rows
        assert plan.status == "conflict" and plan.conflict and plan.conflict.kind == "drift"
        assert plan.action == "INSERT"  # what force would do


def test_stale_preview_returns_409(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        p = preview(c, S)
        tag(c, "alice", "human")
        c.execute("update orders set status = 'x' where id = 2")
        before = snapshot(c, SHOP_TABLES)
        with pytest.raises(StalePreview) as err:
            apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))
        assert err.value.http_status == 409
        assert snapshot(c, SHOP_TABLES) == before
        assert c.execute("select count(*) from backtrack.undos").fetchone() == (0,)


def test_stale_when_session_grows(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        p = preview(c, S)
        c.execute("update products set price = 0 where id = 1")  # the agent is still working
        with pytest.raises(StalePreview):
            apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))


def test_stale_on_uncaptured_write(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        p = preview(c, S)
        c.execute("alter table orders disable trigger backtrack_capture")
        c.execute("update orders set discount = 50 where id = 2")
        c.execute("alter table orders enable trigger backtrack_capture")
        with pytest.raises(StalePreview):
            apply(c, ApplyRequest(selector=S, preview_hash=p.preview_hash))


def test_unknown_resolution_rejected(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        p = preview(c, S)
        with pytest.raises(UndoError) as err:
            apply(
                c,
                ApplyRequest(
                    selector=S,
                    preview_hash=p.preview_hash,
                    resolutions={'public.orders:{"id": 99}': "force"},
                ),
            )
        assert err.value.code == "unknown_rows"


def test_skip_ok_row_explicitly(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        _, r = undo(c, S, {ORDER2: "skip"})
        assert r.applied == 1
        assert c.execute("select total::text from orders order by id").fetchall() == [
            ("21.50",),
            ("0.00",),
        ]


def test_undoing_twice_conflicts_with_the_first_undo(base: TestDB) -> None:
    with base.admin() as c:
        agent_zeroes_totals(c)
        _, first = undo(c, S)
        p = preview(c, S)
        assert {r.status for r in p.rows} == {"conflict"}
        assert {r.conflict.actor for r in p.rows if r.conflict} == {"agent-backtrack"}


def test_concurrent_applies_one_wins(base: TestDB) -> None:
    """Two applies of the same preview: row locks serialize them; the second sees the first's
    changes after acquiring the locks, so its hash no longer matches (409, not a double undo)."""
    with base.admin() as c:
        agent_zeroes_totals(c)
        p = preview(c, S)
    results: list[Any] = []

    def run() -> None:
        with base.admin() as conn:
            try:
                results.append(apply(conn, ApplyRequest(selector=S, preview_hash=p.preview_hash)))
            except StalePreview as e:
                results.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(type(r).__name__ for r in results) == ["StalePreview", "UndoResult"]
    with base.admin() as c:
        assert c.execute("select total::text from orders order by id").fetchall() == [
            ("21.50",),
            ("10.00",),
        ]


def test_skipped_rows_unchanged_with_other_rows_restored(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "X")
        c.execute("delete from customers where id = 1")  # cascade: order 1 + 2 items
        c.execute("update products set price = 0")
        tag(c, "alice", "human")
        c.execute("update products set stock = 1 where id = 2")
        before = snapshot(c, SHOP_TABLES)
        p, r = undo(c, S)
        assert p.counts.conflict == 1
        after = snapshot(c, SHOP_TABLES)
        prod = c.execute("select id, price::text, stock from products order by id").fetchall()
        assert prod == [(1, "9.50", 10), (2, "0.00", 1)]
        assert len(after["customers"]) == len(before["customers"]) + 1
