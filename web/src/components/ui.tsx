import type { ReactNode } from "react";
import type { ActorKind, Flag, Json } from "../api";
import { fmtValue } from "../format";

// Actor kind is the one categorical color in the UI, shown as a small square next to a name.
export const KIND_SWATCH: Record<ActorKind, string> = {
  human: "bg-blue-600",
  app: "bg-neutral-400",
  agent: "bg-violet-600",
  backtrack: "bg-emerald-600",
};

export const KIND_LABEL: Record<ActorKind, string> = {
  human: "human",
  app: "app",
  agent: "agent",
  backtrack: "undo",
};

export function Swatch({ kind }: { kind: ActorKind }) {
  return <span aria-hidden className={`inline-block size-2 shrink-0 rounded-[2px] ${KIND_SWATCH[kind]}`} />;
}

export function ActorChip({ actor, kind }: { actor: string; kind: ActorKind }) {
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap" title={`${actor} (${kind})`}>
      <Swatch kind={kind} />
      <span className="font-medium text-neutral-900">{actor}</span>
      <span className="text-neutral-400">{KIND_LABEL[kind]}</span>
    </span>
  );
}

export const FLAG_LABEL: Record<string, string> = {
  mass_change: "mass change",
  mass_delete: "mass delete",
  zeroed_values: "zeroed values",
  many_tables: "many tables",
  agent_destructive_attempt: "blocked attempt",
  truncate: "truncate",
  agent_schema_change: "agent schema change",
};

export function FlagBadges({ flags }: { flags: Flag[] }) {
  if (!flags.length) return null;
  return (
    <span className="text-[13px] text-red-700">
      {flags.map((f, i) => (
        <span key={f.code} title={f.reason}>
          {i > 0 && <span className="text-red-300"> · </span>}
          {FLAG_LABEL[f.code] ?? f.code}
        </span>
      ))}
    </span>
  );
}

export function OpCountsText({ insert, update, delete: del }: { insert: number; update: number; delete: number }) {
  // Zero counts are dimmed so the eye goes to what actually happened.
  const part = (n: number, sign: string, color: string) => (
    <span className={n ? color : "text-neutral-300"}>
      {sign}
      {n}
    </span>
  );
  return (
    <span className="inline-flex gap-2 font-mono text-xs tabular-nums">
      {part(insert, "+", "text-emerald-700")}
      {part(update, "~", "text-amber-700")}
      {part(del, "−", "text-red-700")}
    </span>
  );
}

type Variant = "primary" | "secondary" | "danger" | "ghost" | "success";
const VARIANT: Record<Variant, string> = {
  primary: "border-neutral-900 bg-neutral-900 text-white hover:bg-neutral-700 disabled:border-neutral-300 disabled:bg-neutral-300",
  success: "border-neutral-900 bg-neutral-900 text-white hover:bg-neutral-700 disabled:border-neutral-300 disabled:bg-neutral-300",
  secondary: "border-neutral-300 bg-white text-neutral-800 hover:bg-neutral-50 disabled:text-neutral-400",
  danger: "border-red-700 bg-red-700 text-white hover:bg-red-600 disabled:opacity-50",
  ghost: "border-transparent text-neutral-600 hover:bg-neutral-100 disabled:text-neutral-300",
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
      className={`inline-flex h-7 items-center justify-center gap-1.5 whitespace-nowrap rounded-md border px-2.5 text-[13px] font-medium disabled:cursor-not-allowed ${VARIANT[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`rounded-md border border-neutral-200 bg-white ${className}`}>{children}</div>;
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-lg font-semibold tracking-tight text-neutral-900">{title}</h1>
        {subtitle && <p className="mt-0.5 max-w-2xl text-[13px] text-neutral-500">{subtitle}</p>}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}

// A small heading for a section within a page.
export function Label({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <h2 className={`mb-2 text-[13px] font-medium text-neutral-500 ${className}`}>{children}</h2>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-md border border-neutral-200 px-5 py-8 text-[13px]">
      <p className="font-medium text-neutral-900">{title}</p>
      {children && <div className="mt-1 max-w-xl text-neutral-500">{children}</div>}
    </div>
  );
}

export function Spinner({ label = "Loading…" }: { label?: string }) {
  return <p className="py-6 text-[13px] text-neutral-500">{label}</p>;
}

export function ErrorBox({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error);
  return (
    <div className="rounded-md border border-red-200 bg-red-50/60 px-3 py-2 text-[13px] text-red-800">{message}</div>
  );
}

export function Code({ children }: { children: ReactNode }) {
  return <code className="rounded-sm bg-neutral-100 px-1 py-px font-mono text-[0.9em] text-neutral-800">{children}</code>;
}

export function Value({ v, muted = false }: { v: Json | undefined; muted?: boolean }) {
  if (v === null || v === undefined) {
    return <span className="font-mono text-xs text-neutral-400">null</span>;
  }
  const text = fmtValue(v);
  return (
    <span className={`break-all font-mono text-xs ${muted ? "text-neutral-400" : "text-neutral-900"}`} title={text}>
      {text.length > 120 ? `${text.slice(0, 120)}…` : text}
    </span>
  );
}

export function CopyButton({ text }: { text: string }) {
  return (
    <button
      type="button"
      className="text-xs text-neutral-500 hover:text-neutral-900"
      onClick={() => void navigator.clipboard.writeText(text)}
    >
      Copy
    </button>
  );
}

export function CodeBlock({ code }: { code: string }) {
  return (
    <div className="rounded-md border border-neutral-200 bg-neutral-50">
      <div className="flex justify-end border-b border-neutral-200 px-3 py-1">
        <CopyButton text={code} />
      </div>
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words p-3 font-mono text-xs leading-relaxed text-neutral-800">{code}</pre>
    </div>
  );
}

// Shared table styling: flat, hairline rows, small column labels.
export const TABLE = "w-full border-collapse text-left text-[13px]";
export const TH = "border-b border-neutral-200 px-3 py-2 text-xs font-medium text-neutral-500";
export const TD = "border-b border-neutral-100 px-3 py-2 align-top";

// Plain-English text written for people (Story, Ask answers) is set in a serif.
export function Prose({ children }: { children: ReactNode }) {
  return <p className="max-w-3xl whitespace-pre-line font-serif text-[15px] leading-relaxed text-neutral-900">{children}</p>;
}
