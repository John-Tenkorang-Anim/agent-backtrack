import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Change } from "../api";
import { fmtPk, fmtTime, plural } from "../format";
import { rowHref } from "../router";
import { useUI } from "../ui-context";
import { Diff } from "./Diff";
import { ActorChip, Button, ErrorBox, FLAG_LABEL, OpCountsText, Spinner } from "./ui";

export const OP_TEXT = {
  INSERT: "text-emerald-700",
  UPDATE: "text-amber-700",
  DELETE: "text-red-700",
};

function ChangeRow({ change }: { change: Change }) {
  const [open, setOpen] = useState(false);
  const changed = change.diff.filter((d) => d.changed).map((d) => d.column);
  return (
    <li className="border-b border-neutral-100">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="grid w-full grid-cols-[4.5rem_9rem_5rem_1fr_auto] items-baseline gap-3 px-5 py-1.5 text-left text-[13px] hover:bg-neutral-50"
      >
        <span className={`font-mono text-xs font-medium ${OP_TEXT[change.op]}`}>{change.op}</span>
        <span className="truncate font-mono text-xs text-neutral-700">{change.table_name}</span>
        <span className="truncate font-mono text-xs">{fmtPk(change.pk)}</span>
        <span className="truncate text-xs text-neutral-500">{change.op === "UPDATE" ? changed.join(", ") : ""}</span>
        <span className="font-mono text-xs text-neutral-400">#{change.id}</span>
      </button>
      {open && (
        <div className="px-5 pb-3 pt-1">
          <Diff diff={change.diff} />
          <a
            className="mt-2 inline-block text-xs text-neutral-600 underline decoration-neutral-300 underline-offset-2 hover:text-neutral-900"
            href={rowHref(change.schema_name, change.table_name, change.pk)}
          >
            Row history
          </a>
        </div>
      )}
    </li>
  );
}

function Meta({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-neutral-500">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </>
  );
}

export function TransactionDrawer({ txid, onClose }: { txid: number; onClose: () => void }) {
  const ui = useUI();
  const q = useQuery({ queryKey: ["tx", txid], queryFn: () => api.transaction(txid) });
  const tx = q.data;
  return (
    <div className="fixed inset-0 z-30 flex justify-end bg-neutral-900/10" onClick={onClose}>
      <aside
        className="animate-drawer-in flex h-full w-full max-w-3xl flex-col border-l border-neutral-200 bg-white"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center justify-between border-b border-neutral-200 px-5 py-3">
          <h2 className="text-[15px] font-semibold">
            Transaction <span className="font-mono">{txid}</span>
          </h2>
          <Button variant="ghost" onClick={onClose} aria-label="Close">
            Close
          </Button>
        </header>
        {q.isLoading && <div className="px-5"><Spinner /></div>}
        {q.error && <div className="p-5"><ErrorBox error={q.error} /></div>}
        {tx && (
          <>
            <div className="border-b border-neutral-200 px-5 py-4">
              <dl className="grid grid-cols-[6rem_1fr] gap-x-4 gap-y-1.5 text-[13px]">
                <Meta label="Actor">
                  <ActorChip actor={tx.actor} kind={tx.actor_kind} />
                </Meta>
                {tx.session_id && (
                  <Meta label="Session">
                    <span className="font-mono text-xs">{tx.session_id}</span>
                  </Meta>
                )}
                <Meta label="Committed">{fmtTime(tx.started_at)}</Meta>
                <Meta label="Rows">
                  <OpCountsText {...tx.counts} />
                </Meta>
                {tx.ddl.length > 0 && (
                  <Meta label="Schema">
                    {plural(tx.ddl.length, "change")}, recorded only: undo restores rows, not the schema
                  </Meta>
                )}
                {tx.flags.length > 0 && (
                  <Meta label="Flags">
                    <ul className="space-y-0.5 text-red-700">
                      {tx.flags.map((f) => (
                        <li key={f.code}>
                          <span className="font-medium">{FLAG_LABEL[f.code] ?? f.code}</span>
                          <span className="text-red-700/80">: {f.reason}</span>
                        </li>
                      ))}
                    </ul>
                  </Meta>
                )}
              </dl>
              <div className="mt-4 flex flex-wrap gap-2">
                {tx.change_count > 0 && (
                  <Button
                    variant="primary"
                    onClick={() => ui.openUndo({ selector: { txids: [tx.txid] }, title: `transaction ${tx.txid}` })}
                  >
                    Undo this transaction
                  </Button>
                )}
                {tx.session_id && (
                  <Button
                    onClick={() =>
                      ui.openUndo({ selector: { session_id: tx.session_id! }, title: `session ${tx.session_id}` })
                    }
                  >
                    Undo entire session
                  </Button>
                )}
              </div>
            </div>
            <div className="flex-1 overflow-y-auto">
              {tx.ddl.length > 0 && (
                <>
                  <p className="px-5 pb-1.5 pt-3 text-xs text-neutral-500">Schema changes</p>
                  <ul className="border-t border-neutral-100">
                    {tx.ddl.map((d) => (
                      <li key={d.id} className="border-b border-neutral-100 px-5 py-2 text-[13px]">
                        <span className="font-medium">{d.command_tag}</span>{" "}
                        <span className="font-mono text-xs text-neutral-600">{d.object_identity}</span>
                        {d.statement && (
                          <pre className="mt-1 whitespace-pre-wrap break-all font-mono text-xs text-neutral-500">{d.statement}</pre>
                        )}
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {tx.changes.length > 0 && (
                <p className="px-5 pb-1.5 pt-3 text-xs text-neutral-500">
                  {plural(tx.changes.length, "change")} in {plural(tx.tables.length, "table")}
                </p>
              )}
              <ul className="border-t border-neutral-100">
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
