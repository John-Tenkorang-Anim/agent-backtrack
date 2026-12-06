import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { ActorChip, Button, Code, Empty, ErrorBox, FlagBadges, OpCountsText, PageHeader, Spinner } from "../components/ui";
import { fmtTime } from "../format";
import { useUI } from "../ui-context";

export function SessionsPage() {
  const ui = useUI();
  const q = useQuery({ queryKey: ["sessions"], queryFn: api.sessions });
  return (
    <>
      <PageHeader title="Sessions" subtitle="Agent and app sessions (set with the SDK's agent_session). Undo a whole session at once." />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data?.length === 0 && (
        <Empty title="No sessions yet.">
          Tag changes with <Code>agent_session(conn, actor=..., session_id=...)</Code> from <Code>backtrack.sdk</Code>, or run{" "}
          <Code>python demo/buggy_agent.py</Code>.
        </Empty>
      )}
      {!!q.data?.length && (
        <div className="overflow-hidden rounded-xl bg-white shadow-sm ring-1 ring-slate-200">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-4 py-2 font-medium">Session</th>
                <th className="px-4 py-2 font-medium">Actor</th>
                <th className="px-4 py-2 font-medium">Active</th>
                <th className="px-4 py-2 font-medium">Changes</th>
                <th className="px-4 py-2 font-medium">Flags</th>
                <th className="px-4 py-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {q.data.map((s) => (
                <tr key={s.session_id} className={s.flags.length ? "bg-red-50/40" : ""}>
                  <td className="px-4 py-3">
                    <a className="font-mono text-xs hover:underline" href={`#/timeline?session_id=${encodeURIComponent(s.session_id)}`}>
                      {s.session_id}
                    </a>
                    {s.undone_by && (
                      <a href="#/undos" className="ml-2 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200">
                        undone
                      </a>
                    )}
                    <div className="text-[11px] text-slate-500">{s.transactions} transactions</div>
                  </td>
                  <td className="px-4 py-3">
                    <ActorChip actor={s.actor} kind={s.actor_kind} />
                  </td>
                  <td className="px-4 py-3 text-xs text-slate-600">
                    {fmtTime(s.first_seen)} → {fmtTime(s.last_seen)}
                  </td>
                  <td className="px-4 py-3">
                    <OpCountsText {...s.counts} />
                  </td>
                  <td className="px-4 py-3">
                    <FlagBadges flags={s.flags} />
                    {s.blocked_attempts > 0 && (
                      <div className="mt-1 text-[11px] text-red-700">{s.blocked_attempts} blocked attempt(s)</div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Button
                      variant={s.is_undo ? "secondary" : "primary"}
                      onClick={() =>
                        ui.openUndo({ selector: { session_id: s.session_id }, title: s.is_undo ? "this undo" : `session ${s.session_id}` })
                      }
                    >
                      ↶ {s.is_undo ? "Undo this undo" : "Undo session"}
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
