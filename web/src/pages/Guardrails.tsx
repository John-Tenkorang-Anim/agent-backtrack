import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type AgentRole } from "../api";
import { Button, Code, Empty, ErrorBox, Label, PageHeader, Spinner, TABLE, TD, TH } from "../components/ui";
import { fmtStamp } from "../format";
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
      ui.toast({ tone: "success", message: `Saved the policy for ${role.role}.` });
    },
  });
  return (
    <tr>
      <td className={`${TD} font-mono text-xs`}>
        {role.role}
        {!role.has_own_policy && <span className="ml-2 font-sans text-neutral-400">uses the default</span>}
      </td>
      <td className={TD}>
        <input
          type="number"
          min={1}
          value={rows}
          onChange={(e) => setRows(Math.max(1, Number(e.target.value)))}
          aria-label={`Row limit for ${role.role}`}
          className="h-7 w-24 rounded-md border border-neutral-300 px-2 text-[13px] tabular-nums focus:border-neutral-500 focus:outline-none"
        />
      </td>
      <td className={TD}>
        <input type="checkbox" className="accent-neutral-900" checked={ddl} onChange={(e) => setDdl(e.target.checked)} aria-label={`Allow DDL for ${role.role}`} />
      </td>
      <td className={TD}>
        <input type="checkbox" className="accent-neutral-900" checked={trunc} onChange={(e) => setTrunc(e.target.checked)} aria-label={`Allow TRUNCATE for ${role.role}`} />
      </td>
      <td className={`${TD} text-right`}>
        <Button variant={dirty ? "primary" : "secondary"} disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
        {save.error && <div className="mt-1 text-xs text-red-700">{(save.error as Error).message}</div>}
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
        subtitle="Agent roles (members of backtrack_agent) can't run DDL or TRUNCATE, and each UPDATE or DELETE statement is capped."
      />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {g && (
        <div className="space-y-10">
          {!g.ddl_event_trigger && (
            <p className="rounded-md border border-amber-300 px-3 py-2 text-[13px] text-amber-900">
              The DDL event trigger isn't installed (it needs a superuser). Privileges still stop agents from altering
              tables they don't own.
            </p>
          )}
          <section>
            <Label>Policies</Label>
            <table className={TABLE}>
              <thead>
                <tr>
                  <th className={TH}>Agent role</th>
                  <th className={TH}>Max rows per statement</th>
                  <th className={TH}>Allow DDL</th>
                  <th className={TH}>Allow TRUNCATE</th>
                  <th className={TH} />
                </tr>
              </thead>
              <tbody>
                {defaults && (
                  <PolicyRow
                    key={`backtrack_agent-${defaults.max_rows_per_statement}-${defaults.allow_ddl}-${defaults.allow_truncate}`}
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
            <p className="mt-2 text-xs text-neutral-500">
              <Code>backtrack_agent</Code> is the default for every agent login without a policy of its own.
            </p>
          </section>

          <section>
            <Label>Blocked statements</Label>
            {g.blocked_attempts.length === 0 ? (
              <Empty title="Nothing blocked yet.">
                Agents that use <Code>agent_session</Code> have their blocked statements logged here.
              </Empty>
            ) : (
              <table className={TABLE}>
                <thead>
                  <tr>
                    <th className={TH}>When</th>
                    <th className={TH}>Role</th>
                    <th className={TH}>Session</th>
                    <th className={TH}>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {g.blocked_attempts.map((b) => (
                    <tr key={b.id}>
                      <td className={`${TD} whitespace-nowrap font-mono text-xs text-neutral-500`}>{fmtStamp(b.at)}</td>
                      <td className={TD}>
                        <span className="font-mono text-xs">{b.db_role}</span>
                        {b.actor && <div className="text-xs text-neutral-500">as {b.actor}</div>}
                      </td>
                      <td className={`${TD} font-mono text-xs text-neutral-600`}>{b.session_id ?? "—"}</td>
                      <td className={TD}>
                        <p className="text-red-800">{b.message}</p>
                        {b.statement && <p className="mt-0.5 font-mono text-xs text-neutral-600">{b.statement}</p>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        </div>
      )}
    </>
  );
}
