import type { FieldDiff, Json, Row } from "../api";
import { Value } from "./ui";

// Field-level diff: before -> after, changed fields highlighted.
export function Diff({ diff, onlyChanged = false }: { diff: FieldDiff[]; onlyChanged?: boolean }) {
  const rows = onlyChanged ? diff.filter((d) => d.changed) : diff;
  return (
    <table className="w-full table-fixed text-left">
      <thead>
        <tr className="text-[11px] uppercase tracking-wide text-slate-400">
          <th className="w-1/4 py-1 pr-2 font-medium">Column</th>
          <th className="w-[37.5%] py-1 pr-2 font-medium">Before</th>
          <th className="w-[37.5%] py-1 font-medium">After</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((d) => (
          <tr key={d.column} className={d.changed ? "bg-amber-50/70" : ""}>
            <td className="py-1 pr-2 align-top font-mono text-xs text-slate-600">{d.column}</td>
            <td className={`py-1 pr-2 align-top ${d.changed ? "line-through decoration-red-300" : ""}`}>
              <Value v={d.before} muted={!d.changed} />
            </td>
            <td className="py-1 align-top">
              <Value v={d.after} muted={!d.changed} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// Compare two row states (e.g. current -> target in the undo preview).
export function rowDiff(before: Row | null, after: Row | null): FieldDiff[] {
  const cols = Array.from(new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]));
  return cols.map((column) => {
    const b: Json = before ? (before[column] ?? null) : null;
    const a: Json = after ? (after[column] ?? null) : null;
    return { column, before: b, after: a, changed: JSON.stringify(b) !== JSON.stringify(a) };
  });
}
