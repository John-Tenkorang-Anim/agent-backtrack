import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api } from "../api";

const NAV: [string, string, string][] = [
  ["/timeline", "Timeline", "⏱"],
  ["/sessions", "Sessions", "◎"],
  ["/tables", "Tables", "▦"],
  ["/ask", "Ask", "?"],
  ["/undos", "Undo history", "↶"],
  ["/guardrails", "Guardrails", "⛨"],
];

export function Layout({ path, live, children }: { path: string; live: boolean; children: ReactNode }) {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 15000 });
  const h = health.data;
  const dbOk = h?.database && h.installed;
  return (
    <div className="flex min-h-screen text-slate-900">
      <nav className="sticky top-0 flex h-screen w-56 shrink-0 flex-col border-r border-slate-200 bg-white">
        <a href="#/timeline" className="flex items-center gap-2 px-5 py-5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-600 text-lg font-bold text-white">
            ↶
          </span>
          <span className="leading-tight">
            <span className="block text-sm font-semibold">Agent Backtrack</span>
            <span className="block text-[11px] text-slate-500">Ctrl+Z for Postgres</span>
          </span>
        </a>
        <ul className="space-y-0.5 px-3">
          {NAV.map(([href, label, icon]) => {
            const active = path === href || (href === "/timeline" && path.startsWith("/rows"));
            return (
              <li key={href}>
                <a
                  href={`#${href}`}
                  className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm ${
                    active ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  <span className="w-4 text-center">{icon}</span>
                  {label}
                </a>
              </li>
            );
          })}
        </ul>
        <div className="mt-auto space-y-1 px-5 py-4 text-[11px] text-slate-400">
          <p>
            <span className="inline-block h-2 w-2 rounded-full bg-blue-500" /> human ·{" "}
            <span className="inline-block h-2 w-2 rounded-full bg-slate-500" /> app
          </p>
          <p>
            <span className="inline-block h-2 w-2 rounded-full bg-violet-500" /> agent ·{" "}
            <span className="inline-block h-2 w-2 rounded-full bg-emerald-500" /> undo
          </p>
        </div>
      </nav>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-12 items-center justify-end gap-5 border-b border-slate-200 bg-white/90 px-6 text-xs backdrop-blur">
          {h?.error && <span className="truncate text-red-600">{h.error}</span>}
          <span className="flex items-center gap-1.5 text-slate-600">
            <span className={`h-2 w-2 rounded-full ${dbOk ? "bg-emerald-500" : health.isLoading ? "bg-slate-300" : "bg-red-500"}`} />
            {dbOk
              ? `Postgres ${h?.server_version?.split(" ")[0] ?? ""} · ${h?.tracked_tables} tracked tables`
              : health.isLoading
                ? "Connecting…"
                : h?.database
                  ? "Not installed: run `backtrack install`"
                  : "Database unreachable"}
          </span>
          <span className="flex items-center gap-1.5 text-slate-600">
            <span className={`relative flex h-2 w-2`}>
              {live && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-75" />}
              <span className={`relative inline-flex h-2 w-2 rounded-full ${live ? "bg-emerald-500" : "bg-slate-300"}`} />
            </span>
            {live ? "Live" : "Offline"}
          </span>
        </header>
        <main className="mx-auto w-full max-w-6xl flex-1 px-6 py-6">{children}</main>
      </div>
    </div>
  );
}
