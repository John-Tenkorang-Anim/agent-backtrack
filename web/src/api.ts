// The one API client module: typed responses for every endpoint in SPEC Section 10.

export type ActorKind = "human" | "app" | "agent" | "backtrack";
export type Json = string | number | boolean | null | Json[] | { [k: string]: Json };
export type Row = Record<string, Json>;

export interface Flag {
  code: string;
  reason: string;
}

export interface OpCounts {
  insert: number;
  update: number;
  delete: number;
}

export interface Transaction {
  txid: number;
  started_at: string;
  ended_at: string;
  actor: string;
  actor_kind: ActorKind;
  session_id: string | null;
  db_role: string;
  counts: OpCounts;
  change_count: number;
  ddl_count: number; // schema changes (DDL log entries)
  truncated: number; // rows recorded from a TRUNCATE
  tables: string[];
  flags: Flag[];
  first_change_id: number;
  last_change_id: number;
}

export interface Timeline {
  transactions: Transaction[];
  next_cursor: number | null;
}

export interface FieldDiff {
  column: string;
  before: Json;
  after: Json;
  changed: boolean;
}

export interface Change {
  id: number;
  txid: number;
  changed_at: string;
  actor: string;
  actor_kind: ActorKind;
  session_id: string | null;
  db_role: string;
  schema_name: string;
  table_name: string;
  op: "INSERT" | "UPDATE" | "DELETE";
  pk: Row;
  old_pk: Row | null;
  old_row: Row | null;
  new_row: Row | null;
  changed_cols: string[] | null;
  via: "TRUNCATE" | null;
  diff: FieldDiff[];
}

export interface DdlEntry {
  id: number;
  txid: number;
  at: string;
  db_role: string;
  actor: string;
  actor_kind: ActorKind;
  session_id: string | null;
  command_tag: string;
  object_type: string | null;
  schema_name: string | null;
  object_identity: string | null;
  statement: string | null;
}

export interface TransactionDetail extends Transaction {
  changes: Change[];
  ddl: DdlEntry[];
}

export interface Session {
  session_id: string;
  actor: string;
  actor_kind: ActorKind;
  first_seen: string;
  last_seen: string;
  transactions: number;
  counts: OpCounts;
  flags: Flag[];
  blocked_attempts: number;
  undone_by: { undo_id: string; at: string; session_id: string } | null;
  is_undo: boolean;
}

export interface Version extends Change {
  tx_size: number;
  tx_tables: string[];
}

export interface RowHistory {
  schema_name: string;
  table_name: string;
  pk: Row;
  keys: string[];
  current: Row | null;
  exists: boolean;
  versions: Version[];
}

export interface Story {
  narrative: string;
  source: "llm" | "template";
  events: unknown[];
  llm_error?: string | null;
}

export interface Selector {
  txids?: number[];
  session_id?: string;
  change_ids?: number[];
}

export type Status = "ok" | "conflict" | "unsupported";
export type Resolution = "skip" | "force";

export interface Conflict {
  kind: "later_change" | "interleaved_change" | "drift";
  message: string;
  change_id: number | null;
  txid: number | null;
  actor: string | null;
  actor_kind: ActorKind | null;
  session_id: string | null;
  changed_at: string | null;
  changed_cols: string[] | null;
}

export interface Step {
  action: "INSERT" | "UPDATE" | "DELETE";
  current_key: string | null;
  target_key: string | null;
  update_cols: string[];
  sql: string | null;
}

export interface RowPlan {
  row_id: string;
  schema_name: string;
  table_name: string;
  pk: Row;
  keys: string[];
  action: "INSERT" | "UPDATE" | "DELETE" | "NOOP" | "MULTI";
  status: Status;
  conflict: Conflict | null;
  unsupported_reason: string | null;
  expected: Row | null;
  current: Row | null;
  target: Row | null;
  update_cols: string[];
  change_ids: number[];
  warnings: string[];
  steps: Step[];
  multi_row: boolean;
  sql: string | null;
}

export interface Counts {
  rows: number;
  insert: number;
  update: number;
  delete: number;
  noop: number;
  ok: number;
  conflict: number;
  unsupported: number;
}

export interface UndoPreview {
  selector: Selector;
  change_count: number;
  counts: Counts;
  rows: RowPlan[];
  offset: number;
  limit: number | null;
  sql_preview: string[];
  preview_hash: string;
  warnings: string[];
  apply_check: { ok: boolean; code: string | null; message: string | null; details: Json } | null;
}

export interface UndoResult {
  undo_id: string;
  session_id: string;
  status: "applied";
  counts: Counts;
  applied: number;
  skipped: { row_id: string; reason: string }[];
  forced: string[];
  side_effects: Row[];
}

