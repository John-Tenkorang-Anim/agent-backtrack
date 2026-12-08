import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type TableInfo } from "../api";
import { Button, Code, Empty, ErrorBox, Label, PageHeader, Spinner, TABLE, TD } from "../components/ui";
import { fmtStamp } from "../format";
import { useUI } from "../ui-context";

function TableList({ title, rows, action }: { title: string; rows: TableInfo[]; action?: (t: TableInfo) => React.ReactNode }) {
  return (
    <section>
      <Label>
        {title} <span className="font-normal text-neutral-400">{rows.length}</span>
      </Label>
      {rows.length === 0 ? (
        <p className="border-t border-neutral-200 py-2 text-[13px] text-neutral-400">None</p>
      ) : (
        <table className={TABLE}>
          <tbody className="border-t border-neutral-200">
            {rows.map((t) => (
              <tr key={`${t.schema_name}.${t.table_name}`}>
                <td className={`${TD} w-1/4 font-mono text-xs`}>
                  {t.schema_name}.{t.table_name}
                </td>
                <td className={`${TD} text-xs text-neutral-500`}>
                  {t.pk_cols.length ? (
                    <>
                      {t.key_index ? (
                        <>
                          unique index <span className="font-mono text-neutral-700">{t.key_index}</span> on{" "}
                        </>
                      ) : (
                        "primary key "
                      )}
                      <span className="font-mono text-neutral-700">{t.pk_cols.join(", ")}</span>
                    </>
                  ) : (
                    <span className="text-red-700">{t.reason}</span>
                  )}
                </td>
                <td className={`${TD} text-xs tabular-nums text-neutral-500`}>~{t.row_estimate.toLocaleString()} rows</td>
                <td className={`${TD} text-xs text-neutral-500`}>
                  {t.changes !== undefined && `${t.changes.toLocaleString()} changes captured`}
                  {t.last_change && `, last ${fmtStamp(t.last_change)}`}
                </td>
                <td className={`${TD} text-right`}>{action?.(t)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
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
      <PageHeader title="Tables" subtitle="Tracked tables have the capture and guardrail triggers installed. A table needs a primary key, or a unique index on NOT NULL columns, to be tracked." />
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {track.error && <ErrorBox error={track.error} />}
      {t && t.tracked.length === 0 && t.untracked.length === 0 && (
        <Empty title="No tables yet.">
          Run <Code>python demo/seed.py</Code>, or <Code>backtrack track --schema public</Code> for your own schema.
        </Empty>
      )}
      {t && (
        <div className="space-y-8">
          <TableList title="Tracked" rows={t.tracked} />
          <TableList
            title="Not tracked"
            rows={t.untracked}
            action={(row) => (
              <Button disabled={track.isPending} onClick={() => track.mutate(row)}>
                Track
              </Button>
            )}
          />
          <TableList title="Skipped (no usable key)" rows={t.skipped} />
        </div>
      )}
    </>
  );
}
