import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ActorKind, type TimelineFilters, type Transaction } from "../api";
import { ActorChip, Button, Code, Empty, ErrorBox, FlagBadges, OpCountsText, PageHeader, Spinner, TABLE, TD, TH } from "../components/ui";
import { fmtStamp, fmtTime, timeAgo } from "../format";
import { useUI } from "../ui-context";

function TxRow({ tx, isNew }: { tx: Transaction; isNew: boolean }) {
  const ui = useUI();
  const open = () => ui.openTx(tx.txid);
  return (
    <tr
      tabIndex={0}
      onClick={open}
      onKeyDown={(e) => e.key === "Enter" && open()}
      title={`Transaction ${tx.txid}`}
      className={`cursor-pointer hover:bg-neutral-50 focus:bg-neutral-50 focus:outline-none ${isNew ? "animate-arrive" : ""}`}
    >
      <td className={`${TD} whitespace-nowrap font-mono text-xs text-neutral-500`} title={`${fmtTime(tx.started_at)} (${timeAgo(tx.started_at)})`}>
        {fmtStamp(tx.started_at)}
      </td>
      <td className={TD}>
        <ActorChip actor={tx.actor} kind={tx.actor_kind} />
      </td>
      <td className={`${TD} max-w-36 truncate font-mono text-xs text-neutral-600`} title={tx.session_id ?? undefined}>
        {tx.session_id ?? <span className="text-neutral-300">—</span>}
      </td>
      <td className={`${TD} whitespace-nowrap`}>
        {tx.change_count > 0 && <OpCountsText {...tx.counts} />}
        {tx.ddl_count > 0 && (
          <span className="text-xs text-neutral-500">
            {tx.change_count > 0 && " · "}
            {tx.ddl_count} schema change{tx.ddl_count === 1 ? "" : "s"}
          </span>
        )}
      </td>
      <td className={`${TD} max-w-40 truncate text-neutral-600`} title={tx.tables.join(", ")}>
        {tx.tables.map((t) => t.replace(/^public\./, "")).join(", ")}
      </td>
      <td className={`${TD} whitespace-nowrap`}>
        <FlagBadges flags={tx.flags} />
      </td>
    </tr>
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
  const input =
    "h-7 rounded-md border border-neutral-300 bg-white px-2 text-[13px] placeholder:text-neutral-400 focus:border-neutral-500 focus:outline-none";

  return (
    <>
      <PageHeader
        title="Timeline"
        subtitle="Every committed transaction on tracked tables, newest first. Open one to see its changes or undo it."
      />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input className={`${input} w-36`} placeholder="Actor" value={filters.actor ?? ""} onChange={(e) => set({ actor: e.target.value })} />
        <select className={input} value={filters.kind ?? ""} onChange={(e) => set({ kind: e.target.value as ActorKind | "" })}>
          <option value="">Any kind</option>
          <option value="human">Human</option>
          <option value="app">App</option>
          <option value="agent">Agent</option>
          <option value="backtrack">Undo</option>
        </select>
        <input className={`${input} w-44`} placeholder="Session" value={filters.session_id ?? ""} onChange={(e) => set({ session_id: e.target.value })} />
        <input className={`${input} w-32`} placeholder="Table" value={filters.table ?? ""} onChange={(e) => set({ table: e.target.value })} />
        <label className="ml-1 flex items-center gap-1.5 text-[13px] text-neutral-700">
          <input type="checkbox" className="accent-neutral-900" checked={!!filters.flagged_only} onChange={(e) => set({ flagged_only: e.target.checked })} />
          Flagged only
        </label>
      </div>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.isSuccess && txs.length === 0 && (
        <Empty title="No changes yet.">
          Run <Code>bash demo/run_demo.sh</Code> to load the demo, or make changes to a tracked table. They appear here
          as they commit.
        </Empty>
      )}
      {txs.length > 0 && (
        <table className={TABLE}>
          <thead>
            <tr>
              <th className={TH}>Time</th>
              <th className={TH}>Actor</th>
              <th className={TH}>Session</th>
              <th className={TH}>Rows</th>
              <th className={TH}>Tables</th>
              <th className={TH}>Flags</th>
            </tr>
          </thead>
          <tbody>
            {txs.map((tx) => (
              <TxRow key={tx.txid} tx={tx} isNew={fresh.has(tx.txid)} />
            ))}
          </tbody>
        </table>
      )}
      {q.hasNextPage && (
        <div className="mt-4">
          <Button onClick={() => void q.fetchNextPage()} disabled={q.isFetchingNextPage}>
            {q.isFetchingNextPage ? "Loading…" : "Load older"}
          </Button>
        </div>
      )}
    </>
  );
}
