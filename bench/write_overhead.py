"""Write overhead of the capture trigger (SPEC M7).

10,000 single-row INSERTs, then 10,000 single-row UPDATEs, each in its own autocommit
transaction (the common OLTP shape), on two identical tables: one plain, one tracked.
Runs in a scratch schema that it drops afterwards, and deletes its captured history.

    python bench/write_overhead.py [--rows 10000] [--rounds 3]
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402

from backtrack import install as inst  # noqa: E402
from backtrack.db import connect_admin  # noqa: E402

SCHEMA = "backtrack_bench"
DDL = sql.SQL(
    "create table {}.{} (id int primary key, name text not null, qty int not null,"
    " price numeric(10,2) not null, updated_at timestamptz not null default now())"
)


def timed(fn: Callable[[], None]) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


def inserts(conn: psycopg.Connection[Any], table: str, n: int) -> None:
    stmt = sql.SQL("insert into {}.{} (id, name, qty, price) values (%s, %s, %s, %s)").format(
        sql.Identifier(SCHEMA), sql.Identifier(table)
    )
    for i in range(n):
        conn.execute(stmt, [i, f"item {i}", i % 7, i % 1000])


def updates(conn: psycopg.Connection[Any], table: str, n: int) -> None:
    stmt = sql.SQL("update {}.{} set qty = qty + 1, updated_at = now() where id = %s").format(
        sql.Identifier(SCHEMA), sql.Identifier(table)
    )
    for i in range(n):
        conn.execute(stmt, [i])


def reset(conn: psycopg.Connection[Any]) -> None:
    conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(SCHEMA)))
    conn.execute("delete from backtrack.changes where schema_name = %s", [SCHEMA])
    conn.execute("delete from backtrack.tracked_tables where schema_name = %s", [SCHEMA])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=10_000)
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args()

    results: dict[str, list[float]] = {
        k: [] for k in ("plain_ins", "tracked_ins", "plain_upd", "tracked_upd")
    }
    with connect_admin(autocommit=True) as conn:
        if not inst.is_installed(conn):
            raise SystemExit("Agent Backtrack isn't installed: run `backtrack install` first.")
        try:
            for _ in range(args.rounds):
                reset(conn)
                conn.execute(sql.SQL("create schema {}").format(sql.Identifier(SCHEMA)))
                for t in ("plain", "tracked"):
                    conn.execute(DDL.format(sql.Identifier(SCHEMA), sql.Identifier(t)))
                inst.track_table(conn, SCHEMA, "tracked")
                # Alternate plain/tracked so drift on the machine affects both equally.
                results["plain_ins"].append(timed(lambda: inserts(conn, "plain", args.rows)))
                results["tracked_ins"].append(timed(lambda: inserts(conn, "tracked", args.rows)))
                results["plain_upd"].append(timed(lambda: updates(conn, "plain", args.rows)))
                results["tracked_upd"].append(timed(lambda: updates(conn, "tracked", args.rows)))
        finally:
            reset(conn)

    med = {k: statistics.median(v) for k, v in results.items()}
    print(f"{args.rows:,} single-row statements per phase, median of {args.rounds} rounds\n")
    print(f"{'':10}{'plain':>12}{'tracked':>12}{'overhead':>11}{'per row':>12}")
    for label, p, t in (
        ("INSERT", "plain_ins", "tracked_ins"),
        ("UPDATE", "plain_upd", "tracked_upd"),
    ):
        overhead = (med[t] - med[p]) / med[p] * 100
        per_row_us = (med[t] - med[p]) / args.rows * 1e6
        print(f"{label:10}{med[p]:>11.2f}s{med[t]:>11.2f}s{overhead:>10.1f}%{per_row_us:>10.1f}µs")


if __name__ == "__main__":
    main()
