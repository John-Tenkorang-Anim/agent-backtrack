import type { Json, Row } from "./api";

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

// Compact, log-style timestamp for dense lists: "Dec 7 17:29:12" (24-hour).
export function fmtStamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const date = d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const time = d.toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return `${date} ${time}`;
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function fmtValue(v: Json | undefined): string {
  if (v === undefined) return "";
  if (v === null) return "NULL";
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

export function fmtPk(pk: Row | null | undefined): string {
  if (!pk) return "";
  const entries = Object.entries(pk);
  if (entries.length === 1) return fmtValue(entries[0][1]);
  return entries.map(([k, v]) => `${k}=${fmtValue(v)}`).join(", ");
}

export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? word : many}`;
}

export function parsePkText(text: string): Row {
  return JSON.parse(text) as Row;
}
