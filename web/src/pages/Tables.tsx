import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type TableInfo } from "../api";
import { Button, Card, Code, Empty, ErrorBox, PageHeader, Spinner } from "../components/ui";
import { fmtTime } from "../format";
import { useUI } from "../ui-context";

function TableList({ title, rows, action }: { title: string; rows: TableInfo[]; action?: (t: TableInfo) => React.ReactNode }) {
  return (
    <div>
      <h2 className="mb-2 text-sm font-semibold text-slate-800">
        {title} <span className="font-normal text-slate-400">({rows.length})</span>
      </h2>
      <Card>
        <table className="w-full text-left text-sm">
          <tbody className="divide-y divide-slate-100">
            {rows.map((t) => (
              <tr key={`${t.schema_name}.${t.table_name}`}>
                <td className="px-4 py-2 font-mono text-xs">
                  {t.schema_name}.{t.table_name}
                </td>
                <td className="px-4 py-2 text-xs text-slate-500">
                  {t.pk_cols.length ? `PK (${t.pk_cols.join(", ")})` : <span className="text-red-600">{t.reason}</span>}
                </td>
                <td className="px-4 py-2 text-xs text-slate-500">~{t.row_estimate.toLocaleString()} rows</td>
                <td className="px-4 py-2 text-xs text-slate-500">
                  {t.changes !== undefined && `${t.changes.toLocaleString()} changes`}
                  {t.last_change && ` · last ${fmtTime(t.last_change)}`}
                </td>
                <td className="px-4 py-2 text-right">{action?.(t)}</td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td className="px-4 py-4 text-center text-xs text-slate-400">None</td>
              </tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

export function TablesPage() {
  const qc = useQueryClient();
  const ui = useUI();
  const q = useQuery({ queryKey: ["tables"], queryFn: api.tables });
  const track = useMutation({
    mutationFn: (t: TableInfo) => api.track(t.schema_name, t.table_name),
    onSuccess: (data) => {
      qc.setQueryData(["tables"], data);
      void qc.invalidateQueries({ queryKey: ["health"] });
      ui.toast({ tone: "success", message: "Table tracked. Its changes are captured from now on." });
    },
  });
  const t = q.data;
  return (
    <>
      <PageHeader title="Tables" subtitle="Tracked tables have capture and guardrail triggers. Tables need a primary key to be tracked." />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {track.error && <ErrorBox error={track.error} />}
      {t && t.tracked.length === 0 && t.untracked.length === 0 && (
        <Empty title="No tables yet.">
          Run <Code>python demo/seed.py</Code>, or <Code>backtrack track --schema public</Code> for your own schema.
        </Empty>
      )}
      {t && (
        <div className="space-y-6">
          <TableList title="Tracked" rows={t.tracked} />
          <TableList
            title="Not tracked"
            rows={t.untracked}
            action={(row) => (
              <Button className="!py-1 text-xs" disabled={track.isPending} onClick={() => track.mutate(row)}>
                Track
              </Button>
            )}
          />
          <TableList title="Skipped (no primary key)" rows={t.skipped} />
        </div>
      )}
    </>
  );
}
