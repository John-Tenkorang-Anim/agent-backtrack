"""Catalog introspection: row keys, generated/identity columns, foreign keys."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import psycopg

from backtrack.db import fetch_all


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    generated: bool  # GENERATED ALWAYS AS (...) STORED: excluded from writes and comparisons
    identity: str  # '' | 'a' (ALWAYS) | 'd' (BY DEFAULT)
    nullable: bool


@dataclass(frozen=True)
class TableInfo:
    schema: str
    name: str
    # The row key: primary key columns, or those of the unique index in key_index (see
    # backtrack.key_index in sql/002). Empty when the table has no usable key.
    pk_cols: tuple[str, ...]
    columns: tuple[Column, ...]
    tracked: bool = False
    foreign_keys: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    key_index: str | None = None  # None: the primary key (or no key at all)

    @property
    def generated_cols(self) -> frozenset[str]:
        return frozenset(c.name for c in self.columns if c.generated)

    @property
    def writable_cols(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns if not c.generated)

    @property
    def column_names(self) -> frozenset[str]:
        return frozenset(c.name for c in self.columns)


_COLUMNS_SQL = """
select n.nspname as schema, c.relname as table, a.attname as name,
       format_type(a.atttypid, a.atttypmod) as type,
       a.attgenerated <> '' as generated, a.attidentity::text as identity,
       not a.attnotnull as nullable,
       coalesce(backtrack.key_columns(c.oid), '{}') as pk_cols,
       (select ic.relname::text from pg_index i join pg_class ic on ic.oid = i.indexrelid
         where i.indexrelid = backtrack.key_index(c.oid) and not i.indisprimary) as key_index,
       exists (select 1 from backtrack.tracked_tables t
                where t.schema_name = n.nspname and t.table_name = c.relname) as tracked
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
 where c.relkind = 'r'
   and n.nspname not in ('pg_catalog', 'information_schema', 'backtrack')
   and n.nspname not like 'pg\\_%%'
   and (%(schema)s::text is null or n.nspname = %(schema)s)
   and (%(table)s::text is null or c.relname = %(table)s)
 order by n.nspname, c.relname, a.attnum
"""

_FK_SQL = """
select con.conname as name, n.nspname as schema, c.relname as table,
       rn.nspname as ref_schema, rc.relname as ref_table,
       array(select a.attname::text from unnest(con.conkey) with ordinality k(n, o)
              join pg_attribute a on a.attrelid = con.conrelid and a.attnum = k.n order by k.o) as cols,
       array(select a.attname::text from unnest(con.confkey) with ordinality k(n, o)
              join pg_attribute a on a.attrelid = con.confrelid and a.attnum = k.n order by k.o)
         as ref_cols,
       con.confdeltype::text as on_delete
  from pg_constraint con
  join pg_class c on c.oid = con.conrelid join pg_namespace n on n.oid = c.relnamespace
  join pg_class rc on rc.oid = con.confrelid join pg_namespace rn on rn.oid = rc.relnamespace
 where con.contype = 'f'
   and n.nspname not in ('pg_catalog', 'information_schema', 'backtrack')
"""


def list_tables(
    conn: psycopg.Connection[Any], schema: str | None = None, table: str | None = None
) -> list[TableInfo]:
    rows = fetch_all(conn, _COLUMNS_SQL, {"schema": schema, "table": table})
    fks: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fk in fetch_all(conn, _FK_SQL):
        fks.setdefault((fk["schema"], fk["table"]), []).append(fk)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault((r["schema"], r["table"]), []).append(r)
    out = []
    for (s, t), cols in grouped.items():
        out.append(
            TableInfo(
                schema=s,
                name=t,
                pk_cols=tuple(cols[0]["pk_cols"]),
                columns=tuple(
                    Column(c["name"], c["type"], c["generated"], c["identity"], c["nullable"])
                    for c in cols
                ),
                tracked=cols[0]["tracked"],
                foreign_keys=tuple(fks.get((s, t), [])),
                key_index=cols[0]["key_index"],
            )
        )
    return out


def get_table(conn: psycopg.Connection[Any], schema: str, table: str) -> TableInfo | None:
    found = list_tables(conn, schema, table)
    return found[0] if found else None


def untracked_without_pk(conn: psycopg.Connection[Any]) -> list[str]:
    """Tables with no row key (they can't be tracked; shown as 'skipped')."""
    return [f"{t.schema}.{t.name}" for t in list_tables(conn) if not t.pk_cols]
