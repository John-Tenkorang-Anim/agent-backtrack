"""Pure undo planning: row lineages, per-row net plans, conflicts, hashing and ordering.

Nothing here touches the database, so it can be property-tested directly. backtrack.undo.apply
feeds it captured changes, the current rows and table metadata, and executes the result.
"""

from __future__ import annotations

import hashlib
import heapq
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from backtrack.undo.models import (
    Action,
    Change,
    ConflictInfo,
    ConflictKind,
    Counts,
    ForeignKey,
    RowAction,
    RowPlan,
    Step,
    TableMeta,
)

TableName = tuple[str, str]


def parse_json(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def dumps_exact(value: Any) -> str:
    """JSON text with Decimals written as exact numbers (json.dumps can't do that).

    Also renders the other values rows contain: datetimes as ISO 8601, UUIDs and intervals as
    strings, bytes as Postgres-style hex.
    """
    if isinstance(value, Decimal):
        if value.is_finite():
            return str(value)
        return json.dumps(str(value))
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(f"{json.dumps(str(k))}: {dumps_exact(v)}" for k, v in value.items())
            + "}"
        )
    if isinstance(value, list | tuple | set | frozenset):
        return "[" + ", ".join(dumps_exact(v) for v in value) + "]"
    if isinstance(value, datetime | date | time):
        return json.dumps(value.isoformat())
    if isinstance(value, bytes | bytearray | memoryview):
        return json.dumps("\\x" + bytes(value).hex())  # Postgres bytea hex format
    if isinstance(value, UUID | timedelta):
        return json.dumps(str(value))
    if isinstance(value, BaseModel):
        return dumps_exact(value.model_dump())
    return json.dumps(value)


def canon(value: Any) -> Any:
    """A hashable, type-tagged form of a JSON value for equality checks.

    Plain Python equality would say True == 1 and treat {"a": true} and {"a": 1} in a jsonb
    column as equal. Numbers compare by value (jsonb treats 1.0 and 1 as equal, and so do we).
    """
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | Decimal):
        d = Decimal(value)
        return ("num", d.normalize() if d.is_finite() else str(d))
    if isinstance(value, float):
        return ("num", Decimal(repr(value)).normalize())
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, list | tuple):
        return ("list", tuple(canon(v) for v in value))
    if isinstance(value, dict):
        return ("obj", tuple(sorted((str(k), canon(v)) for k, v in value.items())))
    return ("other", repr(value))


# ---------------------------------------------------------------------------------------------
# Row lineages (SPEC 8.2)
# ---------------------------------------------------------------------------------------------


@dataclass
class Lineage:
    table: TableName
    keys: set[str]
    changes: list[Change]  # every change on these keys with id >= the first selected one
    selected: list[Change]  # the selected changes on this lineage, in id order

    @property
    def first(self) -> Change:
        return self.selected[0]

    @property
    def last(self) -> Change:
        return self.selected[-1]


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:  # path compression
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)  # deterministic roots


def build_lineages(selected: Sequence[Change], history: Iterable[Change]) -> list[Lineage]:
    """Group the selected changes into row lineages.

    A lineage is the set of keys one row has had: keys are linked when an UPDATE changed the
    primary key (old_pk -> pk). Only PK changes at or after the first selected change on a table
    link keys; older renames are history before the undo window and don't matter. `history` must
    contain every change on the selected rows' keys from that point on (selected ones included).
    """
    by_id: dict[int, Change] = {c.id: c for c in history}
    for c in selected:
        by_id[c.id] = c
    first_on_table: dict[TableName, int] = {}
    for c in selected:
        first_on_table[c.table] = min(first_on_table.get(c.table, c.id), c.id)

    uf = _UnionFind()
    relevant = sorted(
        (
            c
            for c in by_id.values()
            if c.table in first_on_table and c.id >= first_on_table[c.table]
        ),
        key=lambda c: c.id,
    )
    for c in relevant:
        uf.find((c.table, c.pk))
        if c.old_pk is not None:
            uf.union((c.table, c.old_pk), (c.table, c.pk))

    members: dict[Any, set[str]] = defaultdict(set)
    for node in list(uf.parent):
        members[uf.find(node)].add(node[1])
    groups: dict[Any, list[Change]] = defaultdict(list)
    for c in sorted(selected, key=lambda c: c.id):
        groups[uf.find((c.table, c.pk))].append(c)

    lineages = []
    for root, sel in groups.items():
        table, keys = root[0], members[root]
        first_id = sel[0].id
        changes = [
            c
            for c in relevant
            if c.table == table
            and c.id >= first_id
            and (c.pk in keys or (c.old_pk is not None and c.old_pk in keys))
        ]
        lineages.append(Lineage(table=table, keys=keys, changes=changes, selected=sel))
    lineages.sort(key=lambda lin: lin.last.id)
    return lineages


