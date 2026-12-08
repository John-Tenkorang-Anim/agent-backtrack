"""Past the v0 limitations: unique-index row keys, undoable TRUNCATE, the DDL log, retention."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from backtrack import install as inst
from backtrack import queries, retention
from backtrack.db import fetch_all
from backtrack.undo import Selector, preview
from tests.conftest import TestDB
from tests.helpers import SHOP_TABLES, snapshot, tag, undo
from tests.test_api import make_client
from tests.test_undo_basic import seed_basic

Conn = psycopg.Connection[Any]


@pytest.fixture
def base(shop: TestDB) -> TestDB:
    with shop.admin() as c:
        seed_basic(c)
    return shop


def scalar(c: Conn, query: Any, params: Any = None) -> Any:
    row = c.execute(query, params).fetchone()
    return row[0] if row else None


def last_txid(c: Conn) -> int:
    return int(scalar(c, "select max(txid) from backtrack.changes"))


# --- Row keys from unique indexes -------------------------------------------------------------


def test_unique_index_is_the_row_key_when_there_is_no_primary_key(db: TestDB) -> None:
    with db.admin() as c:
        c.execute(
            "create table skus (code text not null, name text, price numeric(8,2),"
            " constraint skus_code_key unique (code))"
        )
        assert inst.track_schema(c, "public") == []
        assert c.execute(
            "select pk_cols, key_index from backtrack.tracked_tables where table_name = 'skus'"
        ).fetchone() == (["code"], "skus_code_key")
        c.execute("insert into skus values ('A-1', 'Mug', 9.50), ('B-2', 'Pen', 1.25)")
        before = snapshot(c, ["skus"])
        tag(c, "bot", "app", "S")
        c.execute("update skus set price = 0")
        c.execute("delete from skus where code = 'B-2'")
        c.execute("update skus set code = 'A-9' where code = 'A-1'")  # the key itself changes
        tag(c, "", "", None)
        keys = fetch_all(c, "select pk, old_pk from backtrack.changes where session_id = 'S'")
        assert {"code": "A-9"} in [k["pk"] for k in keys]
        assert {"code": "A-1"} in [k["old_pk"] for k in keys]
        p, r = undo(c, Selector(session_id="S"))
        assert p.counts.conflict == 0 and r.applied == 2
        assert snapshot(c, ["skus"]) == before


@pytest.mark.parametrize(
    "ddl",
    [
        "create table t (x int, y text unique)",  # nullable: rows may share NULL
        "create table t (x int not null, y text)",
        "create table t (x int not null); create unique index on t (x) where x > 0",  # partial
        "create table t (x text not null); create unique index on t (lower(x))",  # expression
        "create table t (x int not null, constraint u unique (x) deferrable)",  # deferrable
    ],
)
def test_tables_without_a_usable_key_are_still_skipped(db: TestDB, ddl: str) -> None:
    with db.admin() as c:
        c.execute(ddl)  # type: ignore[arg-type]
        assert inst.track_schema(c, "public") == ["public.t"]
        with pytest.raises(psycopg.errors.FeatureNotSupported, match="usable unique index"):
            inst.track_table(c, "public", "t")


def test_primary_key_wins_then_the_narrowest_unique_index(db: TestDB) -> None:
    with db.admin() as c:
        c.execute("create table a (id int primary key, code text not null unique)")
        c.execute(
            "create table b (x int not null, y int not null, z int not null,"
            " constraint b_wide unique (x, y), constraint b_narrow unique (z))"
        )
        c.execute("create table i (id int not null, extra text, unique (id) include (extra))")
        inst.track_schema(c, "public")
        keys = c.execute(
            "select table_name, pk_cols, key_index from backtrack.tracked_tables order by 1"
        ).fetchall()
    assert keys == [("a", ["id"], None), ("b", ["z"], "b_narrow"), ("i", ["id"], "i_id_extra_key")]


def test_tables_api_lists_the_unique_key(db: TestDB) -> None:
    with db.admin() as c:
        c.execute("create table skus (code text not null unique)")
        inst.track_schema(c, "public")
    with make_client(db) as client:
        (t,) = client.get("/api/tables").json()["tracked"]
    assert t["pk_cols"] == ["code"] and t["key_index"] == "skus_code_key"


# --- TRUNCATE ---------------------------------------------------------------------------------


def test_truncate_cascade_is_recorded_and_undone_exactly(base: TestDB) -> None:
    with base.admin() as c:
        before = snapshot(c, SHOP_TABLES)
        tag(c, "alice", "human", "cleanup")
        c.execute("truncate customers cascade")  # also empties orders and order_items
        tag(c, "", "", None)
        rows = fetch_all(
            c,
            "select table_name, count(*) as n from backtrack.changes where via = 'TRUNCATE'"
            " and op = 'DELETE' and actor = 'alice' group by 1 order by 1",
        )
        assert rows == [
            {"table_name": "customers", "n": 2},
            {"table_name": "order_items", "n": 3},
            {"table_name": "orders", "n": 2},
        ]
        p, r = undo(c, Selector(session_id="cleanup"))
        assert p.counts.insert == 7 and p.counts.conflict == 0 and r.applied == 7
        assert snapshot(c, SHOP_TABLES) == before


def test_truncate_shows_on_the_timeline_with_a_flag(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate order_items")
        txid = last_txid(c)
        tx = queries.transaction(c, txid)
    assert tx is not None
    assert tx["truncated"] == 3 and tx["counts"]["delete"] == 3
    assert [f["code"] for f in tx["flags"]] == ["truncate"]
    assert {ch["via"] for ch in tx["changes"]} == {"TRUNCATE"}


def test_truncate_then_new_rows_is_a_conflict_not_an_overwrite(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "alice", "human", "T")
        c.execute("truncate order_items restart identity")
        tag(c, "bob", "human", "later")
        c.execute(
            "insert into order_items (order_id, product_id, qty, unit_price) values (1, 1, 5, 1)"
        )
        tag(c, "", "", None)
        p = preview(c, Selector(session_id="T"))
    # The new row reused id 1 (identity restarted): undo must not clobber it.
    assert p.counts.conflict == 1
    (conflict,) = [r for r in p.rows if r.status == "conflict"]
    assert conflict.row_id.endswith('{"id": 1}')


def test_agent_truncate_still_blocked_and_records_nothing(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("grant truncate on order_items to bt_agent")
        n = scalar(c, "select count(*) from backtrack.changes")
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege):
        a.execute("truncate order_items")
    with base.admin() as c:
        assert scalar(c, "select count(*) from backtrack.changes") == n


def test_allowed_agent_truncate_is_recorded_as_the_agent_and_undoable(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("grant truncate on order_items to bt_agent2")
        c.execute(
            "insert into backtrack.policies (role_name, allow_truncate) values ('bt_agent2', true)"
        )
        before = snapshot(c, SHOP_TABLES)
    with base.connect("bt_agent2") as a:
        tag(a, "janitor", "human", "J")  # claims to be human; recorded as an agent anyway
        a.execute("truncate order_items")
    with base.admin() as c:
        kinds = c.execute(
            "select distinct actor, actor_kind from backtrack.changes where session_id = 'J'"
        ).fetchall()
        assert kinds == [("janitor", "agent")]
        undo(c, Selector(session_id="J"))
        assert snapshot(c, SHOP_TABLES) == before


def test_untrack_removes_the_truncate_capture(base: TestDB) -> None:
    with base.admin() as c:
        inst.untrack_table(c, "public", "order_items")
        c.execute("truncate order_items")
        assert scalar(c, "select count(*) from backtrack.changes where via = 'TRUNCATE'") == 0


# --- DDL log ----------------------------------------------------------------------------------


def ddl_log(c: Conn) -> list[dict[str, Any]]:
    return fetch_all(c, "select * from backtrack.ddl_log order by id")


def test_ddl_is_logged_with_actor_and_session(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate backtrack.ddl_log")  # the shop's own CREATE TABLEs
        tag(c, "migrator", "app", "deploy-42")
        c.execute("alter table orders add column note text")
        c.execute("create index orders_status_idx on orders (status)")
        tag(c, "", "", None)
        rows = ddl_log(c)
    assert [(r["command_tag"], r["object_identity"]) for r in rows] == [
        ("ALTER TABLE", "public.orders"),
        ("CREATE INDEX", "public.orders_status_idx"),
    ]
    assert {(r["actor"], r["actor_kind"], r["session_id"]) for r in rows} == {
        ("migrator", "app", "deploy-42")
    }
    assert rows[0]["statement"] == "alter table orders add column note text"


def test_a_grant_on_many_tables_is_one_entry(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate backtrack.ddl_log")
        c.execute("grant select on all tables in schema public to bt_human")
        rows = ddl_log(c)
    assert [(r["command_tag"], r["object_type"]) for r in rows] == [("GRANT", "TABLE")]


def test_drop_table_is_logged_and_untracks_the_table(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate backtrack.ddl_log")
        c.execute("drop table order_items")
        rows = ddl_log(c)
        tracked = [r[0] for r in c.execute("select table_name from backtrack.tracked_tables")]
    # Only the table itself: its indexes, sequence, type and triggers are dependents.
    assert [(r["command_tag"], r["object_type"], r["object_identity"]) for r in rows] == [
        ("DROP TABLE", "table", "public.order_items")
    ]
    assert "order_items" not in tracked


def test_rolled_back_ddl_and_backtracks_own_ddl_are_not_logged(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate backtrack.ddl_log")
        with pytest.raises(psycopg.errors.DivisionByZero), c.transaction():
            c.execute("alter table orders add column note text")
            c.execute("select 1/0")
        c.execute("create table extra (id int primary key)")  # logged: the user's DDL
        inst.track_table(c, "public", "extra")  # not logged: triggers and grants are ours
        inst.untrack_table(c, "public", "extra")
        inst.install(c, reader_dsn=base.reader_dsn())  # not logged either
        assert [(r["command_tag"], r["object_identity"]) for r in ddl_log(c)] == [
            ("CREATE TABLE", "public.extra")
        ]


def test_ddl_statements_that_can_hold_credentials_are_not_stored(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("truncate backtrack.ddl_log")
        c.execute("create extension if not exists postgres_fdw")
        c.execute("create server other foreign data wrapper postgres_fdw options (host 'h')")
        c.execute(
            "create user mapping for current_user server other"
            " options (user 'u', password 'hunter2')"
        )
        rows = [r for r in ddl_log(c) if r["command_tag"] != "CREATE EXTENSION"]
    assert [r["command_tag"] for r in rows] == ["CREATE SERVER", "CREATE USER MAPPING"]
    assert all(r["statement"] is None for r in rows)


def test_ddl_appears_on_the_timeline_and_in_undo_previews(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "migrator", "app", "M")
        with c.transaction():
            c.execute("alter table orders add column note text")
            c.execute("update orders set note = 'x'")
        c.execute("create index on orders (note)")  # DDL only
        tag(c, "", "", None)
        items = queries.timeline(c, session_id="M")["transactions"]
        p = preview(c, Selector(session_id="M"))
    assert [(t["ddl_count"], t["change_count"]) for t in items] == [(1, 0), (1, 2)]
    assert items[0]["tables"] == []
    assert any("does not reverse schema changes" in w for w in p.warnings)


def test_agent_ddl_is_flagged(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("grant create on schema public to bt_agent2")
        c.execute(
            "insert into backtrack.policies (role_name, allow_ddl) values ('bt_agent2', true)"
        )
    with base.connect("bt_agent2") as a:
        tag(a, "builder", "agent", "B")
        a.execute("create table scratch (id int)")
    with base.admin() as c:
        (tx,) = queries.timeline(c, session_id="B")["transactions"]
        detail = queries.transaction(c, tx["txid"])
    assert [f["code"] for f in tx["flags"]] == ["agent_schema_change"]
    assert detail is not None and detail["ddl"][0]["object_identity"] == "public.scratch"


def test_blocked_agent_ddl_is_not_in_the_ddl_log(base: TestDB) -> None:
    with base.admin() as c:
        n = scalar(c, "select count(*) from backtrack.ddl_log")
    with base.connect("bt_agent") as a, pytest.raises(psycopg.errors.InsufficientPrivilege):
        a.execute("drop table orders")
    with base.admin() as c:
        assert scalar(c, "select count(*) from backtrack.ddl_log") == n


def test_ddl_api(base: TestDB) -> None:
    with base.admin() as c:
        c.execute("alter table orders add column note text")
    with make_client(base) as client:
        entries = client.get("/api/ddl").json()
        health = client.get("/api/health").json()
    assert entries[0]["command_tag"] == "ALTER TABLE"
    assert health["ddl_log"] is True


# --- Retention --------------------------------------------------------------------------------


def age_session(c: Conn, session: str | None, days: int) -> None:
    """Pretend a session's changes (or the untagged ones) happened `days` ago."""
    c.execute(
        "update backtrack.changes set tx_started_at = now() - make_interval(days => %s),"
        " changed_at = now() - make_interval(days => %s)"
        " where session_id is not distinct from %s",
        [days, days, session],
    )
    age_ddl(c)


