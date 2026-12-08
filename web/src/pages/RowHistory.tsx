import { useMutation, useQuery } from "@tanstack/react-query";
import { api, type Row } from "../api";
import { OP_TEXT } from "../components/TransactionDrawer";
import { Diff } from "../components/Diff";
import { ActorChip, Button, Empty, ErrorBox, Label, PageHeader, Prose, Spinner, Value } from "../components/ui";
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
        title={`${schema}.${table} ${fmtPk(parsed)}`}
        subtitle="Every version of this row, oldest first. Follows the row through primary-key changes."
        actions={
          <Button onClick={() => story.mutate()} disabled={story.isPending || !h}>
            {story.isPending ? "Writing…" : "Tell me the story"}
          </Button>
        }
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {story.error && <ErrorBox error={story.error} />}
      {story.data && (
        <section className="mb-8">
          <Label>
            Story
            {story.data.source === "template" && (
              <span className="font-normal text-neutral-400"> (no model reachable, so this is written from a template)</span>
            )}
          </Label>
          <Prose>{story.data.narrative}</Prose>
        </section>
      )}
      {h && (
        <>
          <section className="mb-8">
            <Label>{h.exists ? "Current values" : "Current values: the row no longer exists"}</Label>
            {h.current && (
              <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-1 rounded-md border border-neutral-200 px-4 py-3 sm:grid-cols-[max-content_1fr_max-content_1fr]">
                {Object.entries(h.current).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="font-mono text-xs leading-5 text-neutral-500">{k}</dt>
                    <dd className="min-w-0 text-xs leading-5">
                      <Value v={v} />
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </section>

          <Label>Versions</Label>
          {h.versions.length === 0 && (
            <Empty title="No captured history for this row.">It existed before tracking started and hasn't changed since.</Empty>
          )}
          <ol className="border-t border-neutral-200">
            {h.versions.map((v) => (
              <li key={v.id} className="border-b border-neutral-200 py-3">
                <div className="mb-2 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-[13px]">
                  <span className={`font-mono text-xs font-medium ${OP_TEXT[v.op]}`}>{v.op}</span>
                  <ActorChip actor={v.actor} kind={v.actor_kind} />
                  <span className="text-neutral-500">{fmtTime(v.changed_at)}</span>
                  <button
                    type="button"
                    className="font-mono text-xs text-neutral-600 underline decoration-neutral-300 underline-offset-2 hover:text-neutral-900"
                    onClick={() => ui.openTx(v.txid)}
                  >
                    tx {v.txid}
                  </button>
                  {v.tx_size > 1 && (
                    <span className="text-xs text-neutral-500">
                      with {v.tx_size - 1} other {v.tx_size === 2 ? "change" : "changes"} in {v.tx_tables.join(", ")}
                    </span>
                  )}
                  <span className="ml-auto font-mono text-xs text-neutral-400">#{v.id}</span>
                </div>
                <Diff diff={v.diff} onlyChanged={v.op === "UPDATE"} />
              </li>
            ))}
          </ol>
        </>
      )}
    </>
  );
}
