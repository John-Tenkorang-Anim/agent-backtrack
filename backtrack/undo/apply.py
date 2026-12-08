"""Undo I/O: resolve selectors, read history and current rows, preview and apply atomically.

Type fidelity: restore statements never carry row values from Python. They read the captured
JSON server-side, ``jsonb_populate_record(NULL::t, (SELECT old_row FROM backtrack.changes WHERE
id = %s))``, so Postgres does every type conversion and nothing is rounded in between.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, LiteralString

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backtrack.introspect import list_tables
from backtrack.undo import planner
from backtrack.undo.models import (
    ApplyCheck,
    ApplyRequest,
    Change,
    ForeignKey,
    RowPlan,
    Selector,
    SkippedRow,
    Step,
    TableMeta,
    UndoPreview,
    UndoResult,
)

UNDO_ACTOR = "agent-backtrack"
TableName = tuple[str, str]
Conn = psycopg.Connection[Any]

_CHANGE_COLS: LiteralString = (
    "id, txid, actor, actor_kind, session_id, changed_at, schema_name, table_name, op,"
    " pk::text as pk, old_pk::text as old_pk, old_row, new_row, changed_cols"
)


def _jsonb(value: Any) -> Jsonb:
    return Jsonb(value, dumps=planner.dumps_exact)


class UndoError(Exception):
    http_status = 422

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class StalePreview(UndoError):
    """The data changed between preview and apply (HTTP 409)."""

    http_status = 409


class UndoAborted(UndoError):
    """Apply failed part-way; the whole transaction was rolled back."""


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


def normalize_session(conn: Conn) -> None:
    """Render session-dependent types exactly as capture() does (see sql/002_capture.sql)."""
    conn.execute(
        "select set_config('timezone', 'UTC', true), set_config('intervalstyle', 'postgres', true),"
        " set_config('extra_float_digits', '3', true), set_config('bytea_output', 'hex', true)"
    )


def _changes(conn: Conn, where: sql.Composable, params: list[Any]) -> list[Change]:
    query = sql.SQL("select {} from backtrack.changes where {} order by id").format(
        sql.SQL(_CHANGE_COLS), where
    )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return [Change(**r) for r in cur.fetchall()]


def _ddl_warning(conn: Conn, selector: Selector) -> str | None:
    """Undo restores rows only. Say so when the selected transactions also changed the schema."""
    params: list[Any]
    if selector.txids is not None:
        where, params = sql.SQL("txid = any(%s)"), [selector.txids]
    elif selector.session_id is not None:
        where, params = sql.SQL("session_id = %s"), [selector.session_id]
    else:
        return None
    query = sql.SQL(
        "select count(*), min(command_tag || ' ' || coalesce(object_identity, ''))"
        " from backtrack.ddl_log where {}"
    ).format(where)
    row = conn.execute(query, params).fetchone()
    if not row or not row[0]:
        return None
    return (
        f"This selection also made {row[0]} schema change(s), e.g. {row[1].strip()}."
        " Undo restores rows only; it does not reverse schema changes."
    )


def resolve_selector(conn: Conn, selector: Selector) -> list[Change]:
    """The change set S, ordered by id (SPEC 8.1)."""
    if selector.txids is not None:
        return _changes(conn, sql.SQL("txid = any(%s)"), [selector.txids])
    if selector.session_id is not None:
        return _changes(conn, sql.SQL("session_id = %s"), [selector.session_id])
    assert selector.change_ids is not None
    return _changes(conn, sql.SQL("id = any(%s)"), [selector.change_ids])


def load_history(conn: Conn, selected: list[Change]) -> list[Change]:
    """Every change on the selected rows' keys from the first selected change on, following
    PK-changing updates (old_pk -> pk) until no new keys appear."""
    keys: dict[TableName, set[str]] = defaultdict(set)
    first: dict[TableName, int] = {}
    for c in selected:
        keys[c.table].add(c.pk)
        if c.old_pk:
            keys[c.table].add(c.old_pk)
        first[c.table] = min(first.get(c.table, c.id), c.id)
    found: dict[int, Change] = {}
    pending = {t: set(k) for t, k in keys.items()}
    while pending:
        nxt: dict[TableName, set[str]] = defaultdict(set)
        for (schema, table), ks in sorted(pending.items()):
            where = sql.SQL(
                "schema_name = %s and table_name = %s and id >= %s"
                " and (pk = any(%s::text[]::jsonb[]) or old_pk = any(%s::text[]::jsonb[]))"
            )
            batch = sorted(ks)
            for ch in _changes(conn, where, [schema, table, first[(schema, table)], batch, batch]):
                found[ch.id] = ch
                for k in (ch.pk, ch.old_pk):
                    if k is not None and k not in keys[ch.table]:
                        keys[ch.table].add(k)
                        nxt[ch.table].add(k)
        pending = nxt
    return sorted(found.values(), key=lambda c: c.id)


def load_meta(
    conn: Conn, tables: set[TableName]
) -> tuple[dict[TableName, TableMeta | None], list[ForeignKey]]:
    infos = {(t.schema, t.name): t for t in list_tables(conn)}
    metas: dict[TableName, TableMeta | None] = {}
    fks: list[ForeignKey] = []
    for name in tables:
        info = infos.get(name)
        if info is None or not info.pk_cols:
            metas[name] = None
            continue
        metas[name] = TableMeta(
            schema_name=info.schema,
            table_name=info.name,
            pk_cols=list(info.pk_cols),
            columns=[c.name for c in info.columns],
            generated_cols=[c.name for c in info.columns if c.generated],
            identity_always_cols=[c.name for c in info.columns if c.identity == "a"],
        )
        for fk in info.foreign_keys:
            parent = (fk["ref_schema"], fk["ref_table"])
            if parent in tables:
                fks.append(
                    ForeignKey(child=name, cols=fk["cols"], parent=parent, ref_cols=fk["ref_cols"])
                )
    return metas, fks


def read_rows(
    conn: Conn,
    metas: dict[TableName, TableMeta | None],
    keys_by_table: dict[TableName, set[str]],
    lock: bool,
) -> dict[TableName, dict[str, dict[str, Any]]]:
    """Current rows at the given keys, normalized through to_jsonb (SPEC 8.4).

    With lock=True the rows are read FOR UPDATE, table by table in name order and row by row in
    primary-key order: a deterministic order, so two concurrent undos can't deadlock each other.
    """
    out: dict[TableName, dict[str, dict[str, Any]]] = {}
    for name in sorted(keys_by_table):
        meta = metas.get(name)
        if meta is None:
            continue
        valid = sorted(
            k for k in keys_by_table[name] if set(planner.parse_json(k)) == set(meta.pk_cols)
        )
        if not valid:
            continue
        tbl = sql.Identifier(*name)
        pkc = sql.SQL(", ").join(sql.Identifier(c) for c in meta.pk_cols)
        query = sql.SQL(
            "select (select jsonb_object_agg(c, to_jsonb(t) -> c) from unnest(%s::text[]) c)::text"
            " as key, to_jsonb(t) as r"
            " from {tbl} t"
            " where ({pkc}) in (select {pkc} from jsonb_populate_recordset(null::{tbl}, %s::jsonb))"
            " order by {pkc} {lock}"
        ).format(tbl=tbl, pkc=pkc, lock=sql.SQL("for update of t" if lock else ""))
        # The keys are Postgres' own canonical jsonb text, so joining them makes a valid JSON
        # array; it's passed as a parameter, never spliced into SQL.
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, [meta.pk_cols, "[" + ",".join(valid) + "]"])
            out[name] = {r["key"]: r["r"] for r in cur.fetchall()}
    return out


# ---------------------------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------------------------


@dataclass
class Computed:
    selected: list[Change]
    plans: list[RowPlan]  # display order: decisions first, then apply order, NOOPs last
    metas: dict[TableName, TableMeta | None]
    fks: list[ForeignKey]
    hash: str
    steps: list[Step]  # every row's steps in apply order (for the SQL preview)


def normalize_captured(
    conn: Conn, metas: dict[TableName, TableMeta | None], lineages: list[planner.Lineage]
) -> None:
    """Re-render the captured rows the planner compares through Postgres:
    to_jsonb(jsonb_populate_record(NULL::t, captured)).

    Both sides of every comparison then come from to_jsonb in this session (SPEC 8.4), so
    equality follows Postgres types, not text: a timestamptz captured as "...-04:00" equals the
    same instant read back in UTC, whatever session settings the original writer had.
    """
    wanted: dict[TableName, set[int]] = defaultdict(set)
    for lin in lineages:
        wanted[lin.table] |= {c.id for c in lin.changes}
    normalized: dict[int, tuple[dict[str, Any] | None, dict[str, Any] | None]] = {}
    for name, ids in sorted(wanted.items()):
        if metas.get(name) is None:
            continue
        query = sql.SQL(
            "select c.id,"
            " case when c.old_row is null then null"
            "  else to_jsonb(jsonb_populate_record(null::{tbl}, c.old_row)) end as old_n,"
            " case when c.new_row is null then null"
            "  else to_jsonb(jsonb_populate_record(null::{tbl}, c.new_row)) end as new_n"
            " from backtrack.changes c where c.id = any(%s)"
        ).format(tbl=sql.Identifier(*name))
        try:
            with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                cur.execute(query, [sorted(ids)])
                for r in cur.fetchall():
                    normalized[r["id"]] = (r["old_n"], r["new_n"])
        except psycopg.Error:
            continue  # a column's type changed incompatibly: compare the raw JSON instead

    def merge(raw: dict[str, Any] | None, norm: dict[str, Any] | None) -> dict[str, Any] | None:
        # Keep the captured key set: populate_record adds NULLs for columns added since capture
        # and drops columns that no longer exist; drift warnings need the original keys.
        if raw is None or norm is None:
            return raw
        return {k: norm.get(k, v) if k in norm else v for k, v in raw.items()}

    def norm(c: Change) -> Change:
        if c.id not in normalized:
            return c
        old_n, new_n = normalized[c.id]
        return c.model_copy(
            update={"old_row": merge(c.old_row, old_n), "new_row": merge(c.new_row, new_n)}
        )

    for lin in lineages:
        lin.changes = [norm(c) for c in lin.changes]
        lin.selected = [norm(c) for c in lin.selected]


def compute(conn: Conn, selector: Selector, lock: bool = True) -> Computed:
    selected = resolve_selector(conn, selector)
    history = load_history(conn, selected)
    lineages = planner.build_lineages(selected, history)
    tables = {lin.table for lin in lineages}
    metas, fks = load_meta(conn, tables)
    normalize_captured(conn, metas, lineages)
    keys_by_table: dict[TableName, set[str]] = defaultdict(set)
    for lin in lineages:
        keys_by_table[lin.table] |= lin.keys
    rows = read_rows(conn, metas, keys_by_table, lock)
    plans = []
    for lin in lineages:
        on_table = rows.get(lin.table, {})
        plans.append(
            planner.plan_row(lin, {k: on_table.get(k) for k in lin.keys}, metas[lin.table])
        )
    # Display order: rows that need a decision (conflict, unsupported) first, so they are on the
    # first page of a paginated preview; then the order apply would run them (by each row's
    # first statement); NOOPs last. Display order never drives execution: apply re-derives the
    # order with order_actions over the rows it actually applies.
    steps = planner.order_actions([st for p in plans for st in p.steps], fks)
    position: dict[str, int] = {}
    for i, st in enumerate(steps):
        position.setdefault(st.row_id, i)
        meta = metas[(st.schema_name, st.table_name)]
        if meta is not None:
            st.sql = render_statement(conn, st, meta)
    for p in plans:
        p.sql = "\n".join(st.sql for st in p.steps if st.sql) or None
    rank = {"conflict": 0, "unsupported": 0, "ok": 1}
    ordered = sorted(plans, key=lambda p: (rank[p.status], position.get(p.row_id, len(steps))))
    return Computed(
        selected, ordered, metas, fks, planner.preview_hash(plans, len(selected)), steps
    )


# ---------------------------------------------------------------------------------------------
# SQL generation (SPEC 8.6)
# ---------------------------------------------------------------------------------------------


def build_statement(
    plan: Step, meta: TableMeta, *, display: bool = False
) -> tuple[sql.Composed, list[Any]]:
    """The statement for one row action, plus its parameters.

    With display=True the target JSON is inlined as a literal, for the human-readable preview
    only; executed statements read the captured row by change id instead.
    """
    tbl = sql.Identifier(plan.schema_name, plan.table_name)
    pkc = sql.SQL(", ").join(sql.Identifier(c) for c in meta.pk_cols)
    params: list[Any] = []
    if display:
        src: sql.Composable = sql.SQL("{}::jsonb").format(
            sql.Literal(planner.dumps_exact(plan.target))
        )
    else:
        src = sql.SQL("(select old_row from backtrack.changes where id = %s)")
    target_cols = set(plan.target or {})
    if plan.action == "INSERT":
        cols = sql.SQL(", ").join(
            sql.Identifier(c)
            for c in meta.columns
            if c not in meta.generated_cols and c in target_cols
        )
        # OVERRIDING SYSTEM VALUE restores identity columns with their original values (sequences
        # are not rewound; new ids continue). Generated columns are recomputed by Postgres.
        query = sql.SQL(
            "insert into {tbl} ({cols}) overriding system value"
            " select {cols} from jsonb_populate_record(null::{tbl}, {src})"
        ).format(tbl=tbl, cols=cols, src=src)
        if not display:
            params = [plan.source_change_id]
    elif plan.action == "UPDATE":
        cols = sql.SQL(", ").join(sql.Identifier(c) for c in plan.update_cols)
        key: sql.Composable = (
            sql.SQL("{}::jsonb").format(sql.Literal(plan.current_key))
            if display
            else sql.SQL("%s::jsonb")
        )
        query = sql.SQL(
            "update {tbl} set ({cols}) = (select {cols} from jsonb_populate_record(null::{tbl}, {src}))"
            " where ({pkc}) = (select {pkc} from jsonb_populate_record(null::{tbl}, {key}))"
        ).format(tbl=tbl, cols=cols, src=src, pkc=pkc, key=key)
        if not display:
            params = [plan.source_change_id, plan.current_key]
    elif plan.action == "DELETE":
        key = (
            sql.SQL("{}::jsonb").format(sql.Literal(plan.current_key))
            if display
            else sql.SQL("%s::jsonb")
        )
        query = sql.SQL(
            "delete from {tbl} where ({pkc}) = (select {pkc} from jsonb_populate_record(null::{tbl}, {key}))"
        ).format(tbl=tbl, pkc=pkc, key=key)
        if not display:
            params = [plan.current_key]
    else:
        raise ValueError(f"no statement for action {plan.action}")
    return query, params


def render_statement(conn: Conn, plan: Step, meta: TableMeta) -> str:
    query, _ = build_statement(plan, meta, display=True)
    return query.as_string(conn)


# ---------------------------------------------------------------------------------------------
# Executing
# ---------------------------------------------------------------------------------------------


def _set_context(conn: Conn, session_id: str) -> None:
    conn.execute(
        "select set_config('backtrack.actor', %s, true),"
        " set_config('backtrack.actor_kind', 'backtrack', true),"
        " set_config('backtrack.session', %s, true)",
        [UNDO_ACTOR, session_id],
    )
    normalize_session(conn)
    # Deferrable FKs are then checked once, after every row action, so their order can't matter.
    conn.execute("set constraints all deferred")


def _execute(conn: Conn, ordered: list[Step], metas: dict[TableName, TableMeta | None]) -> None:
    for p in ordered:
        meta = metas[(p.schema_name, p.table_name)]
        assert meta is not None
        query, params = build_statement(p, meta)
        try:
            cur = conn.execute(query, params)
        except psycopg.errors.IntegrityError as e:
            raise UndoAborted(
                "constraint_violation",
                f"Undo aborted, nothing was changed: {e.diag.message_primary}",
                {
                    "row_id": p.row_id,
                    "action": p.action,
                    "constraint": e.diag.constraint_name,
                    "table": e.diag.table_name,
                    "detail": e.diag.message_detail,
                    "sqlstate": e.sqlstate,
                },
            ) from e
        except psycopg.Error as e:
            raise UndoAborted(
                "database_error",
                f"Undo aborted, nothing was changed: {e.diag.message_primary or e}",
                {"row_id": p.row_id, "action": p.action, "sqlstate": e.sqlstate},
            ) from e
        if cur.rowcount != 1:
            raise UndoAborted(
                "row_mismatch",
                f"Undo aborted, nothing was changed: {p.action} on {p.row_id} affected {cur.rowcount} rows",
                {"row_id": p.row_id, "action": p.action, "rowcount": cur.rowcount},
            )
    try:
        conn.execute("set constraints all immediate")  # surface deferred FK violations here
    except psycopg.errors.IntegrityError as e:
        raise UndoAborted(
            "constraint_violation",
            f"Undo aborted, nothing was changed: {e.diag.message_primary}",
            {
                "constraint": e.diag.constraint_name,
                "table": e.diag.table_name,
                "detail": e.diag.message_detail,
                "sqlstate": e.sqlstate,
            },
        ) from e


def _side_effects(conn: Conn, session_id: str, ordered: list[Step]) -> list[dict[str, Any]]:
    """Captured changes in this undo that no planned action accounts for (e.g. cascades)."""
    expected: Counter[tuple[str, str, str | None]] = Counter()
    for p in ordered:
        key = p.current_key if p.action == "DELETE" else p.target_key
        expected[(p.schema_name, p.table_name, key)] += 1
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "select id, schema_name, table_name, op, pk::text as pk from backtrack.changes"
            " where session_id = %s order by id",
            [session_id],
        )
        captured = cur.fetchall()
    extra = []
    for r in captured:
        k = (r["schema_name"], r["table_name"], r["pk"])
        if expected[k] > 0:
            expected[k] -= 1
        else:
            extra.append(
                {
                    "table": f"{r['schema_name']}.{r['table_name']}",
                    "pk": planner.parse_json(r["pk"]),
                    "op": r["op"],
                }
            )
    return extra


def _side_effect_error(effects: list[dict[str, Any]]) -> UndoAborted:
    return UndoAborted(
        "side_effects",
        f"Undo aborted, nothing was changed: it would also change {len(effects)} row(s) it didn't"
        " plan to touch (e.g. ON DELETE CASCADE into rows other actors created).",
        {"side_effects": effects[:50], "count": len(effects)},
    )


def _choose(
    plans: list[RowPlan], resolutions: dict[str, str]
) -> tuple[list[RowPlan], list[SkippedRow], list[str]]:
    apply_rows: list[RowPlan] = []
    skipped: list[SkippedRow] = []
    forced: list[str] = []
    for p in plans:
        res = resolutions.get(p.row_id)
        if p.action == "NOOP":
            continue
        if p.status == "unsupported":
            skipped.append(
                SkippedRow(row_id=p.row_id, reason=f"unsupported: {p.unsupported_reason}")
            )
        elif p.status == "conflict":
            if res == "force":
                apply_rows.append(p)
                forced.append(p.row_id)
            else:
                assert p.conflict is not None
                skipped.append(SkippedRow(row_id=p.row_id, reason=f"conflict: {p.conflict.kind}"))
        elif res == "skip":
            skipped.append(SkippedRow(row_id=p.row_id, reason="skipped by request"))
        else:
            apply_rows.append(p)
    return apply_rows, skipped, forced


def preview(
    conn: Conn,
    selector: Selector,
    offset: int = 0,
    limit: int | None = None,
    dry_run: bool = True,
) -> UndoPreview:
    """Plan the undo and (by default) dry-run it with default resolutions, then roll back."""
    result: UndoPreview | None = None
    with conn.transaction():
        _set_context(conn, f"undo-preview:{uuid.uuid4()}")
        comp = compute(conn, selector, lock=True)
        check = _dry_run(conn, comp) if dry_run else None
        rows = comp.plans[offset : offset + limit if limit is not None else None]
        warnings = sorted({w for p in comp.plans for w in p.warnings})
        if not comp.selected:
            warnings.insert(0, "No captured changes match this selector.")
        ddl = _ddl_warning(conn, selector)
        if ddl:
            warnings.append(ddl)
        result = UndoPreview(
            selector=selector,
            change_count=len(comp.selected),
            counts=planner.count(comp.plans),
            rows=rows,
            offset=offset,
            limit=limit,
            sql_preview=[st.sql for st in comp.steps if st.sql],
            preview_hash=comp.hash,
            warnings=warnings,
            apply_check=check,
        )
        raise psycopg.Rollback()  # a preview never changes anything
    assert result is not None
    return result


def _dry_run(conn: Conn, comp: Computed) -> ApplyCheck:
    session = f"undo-dry-run:{uuid.uuid4()}"
    try:
        with conn.transaction():  # savepoint
            conn.execute("select set_config('backtrack.session', %s, true)", [session])
            apply_rows, _, _ = _choose(comp.plans, {})
            ordered = planner.order_actions([st for p in apply_rows for st in p.steps], comp.fks)
            _execute(conn, ordered, comp.metas)
            if effects := _side_effects(conn, session, ordered):
                raise _side_effect_error(effects)
            raise psycopg.Rollback()
    except UndoAborted as e:
        return ApplyCheck(ok=False, code=e.code, message=e.message, details=e.details)
    return ApplyCheck(ok=True)


def apply(conn: Conn, request: ApplyRequest, created_by: str = UNDO_ACTOR) -> UndoResult:
    """Apply an undo in ONE transaction (SPEC 8.7): lock, re-plan, check the hash, execute in
    FK-safe order, verify no unplanned side effects, record the undo, commit."""
    undo_id = uuid.uuid4()
    session = f"undo:{undo_id}"
    try:
        with conn.transaction():
            _set_context(conn, session)
            # First pass finds the rows and locks them; the second re-plans under the locks, so a
            # change committed between our read and the lock is seen (and fails the hash check).
            compute(conn, request.selector, lock=True)
            comp = compute(conn, request.selector, lock=True)
            if comp.hash != request.preview_hash:
                raise StalePreview(
                    "stale_preview",
                    "Data changed since preview, refresh the preview and try again.",
                    {"expected": request.preview_hash, "actual": comp.hash},
                )
            row_ids = {p.row_id for p in comp.plans}
            if unknown := sorted(set(request.resolutions) - row_ids):
                raise UndoError(
                    "unknown_rows",
                    "Resolutions name rows that aren't in this undo.",
                    {"row_ids": unknown},
                )
            apply_rows, skipped, forced = _choose(comp.plans, dict(request.resolutions))
            ordered = planner.order_actions([st for p in apply_rows for st in p.steps], comp.fks)
            _execute(conn, ordered, comp.metas)
            effects = _side_effects(conn, session, ordered)
            if effects and not request.allow_side_effects:
                raise _side_effect_error(effects)
            counts = planner.count(comp.plans)
            summary = {
                "counts": counts.model_dump(),
                "applied": len(apply_rows),
                "statements": len(ordered),
                "applied_actions": dict(Counter(p.action for p in ordered)),
                "skipped": [s.model_dump() for s in skipped],
                "forced": forced,
                "side_effects": effects,
                "change_count": len(comp.selected),
                "session_id": session,
            }
            conn.execute(
                "insert into backtrack.undos (id, selector, resolutions, created_by, status, summary)"
                " values (%s, %s, %s, %s, 'applied', %s)",
                [
                    undo_id,
                    _jsonb(request.selector.model_dump(exclude_none=True)),
                    _jsonb(dict(request.resolutions)),
                    created_by,
                    _jsonb(summary),
                ],
            )
    except UndoAborted as e:
        _record_failure(conn, undo_id, request, created_by, e)
        raise
    return UndoResult(
        undo_id=str(undo_id),
        session_id=session,
        status="applied",
        counts=counts,
        applied=len(apply_rows),
        skipped=skipped,
        forced=forced,
        side_effects=effects,
    )


def _record_failure(
    conn: Conn, undo_id: uuid.UUID, request: ApplyRequest, created_by: str, err: UndoAborted
) -> None:
    try:
        with conn.transaction():
            conn.execute(
                "insert into backtrack.undos (id, selector, resolutions, created_by, status, summary)"
                " values (%s, %s, %s, %s, 'failed', %s)",
                [
                    undo_id,
                    _jsonb(request.selector.model_dump(exclude_none=True)),
                    _jsonb(dict(request.resolutions)),
                    created_by,
                    _jsonb(
                        {
                            "error": {
                                "code": err.code,
                                "message": err.message,
                                "details": err.details,
                            }
                        }
                    ),
                ],
            )
    except psycopg.Error:
        pass  # recording the failure is best effort; the undo itself already rolled back
