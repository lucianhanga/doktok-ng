import { useEffect, useState } from "react";

import { fetchCallerInfo, type CallerInfo } from "./api";

function isCallerInfo(value: unknown): value is CallerInfo {
  return (
    !!value &&
    typeof value === "object" &&
    typeof (value as CallerInfo).role === "string" &&
    typeof (value as CallerInfo).actor_id === "string" &&
    (value as CallerInfo).actor_id.length > 0
  );
}

/** Fetch resolved caller role/actor_id once on mount (best-effort; null while loading or on error). */
export function useCallerInfo(enabled = true): CallerInfo | null {
  const [info, setInfo] = useState<CallerInfo | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    fetchCallerInfo()
      .then((data) => {
        if (!cancelled && isCallerInfo(data)) setInfo(data);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [enabled]);

  return enabled ? info : null;
}
