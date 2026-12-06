import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

// Subscribes to /api/stream (SSE). Each committed transaction invalidates the list queries;
// returns the connection state and the txids that arrived live (for the slide-in animation).
export function useLiveStream() {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  const [fresh, setFresh] = useState<Set<number>>(new Set());
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    const es = new EventSource("/api/stream");
    es.addEventListener("ready", () => setConnected(true));
    es.addEventListener("tx", (e) => {
      const { txid } = JSON.parse((e as MessageEvent).data) as { txid: number };
      setFresh((prev) => new Set(prev).add(txid));
      // Coalesce bursts (a demo agent commits many transactions quickly).
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => {
        void qc.invalidateQueries({ queryKey: ["timeline"] });
        void qc.invalidateQueries({ queryKey: ["sessions"] });
        void qc.invalidateQueries({ queryKey: ["tables"] });
        void qc.invalidateQueries({ queryKey: ["guardrails"] });
      }, 250);
    });
    es.onerror = () => setConnected(false);
    es.onopen = () => setConnected(true);
    return () => {
      window.clearTimeout(timer.current);
      es.close();
    };
  }, [qc]);

  return { connected, fresh };
}
