"""`backtrack` command-line interface."""

from __future__ import annotations

import getpass
import json
from datetime import UTC

import typer

from backtrack import install as inst
from backtrack import queries, retention
from backtrack.db import connect_admin
from backtrack.undo import ApplyRequest, Selector, UndoError
from backtrack.undo import apply as undo_apply
from backtrack.undo import preview as undo_preview
from backtrack.undo.models import Resolution
from backtrack.undo.planner import dumps_exact

app = typer.Typer(
    help="Agent Backtrack: Ctrl+Z for Postgres and the AI agents touching it.", no_args_is_help=True
)


@app.command()
def install() -> None:
    """Apply sql/*.sql in order (idempotent)."""
    with connect_admin() as conn:
        warnings = inst.install(conn)
    for w in warnings:
        typer.secho(f"warning: {w}", fg="yellow")
    typer.secho("Agent Backtrack installed.", fg="green")


@app.command()
def track(
    schema: str = typer.Option("public", help="Schema whose tables to track"),
    table: str | None = typer.Option(None, help="Track only this table"),
) -> None:
    """Attach capture (and guardrail) triggers to tables with a primary key or unique index."""
    with connect_admin() as conn:
        if table:
            inst.track_table(conn, schema, table)
            typer.echo(f"Tracking {schema}.{table}")
            return
        skipped = inst.track_schema(conn, schema)
    typer.secho(f"Tracking schema {schema}.", fg="green")
    for s in skipped:
        typer.secho(f"skipped {s}: no primary key or usable unique index", fg="yellow")


STATUS_COLOR = {"ok": "green", "conflict": "yellow", "unsupported": "red"}
KIND_COLOR = {"human": "blue", "app": "white", "agent": "magenta", "backtrack": "green"}


@app.command()
def timeline(
    actor: str | None = typer.Option(None, help="Only this actor"),
    session: str | None = typer.Option(None, help="Only this session"),
    kind: str | None = typer.Option(None, help="human | app | agent | backtrack"),
    flagged: bool = typer.Option(False, "--flagged", help="Only flagged transactions"),
    limit: int = typer.Option(50, help="How many transactions"),
) -> None:
    """Recent transactions, newest first, with flags."""
    with connect_admin(autocommit=True) as conn:
        conn.execute("set timezone = 'UTC'")
        page = queries.timeline(
            conn, actor=actor, session_id=session, kind=kind, flagged_only=flagged, limit=limit
        )
    if not page["transactions"]:
        typer.echo("No changes yet. Run `python demo/seed.py` and `python demo/buggy_agent.py`.")
    for tx in page["transactions"]:
        c = tx["counts"]
        head = (
            f"tx {tx['txid']}  {tx['started_at']:%Y-%m-%d %H:%M:%S}  {tx['actor']} ({tx['actor_kind']})"
            f"  session={tx['session_id'] or '-'}  +{c['insert']} ~{c['update']} -{c['delete']}"
            f"  {', '.join(tx['tables'])}"
        )
        typer.secho(head, fg="red" if tx["flags"] else KIND_COLOR.get(tx["actor_kind"]))
        for f in tx["flags"]:
            typer.secho(f"    ! {f['code']}: {f['reason']}", fg="red")


@app.command()
def history(
    table: str = typer.Argument(..., help="schema.table (default schema: public)"),
    pk: str = typer.Option(..., help="Primary key as JSON, e.g. '{\"id\": 812}'"),
) -> None:
    """Every version of one row (follows primary-key changes)."""
    schema, _, name = table.rpartition(".")
    with connect_admin(autocommit=True) as conn:
        conn.execute("set timezone = 'UTC'")
        h = queries.row_history(conn, schema or "public", name, pk)
    if h is None:
        typer.secho("No such row and no history.", fg="red")
        raise typer.Exit(1)
    for v in h["versions"]:
        typer.secho(
            f"#{v['id']} tx {v['txid']} {v['changed_at']:%Y-%m-%d %H:%M:%S}"
            f" {v['op']} by {v['actor']} ({v['actor_kind']})"
            f"{' session ' + v['session_id'] if v['session_id'] else ''}",
            fg=KIND_COLOR.get(v["actor_kind"]),
            bold=True,
        )
        for d in v["diff"]:
            if d["changed"]:
                typer.echo(
                    f"    {d['column']}: {dumps_exact(d['before'])} -> {dumps_exact(d['after'])}"
                )
    typer.echo(f"Current: {dumps_exact(h['current']) if h['exists'] else '(does not exist)'}")


@app.command()
def ask(question: str = typer.Argument(..., help="A plain-English question")) -> None:
    """Answer a question with LLM-written, validated, read-only SQL."""
    from backtrack.ask.llm import OpenAICompatLLM
    from backtrack.ask.nl2sql import AskError
    from backtrack.ask.nl2sql import ask as run_ask
    from backtrack.ask.schema_context import schema_context
    from backtrack.config import get_settings

    with connect_admin(autocommit=True) as conn:
        schema = schema_context(conn)
    try:
        result = run_ask(OpenAICompatLLM(), schema, get_settings().reader_database_url, question)
    except AskError as e:
        typer.secho(f"error: {e.message}", fg="red", err=True)
        if e.sql:
            typer.echo(e.sql, err=True)
        raise typer.Exit(1) from e
    typer.secho(result.answer, bold=True)
    typer.echo(f"\n-- {result.reasoning}\n{result.sql}\n")
    typer.echo(" | ".join(result.columns))
    for row in result.rows[:50]:
        typer.echo(" | ".join(dumps_exact(v) for v in row))
    if len(result.rows) > 50:
        typer.echo(f"... {len(result.rows) - 50} more rows")


