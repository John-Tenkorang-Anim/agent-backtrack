import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { Button, Code, Empty, ErrorBox, PageHeader, Spinner } from "../components/ui";
import { fmtTime } from "../format";
import { useUI } from "../ui-context";

function describe(sel: { txids?: number[]; session_id?: string; change_ids?: number[] }): string {
  if (sel.session_id) return sel.session_id.startsWith("undo:") ? `the undo ${sel.session_id.slice(5, 13)}…` : `session ${sel.session_id}`;
  if (sel.txids) return `transaction${sel.txids.length > 1 ? "s" : ""} ${sel.txids.join(", ")}`;
  return `${sel.change_ids?.length ?? 0} change(s)`;
}

export function UndosPage() {
  const ui = useUI();
  const q = useQuery({ queryKey: ["undos"], queryFn: api.undos });
  return (
    <>
      <PageHeader title="Undo history" subtitle="Every undo is itself recorded (session undo:<id>) and can be undone." />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data?.length === 0 && <Empty title="No undos yet.">Open a transaction or a session and press Undo.</Empty>}
      <div className="space-y-2">
        {q.data?.map((u) => {
          const failed = u.status === "failed";
          return (
            <div
              key={u.id}
              id={u.id}
              className={`rounded-xl border-l-4 bg-white px-4 py-3 shadow-sm ring-1 ${
                failed ? "border-l-red-500 ring-red-200" : "border-l-emerald-500 ring-slate-200"
              }`}
            >
              <div className="flex flex-wrap items-center gap-3">
                <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${failed ? "bg-red-50 text-red-700" : "bg-emerald-50 text-emerald-700"}`}>
                  {u.status}
                </span>
                <span className="text-sm font-medium">Undo of {describe(u.selector)}</span>
                <span className="text-xs text-slate-500">
                  by {u.created_by} · {fmtTime(u.created_at)}
                </span>
                {u.undone_by && <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">undone</span>}
                <span className="ml-auto font-mono text-[11px] text-slate-400">{u.id.slice(0, 8)}</span>
              </div>
              <div className="mt-2 text-xs text-slate-600">
                {failed ? (
                  <span className="text-red-700">{u.summary.error?.message}</span>
                ) : (
                  <>
                    {u.summary.applied} row(s) restored
                    {!!u.summary.skipped?.length && `, ${u.summary.skipped.length} skipped`}
                    {!!u.summary.forced?.length && `, ${u.summary.forced.length} forced`} · session <Code>{u.session_id}</Code>
                  </>
                )}
              </div>
              {!failed && (
                <div className="mt-2 flex gap-2">
                  <Button className="!py-1 text-xs" onClick={() => ui.openUndo({ selector: { session_id: u.session_id }, title: "this undo" })}>
                    ↶ Undo this undo
                  </Button>
                  <a className="self-center text-xs text-blue-700 hover:underline" href={`#/timeline?session_id=${encodeURIComponent(u.session_id)}`}>
                    Its changes →
                  </a>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}
