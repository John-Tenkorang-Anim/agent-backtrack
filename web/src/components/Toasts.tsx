import type { ToastSpec } from "../ui-context";
import { Button } from "./ui";

const TONE = {
  success: "text-neutral-900",
  error: "text-red-800",
  info: "text-neutral-900",
};

export function Toasts({ toasts, dismiss }: { toasts: (ToastSpec & { id: number })[]; dismiss: (id: number) => void }) {
  return (
    <div className="fixed bottom-5 right-5 z-50 flex w-96 flex-col gap-2" role="status">
      {toasts.map((t) => (
        <div key={t.id} className="animate-drawer-in rounded-md border border-neutral-300 bg-white p-3 shadow-lg">
          <div className="flex items-start justify-between gap-3">
            <p className={`text-[13px] ${TONE[t.tone ?? "info"]}`}>{t.message}</p>
            <button
              type="button"
              className="text-xs text-neutral-400 hover:text-neutral-700"
              onClick={() => dismiss(t.id)}
              aria-label="Dismiss"
            >
              Dismiss
            </button>
          </div>
          {(t.action || t.link) && (
            <div className="mt-2.5 flex items-center gap-3">
              {t.action && (
                <Button
                  variant="primary"
                  onClick={() => {
                    dismiss(t.id);
                    t.action!.onClick();
                  }}
                >
                  {t.action.label}
                </Button>
              )}
              {t.link && (
                <a
                  className="text-[13px] text-neutral-600 underline decoration-neutral-300 underline-offset-2 hover:text-neutral-900"
                  href={t.link.href}
                >
                  {t.link.label}
                </a>
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