def is_single_row(lineage: Lineage) -> bool:
    """Does the lineage describe one physical row over the undo window?

    Replays which keys hold a live row. The SPEC 8.3 net plan (one statement from the row's
    current key to its target) is exact when at most one key is live at a time, even across
    several PK changes. It is not when a key is reused while the row lives elsewhere, e.g.
    "rename (3,a) -> (1,b), then insert a new (3,a)": two rows share the lineage, and the plan
    is computed key slot by key slot instead (see plan_row).
    """
    first = lineage.first
    live: set[str] = set() if first.op == "INSERT" else {first.key_before}
    for c in lineage.changes:
        if c.op == "INSERT":
            if c.pk in live:
                return False  # history can't explain this (an uncaptured write); be conservative
            live.add(c.pk)
        else:
            if c.key_before not in live:
                return False
            live.discard(c.key_before)
            if c.op == "UPDATE":
                live.add(c.pk)
        if len(live) > 1:
            return False
    return True


def before_at(c: Change, key: str) -> dict[str, Any] | None:
    """The row at `key` just before change `c` (None: no row there)."""
    return c.old_row if c.key_before == key else None


def after_at(c: Change, key: str) -> dict[str, Any] | None:
    """The row at `key` just after change `c` (None: no row there)."""
    return c.new_row if c.pk == key else None


# ---------------------------------------------------------------------------------------------
# Per-row net plan + conflicts (SPEC 8.3, 8.4)
# ---------------------------------------------------------------------------------------------


def comparable(row: Mapping[str, Any], meta: TableMeta) -> dict[str, Any]:
    """Columns that take part in comparisons: current, non-generated columns."""
    allowed = set(meta.columns) - set(meta.generated_cols)
    return {k: v for k, v in row.items() if k in allowed}


def diff_cols(a: Mapping[str, Any], b: Mapping[str, Any], meta: TableMeta) -> list[str]:
    """Columns (present in both rows, non-generated, still in the table) whose values differ."""
    ca, cb = comparable(a, meta), comparable(b, meta)
    return sorted(k for k in ca.keys() & cb.keys() if canon(ca[k]) != canon(cb[k]))


def schema_drift(row: Mapping[str, Any] | None, meta: TableMeta) -> list[str]:
    if row is None:
        return []
    captured = set(row) - set(meta.generated_cols)
    now = set(meta.columns) - set(meta.generated_cols)
    out = []
    if gone := sorted(captured - now):
        out.append(f"schema drift: captured columns no longer in the table: {', '.join(gone)}")
    if added := sorted(now - captured):
        out.append(
            f"schema drift: columns added since capture (left as they are): {', '.join(added)}"
        )
    return out


def _conflict_from(change: Change, kind: ConflictKind, message: str) -> ConflictInfo:
    return ConflictInfo(
        kind=kind,
        message=message,
        change_id=change.id,
        txid=change.txid,
        actor=change.actor,
        actor_kind=change.actor_kind,
        session_id=change.session_id,
        changed_at=change.changed_at,
        changed_cols=change.changed_cols,
    )


