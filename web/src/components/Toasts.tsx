import type { ToastSpec } from "../ui-context";
import { Button } from "./ui";

const TONE = {
  success: "ring-emerald-300 bg-white",
  error: "ring-red-300 bg-white",
  info: "ring-slate-300 bg-white",
};

export function Toasts({ toasts, dismiss }: { toasts: (ToastSpec & { id: number })[]; dismiss: (id: number) => void }) {
  return (
    <div className="fixed bottom-5 right-5 z-50 flex w-96 flex-col gap-2">
      {toasts.map((t) => (
        <div key={t.id} className={`animate-drawer-in rounded-xl p-4 shadow-lg ring-1 ${TONE[t.tone ?? "info"]}`}>
          <div className="flex items-start justify-between gap-3">
            <p className="text-sm text-slate-800">
              {t.tone === "success" && <span className="mr-1 text-emerald-600">✓</span>}
              {t.message}
            </p>
            <button type="button" className="text-slate-400 hover:text-slate-600" onClick={() => dismiss(t.id)}>
              ✕
            </button>
          </div>
          {(t.action || t.link) && (
            <div className="mt-3 flex items-center gap-3">
              {t.action && (
                <Button
                  variant="primary"
                  className="!py-1 text-xs"
                  onClick={() => {
                    dismiss(t.id);
                    t.action!.onClick();
                  }}
                >
                  {t.action.label}
                </Button>
              )}
              {t.link && (
                <a className="text-xs font-medium text-blue-700 hover:underline" href={t.link.href}>
                  {t.link.label} →
                </a>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
