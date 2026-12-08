import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { ApiError, api, type Resolution, type RowPlan } from "../api";
import { fmtPk, fmtTime, plural } from "../format";
import { rowHref } from "../router";
import { type UndoRequest, useUI } from "../ui-context";
import { Diff, rowDiff } from "./Diff";
import { ActorChip, Button, CodeBlock, ErrorBox, Spinner } from "./ui";

const STATUS_TEXT: Record<RowPlan["status"], string> = {
  ok: "text-neutral-400",
  conflict: "font-medium text-amber-700",
  unsupported: "font-medium text-red-700",
};

const ACTION_TEXT: Record<RowPlan["action"], string> = {
  INSERT: "re-insert",
  UPDATE: "restore",
  DELETE: "delete",
  NOOP: "unchanged",
  MULTI: "restore keys",
};

const CONFLICT_TEXT = {
  later_change: "changed later",
  interleaved_change: "changed in between",
  drift: "drift",
};

type Filter = "all" | "conflict" | "ok" | "noop";
const PAGE = 100;

function PlanRow({
  row,
  resolution,
  onResolve,
}: {
  row: RowPlan;
  resolution: Resolution | undefined;
  onResolve: (r: Resolution) => void;
}) {
  const [open, setOpen] = useState(false);
  const effective: Resolution =
    resolution ?? (row.status === "ok" ? "force" : "skip"); // ok rows apply unless skipped
  const applies = row.action !== "NOOP" && row.status !== "unsupported" && effective === "force";
  return (
    <li className={`border-b border-neutral-100 text-[13px] ${applies ? "" : "text-neutral-500"}`}>
      <div className="flex items-center gap-3 px-3 py-1.5">
        <span className="w-4 shrink-0">
          {row.status === "ok" && row.action !== "NOOP" && (
            <input
              type="checkbox"
              className="accent-neutral-900"
              checked={effective === "force"}
              onChange={(e) => onResolve(e.target.checked ? "force" : "skip")}
              aria-label={`Restore ${row.table_name} ${fmtPk(row.pk)}`}
            />
          )}
        </span>
        <button
          type="button"
          className="w-28 shrink-0 text-left text-xs hover:underline"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          title="Show details"
        >
          <span className={STATUS_TEXT[row.status]}>
            {row.status === "conflict" && row.conflict ? CONFLICT_TEXT[row.conflict.kind] : row.status}
          </span>
        </button>
        <span className="w-20 shrink-0 text-xs text-neutral-500">{ACTION_TEXT[row.action]}</span>
        <a
          className="w-32 shrink-0 truncate font-mono text-xs text-neutral-700 hover:underline"
          href={rowHref(row.schema_name, row.table_name, row.pk)}
        >
          {row.table_name}
        </a>
        <span className="w-20 shrink-0 truncate font-mono text-xs">{fmtPk(row.pk)}</span>
        <span className="flex-1 truncate text-xs text-neutral-500">
          {row.conflict ? (
            <>
              {row.conflict.actor ? `${row.conflict.actor} ` : ""}
              {row.conflict.changed_at ? `· ${fmtTime(row.conflict.changed_at)} ` : ""}
              {row.conflict.changed_cols ? `· ${row.conflict.changed_cols.join(", ")}` : ""}
              {!row.conflict.actor && row.conflict.message}
            </>
          ) : row.unsupported_reason ? (
            row.unsupported_reason
          ) : row.update_cols.length ? (
            row.update_cols.join(", ")
          ) : (
            ""
          )}
        </span>
        {row.status === "conflict" && row.action !== "NOOP" && (
          <div className="flex shrink-0 overflow-hidden rounded-md border border-neutral-300 text-xs" role="group">
            {(["skip", "force"] as Resolution[]).map((r) => (
              <button
                key={r}
                type="button"
                onClick={() => onResolve(r)}
                aria-pressed={effective === r}
                className={`px-2 py-0.5 ${r === "force" ? "border-l border-neutral-300" : ""} ${
                  effective === r ? "bg-neutral-900 text-white" : "bg-white text-neutral-600 hover:bg-neutral-50"
                }`}
              >
                {r === "skip" ? "Skip" : "Force"}
              </button>
            ))}
          </div>
        )}
      </div>
      {open && (
        <div className="space-y-2 px-3 pb-3 pt-1 text-xs text-neutral-900">
          {row.conflict && (
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-amber-800">
              {row.conflict.actor && row.conflict.actor_kind && (
                <ActorChip actor={row.conflict.actor} kind={row.conflict.actor_kind} />
              )}
              <span>{row.conflict.message}</span>
              {row.conflict.change_id && <span className="font-mono text-neutral-500">change #{row.conflict.change_id}</span>}
            </p>
          )}
          {row.warnings.map((w) => (
            <p key={w} className="text-amber-800">
              {w}
            </p>
          ))}
          <p className="text-neutral-500">Now, and after the undo:</p>
          <Diff diff={rowDiff(row.current, row.target)} />
          {row.multi_row && (
            <p className="text-neutral-500">This key was reused by more than one row; each key is restored separately.</p>
          )}
        </div>
      )}
    </li>
  );
}

export function UndoPreviewModal({ request, onClose }: { request: UndoRequest; onClose: () => void }) {
  const ui = useUI();
  const qc = useQueryClient();
  const [resolutions, setResolutions] = useState<Record<string, Resolution>>({});
  const [filter, setFilter] = useState<Filter>("all");
  const [shown, setShown] = useState(PAGE);
  const [showSql, setShowSql] = useState(false);
  const [allowSideEffects, setAllowSideEffects] = useState(false);
  const key = ["preview", request.selector];
  const preview = useQuery({ queryKey: key, queryFn: () => api.undoPreview(request.selector, 5000) });

  const apply = useMutation({
    mutationFn: () => {
      const p = preview.data!;
      // Send only real choices: "force" on ok rows is the default anyway.
      const res = Object.fromEntries(
        Object.entries(resolutions).filter(([id, r]) => {
          const row = p.rows.find((x) => x.row_id === id);
          return row && !(row.status === "ok" && r === "force");
        }),
      );
      return api.undoApply(request.selector, p.preview_hash, res, allowSideEffects);
    },
    onSuccess: (result) => {
      void qc.invalidateQueries();
      onClose();
      ui.toast({
        tone: "success",
        message: `Undo applied: ${plural(result.applied, "row")} restored${
          result.skipped.length ? `, ${result.skipped.length} skipped` : ""
        }.`,
        link: { label: "Undo record", href: "#/undos" },
        action: {
          label: "Undo this undo",
          onClick: () => ui.openUndo({ selector: { session_id: result.session_id }, title: "the undo" }),
        },
      });
    },
  });

  const p = preview.data;
  const rows = useMemo(() => {
    if (!p) return [];
    return p.rows.filter((r) =>
      filter === "all" ? true : filter === "noop" ? r.action === "NOOP" : r.status === filter,
    );
  }, [p, filter]);
  const stale = apply.error instanceof ApiError && apply.error.status === 409;
  const applying = (p?.rows ?? []).filter((r) => {
    if (r.action === "NOOP" || r.status === "unsupported") return false;
    const res = resolutions[r.row_id] ?? (r.status === "ok" ? "force" : "skip");
    return res === "force";
  }).length;

  return (
    <div className="fixed inset-0 z-40 flex items-start justify-center overflow-y-auto bg-neutral-900/25 p-6" onClick={onClose}>
      <div
        className="mt-6 w-full max-w-5xl rounded-lg border border-neutral-300 bg-white shadow-xl"
        role="dialog"
        aria-label={`Undo ${request.title}`}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center justify-between border-b border-neutral-200 px-5 py-3">
          <h2 className="text-[15px] font-semibold">Undo {request.title}</h2>
          <Button variant="ghost" onClick={onClose} aria-label="Close">
            Close
          </Button>
        </header>

        <div className="space-y-4 px-5 py-4">
          {preview.isLoading && <Spinner label="Planning the undo (dry run)…" />}
          {preview.error && <ErrorBox error={preview.error} />}
          {p && (
            <>
              <div>
                <p className="text-[15px] font-medium text-neutral-900">
                  Restore {plural(p.counts.rows - p.counts.noop, "row")}: {plural(p.counts.insert, "insert")},{" "}
                  {plural(p.counts.update, "update")}, {plural(p.counts.delete, "delete")}
                  <span className={p.counts.conflict ? "text-amber-700" : "text-neutral-500"}>
                    {" "}
                    · {plural(p.counts.conflict, "conflict")}
                  </span>
                  {p.counts.unsupported > 0 && (
                    <span className="text-red-700"> · {p.counts.unsupported} unsupported</span>
                  )}
                </p>
                <p className="mt-0.5 text-[13px] text-neutral-500">
                  From {plural(p.change_count, "captured change")}.
                  {p.counts.noop > 0 && ` ${plural(p.counts.noop, "row")} already match and need nothing.`} Conflicting
                  rows are skipped unless you force them; untick any other row to leave it out. Everything is applied in
                  one transaction.
                </p>
              </div>

              {p.warnings.map((w) => (
                <p key={w} className="text-[13px] text-amber-800">
                  {w}
                </p>
              ))}

              {p.apply_check && !p.apply_check.ok && (
                <div className="space-y-2 rounded-md border border-red-200 px-3 py-2 text-[13px] text-red-800">
                  <p className="font-medium">Dry run: {p.apply_check.message}</p>
                  <pre className="max-h-32 overflow-auto font-mono text-xs">
                    {JSON.stringify(p.apply_check.details, null, 2)}
                  </pre>
                  {p.apply_check.code === "side_effects" && (
                    <label className="flex items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={allowSideEffects}
                        onChange={(e) => setAllowSideEffects(e.target.checked)}
                      />
                      Apply anyway and accept these side effects (they are recorded and can be undone too).
                    </label>
                  )}
                </div>
              )}

              <div className="flex items-center gap-5 border-b border-neutral-200 text-[13px]">
                {(
                  [
                    ["all", `All ${p.counts.rows}`],
                    ["conflict", `Conflicts ${p.counts.conflict}`],
                    ["ok", `OK ${p.counts.ok}`],
                    ["noop", `Unchanged ${p.counts.noop}`],
                  ] as [Filter, string][]
                ).map(([f, label]) => (
                  <button
                    key={f}
                    type="button"
                    onClick={() => {
                      setFilter(f);
                      setShown(PAGE);
                    }}
                    className={`-mb-px border-b-2 pb-1.5 ${
                      filter === f
                        ? "border-neutral-900 font-medium text-neutral-900"
                        : "border-transparent text-neutral-500 hover:text-neutral-900"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <ul className="max-h-[45vh] overflow-y-auto">
                {rows.slice(0, shown).map((r) => (
                  <PlanRow
                    key={r.row_id}
                    row={r}
                    resolution={resolutions[r.row_id]}
                    onResolve={(res) => setResolutions((prev) => ({ ...prev, [r.row_id]: res }))}
                  />
                ))}
                {rows.length > shown && (
                  <li className="p-3 text-center">
                    <Button variant="ghost" onClick={() => setShown(shown + PAGE)}>
                      Show {Math.min(PAGE, rows.length - shown)} more of {rows.length - shown}
                    </Button>
                  </li>
                )}
                {rows.length === 0 && <li className="px-3 py-4 text-[13px] text-neutral-500">No rows here.</li>}
              </ul>

              <div>
                <button
                  type="button"
                  className="text-[13px] text-neutral-600 underline decoration-neutral-300 underline-offset-2 hover:text-neutral-900"
                  onClick={() => setShowSql(!showSql)}
                  aria-expanded={showSql}
                >
                  {showSql ? "Hide" : "Show"} the SQL ({plural(p.sql_preview.length, "statement")}, values inlined for
                  display)
                </button>
                {showSql && (
                  <div className="mt-2">
                    <CodeBlock code={p.sql_preview.map((s) => `${s};`).join("\n\n") || "-- nothing to do"} />
                  </div>
                )}
              </div>
            </>
          )}

          {apply.error && !stale && <ErrorBox error={apply.error} />}
          {stale && (
            <div className="flex items-center justify-between rounded-md border border-amber-300 px-3 py-2 text-[13px] text-amber-900">
              <span>Data changed since preview, refresh.</span>
              <Button
                onClick={() => {
                  apply.reset();
                  void preview.refetch();
                }}
              >
                Refresh preview
              </Button>
            </div>
          )}
        </div>

        <footer className="flex items-center justify-between border-t border-neutral-200 px-5 py-3">
          <span className="text-[13px] text-neutral-500">{p && `${plural(applying, "row")} will change.`}</span>
          <div className="flex gap-2">
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="success"
              disabled={!p || preview.isFetching || apply.isPending || stale || applying === 0}
              onClick={() => apply.mutate()}
            >
              {apply.isPending ? "Applying…" : "Apply undo"}
            </Button>
          </div>
        </footer>
      </div>
    </div>
  );
}
