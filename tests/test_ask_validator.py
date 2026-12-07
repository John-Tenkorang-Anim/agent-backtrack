"""Ask safety (SPEC 9.1, M6): the sqlglot validator, the LIMIT wrapper, and the reader-role layer.

Two independent layers keep Ask read-only. The validator rejects anything that isn't a single
read-only query. The execution layer runs as backtrack_reader in a READ ONLY transaction with a
statement timeout, and these tests prove it holds even for SQL that never went through the
validator.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from backtrack.ask import nl2sql
from backtrack.ask.validator import ROW_LIMIT, ValidationError, validate, validate_and_wrap
from tests.conftest import TestDB
from tests.test_api import FakeLLM, sql_reply

REJECTED = {
    # DML
    "insert": "insert into public.orders (id) values (1)",
    "update": "update public.orders set total = 0",
    "delete": "delete from public.orders",
    "merge": "merge into public.orders o using public.orders s on o.id = s.id when matched then delete",
    "data-modifying CTE": "with d as (delete from public.orders returning *) select * from d",
    "update in CTE": "with u as (update public.orders set total = 0 returning id) select count(*) from u",
    "select into": "select * into public.stolen from public.orders",
    # DDL and other commands
    "drop": "drop table public.orders",
    "create": "create table public.x (id int)",
    "alter": "alter table public.orders add column x int",
    "truncate": "truncate public.orders",
    "grant": "grant all on public.orders to public",
    "copy": "copy public.orders to stdout",
    "set": "set role backtrack_admin",
    "do block": "do $$ begin perform 1; end $$",
    "call": "call some_proc()",
    "explain analyze": "explain analyze delete from public.orders",
    "begin": "begin",
    # multiple statements
    "two selects": "select 1; select 2",
    "select then drop": "select 1; drop table public.orders",
    # locks
    "for update": "select * from public.orders for update",
    "nested for share": "select * from (select * from public.orders for share) x",
    # denied functions, plain, schema-qualified, quoted, upper case and nested
    "pg_read_file": "select pg_read_file('/etc/passwd')",
    "pg_ls_dir": "select pg_ls_dir('.')",
    "pg_sleep": "select pg_sleep(10)",
    "qualified pg_sleep": "select pg_catalog.pg_sleep(10)",
    "quoted pg_sleep": 'select "pg_sleep"(10)',
    "upper case": "SELECT PG_READ_FILE('x')",
    "nested pg_sleep": "select id from public.orders where id = (select 1 from pg_sleep(5))",
    "dblink": "select * from dblink('host=evil', 'select 1') as t(x int)",
    "dblink_exec": "select dblink_exec('x', 'drop table public.orders')",
    "lo_import": "select lo_import('/etc/passwd')",
    "lo_export": "select lo_export(1, '/tmp/x')",
    "set_config": "select set_config('backtrack.actor', 'x', false)",
    "advisory lock": "select pg_advisory_lock(1)",
    "terminate": "select pg_terminate_backend(1)",
    # junk
    "empty": "   ",
    "garbage": "this is not sql at all (",
}

ACCEPTED = {
    "select": "select id, total from public.orders where total = 0",
    "cte": "with z as (select * from public.orders where total = 0) select count(*) from z",
    "recursive cte": "with recursive n(i) as (select 1 union all select i + 1 from n where i < 3) select * from n",
    "join + aggregates": (
        "select c.actor, count(*) from backtrack.changes c"
        " join public.orders o on o.id = (c.pk ->> 'id')::bigint group by c.actor"
    ),
    "union": "select 1 as x union select 2",
    "window": "select id, row_number() over (order by id) from public.orders",
    "jsonb operators": "select pk ->> 'id', new_row -> 'total' from backtrack.changes where pk @> '{\"id\": 1}'",
    "trailing semicolon": "select 1;",
    "own limit": "select * from public.orders order by id limit 5",
}


@pytest.mark.parametrize("query", list(REJECTED.values()), ids=list(REJECTED))
def test_rejects(query: str) -> None:
    with pytest.raises(ValidationError):
        validate(query)


@pytest.mark.parametrize("query", list(ACCEPTED.values()), ids=list(ACCEPTED))
def test_accepts(query: str) -> None:
    validate(query)


def test_wraps_with_limit() -> None:
    assert validate_and_wrap("select id from public.orders") == (
        f"SELECT * FROM (SELECT id FROM public.orders) AS q LIMIT {ROW_LIMIT}"
    )
    # The query's own LIMIT stays inside; the outer cap still applies.
    wrapped = validate_and_wrap("select id from public.orders order by id limit 5000")
    assert wrapped.endswith(f") AS q LIMIT {ROW_LIMIT}")
    assert "LIMIT 5000" in wrapped


def test_wrapped_sql_is_regenerated_not_pasted() -> None:
    # Comments (and anything hiding in them) never reach the server: we execute SQL rendered
    # from the AST, not the model's text.
    wrapped = validate_and_wrap("select 1 as x -- ; drop table public.orders")
    assert "drop" not in wrapped.lower()


@pytest.mark.parametrize("_q, query", nl2sql.FEW_SHOTS, ids=[q for q, _ in nl2sql.FEW_SHOTS])
def test_few_shots_validate_and_run_as_reader(shop: TestDB, _q: str, query: str) -> None:
    columns, _rows = nl2sql.execute_readonly(shop.reader_dsn(), validate_and_wrap(query))
    assert columns


# --- second layer: the reader role in a read-only transaction ---------------------------------


def _orders(shop: TestDB) -> list[Any]:
    with shop.admin() as conn:
        return conn.execute("select id, total from public.orders order by id").fetchall()


def _seed(shop: TestDB) -> None:
    with shop.admin() as conn:
        conn.execute("insert into public.customers (name) values ('a')")
        conn.execute(
            "insert into public.orders (id, customer_id, total)"
            " select 1, id, 10 from public.customers limit 1"
        )


@pytest.mark.parametrize(
    "raw",
    [
        "update public.orders set total = 0",
        "delete from public.orders",
        "insert into backtrack.changes (txid, actor, actor_kind, db_role, schema_name,"
        " table_name, op, pk) values (1, 'x', 'human', 'x', 'public', 'orders', 'DELETE', '{}')",
        "select set_config('transaction_read_only', 'off', true)",
    ],
)
def test_reader_layer_blocks_writes_even_without_validator(shop: TestDB, raw: str) -> None:
    _seed(shop)
    before = _orders(shop)
    with pytest.raises(psycopg.Error):
        # Deliberately unvalidated, to show the second layer stands on its own.
        nl2sql.execute_readonly(shop.reader_dsn(), raw)
    assert _orders(shop) == before


def test_reader_role_has_no_write_privileges(shop: TestDB) -> None:
    with shop.admin() as conn:
        privs = conn.execute(
            "select count(*) from information_schema.role_table_grants"
            " where grantee = 'backtrack_reader' and privilege_type <> 'SELECT'"
        ).fetchone()
        assert privs is not None and privs[0] == 0
        attrs = conn.execute(
            "select rolsuper, rolcreaterole, rolcreatedb, rolbypassrls"
            " from pg_roles where rolname = 'backtrack_reader'"
        ).fetchone()
        assert attrs == (False, False, False, False)


def test_statement_timeout(shop: TestDB, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nl2sql, "STATEMENT_TIMEOUT_MS", 200)
    with pytest.raises(psycopg.errors.QueryCanceled):
        # generate_series is allowed; a big cross join is just slow, which the timeout must stop.
        nl2sql.execute_readonly(
            shop.reader_dsn(),
            validate_and_wrap(
                "select count(*) from generate_series(1, 100000000) a, generate_series(1, 10) b"
            ),
        )


def test_result_is_capped(shop: TestDB) -> None:
    _cols, rows = nl2sql.execute_readonly(
        shop.reader_dsn(), validate_and_wrap("select * from generate_series(1, 1000)")
    )
    assert len(rows) == ROW_LIMIT


def test_ask_never_executes_rejected_sql(shop: TestDB) -> None:
    _seed(shop)
    before = _orders(shop)
    llm = FakeLLM(
        sql_reply("delete from public.orders"),
        sql_reply("select 1; update public.orders set total = 0"),
    )
    with pytest.raises(nl2sql.AskError) as err:
        nl2sql.ask(llm, "schema", shop.reader_dsn(), "delete everything")
    assert "validator" in err.value.message
    assert err.value.attempts == 2
    assert _orders(shop) == before


def test_ask_retry_sends_the_error_back(shop: TestDB) -> None:
    seen: list[list[nl2sql.Message]] = []

    def second(messages: list[nl2sql.Message]) -> str:
        seen.append(messages)
        return sql_reply("select count(*) as n from public.orders")

    llm = FakeLLM(sql_reply("drop table public.orders"), second, "There are 0 orders.")
    result = nl2sql.ask(llm, "schema", shop.reader_dsn(), "how many orders?")
    assert result.attempts == 2
    assert result.rows == [[0]]
    assert "rejected by the validator" in seen[0][-1]["content"]


# --- the LLM client's JSON mode ---------------------------------------------------------------


def _fake_post(statuses: list[int], seen: list[dict[str, Any]]) -> Any:
    import httpx

    def post(url: str, *, json: dict[str, Any], **_: Any) -> httpx.Response:
        seen.append(dict(json))
        status = statuses.pop(0)
        body = {"choices": [{"message": {"content": '{"sql": "select 1"}'}}]}
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    return post


def test_json_mode_requests_json_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from backtrack.ask.llm import OpenAICompatLLM
    from backtrack.config import Settings

    llm = OpenAICompatLLM(Settings(llm_base_url="http://llm.test/v1"))
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", _fake_post([200], seen))
    assert llm.complete([{"role": "user", "content": "q"}], json_mode=True) == '{"sql": "select 1"}'
    assert seen[0]["response_format"] == {"type": "json_object"}

    # A server that rejects response_format gets one plain retry.
    seen.clear()
    monkeypatch.setattr(httpx, "post", _fake_post([400, 200], seen))
    llm.complete([{"role": "user", "content": "q"}], json_mode=True)
    assert "response_format" in seen[0] and "response_format" not in seen[1]

    # Plain completions (summaries, stories) never ask for JSON.
    seen.clear()
    monkeypatch.setattr(httpx, "post", _fake_post([200], seen))
    llm.complete([{"role": "user", "content": "q"}])
    assert "response_format" not in seen[0]
