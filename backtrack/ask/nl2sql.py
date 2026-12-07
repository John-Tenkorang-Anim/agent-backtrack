"""Ask: question -> validated read-only SQL -> rows -> short answer (SPEC 9.1).

Never executes unvalidated SQL: every query passes validator.validate_and_wrap first, then runs
as backtrack_reader in a READ ONLY transaction with a 5 s statement timeout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import psycopg

from backtrack.ask.llm import LLM, LLMError, Message, parse_json_object
from backtrack.ask.validator import ValidationError, validate_and_wrap
from backtrack.undo.planner import dumps_exact

STATEMENT_TIMEOUT_MS = 5000
MAX_ROWS_FOR_SUMMARY = 50

SYSTEM_PROMPT = """\
You answer questions about a PostgreSQL database and its full change history by writing ONE \
read-only PostgreSQL query.

Rules:
- Exactly one SELECT statement (CTEs allowed). Never INSERT, UPDATE, DELETE, DDL, or locks.
- Use only the tables and columns described below. Qualify app tables with their schema.
- Prefer including change ids (backtrack.changes.id) and txid columns when the question is about \
history, so the answer can cite them.
- Reply with ONLY a JSON object: {"sql": "<the query>", "reasoning": "<one sentence>"}

Schema:
"""

FEW_SHOTS: list[tuple[str, str]] = [
    (
        "What did cleanup-agent do?",
        "select txid, session_id, table_name, op, count(*) as rows, min(id) as first_change_id,"
        " max(id) as last_change_id, min(changed_at) as started_at from backtrack.changes"
        " where actor = 'cleanup-agent' group by txid, session_id, table_name, op"
        " order by min(id)",
    ),
    (
        "Who changed order 812's total?",
        "select id as change_id, txid, changed_at, actor, actor_kind, session_id,"
        " old_row ->> 'total' as old_total, new_row ->> 'total' as new_total"
        " from backtrack.changes where schema_name = 'public' and table_name = 'orders'"
        " and pk = jsonb_build_object('id', 812) and op = 'UPDATE' and 'total' = any(changed_cols)"
        " order by id",
    ),
    (
        "Which agent sessions deleted rows today?",
        "select session_id, actor, count(*) as deleted_rows, min(id) as first_change_id,"
        " max(id) as last_change_id from backtrack.changes where actor_kind = 'agent'"
        " and op = 'DELETE' and changed_at >= date_trunc('day', now())"
        " group by session_id, actor order by deleted_rows desc",
    ),
    (
        "Show the history of customer 42",
        "select id as change_id, txid, changed_at, actor, actor_kind, op, changed_cols,"
        " old_row, new_row from backtrack.changes where schema_name = 'public'"
        " and table_name = 'customers' and (pk = jsonb_build_object('id', 42)"
        " or old_pk = jsonb_build_object('id', 42)) order by id",
    ),
    (
        "How many orders have a total of zero right now?",
        "select count(*) as orders_with_zero_total from public.orders where total = 0",
    ),
    (
        "Which transactions changed more than 50 rows?",
        "select txid, min(actor) as actor, min(session_id) as session_id, count(*) as rows,"
        " min(id) as first_change_id from backtrack.changes group by txid"
        " having count(*) > 50 order by min(id)",
    ),
    (
        "What did the guardrails block?",
        "select id, at, db_role, actor, session_id, message, statement"
        " from backtrack.blocked_attempts order by id",
    ),
    (
        "What did the last undo restore?",
        "select u.id as undo_id, u.created_at, u.selector, c.table_name, c.op, count(*) as rows"
        " from backtrack.undos u join backtrack.changes c on c.session_id = 'undo:' || u.id::text"
        " where u.id = (select id from backtrack.undos where status = 'applied'"
        " order by created_at desc limit 1)"
        " group by u.id, u.created_at, u.selector, c.table_name, c.op",
    ),
]

SUMMARY_PROMPT = """\
You explain database query results to an engineer. Answer the question in 1-4 short sentences \
using ONLY the rows given. When the rows contain change ids or transaction ids, cite them in the \
form "change #<id>" and "tx <txid>", using the real values from the rows; never cite an id that \
is not in the rows. If there are no rows, say so plainly. Do not \
invent facts. Plain text, no markdown tables."""


class AskError(Exception):
    def __init__(self, message: str, sql: str | None = None, attempts: int = 0) -> None:
        super().__init__(message)
        self.message = message
        self.sql = sql
        self.attempts = attempts


@dataclass
class AskResult:
    question: str
    sql: str
    executed_sql: str
    reasoning: str
    columns: list[str]
    rows: list[list[Any]]
    answer: str
    attempts: int
    truncated: bool = False
    errors: list[str] = field(default_factory=list)


def build_messages(
    schema: str, question: str, error: str | None = None, previous_sql: str | None = None
) -> list[Message]:
    messages: list[Message] = [{"role": "system", "content": SYSTEM_PROMPT + schema}]
    for q, s in FEW_SHOTS:
        messages.append({"role": "user", "content": q})
        messages.append(
            {"role": "assistant", "content": dumps_exact({"sql": s, "reasoning": "example"})}
        )
    messages.append({"role": "user", "content": question})
    if error and previous_sql:
        messages.append(
            {"role": "assistant", "content": dumps_exact({"sql": previous_sql, "reasoning": ""})}
        )
        messages.append(
            {
                "role": "user",
                "content": f"That query failed: {error}\nReturn a corrected JSON object.",
            }
        )
    return messages


def generate_sql(
    llm: LLM, schema: str, question: str, error: str | None = None, previous: str | None = None
) -> tuple[str, str]:
    reply = llm.complete(build_messages(schema, question, error, previous), json_mode=True)
    obj = parse_json_object(reply)
    query = obj.get("sql")
    if not isinstance(query, str) or not query.strip():
        raise LLMError(f"the model's JSON has no 'sql' string: {reply[:200]!r}")
    return query.strip(), str(obj.get("reasoning") or "")


def execute_readonly(reader_dsn: str, wrapped_sql: str) -> tuple[list[str], list[list[Any]]]:
    """Run already-validated SQL as backtrack_reader, read-only, with a timeout."""
    with psycopg.connect(reader_dsn) as conn, conn.transaction(force_rollback=True):
        conn.execute("set transaction read only")
        conn.execute(
            "select set_config('statement_timeout', %s, true)", [str(STATEMENT_TIMEOUT_MS)]
        )
        cur = conn.execute(wrapped_sql.encode())  # validated + wrapped above
        columns = [d.name for d in cur.description or []]
        rows = [list(r) for r in cur.fetchall()]
    return columns, rows


def summarize(llm: LLM, question: str, sql: str, columns: list[str], rows: list[list[Any]]) -> str:
    shown = rows[:MAX_ROWS_FOR_SUMMARY]
    payload = dumps_exact(
        {
            "question": question,
            "sql": sql,
            "columns": columns,
            "rows": shown,
            "total_rows": len(rows),
            "rows_shown": len(shown),
        }
    )
    return llm.complete(
        [{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": payload}]
    ).strip()


def ask(llm: LLM, schema: str, reader_dsn: str, question: str) -> AskResult:
    """Generate, validate, execute (retrying once with the error), then summarize."""
    question = question.strip()
    if not question:
        raise AskError("Ask a question first.")
    errors: list[str] = []
    previous: str | None = None
    for attempt in (1, 2):
        try:
            query, reasoning = generate_sql(
                llm, schema, question, errors[-1] if errors else None, previous
            )
        except LLMError as e:
            raise AskError(str(e), previous, attempt) from e
        previous = query
        try:
            wrapped = validate_and_wrap(query)
            columns, rows = execute_readonly(reader_dsn, wrapped)
        except ValidationError as e:
            errors.append(f"rejected by the validator: {e}")
            continue
        except psycopg.Error as e:
            errors.append(f"Postgres error: {e.diag.message_primary or e}")
            continue
        try:
            answer = summarize(llm, question, query, columns, rows)
        except LLMError as e:
            answer = f"(Could not summarize: {e}) The query returned {len(rows)} row(s)."
        return AskResult(
            question=question,
            sql=query,
            executed_sql=wrapped,
            reasoning=reasoning,
            columns=columns,
            rows=rows,
            answer=answer,
            attempts=attempt,
            truncated=len(rows) >= 200,
            errors=errors,
        )
    raise AskError(f"Couldn't answer that: {errors[-1]}", previous, 2)
