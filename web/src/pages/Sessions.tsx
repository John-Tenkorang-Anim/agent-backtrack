import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { ActorChip, Button, Code, Empty, ErrorBox, FlagBadges, OpCountsText, PageHeader, Spinner, TABLE, TD, TH } from "../components/ui";
import { fmtStamp } from "../format";
import { useUI } from "../ui-context";

export function SessionsPage() {
  const ui = useUI();
  const q = useQuery({ queryKey: ["sessions"], queryFn: api.sessions });
  return (
    <>
      <PageHeader
        title="Sessions"
        subtitle="Work tagged with a session id by agents and apps (the SDK's agent_session). Undo a whole session at once."
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data?.length === 0 && (
        <Empty title="No sessions yet.">
          Tag changes with <Code>agent_session(conn, actor=..., session_id=...)</Code> from <Code>backtrack.sdk</Code>, or
          run <Code>bash demo/run_demo.sh</Code>.
        </Empty>
      )}
      {!!q.data?.length && (
        <table className={TABLE}>
          <thead>
            <tr>
              <th className={TH}>Session</th>
              <th className={TH}>Actor</th>
              <th className={TH}>Active</th>
              <th className={TH}>Rows</th>
              <th className={TH}>Flags</th>
              <th className={TH} />
            </tr>
          </thead>
          <tbody>
            {q.data.map((s) => (
              <tr key={s.session_id}>
                <td className={TD}>
                  <a
                    className="font-mono text-xs text-neutral-900 hover:underline"
                    href={`#/timeline?session_id=${encodeURIComponent(s.session_id)}`}
                  >
                    {s.session_id}
                  </a>
                  <div className="text-xs text-neutral-500">
                    {s.transactions} transactions
                    {s.undone_by && (
                      <>
                        {" · "}
                        <a href="#/undos" className="text-emerald-700 hover:underline">
                          undone
                        </a>
                      </>
                    )}
                  </div>
                </td>
                <td className={TD}>
                  <ActorChip actor={s.actor} kind={s.actor_kind} />
                </td>
                <td className={`${TD} whitespace-nowrap font-mono text-xs text-neutral-500`}>
                  {fmtStamp(s.first_seen)}
                  <br />
                  {fmtStamp(s.last_seen)}
                </td>
                <td className={TD}>
                  <OpCountsText {...s.counts} />
                </td>
                <td className={TD}>
                  <FlagBadges flags={s.flags} />
                  {s.blocked_attempts > 0 && (
                    <div className="text-xs text-red-700">
                      {s.blocked_attempts} blocked {s.blocked_attempts === 1 ? "statement" : "statements"}
                    </div>
                  )}
                </td>
                <td className={`${TD} text-right`}>
                  <Button
                    onClick={() =>
                      ui.openUndo({
                        selector: { session_id: s.session_id },
                        title: s.is_undo ? "this undo" : `session ${s.session_id}`,
                      })
                    }
                  >
                    {s.is_undo ? "Undo this undo" : "Undo session"}
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
