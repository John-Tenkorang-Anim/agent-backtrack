"""Request/response models. Responses are documented with these and serialized exactly
(see common.ExactJSONResponse)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class Flag(BaseModel):
    code: str
    reason: str


class OpCounts(BaseModel):
    insert: int
    update: int
    delete: int


class Transaction(BaseModel):
    txid: int
    started_at: datetime
    ended_at: datetime
    actor: str
    actor_kind: str
    session_id: str | None
    db_role: str
    counts: OpCounts
    change_count: int
    ddl_count: int = 0  # schema changes (DDL log entries) in the transaction
    truncated: int = 0  # rows recorded from a TRUNCATE
    tables: list[str]
    flags: list[Flag]
    first_change_id: int
    last_change_id: int


class Timeline(BaseModel):
    transactions: list[Transaction]
    next_cursor: int | None


class FieldDiff(BaseModel):
    column: str
    before: Any
    after: Any
    changed: bool


class ChangeOut(BaseModel):
    id: int
    txid: int
    changed_at: datetime
    actor: str
    actor_kind: str
    session_id: str | None
    db_role: str
    schema_name: str
    table_name: str
    op: str
    pk: dict[str, Any]
    old_pk: dict[str, Any] | None
    old_row: dict[str, Any] | None
    new_row: dict[str, Any] | None
    changed_cols: list[str] | None
    via: str | None = None  # 'TRUNCATE' for rows recorded by a TRUNCATE
    diff: list[FieldDiff]


class DdlEntry(BaseModel):
    id: int
    txid: int
    at: datetime
    db_role: str
    actor: str
    actor_kind: str
    session_id: str | None
    command_tag: str
    object_type: str | None
    schema_name: str | None
    object_identity: str | None
    statement: str | None


class TransactionDetail(Transaction):
    changes: list[ChangeOut]
    ddl: list[DdlEntry] = Field(default_factory=list)


class SessionOut(BaseModel):
    session_id: str
    actor: str
    actor_kind: str
    first_seen: datetime
    last_seen: datetime
    transactions: int
    counts: OpCounts
    flags: list[Flag]
    blocked_attempts: int
    undone_by: dict[str, Any] | None
    is_undo: bool


class Version(ChangeOut):
    tx_size: int
    tx_tables: list[str]


class RowHistory(BaseModel):
    schema_name: str
    table_name: str
    pk: dict[str, Any]
    keys: list[str]
    current: dict[str, Any] | None
    exists: bool
    versions: list[Version]


class Story(BaseModel):
    narrative: str
    source: str  # "llm" | "template"
    events: list[dict[str, Any]]
    llm_error: str | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class AskResponse(BaseModel):
    question: str
    sql: str
    executed_sql: str
    reasoning: str
    columns: list[str]
    rows: list[list[Any]]
    answer: str
    attempts: int
    truncated: bool


class TrackRequest(BaseModel):
    schema_name: str = Field("public", alias="schema")
    table: str | None = None

    model_config = {"populate_by_name": True}


class PolicyUpdate(BaseModel):
    max_rows_per_statement: int = Field(100, ge=1)
    allow_ddl: bool = False
    allow_truncate: bool = False


class PruneRequest(BaseModel):
    older_than: str = Field(..., description="An age such as 30d, 12h or 2w", examples=["30d"])
    dry_run: bool = True


class Health(BaseModel):
    ok: bool
    database: bool
    installed: bool
    tracked_tables: int = 0
    ddl_event_trigger: bool = False
    ddl_log: bool = False
    server_version: str | None = None
    llm: dict[str, str] = Field(default_factory=dict)
    error: str | None = None