def _row_ids(conn, specs: list[str]) -> list[str]:  # type: ignore[no-untyped-def]
    """'orders:{"id": 1}' or 'public.orders:{"id": 1}' -> the preview's row_id form."""
    out = []
    for spec in specs:
        table, sep, pk = spec.partition(":")
        if not sep:
            raise typer.BadParameter(f"expected <table>:<pk json>, got {spec!r}")
        if "." not in table:
            table = f"public.{table}"
        canonical = conn.execute("select %s::jsonb::text", [pk]).fetchone()[0]
        out.append(f"{table}:{canonical}")
    return out


@app.command()
def undo(
    session: str | None = typer.Option(None, help="Undo this session"),
    tx: list[int] = typer.Option([], help="Undo this transaction id (repeatable)"),
    change_id: list[int] = typer.Option([], "--change-id", help="Undo this change id (repeatable)"),
    apply: bool = typer.Option(False, "--apply", help="Apply (default: preview only)"),
    force_row: list[str] = typer.Option([], help="Force a conflicting row: '<table>:<pk json>'"),
    skip_row: list[str] = typer.Option([], help="Skip a row: '<table>:<pk json>'"),
    allow_side_effects: bool = typer.Option(False, help="Accept cascades into unplanned rows"),
    show_sql: bool = typer.Option(True, "--sql/--no-sql", help="Print the SQL preview"),
) -> None:
    """Preview (or --apply) an undo of a session, transactions or change ids."""
    chosen = [bool(session), bool(tx), bool(change_id)]
    if sum(chosen) != 1:
        raise typer.BadParameter("give exactly one of --session, --tx, --change-id")
    selector = Selector(session_id=session, txids=tx or None, change_ids=change_id or None)
    with connect_admin(autocommit=True) as conn:
        pv = undo_preview(conn, selector)
        c = pv.counts
        typer.secho(
            f"Restore {c.rows} rows: {c.insert} inserts, {c.update} updates, {c.delete} deletes"
            f" ({c.noop} unchanged) · {c.conflict} conflict(s) · {c.unsupported} unsupported"
            f" · from {pv.change_count} captured changes",
            bold=True,
        )
        for w in pv.warnings:
            typer.secho(f"warning: {w}", fg="yellow")
        for r in pv.rows:
            line = f"  {r.status:<11} {r.action:<6} {r.row_id}"
            if r.conflict:
                line += f"  ({r.conflict.kind}: {r.conflict.message})"
            if r.unsupported_reason:
                line += f"  ({r.unsupported_reason})"
            typer.secho(line, fg=STATUS_COLOR[r.status])
        if pv.apply_check and not pv.apply_check.ok:
            typer.secho(f"dry run: {pv.apply_check.message}", fg="red")
            typer.echo(json.dumps(pv.apply_check.details, default=str, indent=2))
        if show_sql and pv.sql_preview:
            typer.echo("\n-- SQL preview (values inlined for display; apply reads captured rows)")
            for stmt in pv.sql_preview:
                typer.echo(stmt + ";")
        if not apply:
            typer.echo("\nPreview only. Re-run with --apply to apply.")
            return
        resolutions: dict[str, Resolution] = {rid: "force" for rid in _row_ids(conn, force_row)}
        resolutions |= {rid: "skip" for rid in _row_ids(conn, skip_row)}
        try:
            result = undo_apply(
                conn,
                ApplyRequest(
                    selector=selector,
                    resolutions=resolutions,
                    preview_hash=pv.preview_hash,
                    allow_side_effects=allow_side_effects,
                ),
                created_by=getpass.getuser(),
            )
        except UndoError as e:
            typer.secho(f"error ({e.code}): {e.message}", fg="red", err=True)
            if e.details:
                typer.echo(json.dumps(e.details, default=str, indent=2), err=True)
            raise typer.Exit(1) from e
    typer.secho(
        f"Applied undo {result.undo_id}: {result.applied} rows restored,"
        f" {len(result.skipped)} skipped, {len(result.forced)} forced.",
        fg="green",
    )
    for s in result.skipped:
        typer.echo(f"  skipped {s.row_id}: {s.reason}")
    typer.echo(f"To undo this undo: backtrack undo --session {result.session_id} --apply")


@app.command()
def prune(
    older_than: str = typer.Option(..., "--older-than", help="Age to keep, e.g. 30d, 12h, 2w"),
    yes: bool = typer.Option(False, "--yes", help="Delete (default: report what would go)"),
) -> None:
    """Delete history older than an age. Sessions that continue past it are kept whole."""
    try:
        age = retention.parse_age(older_than)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    with connect_admin(autocommit=True) as conn:
        r = retention.prune(conn, age, dry_run=not yes)
    verb = "Deleted" if yes else "Would delete"
    typer.secho(
        f"{verb} {r.changes} changes ({r.transactions} transactions, {r.sessions} sessions),"
        f" {r.ddl_entries} DDL log entries and {r.blocked_attempts} blocked attempts"
        f" from before {r.cutoff.astimezone(UTC):%Y-%m-%d %H:%M} UTC.",
        bold=True,
    )
    for s in r.kept_older_sessions:
        typer.echo(
            f"  kept older session {s}: it continues past the cutoff or overlaps one that does"
        )
    if not yes:
        typer.echo("Dry run. Re-run with --yes to delete.")


if __name__ == "__main__":
    app()
