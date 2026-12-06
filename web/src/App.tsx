import { useCallback, useMemo, useState } from "react";
import { Layout } from "./components/Layout";
import { Toasts } from "./components/Toasts";
import { TransactionDrawer } from "./components/TransactionDrawer";
import { UndoPreviewModal } from "./components/UndoPreviewModal";
import { useLiveStream } from "./live";
import { AskPage } from "./pages/Ask";
import { GuardrailsPage } from "./pages/Guardrails";
import { RowHistoryPage } from "./pages/RowHistory";
import { SessionsPage } from "./pages/Sessions";
import { TablesPage } from "./pages/Tables";
import { TimelinePage } from "./pages/Timeline";
import { UndosPage } from "./pages/Undos";
import { useRoute } from "./router";
import { type ToastSpec, type UI, UIContext, type UndoRequest } from "./ui-context";

export default function App() {
  const route = useRoute();
  const { connected, fresh } = useLiveStream();
  const [txid, setTxid] = useState<number | null>(null);
  const [undo, setUndo] = useState<UndoRequest | null>(null);
  const [toasts, setToasts] = useState<(ToastSpec & { id: number })[]>([]);

  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const ui: UI = useMemo(
    () => ({
      openTx: (id) => setTxid(id),
      openUndo: (req) => {
        setTxid(null);
        setUndo(req);
      },
      toast: (t) => {
        const id = Date.now() + Math.random();
        setToasts((prev) => [...prev, { ...t, id }]);
        window.setTimeout(() => dismiss(id), 15000);
      },
    }),
    [dismiss],
  );

  let page;
  switch (route.segments[0]) {
    case "sessions":
      page = <SessionsPage />;
      break;
    case "tables":
      page = <TablesPage />;
      break;
    case "ask":
      page = <AskPage />;
      break;
    case "undos":
      page = <UndosPage />;
      break;
    case "guardrails":
      page = <GuardrailsPage />;
      break;
    case "rows":
      page = (
        <RowHistoryPage
          key={route.path + route.query.toString()}
          schema={route.segments[1]}
          table={route.segments[2]}
          pk={route.query.get("pk") ?? "{}"}
        />
      );
      break;
    default:
      page = (
        <TimelinePage
          key={route.query.get("session_id") ?? ""}
          fresh={fresh}
          initialSession={route.query.get("session_id")}
        />
      );
  }

  return (
    <UIContext.Provider value={ui}>
      <Layout path={route.path} live={connected}>
        {page}
      </Layout>
      {txid !== null && <TransactionDrawer txid={txid} onClose={() => setTxid(null)} />}
      {undo && <UndoPreviewModal request={undo} onClose={() => setUndo(null)} />}
      <Toasts toasts={toasts} dismiss={dismiss} />
    </UIContext.Provider>
  );
}
