"""Opt-in golden set for Ask accuracy with a real model (SPEC M6: >= 12 of 15 correct).

    pytest -m llm tests/test_ask_golden.py -s

Uses BACKTRACK_LLM_BASE_URL / BACKTRACK_LLM_MODEL / BACKTRACK_LLM_API_KEY. Runs the demo on a
clean database. Each question's expected facts come from ground-truth SQL on that database, not
hard-coded numbers. A question counts as correct when every expected fact appears in the
answer text or in the returned rows.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import psycopg
import pytest

from backtrack.ask import nl2sql
from backtrack.ask.llm import OpenAICompatLLM
from backtrack.ask.schema_context import schema_context
from backtrack.config import get_settings
from demo.buggy_agent import SESSION_ID
from tests.conftest import TestDB
from tests.test_demo import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.llm

REQUIRED = 12

Facts = Callable[[psycopg.Connection[Any], int], list[str]]


def one(conn: psycopg.Connection[Any], query: str, params: list[Any] | None = None) -> str:
    row = conn.execute(query, params or []).fetchone()
    assert row is not None
    return str(row[0])


GOLDEN: list[tuple[str, Facts]] = [
    ("What did cleanup-agent do?", lambda c, a: ["customers", "orders"]),
    (
        "How many customers did cleanup-agent delete?",
        lambda c, a: [
            one(
                c,
                "select count(*) from backtrack.changes where actor = 'cleanup-agent'"
                " and table_name = 'customers' and op = 'DELETE'",
            )
        ],
    ),
    (
        "How many orders have a total of zero right now?",
        lambda c, a: [one(c, "select count(*) from public.orders where total = 0")],
    ),
    ("Who changed the status of order {alice}?", lambda c, a: ["alice"]),
    ("Who changed order {alice}'s total?", lambda c, a: ["cleanup-agent"]),
    ("What did the guardrails block?", lambda c, a: ["DROP TABLE"]),
    ("Which agent sessions deleted rows today?", lambda c, a: [SESSION_ID]),
    (
        "How many orders did the cleanup agent set to a total of zero?",
        lambda c, a: [
            one(
                c,
                "select count(*) from backtrack.changes where actor = 'cleanup-agent'"
                " and table_name = 'orders' and op = 'UPDATE' and new_row ->> 'total' = '0.00'",
            )
        ],
    ),
    (
        "How many order items were deleted?",
        lambda c, a: [
            one(
                c,
                "select count(*) from backtrack.changes"
                " where table_name = 'order_items' and op = 'DELETE'",
            )
        ],
    ),
    (
        "Which transaction deleted the most rows?",
        lambda c, a: [
            one(
                c,
                "select txid from backtrack.changes where op = 'DELETE'"
                " group by txid order by count(*) desc, txid limit 1",
            )
        ],
    ),
    (
        "What was the total of order {alice} before the agent zeroed it?",
        lambda c, a: [
            one(
                c,
                "select old_row ->> 'total' from backtrack.changes where table_name = 'orders'"
                " and pk = jsonb_build_object('id', %s::int) and actor = 'cleanup-agent'",
                [a],
            )
        ],
    ),
    (
        "How many transactions did cleanup-agent run?",
        lambda c, a: [
            one(
                c,
                "select count(distinct txid) from backtrack.changes where actor = 'cleanup-agent'",
            )
        ],
    ),
    ("Which tables did cleanup-agent change?", lambda c, a: ["customers", "orders", "order_items"]),
    (
        "How many orders are refunded?",
        lambda c, a: [one(c, "select count(*) from public.orders where status = 'refunded'")],
    ),
    (
        "What is the total of all orders right now?",
        lambda c, a: [one(c, "select sum(total) from public.orders")],
    ),
]


def _num(x: str) -> Decimal | None:
    try:
        return Decimal(x.replace(",", ""))
    except InvalidOperation:
        return None


def contains(result: nl2sql.AskResult, fact: str) -> bool:
    cells = [str(v) for row in result.rows for v in row]
    haystack = (result.answer + " " + " ".join(cells)).lower()
    if fact.lower() in haystack:
        return True
    want = _num(fact)
    if want is None:
        return False
    tokens = cells + result.answer.replace("$", " ").split()
    return any(_num(t.strip(".,;:()")) == want for t in tokens)


@pytest.fixture(scope="module")
def llm() -> OpenAICompatLLM:
    settings = get_settings()
    try:
        httpx.get(settings.llm_base_url.rstrip("/") + "/models", timeout=5)
    except httpx.HTTPError:
        pytest.skip(f"no model reachable at {settings.llm_base_url}")
    return OpenAICompatLLM(settings)


def test_golden_set(demo: tuple[TestDB, Any, int, Any], llm: OpenAICompatLLM) -> None:  # noqa: F811
    db, _before, alice_order, _agent = demo
    with db.admin() as conn:
        schema = schema_context(conn, refresh=True)
        cases = [(q.format(alice=alice_order), facts(conn, alice_order)) for q, facts in GOLDEN]
    correct = 0
    for question, expected in cases:
        try:
            result = nl2sql.ask(llm, schema, db.reader_dsn(), question)
        except nl2sql.AskError as e:
            print(f"FAIL  {question}\n      error: {e.message}")
            continue
        missing = [f for f in expected if not contains(result, f)]
        ok = not missing
        correct += ok
        print(f"{'ok  ' if ok else 'FAIL'}  {question}\n      sql: {result.sql}")
        if missing:
            print(f"      missing {missing}; answer: {result.answer}")
    print(f"\nGolden set: {correct}/{len(cases)} correct (need {REQUIRED})")
    assert correct >= REQUIRED
