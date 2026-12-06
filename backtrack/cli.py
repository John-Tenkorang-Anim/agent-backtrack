"""`backtrack` command-line interface."""

from __future__ import annotations

import getpass
import json

import typer

from backtrack import install as inst
from backtrack.db import connect_admin
from backtrack.undo import ApplyRequest, Selector, UndoError
from backtrack.undo import apply as undo_apply
from backtrack.undo import preview as undo_preview
from backtrack.undo.models import Resolution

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
    """Attach capture (and guardrail) triggers to tables with a primary key."""
    with connect_admin() as conn:
        if table:
            inst.track_table(conn, schema, table)
            typer.echo(f"Tracking {schema}.{table}")
            return
        skipped = inst.track_schema(conn, schema)
    typer.secho(f"Tracking schema {schema}.", fg="green")
    for s in skipped:
        typer.secho(f"skipped {s}: no primary key", fg="yellow")


STATUS_COLOR = {"ok": "green", "conflict": "yellow", "unsupported": "red"}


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


if __name__ == "__main__":
    app()
