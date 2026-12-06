import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { ApiError, api, type Resolution, type RowPlan } from "../api";
import { fmtPk, fmtTime, plural } from "../format";
import { rowHref } from "../router";
import { type UndoRequest, useUI } from "../ui-context";
import { Diff, rowDiff } from "./Diff";
import { ActorChip, Button, CodeBlock, ErrorBox, Spinner } from "./ui";

const STATUS_CHIP: Record<RowPlan["status"], string> = {
  ok: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  conflict: "bg-amber-50 text-amber-800 ring-amber-300",
  unsupported: "bg-red-50 text-red-700 ring-red-200",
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
    <li className={`border-b border-slate-100 last:border-0 ${applies ? "" : "bg-slate-50/70"}`}>
      <div className="flex items-center gap-3 px-4 py-2">
        <button type="button" className="w-4 text-slate-400" onClick={() => setOpen(!open)} aria-label="Details">
          {open ? "▾" : "▸"}
        </button>
        <span className={`w-24 rounded-full px-2 py-0.5 text-center text-[11px] font-semibold ring-1 ring-inset ${STATUS_CHIP[row.status]}`}>
          {row.status === "conflict" && row.conflict ? CONFLICT_TEXT[row.conflict.kind] : row.status}
        </span>
        <span className="w-24 text-xs text-slate-500">{ACTION_TEXT[row.action]}</span>
        <a
          className="w-36 truncate font-mono text-xs text-slate-700 hover:underline"
          href={rowHref(row.schema_name, row.table_name, row.pk)}
        >
          {row.table_name}
        </a>
        <span className="w-20 truncate font-mono text-xs">{fmtPk(row.pk)}</span>
        <span className="flex-1 truncate text-xs text-slate-500">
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
        {row.action !== "NOOP" && row.status !== "unsupported" && (
          <div className="flex overflow-hidden rounded-md ring-1 ring-slate-300">
            {(["skip", "force"] as Resolution[]).map((r) => (
              <button
                key={r}
                type="button"
                onClick={() => onResolve(r)}
                className={`px-2 py-0.5 text-[11px] font-medium ${
                  effective === r
                    ? r === "force"
                      ? row.status === "ok"
                        ? "bg-emerald-600 text-white"
                        : "bg-amber-600 text-white"
                      : "bg-slate-700 text-white"
                    : "bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                {r === "skip" ? "Skip" : row.status === "ok" ? "Apply" : "Force"}
              </button>
            ))}
          </div>
        )}
      </div>
      {open && (
        <div className="space-y-2 bg-slate-50/60 px-11 pb-3 pt-1 text-xs">
          {row.conflict && (
            <div className="flex flex-wrap items-center gap-2 rounded-md bg-amber-50 px-3 py-2 text-amber-900 ring-1 ring-amber-200">
              {row.conflict.actor && row.conflict.actor_kind && (
                <ActorChip actor={row.conflict.actor} kind={row.conflict.actor_kind} />
              )}
              <span>{row.conflict.message}</span>
              {row.conflict.change_id && <span className="font-mono">change #{row.conflict.change_id}</span>}
            </div>
          )}
          {row.warnings.map((w) => (
            <p key={w} className="text-amber-700">
              ⚠ {w}
            </p>
          ))}
          <p className="font-medium text-slate-500">Current → after undo</p>
          <Diff diff={rowDiff(row.current, row.target)} />
          {row.multi_row && (
            <p className="text-slate-500">This key was reused by more than one row; each key is restored separately.</p>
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
          label: "↶ Undo this undo",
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
    <div className="fixed inset-0 z-40 flex items-start justify-center overflow-y-auto bg-slate-900/40 p-6" onClick={onClose}>
      <div className="w-full max-w-5xl rounded-2xl bg-white shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <header className="flex items-start justify-between border-b border-slate-200 px-6 py-4">
          <div>
            <p className="text-xs uppercase tracking-wide text-slate-400">Undo preview</p>
            <h2 className="text-lg font-semibold">Undo {request.title}</h2>
          </div>
          <Button variant="ghost" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </header>

        <div className="space-y-4 px-6 py-4">
          {preview.isLoading && <Spinner label="Planning the undo (dry run)…" />}
          {preview.error && <ErrorBox error={preview.error} />}
          {p && (
            <>
              <div className="rounded-xl bg-slate-50 px-4 py-3 ring-1 ring-slate-200">
                <p className="text-base font-semibold text-slate-900">
                  Restore {plural(p.counts.rows - p.counts.noop, "row")}: {plural(p.counts.insert, "insert")},{" "}
                  {plural(p.counts.update, "update")}, {plural(p.counts.delete, "delete")}
                  <span className={p.counts.conflict ? "text-amber-700" : "text-slate-500"}>
                    {" "}
                    · {plural(p.counts.conflict, "conflict")}
                  </span>
                  {p.counts.unsupported > 0 && (
                    <span className="text-red-700"> · {p.counts.unsupported} unsupported</span>
                  )}
                </p>
                <p className="mt-0.5 text-xs text-slate-500">
                  From {plural(p.change_count, "captured change")}.
                  {p.counts.noop > 0 && ` ${plural(p.counts.noop, "row")} already match and need nothing.`} Conflicting
                  rows are skipped unless you force them. Everything is applied in one transaction.
                </p>
              </div>

              {p.warnings.map((w) => (
                <p key={w} className="text-sm text-amber-700">
                  ⚠ {w}
                </p>
              ))}

              {p.apply_check && !p.apply_check.ok && (
                <div className="space-y-2 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800 ring-1 ring-red-200">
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

              <div className="flex items-center gap-1 text-sm">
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
                    className={`rounded-md px-2.5 py-1 ${filter === f ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <ul className="max-h-[45vh] overflow-y-auto rounded-xl ring-1 ring-slate-200">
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
                {rows.length === 0 && <li className="p-6 text-center text-sm text-slate-500">No rows here.</li>}
              </ul>

              <div>
                <button
                  type="button"
                  className="text-sm font-medium text-slate-700 hover:underline"
                  onClick={() => setShowSql(!showSql)}
                >
                  {showSql ? "▾" : "▸"} SQL preview ({plural(p.sql_preview.length, "statement")}, values inlined for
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
            <div className="flex items-center justify-between rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900 ring-1 ring-amber-300">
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

        <footer className="flex items-center justify-between rounded-b-2xl border-t border-slate-200 bg-slate-50 px-6 py-3">
          <span className="text-xs text-slate-500">{p && `${plural(applying, "row")} will change.`}</span>
          <div className="flex gap-2">
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="success"
              disabled={!p || preview.isFetching || apply.isPending || stale || applying === 0}
              onClick={() => apply.mutate()}
            >
              {apply.isPending ? "Applying…" : "↶ Apply undo"}
            </Button>
          </div>
        </footer>
      </div>
    </div>
  );
}
