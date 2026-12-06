import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ActorKind, type TimelineFilters, type Transaction } from "../api";
import { ActorChip, Button, Code, Empty, ErrorBox, FlagBadges, OpCountsText, PageHeader, Spinner } from "../components/ui";
import { fmtTime, timeAgo } from "../format";
import { useUI } from "../ui-context";

const BORDER: Record<ActorKind, string> = {
  human: "border-l-blue-500",
  app: "border-l-slate-400",
  agent: "border-l-violet-500",
  backtrack: "border-l-emerald-500",
};

function TxCard({ tx, isNew }: { tx: Transaction; isNew: boolean }) {
  const ui = useUI();
  const flagged = tx.flags.length > 0;
  return (
    <button
      type="button"
      onClick={() => ui.openTx(tx.txid)}
      className={`block w-full rounded-xl border-l-4 bg-white px-4 py-3 text-left shadow-sm ring-1 transition hover:shadow-md ${
        flagged ? "border-l-red-500 ring-red-300" : `${BORDER[tx.actor_kind]} ring-slate-200`
      } ${isNew ? "animate-slide-in" : ""}`}
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <ActorChip actor={tx.actor} kind={tx.actor_kind} />
        <span className="text-xs text-slate-500" title={fmtTime(tx.started_at)}>
          {fmtTime(tx.started_at)} · {timeAgo(tx.started_at)}
        </span>
        <OpCountsText {...tx.counts} />
        <span className="truncate text-xs text-slate-600">{tx.tables.map((t) => t.replace(/^public\./, "")).join(", ")}</span>
        <span className="ml-auto font-mono text-[11px] text-slate-400">tx {tx.txid}</span>
      </div>
      {(flagged || tx.session_id) && (
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <FlagBadges flags={tx.flags} />
          {tx.session_id && (
            <span className="text-[11px] text-slate-500">
              session <span className="font-mono">{tx.session_id}</span>
            </span>
          )}
        </div>
      )}
      {flagged && <p className="mt-1.5 text-xs text-red-700">{tx.flags[0].reason}</p>}
    </button>
  );
}

export function TimelinePage({ fresh, initialSession }: { fresh: Set<number>; initialSession?: string | null }) {
  const [filters, setFilters] = useState<TimelineFilters>({ kind: "", session_id: initialSession ?? "" });
  const q = useInfiniteQuery({
    queryKey: ["timeline", filters],
    queryFn: ({ pageParam }) => api.timeline(filters, pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const txs = q.data?.pages.flatMap((p) => p.transactions) ?? [];
  const set = (patch: Partial<TimelineFilters>) => setFilters((f) => ({ ...f, ...patch }));
  const input = "rounded-lg border-0 px-3 py-1.5 text-sm ring-1 ring-inset ring-slate-300 focus:ring-2 focus:ring-slate-500";

  return (
    <>
      <PageHeader
        title="Timeline"
        subtitle="Every committed transaction on tracked tables, newest first. Click one to see the changes and undo it."
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <input className={input} placeholder="Actor" value={filters.actor ?? ""} onChange={(e) => set({ actor: e.target.value })} />
        <select className={input} value={filters.kind ?? ""} onChange={(e) => set({ kind: e.target.value as ActorKind | "" })}>
          <option value="">All kinds</option>
          <option value="human">Human</option>
          <option value="app">App</option>
          <option value="agent">Agent</option>
          <option value="backtrack">Undo</option>
        </select>
        <input className={input} placeholder="Session" value={filters.session_id ?? ""} onChange={(e) => set({ session_id: e.target.value })} />
        <input className={input} placeholder="Table" value={filters.table ?? ""} onChange={(e) => set({ table: e.target.value })} />
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input type="checkbox" checked={!!filters.flagged_only} onChange={(e) => set({ flagged_only: e.target.checked })} />
          Flagged only
        </label>
      </div>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.isSuccess && txs.length === 0 && (
        <Empty title="No changes yet.">
          Run <Code>python demo/seed.py</Code> then <Code>python demo/buggy_agent.py</Code>, or{" "}
          <Code>bash demo/run_demo.sh</Code>. Changes to tracked tables appear here live.
        </Empty>
      )}
      <div className="space-y-2">
        {txs.map((tx) => (
          <TxCard key={tx.txid} tx={tx} isNew={fresh.has(tx.txid)} />
        ))}
      </div>
      {q.hasNextPage && (
        <div className="mt-4 text-center">
          <Button onClick={() => void q.fetchNextPage()} disabled={q.isFetchingNextPage}>
            {q.isFetchingNextPage ? "Loading…" : "Load older"}
          </Button>
        </div>
      )}
    </>
  );
}