def plan_row(
    lineage: Lineage,
    current_rows: Mapping[str, dict[str, Any] | None],
    meta: TableMeta | None,
) -> RowPlan:
    """Net plan for one lineage, given the actual rows now at each of its keys."""
    first, last = lineage.first, lineage.last
    head = lineage.changes[-1]  # the newest change on the lineage, selected or not
    schema, table = lineage.table
    target = first.old_row if first.op != "INSERT" else None
    target_key = first.key_before if target is not None else None
    expected = last.new_row if last.op != "DELETE" else None
    current_key = head.pk
    current = current_rows.get(current_key)
    row_id = f"{schema}.{table}:{last.pk}"

    plan = RowPlan(
        row_id=row_id,
        schema_name=schema,
        table_name=table,
        pk=parse_json(current_key),
        keys=sorted(lineage.keys),
        target_key=target_key,
        current_key=current_key,
        action="NOOP",
        status="ok",
        expected=expected,
        current=current,
        target=target,
        first_change_id=first.id,
        last_change_id=last.id,
        max_change_id=head.id,
        change_ids=[c.id for c in lineage.selected],
    )

    if meta is None:
        plan.status, plan.unsupported_reason = "unsupported", "the table no longer exists"
        return plan
    if set(parse_json(current_key)) != set(meta.pk_cols):
        plan.status = "unsupported"
        plan.unsupported_reason = (
            "the table's primary key changed since these changes were captured"
        )
        return plan

    plan.warnings = sorted(set(schema_drift(target, meta) + schema_drift(expected, meta)))
    plan.multi_row = not is_single_row(lineage)
    if plan.multi_row:
        plan.steps = _slot_steps(lineage, current_rows, meta, row_id)
    else:
        action, cols = _action(target, current, meta)
        if action != "NOOP":
            plan.steps = [
                Step(
                    schema_name=schema,
                    table_name=table,
                    row_id=row_id,
                    action=action,
                    current_key=current_key if action in ("UPDATE", "DELETE") else None,
                    target_key=target_key if action in ("INSERT", "UPDATE") else None,
                    update_cols=cols,
                    source_change_id=first.id if action in ("INSERT", "UPDATE") else None,
                    target=target,
                    current=current,
                    last_change_id=last.id,
                )
            ]
    plan.action = _summary_action(plan.steps)
    plan.update_cols = sorted({c for st in plan.steps for c in st.update_cols})
    if set(plan.update_cols) & set(meta.identity_always_cols):
        plan.status = "unsupported"
        plan.unsupported_reason = "restoring would change a GENERATED ALWAYS identity column"
        return plan

    # Conflict checks, in order; the first match wins (SPEC 8.4).
    selected_ids = {c.id for c in lineage.selected}
    others = [c for c in lineage.changes if c.id not in selected_ids]
    later = [c for c in others if c.id > last.id]
    interleaved = [c for c in others if first.id < c.id < last.id]
    if later:
        c = later[-1]
        plan.status = "conflict"
        plan.conflict = _conflict_from(
            c,
            "later_change",
            f"{c.actor} ({c.actor_kind}) changed this row after the selected changes",
        )
    elif interleaved:
        c = interleaved[-1]
        plan.status = "conflict"
        plan.conflict = _conflict_from(
            c,
            "interleaved_change",
            f"{c.actor} ({c.actor_kind}) changed this row between the selected changes",
        )
    else:
        drift = (
            _slot_drift(lineage, current_rows, meta)
            if plan.multi_row
            else _drift(expected, current, target_key, current_key, current_rows, meta)
        )
        if drift:
            plan.status = "conflict"
            plan.conflict = ConflictInfo(kind="drift", message=drift)
    return plan


def _summary_action(steps: Sequence[Step]) -> RowAction:
    if not steps:
        return "NOOP"
    if len(steps) == 1:
        return steps[0].action
    return "MULTI"


