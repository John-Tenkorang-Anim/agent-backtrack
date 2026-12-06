import { useMutation, useQuery } from "@tanstack/react-query";
import { api, type Row } from "../api";
import { Diff } from "../components/Diff";
import { ActorChip, Button, Card, Empty, ErrorBox, PageHeader, Spinner, Value } from "../components/ui";
import { fmtPk, fmtTime } from "../format";
import { useUI } from "../ui-context";

export function RowHistoryPage({ schema, table, pk }: { schema: string; table: string; pk: string }) {
  const ui = useUI();
  let parsed: Row | null = null;
  try {
    parsed = JSON.parse(pk) as Row;
  } catch {
    parsed = null;
  }
  const q = useQuery({
    queryKey: ["row", schema, table, pk],
    queryFn: () => api.rowHistory(schema, table, parsed!),
    enabled: parsed !== null,
  });
  const story = useMutation({ mutationFn: () => api.rowStory(schema, table, parsed!) });
  const h = q.data;
  if (parsed === null) return <ErrorBox error="The pk in the URL is not valid JSON." />;

  return (
    <>
      <PageHeader
        title={`${schema}.${table} · ${fmtPk(parsed)}`}
        subtitle="Every version of this row, oldest first (follows primary-key changes)."
        actions={
          <Button variant="primary" onClick={() => story.mutate()} disabled={story.isPending || !h}>
            {story.isPending ? "Writing…" : "✦ Tell me the story"}
          </Button>
        }
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {story.error && <ErrorBox error={story.error} />}
      {story.data && (
        <Card className="mb-5 border-l-4 border-l-violet-500 px-5 py-4">
          <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-400">
            Story {story.data.source === "template" && "· (no LLM reachable: generated from the history)"}
          </p>
          <p className="whitespace-pre-line text-sm leading-relaxed text-slate-800">{story.data.narrative}</p>
        </Card>
      )}
      {h && (
        <>
          <Card className="mb-5 px-5 py-4">
            <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-400">
              Now · {h.exists ? "exists" : "does not exist"}
            </p>
            {h.current ? (
              <div className="grid grid-cols-2 gap-x-6 gap-y-1 md:grid-cols-3">
                {Object.entries(h.current).map(([k, v]) => (
                  <div key={k} className="flex gap-2 text-xs">
                    <span className="font-mono text-slate-500">{k}</span>
                    <Value v={v} />
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-sm text-slate-500">This row was deleted.</p>
            )}
          </Card>
          {h.versions.length === 0 && <Empty title="No captured history for this row (it existed before tracking started)." />}
          <ol className="relative space-y-4 border-l-2 border-slate-200 pl-6">
            {h.versions.map((v) => (
              <li key={v.id} className="relative">
                <span className="absolute -left-[33px] top-3 h-4 w-4 rounded-full border-2 border-white bg-slate-400 ring-2 ring-slate-200" />
                <Card className="px-4 py-3">
                  <div className="mb-2 flex flex-wrap items-center gap-3">
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-semibold text-slate-700">{v.op}</span>
                    <ActorChip actor={v.actor} kind={v.actor_kind} />
                    <span className="text-xs text-slate-500">{fmtTime(v.changed_at)}</span>
                    <button type="button" className="font-mono text-xs text-blue-700 hover:underline" onClick={() => ui.openTx(v.txid)}>
                      tx {v.txid}
                    </button>
                    {v.tx_size > 1 && (
                      <span className="text-xs text-slate-500">with {v.tx_size - 1} other change(s) in {v.tx_tables.join(", ")}</span>
                    )}
                    <span className="ml-auto font-mono text-[11px] text-slate-400">#{v.id}</span>
                  </div>
                  <Diff diff={v.diff} onlyChanged={v.op === "UPDATE"} />
                </Card>
              </li>
            ))}
          </ol>
        </>
      )}
    </>
  );
}
