import { createContext, useContext } from "react";
import type { Selector } from "./api";

export interface ToastSpec {
  message: string;
  tone?: "success" | "error" | "info";
  action?: { label: string; onClick: () => void };
  link?: { label: string; href: string };
}

export interface UndoRequest {
  selector: Selector;
  title: string;
}

export interface UI {
  openTx: (txid: number) => void;
  openUndo: (req: UndoRequest) => void;
  toast: (t: ToastSpec) => void;
}

export const UIContext = createContext<UI | null>(null);

export function useUI(): UI {
  const ui = useContext(UIContext);
  if (!ui) throw new Error("useUI outside UIContext");
  return ui;
}