def _slot_steps(
    lineage: Lineage,
    current_rows: Mapping[str, dict[str, Any] | None],
    meta: TableMeta,
    row_id: str,
) -> list[Step]:
    """Restore each key slot of a multi-row lineage to its state at the start of the window.

    A slot's target is the row at that key just before the first change in the window that
    touched the key; its current state is the actual row there now. In-place UPDATEs never
    move a row between slots here, so every statement acts on exactly one key.
    """
    schema, table = lineage.table
    steps = []
    for key in sorted(lineage.keys):
        touching = [c for c in lineage.changes if c.pk == key or c.old_pk == key]
        if not touching:
            continue
        target = before_at(touching[0], key)
        current = current_rows.get(key)
        action, cols = _action(target, current, meta)
        if action == "NOOP":
            continue
        steps.append(
            Step(
                schema_name=schema,
                table_name=table,
                row_id=row_id,
                action=action,
                current_key=key if action in ("UPDATE", "DELETE") else None,
                target_key=key if action in ("INSERT", "UPDATE") else None,
                update_cols=cols,
                source_change_id=touching[0].id if action in ("INSERT", "UPDATE") else None,
                target=target,
                current=current,
                last_change_id=touching[-1].id,
            )
        )
    return steps


def _slot_drift(
    lineage: Lineage, current_rows: Mapping[str, dict[str, Any] | None], meta: TableMeta
) -> str | None:
    for key in sorted(lineage.keys):
        touching = [c for c in lineage.changes if c.pk == key or c.old_pk == key]
        if not touching:
            continue
        expected, current = after_at(touching[-1], key), current_rows.get(key)
        if expected is None and current is not None:
            return f"a row exists at {key} but history says there is none (an uncaptured write?)"
        if expected is not None and current is None:
            return f"the row at {key} is missing but history says it exists (an uncaptured write?)"
        if (
            expected is not None
            and current is not None
            and (cols := diff_cols(expected, current, meta))
        ):
            return f"the row at {key} doesn't match history in: {', '.join(cols)} (an uncaptured write?)"
    return None


def _action(
    target: Mapping[str, Any] | None, current: Mapping[str, Any] | None, meta: TableMeta
) -> tuple[Action, list[str]]:
    # Computed against the *actual* current row. For an `ok` row that equals the expected state,
    # so this is exactly SPEC 8.3; for a forced conflict it's what "apply the target" means.
    if target is None:
        return ("DELETE" if current is not None else "NOOP"), []
    if current is None:
        return "INSERT", []
    cols = diff_cols(target, current, meta)
    return ("UPDATE" if cols else "NOOP"), cols


def _drift(
    expected: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
    target_key: str | None,
    current_key: str,
    current_rows: Mapping[str, dict[str, Any] | None],
    meta: TableMeta,
) -> str | None:
    if expected is None and current is not None:
        return "the row exists but history says it was deleted (an uncaptured write?)"
    if expected is not None and current is None:
        return "the row is missing but history says it exists (an uncaptured write?)"
    if expected is not None and current is not None:
        cols = diff_cols(expected, current, meta)
        if cols:
            return f"the current row doesn't match history in: {', '.join(cols)} (an uncaptured write?)"
    if (
        target_key is not None
        and target_key != current_key
        and current_rows.get(target_key) is not None
    ):
        return f"another row already uses the key this row must return to ({target_key})"
    return None


# ---------------------------------------------------------------------------------------------
# Counting, hashing and ordering (SPEC 8.5, 8.7)
# ---------------------------------------------------------------------------------------------


def count(plans: Sequence[RowPlan]) -> Counts:
    """Rows by status, and statements by action (a multi-row lineage can need several)."""
    c = Counts(rows=len(plans))
    for p in plans:
        setattr(c, p.status, getattr(c, p.status) + 1)
        if not p.steps:
            c.noop += 1
        for st in p.steps:
            setattr(c, st.action.lower(), getattr(c, st.action.lower()) + 1)
    return c


