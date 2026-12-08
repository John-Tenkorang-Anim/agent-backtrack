import type { FieldDiff, Json, Row } from "../api";
import { Value } from "./ui";

// Field-level diff: before -> after. Changed fields get a faint highlight; the old value is struck.
export function Diff({ diff, onlyChanged = false }: { diff: FieldDiff[]; onlyChanged?: boolean }) {
  const rows = onlyChanged ? diff.filter((d) => d.changed) : diff;
  return (
    <table className="w-full table-fixed border-collapse text-left">
      <thead>
        <tr className="text-xs text-neutral-400">
          <th className="w-1/4 py-1 pr-2 font-normal">Column</th>
          <th className="w-[37.5%] py-1 pr-2 font-normal">Before</th>
          <th className="w-[37.5%] py-1 font-normal">After</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((d) => (
          <tr key={d.column} className={`border-t border-neutral-100 text-xs leading-5 ${d.changed ? "bg-yellow-50" : ""}`}>
            <td className="py-1 pr-2 align-top font-mono text-xs text-neutral-600">{d.column}</td>
            <td className={`py-1 pr-2 align-top ${d.changed ? "line-through decoration-neutral-400" : ""}`}>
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