def age_ddl(c: Conn) -> None:
    """The test shop's CREATE TABLEs are in the DDL log too; make them old as well."""
    c.execute("update backtrack.ddl_log set tx_started_at = now() - interval '90 days'")


def test_parse_age() -> None:
    assert retention.parse_age("30d") == timedelta(days=30)
    assert retention.parse_age("12h") == timedelta(hours=12)
    assert retention.parse_age("2w") == timedelta(weeks=2)
    assert retention.parse_age("7") == timedelta(days=7)
    for bad in ["", "abc", "-1d", "0"]:
        with pytest.raises(ValueError):
            retention.parse_age(bad)


def test_prune_deletes_old_history_and_keeps_recent(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "old-bot", "agent", "OLD")
        c.execute("update products set stock = stock + 1")
        tag(c, "new-bot", "agent", "NEW")
        c.execute("update products set stock = stock + 1")
        tag(c, "", "", None)
        age_session(c, None, 90)  # seed_basic's untagged inserts
        age_session(c, "OLD", 60)
        c.execute(
            "insert into backtrack.blocked_attempts (db_role, session_id, message, at)"
            " values ('x', 'OLD', 'm', now() - interval '60 days')"
        )
        new_preview = preview(c, Selector(session_id="NEW"))
        total = scalar(c, "select count(*) from backtrack.changes")

        dry = retention.prune(c, timedelta(days=30))
        assert scalar(c, "select count(*) from backtrack.changes") == total  # nothing deleted
        assert dry.changes == total - 2 and dry.sessions == 1 and dry.blocked_attempts == 1

        done = retention.prune(c, timedelta(days=30), dry_run=False, batch_size=3)
        assert done.changes == dry.changes
        left = c.execute("select distinct session_id from backtrack.changes").fetchall()
        assert left == [("NEW",)]
        assert scalar(c, "select count(*) from backtrack.blocked_attempts") == 0
        # The kept session's undo is exactly what it was.
        assert preview(c, Selector(session_id="NEW")).preview_hash == new_preview.preview_hash