def preview_hash(plans: Sequence[RowPlan], change_count: int) -> str:
    """Hash of the sorted row keys + newest change id per row (SPEC 8.7).

    Status, conflict kind and actions are included too, so a write that history can't see
    (drift) between preview and apply also invalidates the preview.
    """
    items = sorted(
        (
            p.row_id,
            p.max_change_id,
            p.status,
            p.conflict.kind if p.conflict else "",
            ",".join(f"{st.action}:{st.current_key}>{st.target_key}" for st in p.steps),
        )
        for p in plans
    )
    payload = json.dumps([change_count, items], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _ref(row: Mapping[str, Any] | None, cols: Sequence[str]) -> tuple[Any, ...] | None:
    if row is None or any(row.get(c) is None for c in cols):
        return None
    return tuple(canon(row[c]) for c in cols)


@dataclass(order=True)
class _Item:
    sort_key: tuple[int, str]
    index: int = field(compare=False)


def order_actions(plans: Sequence[Step], fks: Sequence[ForeignKey]) -> list[Step]:
    """Order row statements so foreign keys stay satisfied.

    The base order is descending last_change_id (SPEC 8.5): reversing history also handles
    unique-key reuse, e.g. "delete row 5 (email x), insert row 6 (email x)" is undone by deleting
    6 before re-inserting 5. But reversed ids alone are not FK-safe: for an ON DELETE CASCADE,
    Postgres captures the parent's DELETE *before* the cascaded children's, so reversing would
    re-insert children before their parent. We add explicit dependency edges and run a
    topological sort that falls back to the base order:

    * a row action that makes a parent key exist runs before child actions that start
      referencing that key;
    * child actions that stop referencing a parent key run before the action that removes it.

    Cycles (e.g. self-references) are broken in base order; if that still violates an FK, apply
    aborts atomically with the constraint name.
    """
    n = len(plans)
    succ: dict[int, set[int]] = defaultdict(set)
    indeg = [0] * n

    def edge(a: int, b: int) -> None:
        if a != b and b not in succ[a]:
            succ[a].add(b)
            indeg[b] += 1

    by_table: dict[TableName, list[int]] = defaultdict(list)
    for i, p in enumerate(plans):
        by_table[(p.schema_name, p.table_name)].append(i)

    for fk in fks:
        parents, children = by_table.get(fk.parent, []), by_table.get(fk.child, [])
        if not parents or not children:
            continue
        provides: dict[Any, list[int]] = defaultdict(list)
        removes: dict[Any, list[int]] = defaultdict(list)
        for i in parents:
            t, c = _ref(plans[i].target, fk.ref_cols), _ref(plans[i].current, fk.ref_cols)
            if t is not None and t != c:
                provides[t].append(i)
            if c is not None and c != t:
                removes[c].append(i)
        for j in children:
            t, c = _ref(plans[j].target, fk.cols), _ref(plans[j].current, fk.cols)
            if t is not None and t != c:
                for i in provides.get(t, []):
                    edge(i, j)
            if c is not None and c != t:
                for i in removes.get(c, []):
                    edge(j, i)

    def item(i: int) -> _Item:
        return _Item((-plans[i].last_change_id, plans[i].row_id), i)

    heap = [item(i) for i in range(n) if indeg[i] == 0]
    heapq.heapify(heap)
    done = [False] * n
    out: list[Step] = []
    while len(out) < n:
        if not heap:  # cycle: release the remaining node that comes first in base order
            i = min(item(i) for i in range(n) if not done[i]).index
            indeg[i] = 0
            heapq.heappush(heap, item(i))
        i = heapq.heappop(heap).index
        if done[i]:
            continue
        done[i] = True
        out.append(plans[i])
        for j in succ[i]:
            indeg[j] -= 1
            if indeg[j] == 0 and not done[j]:
                heapq.heappush(heap, item(j))
    return out
