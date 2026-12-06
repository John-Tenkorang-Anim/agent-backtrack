"""`backtrack` command-line interface."""

from __future__ import annotations

import typer

from backtrack import install as inst
from backtrack.db import connect_admin

app = typer.Typer(help="Agent Backtrack: Ctrl+Z for Postgres and the AI agents touching it.",
                  no_args_is_help=True)


@app.command()
def install() -> None:
    """Apply sql/*.sql in order (idempotent)."""
    with connect_admin() as conn:
        warnings = inst.install(conn)
    for w in warnings:
        typer.secho(f"warning: {w}", fg="yellow")
    typer.secho("Agent Backtrack installed.", fg="green")


@app.command()
def track(schema: str = typer.Option("public", help="Schema whose tables to track"),
          table: str | None = typer.Option(None, help="Track only this table")) -> None:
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


if __name__ == "__main__":
    app()
