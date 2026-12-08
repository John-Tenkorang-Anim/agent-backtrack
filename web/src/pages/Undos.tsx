import { useQuery } from "@tanstack/react-query";
import { api, type UndoRecord } from "../api";
import { Button, Empty, ErrorBox, PageHeader, Spinner, TABLE, TD, TH } from "../components/ui";
import { fmtStamp } from "../format";
import { useUI } from "../ui-context";

function target(sel: UndoRecord["selector"]): string {
  if (sel.session_id) return sel.session_id.startsWith("undo:") ? `undo ${sel.session_id.slice(5, 13)}` : `session ${sel.session_id}`;
  if (sel.txids) return `${sel.txids.length > 1 ? "transactions" : "transaction"} ${sel.txids.join(", ")}`;
  return `${sel.change_ids?.length ?? 0} changes`;
}

function outcome(u: UndoRecord): string {
  if (u.status === "failed") return u.summary.error?.message ?? "failed";
  const parts = [`${u.summary.applied ?? 0} restored`];
  if (u.summary.skipped?.length) parts.push(`${u.summary.skipped.length} skipped`);
  if (u.summary.forced?.length) parts.push(`${u.summary.forced.length} forced`);
  return parts.join(", ");
}

export function UndosPage() {
  const ui = useUI();
  const q = useQuery({ queryKey: ["undos"], queryFn: api.undos });
  return (
    <>
      <PageHeader
        title="Undo history"
        subtitle="Every undo is recorded like any other change, under its own session, so it can be undone too."
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data?.length === 0 && <Empty title="No undos yet.">Open a transaction or a session and choose Undo.</Empty>}
      {!!q.data?.length && (
        <table className={TABLE}>
          <thead>
            <tr>
              <th className={TH}>When</th>
              <th className={TH}>Undid</th>
              <th className={TH}>Result</th>
              <th className={TH}>By</th>
              <th className={TH} />
            </tr>
          </thead>
          <tbody>
            {q.data.map((u) => {
              const failed = u.status === "failed";
              return (
                <tr key={u.id} id={u.id}>
                  <td className={`${TD} whitespace-nowrap font-mono text-xs text-neutral-500`}>{fmtStamp(u.created_at)}</td>
                  <td className={TD}>
                    <span className="font-medium">{target(u.selector)}</span>
                    {u.undone_by && <span className="text-neutral-500"> · since undone</span>}
                    <div className="font-mono text-xs text-neutral-400">{u.session_id}</div>
                  </td>
                  <td className={`${TD} ${failed ? "text-red-700" : "text-neutral-700"}`}>
                    {failed && <span className="font-medium">Failed: </span>}
                    {outcome(u)}
                  </td>
                  <td className={`${TD} text-neutral-600`}>{u.created_by}</td>
                  <td className={`${TD} whitespace-nowrap text-right`}>
                    {!failed && (
                      <span className="inline-flex items-center gap-3">
                        <a
                          className="text-[13px] text-neutral-600 underline decoration-neutral-300 underline-offset-2 hover:text-neutral-900"
                          href={`#/timeline?session_id=${encodeURIComponent(u.session_id)}`}
                        >
                          Changes
                        </a>
                        <Button onClick={() => ui.openUndo({ selector: { session_id: u.session_id }, title: "this undo" })}>
                          Undo this undo
                        </Button>
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </>
  );
}
