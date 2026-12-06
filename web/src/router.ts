import { useEffect, useState } from "react";

// A tiny hash router: #/timeline, #/rows/public/orders?pk={"id":1}, ...
export interface Route {
  path: string;
  segments: string[];
  query: URLSearchParams;
}

function parse(): Route {
  const raw = window.location.hash.replace(/^#/, "") || "/timeline";
  const [path, search = ""] = raw.split("?");
  return {
    path,
    segments: path.split("/").filter(Boolean).map(decodeURIComponent),
    query: new URLSearchParams(search),
  };
}

export function useRoute(): Route {
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const on = () => setRoute(parse());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export function navigate(path: string): void {
  window.location.hash = path;
}

export function rowHref(schema: string, table: string, pk: unknown): string {
  return `#/rows/${encodeURIComponent(schema)}/${encodeURIComponent(table)}?pk=${encodeURIComponent(JSON.stringify(pk))}`;
}
