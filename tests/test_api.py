"""M4: API happy paths and errors (LLM mocked)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from backtrack.api.main import create_app
from backtrack.ask.llm import LLMError, Message
from backtrack.config import Settings
from backtrack.sdk import agent_session
from tests.conftest import TestDB
from tests.helpers import tag
from tests.test_undo_basic import seed_basic


class FakeLLM:
    """Replies in order; a callable reply gets the messages."""

    def __init__(self, *replies: str | Callable[[list[Message]], str] | Exception) -> None:
        self.replies = list(replies)
        self.calls: list[list[Message]] = []

    def complete(
        self, messages: list[Message], *, temperature: float = 0.0, json_mode: bool = False
    ) -> str:
        self.calls.append(messages)
        if not self.replies:
            raise LLMError("no scripted reply left")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(messages) if callable(reply) else reply


def sql_reply(query: str, reasoning: str = "because") -> str:
    return "```json\n" + json.dumps({"sql": query, "reasoning": reasoning}) + "\n```"


@pytest.fixture
def base(shop: TestDB) -> TestDB:
    with shop.admin() as c:
        seed_basic(c)
        c.execute("insert into products select g, 'p' || g, 10, 1 from generate_series(3, 80) g")
    return shop


def make_client(db: TestDB, llm: Any = None) -> TestClient:
    settings = Settings(database_url=db.dsn, reader_database_url=db.reader_dsn())
    return TestClient(create_app(settings, llm=llm or FakeLLM()))


@pytest.fixture
def client(base: TestDB) -> Iterator[TestClient]:
    with make_client(base) as c:
        yield c


def agent_damage(db: TestDB) -> None:
    """The demo in miniature: a big zeroing update + deletes + a blocked DROP, as an agent."""
    with (
        db.connect("bt_agent") as a,
        agent_session(a, "cleanup-agent", "cleanup-1", admin_dsn=db.dsn),
    ):
        with a.transaction():
            a.execute("update products set price = 0 where id between 3 and 80")  # 78 rows
        a.execute("delete from customers where id = 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            a.execute("drop table orders")
    with db.admin() as c:
        tag(c, "alice", "human")
        c.execute("update products set stock = 5 where id = 3")


def test_health_and_docs(client: TestClient) -> None:
    h = client.get("/api/health").json()
    assert h["ok"] and h["database"] and h["installed"] and h["ddl_event_trigger"]
    assert h["tracked_tables"] == 6
    assert client.get("/docs").status_code == 200
    assert "/api/undo/apply" in client.get("/openapi.json").json()["paths"]


def test_timeline_flags_filters_and_pagination(base: TestDB, client: TestClient) -> None:
    agent_damage(base)
    page = client.get("/api/timeline", params={"limit": 2}).json()
    first, second = page["transactions"]
    assert first["actor"] == "alice" and first["actor_kind"] == "human"
    assert second["actor"] == "cleanup-agent" and second["actor_kind"] == "agent"
    assert second["counts"] == {"insert": 0, "update": 0, "delete": 4}
    assert second["tables"] == ["public.customers", "public.order_items", "public.orders"]
    assert page["next_cursor"] == second["last_change_id"]
    rest = client.get("/api/timeline", params={"cursor": page["next_cursor"], "limit": 1}).json()
    big = rest["transactions"][0]
    assert big["counts"]["update"] == 78
    codes = {f["code"] for f in big["flags"]}
    assert codes == {"mass_change", "zeroed_values", "agent_destructive_attempt"}
    flagged = client.get("/api/timeline", params={"flagged_only": True, "limit": 100}).json()
    by_session = {t["session_id"]: t for t in flagged["transactions"]}
    assert set(by_session) == {"cleanup-1", None}  # None: the fixture's own 78-row seed insert
    assert [f["code"] for f in by_session[None]["flags"]] == ["mass_change"]
    unflagged = client.get("/api/timeline", params={"limit": 100}).json()["transactions"]
    assert any(not t["flags"] for t in unflagged)
    agents = client.get("/api/timeline", params={"kind": "agent", "limit": 100}).json()
    assert {t["actor"] for t in agents["transactions"]} == {"cleanup-agent"}
    by_table = client.get(
        "/api/timeline", params={"table": "public.order_items", "limit": 100}
    ).json()
    assert {t["session_id"] for t in by_table["transactions"]} == {None, "cleanup-1"}
    session = client.get("/api/timeline", params={"session_id": "cleanup-1"}).json()
    assert len(session["transactions"]) == 2


def test_mass_delete_and_many_tables_flags(base: TestDB, client: TestClient) -> None:
    with base.admin() as c:
        for i in range(6):
            c.execute(
                psycopg.sql.SQL("create table {} (id int primary key)").format(
                    psycopg.sql.Identifier(f"t{i}")
                )
            )
            c.execute(
                psycopg.sql.SQL("select backtrack.track_table({})").format(
                    psycopg.sql.Literal(f"t{i}")
                )
            )
        with c.transaction():
            for i in range(6):
                c.execute(
                    psycopg.sql.SQL("insert into {} values (1)").format(
                        psycopg.sql.Identifier(f"t{i}")
                    )
                )
        c.execute("delete from products where id > 50")
    txs = client.get("/api/timeline").json()["transactions"]
    delete_flags = {f["code"]: f["reason"] for f in txs[0]["flags"]}
    assert delete_flags["mass_delete"] == "30 rows deleted in one transaction (threshold 20)"
    # 30 rows is also > 5x this actor's median transaction size (it has >= 5 transactions)
    assert "median" in delete_flags["mass_change"]
    assert [f["code"] for f in txs[1]["flags"]] == ["many_tables"]


def test_transaction_detail(base: TestDB, client: TestClient) -> None:
    agent_damage(base)
    tx = client.get("/api/timeline", params={"actor": "alice"}).json()["transactions"][0]
    detail = client.get(f"/api/transactions/{tx['txid']}").json()
    (change,) = detail["changes"]
    assert change["op"] == "UPDATE" and change["pk"] == {"id": 3}
    stock = next(d for d in change["diff"] if d["column"] == "stock")
    assert stock == {"column": "stock", "before": 1, "after": 5, "changed": True}
    assert not next(d for d in change["diff"] if d["column"] == "name")["changed"]
    err = client.get("/api/transactions/1")
    assert err.status_code == 404 and err.json()["error"]["code"] == "not_found"


def test_exact_numbers_in_json(base: TestDB, client: TestClient) -> None:
    with base.admin() as c:
        c.execute("update orders set total = 33.10 where id = 1")
    txid = client.get("/api/timeline").json()["transactions"][0]["txid"]
    raw = client.get(f"/api/transactions/{txid}").text
    assert '"total": 33.10' in raw  # not 33.1, not "33.10"


def test_sessions_and_undo_flow(base: TestDB, client: TestClient) -> None:
    agent_damage(base)
    (s,) = client.get("/api/sessions").json()
    assert s["session_id"] == "cleanup-1" and s["actor_kind"] == "agent"
    assert s["counts"] == {"insert": 0, "update": 78, "delete": 4}
    assert s["blocked_attempts"] == 1 and s["undone_by"] is None
    assert {f["code"] for f in s["flags"]} >= {"mass_change", "agent_destructive_attempt"}

    selector = {"session_id": "cleanup-1"}
    preview = client.post("/api/undo/preview", json=selector).json()
    assert preview["counts"]["rows"] == 82 and preview["counts"]["conflict"] == 1
    assert preview["apply_check"]["ok"] is True
    conflict = next(r for r in preview["rows"] if r["status"] == "conflict")
    assert conflict["row_id"] == 'public.products:{"id": 3}'
    assert conflict["conflict"]["actor"] == "alice"
    page = client.post("/api/undo/preview", json=selector, params={"limit": 10, "offset": 5}).json()
    assert len(page["rows"]) == 10 and page["preview_hash"] == preview["preview_hash"]

    body = {"selector": selector, "preview_hash": preview["preview_hash"], "resolutions": {}}
    result = client.post("/api/undo/apply", json=body, headers={"x-backtrack-user": "jo"}).json()
    assert result["applied"] == 81 and [s["row_id"] for s in result["skipped"]] == [
        conflict["row_id"]
    ]
    stale = client.post("/api/undo/apply", json=body)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_preview"

    sessions = {s["session_id"]: s for s in client.get("/api/sessions").json()}
    assert sessions["cleanup-1"]["undone_by"]["undo_id"] == result["undo_id"]
    assert sessions[result["session_id"]]["is_undo"] is True
    (undo,) = client.get("/api/undos").json()
    assert undo["status"] == "applied" and undo["created_by"] == "jo"
    assert client.get(f"/api/undos/{result['undo_id']}").json()["id"] == result["undo_id"]
    assert client.get("/api/undos/not-a-uuid").status_code == 404

    # Undo the undo.
    redo = client.post("/api/undo/preview", json={"session_id": result["session_id"]}).json()
    again = client.post(
        "/api/undo/apply",
        json={
            "selector": {"session_id": result["session_id"]},
            "preview_hash": redo["preview_hash"],
        },
    ).json()
    assert again["applied"] == 81
    with base.admin() as c:
        assert c.execute("select count(*) from products where price = 0").fetchone() == (78,)


def test_undo_validation_errors(client: TestClient) -> None:
    r = client.post("/api/undo/preview", json={"session_id": "a", "txids": [1]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = client.post(
        "/api/undo/apply",
        json={"selector": {"session_id": "x"}, "preview_hash": "h", "resolutions": {"r": "maybe"}},
    )
    assert r.status_code == 422


def test_row_history_and_story(base: TestDB) -> None:
    with base.admin() as c:
        tag(c, "x", "agent", "s")
        c.execute("insert into pairs values (1, 'a', 1)")
        c.execute("update pairs set b = 'b', v = 2")
        c.execute("update pairs set v = 3")
    llm = FakeLLM("It was created by x, renamed, then updated (change #3).", LLMError("down"))
    with make_client(base, llm) as client:
        h = client.get("/api/rows/public/pairs/history", params={"pk": '{"a": 1, "b": "a"}'}).json()
        assert [v["op"] for v in h["versions"]] == ["INSERT", "UPDATE", "UPDATE"]
        assert h["keys"] == ['{"a": 1, "b": "a"}', '{"a": 1, "b": "b"}']
        assert h["current"] == {"a": 1, "b": "b", "v": 3} and h["exists"]
        story = client.get(
            "/api/rows/public/pairs/story", params={"pk": '{"a": 1, "b": "b"}'}
        ).json()
        assert story["source"] == "llm" and "renamed" in story["narrative"]
        assert len(story["events"]) == 3
        fallback = client.get(
            "/api/rows/public/pairs/story", params={"pk": '{"a": 1, "b": "b"}'}
        ).json()
        assert (
            fallback["source"] == "template" and "x (AI agent) created it" in fallback["narrative"]
        )
        assert (
            client.get(
                "/api/rows/public/pairs/history", params={"pk": '{"a": 9, "b": "z"}'}
            ).status_code
            == 404
        )
        bad = client.get("/api/rows/public/pairs/history", params={"pk": "nope"})
        assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_pk"
        # untracked history but an existing row: still shown
        pre = client.get("/api/rows/public/products/history", params={"pk": '{"id": 1}'}).json()
        assert pre["exists"] and len(pre["versions"]) == 1


def test_guardrails_endpoints(base: TestDB, client: TestClient) -> None:
    agent_damage(base)
    g = client.get("/api/guardrails").json()
    assert g["ddl_event_trigger"] is True
    assert {r["role"] for r in g["agent_roles"]} >= {"bt_agent", "bt_agent2"}
    assert g["blocked_attempts"][0]["statement"] == "drop table orders"
    r = client.put(
        "/api/guardrails/bt_agent2",
        json={"max_rows_per_statement": 5, "allow_ddl": False, "allow_truncate": False},
    )
    assert r.status_code == 200 and r.json()["max_rows_per_statement"] == 5
    roles = {x["role"]: x for x in client.get("/api/guardrails").json()["agent_roles"]}
    assert roles["bt_agent2"]["max_rows"] == 5 and roles["bt_agent2"]["has_own_policy"]
    assert client.put("/api/guardrails/nobody", json={}).status_code == 404
    assert (
        client.put("/api/guardrails/bt_agent2", json={"max_rows_per_statement": 0}).status_code
        == 422
    )
    with base.connect("bt_agent2") as a, pytest.raises(psycopg.errors.InsufficientPrivilege):
        a.execute("update products set stock = 0 where id <= 6")


def test_tables_and_track(base: TestDB, client: TestClient) -> None:
    t = client.get("/api/tables").json()
    assert {x["table_name"] for x in t["tracked"]} >= {"orders", "customers"}
    assert [x["table_name"] for x in t["skipped"]] == ["nopk"]
    with base.admin() as c:
        c.execute("create table later (id int primary key)")
    assert [x["table_name"] for x in client.get("/api/tables").json()["untracked"]] == ["later"]
    r = client.post("/api/tables/track", json={"schema": "public", "table": "later"}).json()
    assert "later" in {x["table_name"] for x in r["tracked"]}
    bad = client.post("/api/tables/track", json={"schema": "public", "table": "nopk"})
    assert bad.status_code == 422 and "no primary key" in bad.json()["error"]["message"]
    again = client.post("/api/tables/track", json={"schema": "public"}).json()
    assert [x["table_name"] for x in again["skipped"]] == ["nopk"]


def test_ask_happy_path(base: TestDB) -> None:
    agent_damage(base)
    llm = FakeLLM(
        sql_reply(
            "select txid, op, count(*) as n, min(id) as first_change_id from backtrack.changes"
            " where actor = 'cleanup-agent' group by txid, op order by 4"
        ),
        "cleanup-agent zeroed 78 prices in tx A (change #1) and deleted a customer.",
    )
    with make_client(base, llm) as client:
        r = client.post("/api/ask", json={"question": "What did cleanup-agent do?"}).json()
    assert r["columns"] == ["txid", "op", "n", "first_change_id"]
    assert [row[1:3] for row in r["rows"]] == [["UPDATE", 78], ["DELETE", 4]]
    assert r["answer"].startswith("cleanup-agent zeroed")
    assert r["executed_sql"].endswith("LIMIT 200") and r["attempts"] == 1
    # the schema context and few-shots reached the model
    assert (
        "backtrack.changes" in llm.calls[0][0]["content"]
        and "public.orders(" in llm.calls[0][0]["content"]
    )
    assert '"rows"' in llm.calls[1][1]["content"]


def test_ask_retries_once_then_fails(base: TestDB) -> None:
    llm = FakeLLM(
        sql_reply("delete from orders"),  # rejected by the validator
        sql_reply("select count(*) as n from public.orders"),
        "There are 2 orders.",
    )
    with make_client(base, llm) as client:
        r = client.post("/api/ask", json={"question": "How many orders?"}).json()
        assert r["rows"] == [[2]] and r["attempts"] == 2
        assert "rejected by the validator" in llm.calls[1][-1]["content"]
        llm.replies = [sql_reply("select nope from public.orders"), sql_reply("drop table orders")]
        err = client.post("/api/ask", json={"question": "x"})
        assert err.status_code == 422
        body = err.json()["error"]
        assert body["code"] == "ask_failed" and body["details"]["sql"] == "drop table orders"
        llm.replies = [LLMError("model unreachable")]
        assert (
            "model unreachable"
            in client.post("/api/ask", json={"question": "x"}).json()["error"]["message"]
        )
    with base.admin() as c:
        assert c.execute("select count(*) from orders").fetchone() == (2,)


def test_sse_stream_emits_committed_transactions(base: TestDB) -> None:
    import asyncio

    from backtrack.api.routes_stream import tx_events

    async def collect() -> list[str]:
        events: list[str] = []
        gen = tx_events(base.dsn)
        assert (await anext(gen)).startswith("event: ready")

        def write() -> None:
            time.sleep(0.3)
            with base.admin() as c:
                with c.transaction():
                    c.execute("update products set stock = 9 where id in (1, 2)")
                with c.transaction():
                    c.execute("update products set stock = 8 where id = 1")
                    raise psycopg.Rollback()  # rolled back: no event
                c.execute("update products set stock = 7 where id = 2")

        threading.Thread(target=write).start()
        while len(events) < 2:
            item = await asyncio.wait_for(anext(gen), timeout=20)
            if item.startswith("event: tx"):
                events.append(item)
        await gen.aclose()
        return events

    events = asyncio.run(collect())
    txids = [json.loads(e.split("data: ", 1)[1])["txid"] for e in events]
    with base.admin() as c:
        expected = [
            r[0]
            for r in c.execute(
                "select txid from backtrack.changes group by txid order by min(id) desc limit 2"
            ).fetchall()
        ]
    assert txids == expected[::-1]


def test_stream_route_is_registered(client: TestClient) -> None:
    assert "/api/stream" in client.get("/openapi.json").json()["paths"]
