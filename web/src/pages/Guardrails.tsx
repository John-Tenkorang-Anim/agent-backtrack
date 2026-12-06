import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type AgentRole } from "../api";
import { Button, Card, Code, Empty, ErrorBox, PageHeader, Spinner } from "../components/ui";
import { fmtTime } from "../format";
import { useUI } from "../ui-context";

function PolicyRow({ role }: { role: AgentRole }) {
  const qc = useQueryClient();
  const ui = useUI();
  const [rows, setRows] = useState(role.max_rows);
  const [ddl, setDdl] = useState(role.allow_ddl);
  const [trunc, setTrunc] = useState(role.allow_truncate);
  const dirty = rows !== role.max_rows || ddl !== role.allow_ddl || trunc !== role.allow_truncate;
  const save = useMutation({
    mutationFn: () => api.setPolicy(role.role, { max_rows_per_statement: rows, allow_ddl: ddl, allow_truncate: trunc }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["guardrails"] });
      ui.toast({ tone: "success", message: `Policy for ${role.role} saved.` });
    },
  });
  return (
    <tr>
      <td className="px-4 py-2 font-mono text-xs">
        {role.role}
        {!role.has_own_policy && <span className="ml-2 text-[11px] text-slate-400">(default)</span>}
      </td>
      <td className="px-4 py-2">
        <input
          type="number"
          min={1}
          value={rows}
          onChange={(e) => setRows(Math.max(1, Number(e.target.value)))}
          className="w-24 rounded-md border-0 px-2 py-1 text-sm ring-1 ring-inset ring-slate-300"
        />
      </td>
      <td className="px-4 py-2">
        <input type="checkbox" checked={ddl} onChange={(e) => setDdl(e.target.checked)} />
      </td>
      <td className="px-4 py-2">
        <input type="checkbox" checked={trunc} onChange={(e) => setTrunc(e.target.checked)} />
      </td>
      <td className="px-4 py-2 text-right">
        <Button variant="primary" className="!py-1 text-xs" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
        {save.error && <div className="text-xs text-red-700">{(save.error as Error).message}</div>}
      </td>
    </tr>
  );
}

export function GuardrailsPage() {
  const q = useQuery({ queryKey: ["guardrails"], queryFn: api.guardrails });
  const g = q.data;
  const defaults = g?.policies.find((p) => p.role_name === "backtrack_agent");
  return (
    <>
      <PageHeader
        title="Guardrails"
        subtitle="Agent roles (members of backtrack_agent) can't run DDL or TRUNCATE, and each UPDATE/DELETE is capped."
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {g && (
        <div className="space-y-6">
          {!g.ddl_event_trigger && (
            <div className="rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900 ring-1 ring-amber-200">
              The DDL event trigger isn't installed (it needs a superuser). Privileges still stop agents from altering
              tables they don't own.
            </div>
          )}
          <Card>
            <table className="w-full text-left text-sm">
              <thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-4 py-2 font-medium">Agent role</th>
                  <th className="px-4 py-2 font-medium">Max rows / statement</th>
                  <th className="px-4 py-2 font-medium">Allow DDL</th>
                  <th className="px-4 py-2 font-medium">Allow TRUNCATE</th>
                  <th className="px-4 py-2" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {defaults && (
                  <PolicyRow
                    key={`backtrack_agent-${defaults.max_rows_per_statement}`}
                    role={{
                      role: "backtrack_agent",
                      max_rows: defaults.max_rows_per_statement,
                      allow_ddl: defaults.allow_ddl,
                      allow_truncate: defaults.allow_truncate,
                      has_own_policy: true,
                    }}
                  />
                )}
                {g.agent_roles.map((r) => (
                  <PolicyRow key={`${r.role}-${r.max_rows}-${r.allow_ddl}-${r.allow_truncate}`} role={r} />
                ))}
              </tbody>
            </table>
            <p className="px-4 py-2 text-[11px] text-slate-400">
              <Code>backtrack_agent</Code> is the default for every agent login without its own policy.
            </p>
          </Card>
          <div>
            <h2 className="mb-2 text-sm font-semibold text-slate-800">Blocked attempts</h2>
            {g.blocked_attempts.length === 0 ? (
              <Empty title="Nothing blocked yet.">
                Agents using <Code>agent_session</Code> get their blocked statements logged here.
              </Empty>
            ) : (
              <div className="space-y-2">
                {g.blocked_attempts.map((b) => (
                  <Card key={b.id} className="border-l-4 border-l-red-500 px-4 py-3">
                    <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
                      <span className="font-mono text-slate-800">{b.db_role}</span>
                      {b.actor && <span>as {b.actor}</span>}
                      {b.session_id && (
                        <span>
                          session <span className="font-mono">{b.session_id}</span>
                        </span>
                      )}
                      <span>{fmtTime(b.at)}</span>
                      <span className="ml-auto font-mono">{b.sqlstate}</span>
                    </div>
                    <p className="mt-1 text-sm text-red-800">{b.message}</p>
                    {b.statement && <pre className="mt-1 overflow-x-auto rounded bg-slate-50 px-2 py-1 font-mono text-xs">{b.statement}</pre>}
                  </Card>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
}
