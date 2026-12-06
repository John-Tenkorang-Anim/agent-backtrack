import type { ReactNode } from "react";
import type { ActorKind, Flag, Json } from "../api";
import { fmtValue } from "../format";

export const KIND_STYLE: Record<ActorKind, string> = {
  human: "bg-blue-50 text-blue-700 ring-blue-200",
  app: "bg-slate-100 text-slate-700 ring-slate-300",
  agent: "bg-violet-50 text-violet-700 ring-violet-200",
  backtrack: "bg-emerald-50 text-emerald-700 ring-emerald-200",
};

export const KIND_DOT: Record<ActorKind, string> = {
  human: "bg-blue-500",
  app: "bg-slate-500",
  agent: "bg-violet-500",
  backtrack: "bg-emerald-500",
};

const KIND_LABEL: Record<ActorKind, string> = {
  human: "human",
  app: "app",
  agent: "AI agent",
  backtrack: "undo",
};

export function ActorChip({ actor, kind }: { actor: string; kind: ActorKind }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${KIND_STYLE[kind]}`}
      title={`${actor} (${kind})`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${KIND_DOT[kind]}`} />
      {actor}
      <span className="opacity-60">· {KIND_LABEL[kind]}</span>
    </span>
  );
}

const FLAG_LABEL: Record<string, string> = {
  mass_change: "Mass change",
  mass_delete: "Mass delete",
  zeroed_values: "Zeroed values",
  many_tables: "Many tables",
  agent_destructive_attempt: "Blocked attempt",
};

export function FlagBadges({ flags }: { flags: Flag[] }) {
  if (!flags.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {flags.map((f) => (
        <span
          key={f.code}
          title={f.reason}
          className="inline-flex items-center gap-1 rounded-md bg-red-50 px-2 py-0.5 text-xs font-medium text-red-700 ring-1 ring-inset ring-red-200"
        >
          <span aria-hidden>⚑</span> {FLAG_LABEL[f.code] ?? f.code}
        </span>
      ))}
    </div>
  );
}

export function OpCountsText({ insert, update, delete: del }: { insert: number; update: number; delete: number }) {
  return (
    <span className="font-mono text-xs tabular-nums">
      <span className="text-emerald-700">+{insert}</span>{" "}
      <span className="text-amber-700">~{update}</span>{" "}
      <span className="text-red-700">−{del}</span>
    </span>
  );
}

type Variant = "primary" | "secondary" | "danger" | "ghost" | "success";
const VARIANT: Record<Variant, string> = {
  primary: "bg-slate-900 text-white hover:bg-slate-700 disabled:bg-slate-400",
  secondary: "bg-white text-slate-800 ring-1 ring-inset ring-slate-300 hover:bg-slate-50 disabled:text-slate-400",
  danger: "bg-red-600 text-white hover:bg-red-500 disabled:bg-red-300",
  success: "bg-emerald-600 text-white hover:bg-emerald-500 disabled:bg-emerald-300",
  ghost: "text-slate-600 hover:bg-slate-100 disabled:text-slate-300",
};

export function Button({
  children,
  variant = "secondary",
  className = "",
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  return (
    <button
      type="button"
      className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:cursor-not-allowed ${VARIANT[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`rounded-xl bg-white shadow-sm ring-1 ring-slate-200 ${className}`}>{children}</div>;
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
      <p className="font-medium text-slate-800">{title}</p>
      {children && <div className="mx-auto mt-2 max-w-md text-sm text-slate-500">{children}</div>}
    </div>
  );
}

export function Spinner({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 py-6 text-sm text-slate-500">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-slate-700" />
      {label}
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error);
  return (
    <div className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800 ring-1 ring-red-200">
      {message}
    </div>
  );
}

export function Code({ children }: { children: ReactNode }) {
  return <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[0.85em] text-slate-800">{children}</code>;
}

export function Value({ v, muted = false }: { v: Json | undefined; muted?: boolean }) {
  if (v === null || v === undefined) {
    return <span className="font-mono text-xs italic text-slate-400">NULL</span>;
  }
  const text = fmtValue(v);
  return (
    <span className={`break-all font-mono text-xs ${muted ? "text-slate-500" : "text-slate-800"}`} title={text}>
      {text.length > 120 ? `${text.slice(0, 120)}…` : text}
    </span>
  );
}

export function CopyButton({ text }: { text: string }) {
  return (
    <Button variant="ghost" className="!px-2 !py-1 text-xs" onClick={() => void navigator.clipboard.writeText(text)}>
      Copy
    </Button>
  );
}

export function CodeBlock({ code }: { code: string }) {
  return (
    <div className="relative">
      <div className="absolute right-2 top-2">
        <CopyButton text={code} />
      </div>
      <pre className="max-h-80 overflow-auto rounded-lg bg-slate-900 p-4 pr-16 font-mono text-xs leading-relaxed text-slate-100">
        {code}
      </pre>
    </div>
  );
}
