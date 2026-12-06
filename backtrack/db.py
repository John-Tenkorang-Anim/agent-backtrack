"""Connection helpers for the admin and read-only (Ask) roles.

JSON from Postgres is parsed with ``parse_float=Decimal`` so numeric values (prices, totals)
keep their exact value when we compare row states. Row data is never sent back to Postgres
from Python: undo statements read the stored JSON server-side (see backtrack/undo/apply.py),
so Postgres does every type conversion.
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import partial
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import set_json_loads

from backtrack.config import get_settings

loads = partial(json.loads, parse_float=Decimal)
set_json_loads(loads)


def connect_admin(dsn: str | None = None, *, autocommit: bool = False) -> psycopg.Connection[Any]:
    return psycopg.connect(dsn or get_settings().database_url, autocommit=autocommit)


def connect_reader(dsn: str | None = None) -> psycopg.Connection[Any]:
    return psycopg.connect(dsn or get_settings().reader_database_url)


def fetch_all(
    conn: psycopg.Connection[Any], query: Any, params: Any = None
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchall()


def fetch_one(
    conn: psycopg.Connection[Any], query: Any, params: Any = None
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchone()
