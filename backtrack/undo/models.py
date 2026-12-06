"""Pydantic models for undo selectors, plans, previews and results (SPEC Section 8)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Op = Literal["INSERT", "UPDATE", "DELETE"]
Action = Literal["INSERT", "UPDATE", "DELETE", "NOOP"]
RowAction = Literal["INSERT", "UPDATE", "DELETE", "NOOP", "MULTI"]  # MULTI: several key slots
Status = Literal["ok", "conflict", "unsupported"]
ConflictKind = Literal["later_change", "interleaved_change", "drift"]
Resolution = Literal["skip", "force"]


class Selector(BaseModel):
    """What to undo. Exactly one field must be set."""

    txids: list[int] | None = None
    session_id: str | None = None
    change_ids: list[int] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Selector:
        chosen = [v for v in (self.txids, self.session_id, self.change_ids) if v is not None]
        if len(chosen) != 1:
            raise ValueError("exactly one of txids, session_id, change_ids must be set")
        if self.txids is not None and not self.txids:
            raise ValueError("txids must not be empty")
        if self.change_ids is not None and not self.change_ids:
            raise ValueError("change_ids must not be empty")
        if self.session_id is not None and not self.session_id.strip():
            raise ValueError("session_id must not be empty")
        return self


class Change(BaseModel):
    """One captured change, as the planner sees it.

    `pk` / `old_pk` are Postgres' canonical jsonb text (``pk::text``): jsonb normalizes key order
    and spacing, so equal keys always have equal text, and the text can be sent back as a
    parameter without a lossy Python round trip.
    """

    id: int
    txid: int
    actor: str
    actor_kind: str
    session_id: str | None
    changed_at: datetime
    schema_name: str
    table_name: str
    op: Op
    pk: str
    old_pk: str | None = None
    old_row: dict[str, Any] | None = None
    new_row: dict[str, Any] | None = None
    changed_cols: list[str] | None = None

    @property
    def table(self) -> tuple[str, str]:
        return (self.schema_name, self.table_name)

    @property
    def key_before(self) -> str:
        """Row key before this change (the old PK for a PK-changing UPDATE)."""
        return self.old_pk or self.pk


class TableMeta(BaseModel):
    """What the planner needs to know about a table (pure data, no connection)."""

    schema_name: str
    table_name: str
    pk_cols: list[str]
    columns: list[str]
    generated_cols: list[str] = Field(default_factory=list)
    identity_always_cols: list[str] = Field(default_factory=list)


class ForeignKey(BaseModel):
    child: tuple[str, str]
    cols: list[str]
    parent: tuple[str, str]
    ref_cols: list[str]


class ConflictInfo(BaseModel):
    kind: ConflictKind
    message: str
    change_id: int | None = None
    txid: int | None = None
    actor: str | None = None
    actor_kind: str | None = None
    session_id: str | None = None
    changed_at: datetime | None = None
    changed_cols: list[str] | None = None


class Step(BaseModel):
    """One statement of a row plan. A lineage that is a single physical row has at most one
    step; one whose keys were reused by several rows gets one step per key slot."""

    schema_name: str
    table_name: str
    row_id: str
    action: Action
    current_key: str | None  # the row the statement reads/changes (UPDATE, DELETE)
    target_key: str | None  # the key the row has afterwards (INSERT, UPDATE)
    update_cols: list[str] = Field(default_factory=list)
    source_change_id: int | None = None  # change whose old_row is the target state
    target: dict[str, Any] | None = None
    current: dict[str, Any] | None = None
    last_change_id: int  # base ordering key (SPEC 8.5)
    sql: str | None = None


class RowPlan(BaseModel):
    """The net plan for one row lineage touched by the selected changes."""

    row_id: (
        str  # "<schema>.<table>:<pk json>", keyed on the row's key after the last selected change
    )
    schema_name: str
    table_name: str
    pk: dict[str, Any]
    keys: list[str]  # every key in the lineage (more than one if a PK changed)
    target_key: str | None  # where the row should be after undo (None: it should not exist)
    current_key: str  # where history says the row is now
    action: RowAction  # what applying will do, computed from the actual current row
    status: Status
    conflict: ConflictInfo | None = None
    unsupported_reason: str | None = None
    expected: dict[str, Any] | None = None  # state right after the last selected change
    current: dict[str, Any] | None = None  # actual row now (read FOR UPDATE)
    target: dict[str, Any] | None = None  # state right before the first selected change
    update_cols: list[str] = Field(default_factory=list)
    first_change_id: int
    last_change_id: int
    max_change_id: int  # newest change on the lineage (part of preview_hash)
    change_ids: list[int]
    warnings: list[str] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)  # what applying runs (NOOP steps omitted)
    multi_row: bool = False  # keys reused by several rows: restored key slot by key slot
    sql: str | None = None  # human-readable rendering; never executed


class Counts(BaseModel):
    rows: int = 0
    insert: int = 0
    update: int = 0
    delete: int = 0
    noop: int = 0
    ok: int = 0
    conflict: int = 0
    unsupported: int = 0


class ApplyCheck(BaseModel):
    """Result of the dry run done during preview (default resolutions, rolled back)."""

    ok: bool
    code: str | None = None
    message: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class UndoPreview(BaseModel):
    selector: Selector
    change_count: int
    counts: Counts
    rows: list[RowPlan]
    offset: int = 0
    limit: int | None = None
    sql_preview: list[str]
    preview_hash: str
    warnings: list[str] = Field(default_factory=list)
    apply_check: ApplyCheck | None = None


class ApplyRequest(BaseModel):
    selector: Selector
    resolutions: dict[str, Resolution] = Field(default_factory=dict)
    preview_hash: str
    # Undo statements can cascade (ON DELETE CASCADE) into rows the undo didn't plan to touch,
    # e.g. deleting an agent-inserted customer would delete a human's order for it. By default
    # that aborts the apply; set this to accept those side effects (they're recorded and undoable).
    allow_side_effects: bool = False


class SkippedRow(BaseModel):
    row_id: str
    reason: str


class UndoResult(BaseModel):
    undo_id: str
    session_id: str  # 'undo:<uuid>': undo this to undo the undo
    status: Literal["applied"]
    counts: Counts
    applied: int
    skipped: list[SkippedRow]
    forced: list[str]
    side_effects: list[dict[str, Any]] = Field(default_factory=list)