def test_prune_keeps_sessions_that_continue_past_the_cutoff(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "a", "agent", "LONG")
        c.execute("update products set stock = 1 where id = 1")  # old start
        tag(c, "b", "human", "OTHER")
        c.execute("update products set stock = 2 where id = 1")  # old, inside LONG's span
        tag(c, "a", "agent", "LONG")
        c.execute("update products set stock = 3 where id = 2")
        tag(c, "", "", None)
        c.execute(
            "update backtrack.changes set tx_started_at = now() - interval '60 days'"
            " where id < (select max(id) from backtrack.changes)"
        )
        age_ddl(c)
        before = preview(c, Selector(session_id="LONG"))
        r = retention.prune(c, timedelta(days=30), dry_run=False)
        sessions = {s for (s,) in c.execute("select distinct session_id from backtrack.changes")}
        after = preview(c, Selector(session_id="LONG"))
    # LONG is kept from its first change, so the OTHER change interleaved with it stays too
    # and its undo still sees the conflict. Only seed_basic's untagged inserts go.
    assert sessions == {"LONG", "OTHER"}
    assert r.kept_older_sessions == ["LONG", "OTHER"]
    assert before.counts.conflict == after.counts.conflict == 1
    assert after.preview_hash == before.preview_hash


def test_prune_never_splits_a_session(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "a", "agent", "S0")
        c.execute("update products set stock = 5 where id = 1")
        tag(c, "b", "agent", "S1")
        c.execute("update products set stock = 6 where id = 2")
        tag(c, "a", "agent", "S0")
        c.execute("update products set stock = 7 where id = 2")
        tag(c, "b", "agent", "S1")
        c.execute("update products set stock = 8 where id = 1")
        tag(c, "", "", None)
        # All old except S1's last change. S1 is kept from its first change, and S0 has a change
        # after that, so S0 must be kept whole as well, including its earlier change.
        c.execute(
            "update backtrack.changes set tx_started_at = now() - interval '60 days'"
            " where id < (select max(id) from backtrack.changes)"
        )
        age_ddl(c)
        s0 = scalar(c, "select count(*) from backtrack.changes where session_id = 'S0'")
        retention.prune(c, timedelta(days=30), dry_run=False)
        assert scalar(c, "select count(*) from backtrack.changes where session_id = 'S0'") == s0
        assert scalar(c, "select count(*) from backtrack.changes where session_id is null") == 0


def test_prune_with_nothing_recent_deletes_everything(base: TestDB) -> None:
    with base.admin() as c:
        age_session(c, None, 90)
        r = retention.prune(c, timedelta(days=30), dry_run=False)
        assert r.keep_from_change_id is None and r.changes > 0
        assert scalar(c, "select count(*) from backtrack.changes") == 0


def test_prune_api(base: TestDB) -> None:
    with base.admin() as c:
        age_session(c, None, 90)
        n = scalar(c, "select count(*) from backtrack.changes")
    with make_client(base) as client:
        dry = client.post("/api/admin/prune", json={"older_than": "30d"}).json()
        bad = client.post("/api/admin/prune", json={"older_than": "soon"})
        done = client.post("/api/admin/prune", json={"older_than": "30d", "dry_run": False}).json()
    assert dry["dry_run"] is True and dry["changes"] == n
    assert bad.status_code == 422
    assert done["changes"] == n
    with base.admin() as c:
        assert scalar(c, "select count(*) from backtrack.changes") == 0
