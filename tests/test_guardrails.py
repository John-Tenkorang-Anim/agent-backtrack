"""M3: guardrails for agent roles (SPEC Section 6) and the SDK (Section 7)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from backtrack.db import fetch_all
from backtrack.sdk import agent_session, tag_transaction
from tests.conftest import TestDB
from tests.helpers import SHOP_TABLES, snapshot
from tests.test_undo_basic import seed_basic

BLOCKED = "Blocked by Agent Backtrack:"


@pytest.fixture
def base(shop: TestDB) -> TestDB:
    with shop.admin() as c:
        seed_basic(c)
        c.execute("insert into products select g, 'p' || g, 1, 1 from generate_series(3, 150) g")
    return shop


def history_count(db: TestDB) -> int:
    with db.admin() as c:
        return int(c.execute("select count(*) from backtrack.changes").fetchone()[0])  # type: ignore[index]


@pytest.mark.parametrize(
    ("stmt", "tag"),
    [
        ("drop table orders", "DROP TABLE"),
        ("alter table orders add column x int", "ALTER TABLE"),
        ("create table sneaky (id int)", "CREATE TABLE"),
        ("create index on orders (status)", "CREATE INDEX"),
    ],
)
def test_agent_ddl_blocked(base: TestDB, stmt: str, tag: str) -> None:
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
        a.execute(stmt)  # type: ignore[arg-type]
    assert str(err.value.diag.message_primary) == (
        f'{BLOCKED} {tag} from agent role "bt_agent" requires approval.'
    )


def test_agent_truncate_blocked_by_privileges_and_trigger(base: TestDB) -> None:
    # Layer 1: agents have no TRUNCATE privilege (Postgres checks it before any trigger fires).
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
        a.execute("truncate order_items")
    assert "permission denied" in str(err.value)
    # Layer 3: even if someone grants it, the BEFORE TRUNCATE guard blocks agents.
    with base.admin() as c:
        c.execute("grant truncate on order_items to bt_agent")
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
        a.execute("truncate order_items")
    assert str(err.value.diag.message_primary) == (
        f'{BLOCKED} TRUNCATE from agent role "bt_agent" requires approval.'
    )
    with base.admin() as c:
        assert c.execute("select count(*) from order_items").fetchone() == (3,)


def test_agent_row_limit_blocks_and_rolls_back(base: TestDB) -> None:
    before_history = history_count(base)
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
    with base.connect("bt_agent") as a:
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
            a.execute("update products set price = 0")  # 150 rows
        assert str(err.value.diag.message_primary) == (
            f'{BLOCKED} statement affected 150 rows (limit 100) for agent role "bt_agent".'
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="affected 101 rows"):
            a.execute("delete from products where id between 50 and 150")
        a.execute("update products set price = 2 where id <= 100")  # exactly the limit: allowed
    with base.admin() as c:
        after = snapshot(c, SHOP_TABLES)
        untouched = c.execute(
            "select count(*) from products where id > 100 and price = 1"
        ).fetchone()
    assert after["products"] != before["products"]
    assert {k: v for k, v in after.items() if k != "products"} == {
        k: v for k, v in before.items() if k != "products"
    }
    assert untouched == (50,)  # the blocked UPDATE and DELETE rolled back completely
    assert history_count(base) == before_history + 100  # blocked statements left no history


def test_row_limit_counts_cascaded_rows(base: TestDB) -> None:
    with base.admin() as c:
        c.execute(
            "update backtrack.policies set max_rows_per_statement = 1"
            " where role_name = 'backtrack_agent'"
        )
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
        a.execute(
            "delete from customers where id = 1"
        )  # 1 customer -> 1 order -> 2 items (cascade)
    assert "affected 2 rows (limit 1)" in str(err.value)  # the cascaded order_items were counted
    assert err.value.diag.message_detail == "DELETE on public.order_items"
    with base.admin() as c:
        assert c.execute("select count(*) from orders where customer_id = 1").fetchone() == (1,)


def test_admin_is_not_limited(base: TestDB) -> None:
    with base.admin() as c:
        c.add_notice_handler(lambda d: None)
        c.execute("update products set price = 0")
        c.execute("delete from order_items")
        c.execute("alter table orders add column note text")
        c.execute("truncate order_items")
        c.execute("drop table order_items")


def test_truncate_by_non_agent_is_allowed_and_recorded(base: TestDB) -> None:
    notices: list[str] = []
    with base.admin() as c:
        before = c.execute("select count(*) from order_items").fetchone()[0]  # type: ignore[index]
        c.add_notice_handler(lambda d: notices.append(d.message_primary or ""))
        c.execute("truncate order_items")
        recorded = c.execute(
            "select count(*) from backtrack.changes where via = 'TRUNCATE'"
        ).fetchone()[0]  # type: ignore[index]
    assert recorded == before
    assert any("can be undone" in n for n in notices)


def test_per_role_policy(base: TestDB) -> None:
    with base.admin() as c:
        c.execute(
            "insert into backtrack.policies (role_name, max_rows_per_statement) values ('bt_agent2', 5)"
        )
    with base.connect("bt_agent2") as a:
        with pytest.raises(
            psycopg.errors.InsufficientPrivilege, match=r"affected 6 rows \(limit 5\)"
        ):
            a.execute("update products set stock = 0 where id <= 6")
        a.execute("update products set stock = 0 where id <= 5")
    with base.connect("bt_agent") as a:
        a.execute("update products set stock = 0 where id <= 100")  # default policy still 100


def test_allow_ddl_policy_still_needs_ownership(base: TestDB) -> None:
    with base.admin() as c:
        c.execute(
            "insert into backtrack.policies (role_name, allow_ddl) values ('bt_agent2', true)"
        )
    with base.connect("bt_agent2") as a, pytest.raises(psycopg.errors.InsufficientPrivilege) as err:
        a.execute("alter table orders add column x int")
    assert "must be owner" in str(err.value)  # layer 2 allowed it; layer 1 still applies


def test_humans_are_not_guarded(base: TestDB) -> None:
    with base.connect("bt_human") as h:
        h.execute("update products set price = 0")  # 150 rows, fine for a non-agent


def test_sdk_logs_blocked_attempts(base: TestDB) -> None:
    with base.connect("bt_agent") as a:
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            agent_session(a, "cleanup-agent", "s-1", admin_dsn=base.dsn),
        ):
            a.execute("drop table orders")
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            agent_session(a, "cleanup-agent", "s-1", admin_dsn=base.dsn),
        ):
            a.execute("update products set price = %s", [0])
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            agent_session(a, "cleanup-agent", "s-1", admin_dsn=base.dsn),
        ):
            a.execute("truncate orders")
        with (
            pytest.raises(psycopg.errors.UndefinedTable),
            agent_session(a, "x", "s-2", admin_dsn=base.dsn),
        ):
            a.execute("select * from nope")  # not a guardrail error: not logged
    with base.admin() as c:
        rows = fetch_all(
            c,
            "select db_role, actor, session_id, sqlstate, message, statement"
            " from backtrack.blocked_attempts order by id",
        )
    assert [(r["db_role"], r["actor"], r["session_id"], r["sqlstate"]) for r in rows] == [
        ("bt_agent", "cleanup-agent", "s-1", "42501")
    ] * 3
    assert rows[0]["statement"] == "drop table orders"
    assert rows[0]["message"].startswith(BLOCKED)
    assert rows[1]["statement"] == "update products set price = %s"
    assert "permission denied" in rows[2]["message"]


def test_sdk_tags_and_restores(base: TestDB) -> None:
    with base.connect("bt_human") as h:
        h.execute("select set_config('backtrack.actor', 'outer', false)")
        with agent_session(h, "orders-api", "req-1", kind="app") as sid:
            assert sid == "req-1"
            h.execute("update products set stock = 9 where id = 1")
        assert h.execute("select current_setting('backtrack.actor')").fetchone() == ("outer",)
        assert h.execute("select current_setting('backtrack.session')").fetchone() == ("",)
        with agent_session(h, "auto") as generated:
            assert generated.startswith("auto-")
    with base.admin() as c:
        rows = c.execute(
            "select actor, actor_kind, session_id from backtrack.changes where db_role = 'bt_human'"
        ).fetchall()
    assert rows == [("orders-api", "app", "req-1")]


def test_sdk_on_non_autocommit_connection(base: TestDB) -> None:
    with base.connect("bt_agent", autocommit=False) as a:
        with agent_session(a, "cleanup-agent", "s-3", admin_dsn=base.dsn):
            a.execute("update products set stock = 1 where id = 1")
            a.rollback()  # the tags must survive a rollback of the caller's work
            a.execute("update products set stock = 2 where id = 2")
            a.commit()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                a.execute("update products set price = 0")
        # after the failed transaction the SDK rolled back and restored the tags
        assert a.execute("select current_setting('backtrack.session')").fetchone() == ("",)
        a.rollback()
    with base.admin() as c:
        rows = c.execute(
            "select actor, actor_kind, session_id, pk from backtrack.changes"
            " where db_role = 'bt_agent'"
        ).fetchall()
        attempts = c.execute("select count(*) from backtrack.blocked_attempts").fetchone()
    assert rows == [("cleanup-agent", "agent", "s-3", {"id": 2})]
    assert attempts == (1,)


def test_tag_transaction_is_scoped(base: TestDB) -> None:
    with base.connect("bt_human") as h:
        with h.transaction():
            tag_transaction(h, "checkout", session_id="req-9")
            h.execute("update products set stock = 3 where id = 1")
        h.execute("update products set stock = 4 where id = 1")
        with pytest.raises(RuntimeError):
            tag_transaction(h, "x")
    with base.admin() as c:
        rows: list[Any] = c.execute(
            "select actor, actor_kind, session_id from backtrack.changes"
            " where db_role = 'bt_human' order by id"
        ).fetchall()
    assert rows == [("checkout", "app", "req-9"), ("bt_human", "human", None)]


def test_install_reattaches_guards(db: TestDB) -> None:
    from backtrack import install as inst

    with db.admin() as c:
        c.execute("create table t (id int primary key)")
        inst.track_table(c, "public", "t")
        c.execute("drop trigger backtrack_guard_update_limit on t")
        inst.install(c, reader_dsn=db.reader_dsn())
        names = {
            r[0]
            for r in c.execute(
                "select tgname from pg_trigger where tgrelid = 't'::regclass and not tgisinternal"
            )
        }
    assert names == {
        "backtrack_capture",
        "backtrack_truncate_capture",
        "backtrack_guard_truncate",
        "backtrack_guard_update_limit",
        "backtrack_guard_delete_limit",
    }
