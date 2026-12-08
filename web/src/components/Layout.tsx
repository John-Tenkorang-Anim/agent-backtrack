import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api, type ActorKind } from "../api";
import { KIND_LABEL, Swatch } from "./ui";

const NAV: [string, string][] = [
  ["/timeline", "Timeline"],
  ["/sessions", "Sessions"],
  ["/undos", "Undo history"],
  ["/ask", "Ask"],
  ["/guardrails", "Guardrails"],
  ["/tables", "Tables"],
];

const KINDS: ActorKind[] = ["human", "app", "agent", "backtrack"];

export function Layout({ path, live, children }: { path: string; live: boolean; children: ReactNode }) {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 15000 });
  const h = health.data;
  const dbOk = h?.database && h.installed;
  const status = dbOk
    ? `Postgres ${h?.server_version?.split(" ")[0] ?? ""}, ${h?.tracked_tables} tables tracked`
    : health.isLoading
      ? "Connecting…"
      : h?.database
        ? "Not installed: run backtrack install"
        : "Database unreachable";

  return (
    <div className="flex min-h-screen">
      <nav className="sticky top-0 flex h-screen w-52 shrink-0 flex-col border-r border-neutral-200 bg-neutral-50">
        <a href="#/timeline" className="block px-5 pb-6 pt-5">
          <span className="block font-mono text-[15px] font-semibold tracking-tight">backtrack</span>
          <span className="block text-xs text-neutral-500">Ctrl+Z for Postgres</span>
        </a>
        <ul className="px-2">
          {NAV.map(([href, label]) => {
            const active = path === href || (href === "/timeline" && path.startsWith("/rows"));
            return (
              <li key={href}>
                <a
                  href={`#${href}`}
                  className={`block rounded-md px-3 py-1.5 text-[13px] ${
                    active ? "bg-neutral-200/70 font-medium text-neutral-900" : "text-neutral-600 hover:text-neutral-900"
                  }`}
                >
                  {label}
                </a>
              </li>
            );
          })}
        </ul>

        <div className="mt-auto space-y-4 px-5 pb-5 text-xs text-neutral-500">
          <ul className="space-y-1">
            {KINDS.map((k) => (
              <li key={k} className="flex items-center gap-2">
                <Swatch kind={k} />
                {KIND_LABEL[k]}
              </li>
            ))}
          </ul>
          <div className="space-y-1 border-t border-neutral-200 pt-3">
            <p className={dbOk ? "" : "text-red-700"} title={h?.error ?? undefined}>
              {status}
            </p>
            <p className="flex items-center gap-1.5">
              <span className={`size-1.5 rounded-full ${live ? "bg-emerald-600" : "bg-neutral-300"}`} />
              {live ? "Live updates on" : "Live updates off"}
            </p>
          </div>
        </div>
      </nav>
      <main className="mx-auto w-full min-w-0 max-w-7xl flex-1 px-8 py-7">{children}</main>
    </div>
  );
}