export interface UndoRecord {
  id: string;
  selector: Selector;
  resolutions: Record<string, Resolution>;
  created_by: string;
  created_at: string;
  status: "applied" | "failed";
  summary: {
    counts?: Counts;
    applied?: number;
    skipped?: { row_id: string; reason: string }[];
    forced?: string[];
    error?: { code: string; message: string };
  };
  session_id: string;
  undone_by: string | null;
}

export interface Policy {
  role_name: string;
  max_rows_per_statement: number;
  allow_ddl: boolean;
  allow_truncate: boolean;
}

export interface AgentRole {
  role: string;
  max_rows: number;
  allow_ddl: boolean;
  allow_truncate: boolean;
  has_own_policy: boolean;
}

export interface BlockedAttempt {
  id: number;
  at: string;
  db_role: string;
  actor: string | null;
  session_id: string | null;
  sqlstate: string | null;
  message: string;
  statement: string | null;
}

export interface Guardrails {
  policies: Policy[];
  agent_roles: AgentRole[];
  blocked_attempts: BlockedAttempt[];
  ddl_event_trigger: boolean;
}

export interface TableInfo {
  schema_name: string;
  table_name: string;
  pk_cols: string[];
  key_index: string | null; // set when the row key is a unique index, not the primary key
  columns: string[];
  row_estimate: number;
  changes?: number;
  last_change?: string | null;
  reason?: string;
}

export interface Tables {
  tracked: TableInfo[];
  untracked: TableInfo[];
  skipped: TableInfo[];
}

export interface AskAnswer {
  question: string;
  sql: string;
  executed_sql: string;
  reasoning: string;
  columns: string[];
  rows: Json[][];
  answer: string;
  attempts: number;
  truncated: boolean;
}

export interface Health {
  ok: boolean;
  database: boolean;
  installed: boolean;
  tracked_tables: number;
  ddl_event_trigger: boolean;
  ddl_log: boolean;
  server_version: string | null;
  llm: { base_url?: string; model?: string };
  error: string | null;
}

export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const err = data?.error ?? {};
    throw new ApiError(
      res.status,
      err.code ?? "http_error",
      err.message ?? `${res.status} ${res.statusText}`,
      err.details ?? {},
    );
  }
  return data as T;
}

function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "" && v !== false) p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

export interface TimelineFilters {
  actor?: string;
  kind?: ActorKind | "";
  session_id?: string;
  table?: string;
  flagged_only?: boolean;
}

export const api = {
  health: () => request<Health>("GET", "/api/health"),
  timeline: (f: TimelineFilters, cursor?: number | null, limit = 50) =>
    request<Timeline>("GET", `/api/timeline${qs({ ...f, cursor, limit })}`),
  transaction: (txid: number) => request<TransactionDetail>("GET", `/api/transactions/${txid}`),
  sessions: () => request<Session[]>("GET", "/api/sessions"),
  rowHistory: (schema: string, table: string, pk: Row) =>
    request<RowHistory>(
      "GET",
      `/api/rows/${encodeURIComponent(schema)}/${encodeURIComponent(table)}/history${qs({ pk: JSON.stringify(pk) })}`,
    ),
  rowStory: (schema: string, table: string, pk: Row) =>
    request<Story>(
      "GET",
      `/api/rows/${encodeURIComponent(schema)}/${encodeURIComponent(table)}/story${qs({ pk: JSON.stringify(pk) })}`,
    ),
  undoPreview: (selector: Selector, limit = 500) =>
    request<UndoPreview>("POST", `/api/undo/preview${qs({ limit })}`, selector),
  undoApply: (
    selector: Selector,
    previewHash: string,
    resolutions: Record<string, Resolution>,
    allowSideEffects = false,
  ) =>
    request<UndoResult>("POST", "/api/undo/apply", {
      selector,
      preview_hash: previewHash,
      resolutions,
      allow_side_effects: allowSideEffects,
    }),
  undos: () => request<UndoRecord[]>("GET", "/api/undos"),
  guardrails: () => request<Guardrails>("GET", "/api/guardrails"),
  setPolicy: (role: string, p: Omit<Policy, "role_name">) =>
    request<Policy>("PUT", `/api/guardrails/${encodeURIComponent(role)}`, p),
  tables: () => request<Tables>("GET", "/api/tables"),
  track: (schema: string, table?: string) =>
    request<Tables>("POST", "/api/tables/track", { schema, table }),
  ask: (question: string) => request<AskAnswer>("POST", "/api/ask", { question }),
};
