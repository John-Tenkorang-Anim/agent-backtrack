import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Change } from "../api";
import { fmtPk, fmtTime, plural } from "../format";
import { rowHref } from "../router";
import { useUI } from "../ui-context";
import { Diff } from "./Diff";
import { ActorChip, Button, Code, ErrorBox, FlagBadges, OpCountsText, Spinner } from "./ui";

const OP_STYLE = {
  INSERT: "bg-emerald-50 text-emerald-700",
  UPDATE: "bg-amber-50 text-amber-700",
  DELETE: "bg-red-50 text-red-700",
};

function ChangeRow({ change }: { change: Change }) {
  const [open, setOpen] = useState(false);
  const changed = change.diff.filter((d) => d.changed).map((d) => d.column);
  return (
    <li className="border-b border-slate-100 last:border-0">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-3 px-4 py-2 text-left hover:bg-slate-50"
      >
        <span className="w-4 text-slate-400">{open ? "▾" : "▸"}</span>
        <span className={`w-16 rounded px-1.5 py-0.5 text-center text-[11px] font-semibold ${OP_STYLE[change.op]}`}>
          {change.op}
        </span>
        <span className="w-40 truncate font-mono text-xs text-slate-600">{change.table_name}</span>
        <span className="w-24 truncate font-mono text-xs">{fmtPk(change.pk)}</span>
        <span className="flex-1 truncate text-xs text-slate-500">
          {change.op === "UPDATE" ? changed.join(", ") : ""}
        </span>
        <span className="font-mono text-[11px] text-slate-400">#{change.id}</span>
      </button>
      {open && (
        <div className="bg-slate-50/60 px-11 pb-3 pt-1">
          <Diff diff={change.diff} />
          <a
            className="mt-2 inline-block text-xs font-medium text-blue-700 hover:underline"
            href={rowHref(change.schema_name, change.table_name, change.pk)}
          >
            Row history →
          </a>
        </div>
      )}
    </li>
  );
}

export function TransactionDrawer({ txid, onClose }: { txid: number; onClose: () => void }) {
  const ui = useUI();
  const q = useQuery({ queryKey: ["tx", txid], queryFn: () => api.transaction(txid) });
  const tx = q.data;
  return (
    <div className="fixed inset-0 z-30 flex justify-end bg-slate-900/20" onClick={onClose}>
      <aside
        className="animate-drawer-in flex h-full w-full max-w-3xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-start justify-between border-b border-slate-200 px-5 py-4">
          <div>
            <p className="text-xs uppercase tracking-wide text-slate-400">Transaction</p>
            <h2 className="font-mono text-lg font-semibold">{txid}</h2>
          </div>
          <Button variant="ghost" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </header>
        {q.isLoading && <div className="px-5"><Spinner /></div>}
        {q.error && <div className="p-5"><ErrorBox error={q.error} /></div>}
        {tx && (
          <>
            <div className="space-y-3 border-b border-slate-200 px-5 py-4">
              <div className="flex flex-wrap items-center gap-3">
                <ActorChip actor={tx.actor} kind={tx.actor_kind} />
                {tx.session_id && (
                  <span className="text-xs text-slate-500">
                    session <Code>{tx.session_id}</Code>
                  </span>
                )}
                <span className="text-xs text-slate-500">{fmtTime(tx.started_at)}</span>
                <OpCountsText {...tx.counts} />
              </div>
              <FlagBadges flags={tx.flags} />
              {tx.flags.map((f) => (
                <p key={f.code} className="text-xs text-red-700">
                  {f.reason}
                </p>
              ))}
              <div className="flex flex-wrap gap-2 pt-1">
                <Button
                  variant="primary"
                  onClick={() => ui.openUndo({ selector: { txids: [tx.txid] }, title: `transaction ${tx.txid}` })}
                >
                  ↶ Undo this transaction
                </Button>
                {tx.session_id && (
                  <Button
                    onClick={() =>
                      ui.openUndo({ selector: { session_id: tx.session_id! }, title: `session ${tx.session_id}` })
                    }
                  >
                    ↶ Undo entire session
                  </Button>
                )}
              </div>
            </div>
            <div className="flex-1 overflow-y-auto">
              <p className="px-5 pb-1 pt-3 text-xs font-medium text-slate-500">
                {plural(tx.changes.length, "change")} in {plural(tx.tables.length, "table")}
              </p>
              <ul>
                {tx.changes.map((c) => (
                  <ChangeRow key={c.id} change={c} />
                ))}
              </ul>
            </div>
          </>
        )}
      </aside>
    </div>
  );
}
