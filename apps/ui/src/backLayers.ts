import { useCallback, useEffect, useRef } from "react";

/**
 * In-app Back layers on top of browser history (#1120):
 * - Opening a layer pushes a same-URL history entry tagged with a unique `doktokLayer` token.
 * - Hardware Back / browser Back / swipe-back (`popstate`) closes only the layer(s) above the
 *   popped-to entry (LIFO), instead of exiting the app or skipping past the open screen.
 * - Closing via the UI close button (`close()` from useBackLayer) calls history.back() when its
 *   entry is on top so UI buttons and hardware Back share one code path.
 * - `hashchange` is also observed so clicking a top-level tab while a layer is open releases it
 *   without trapping history.
 */

const entries = new Map<string, () => void>();
let order: string[] = [];
let listenerInstalled = false;
let counter = 0;

function handlePopOrHash() {
  const raw = window.history.state as { doktokLayer?: unknown } | null;
  const current = typeof raw?.doktokLayer === "string" ? raw.doktokLayer : null;
  const kept = new Set<string>();
  if (current !== null) {
    const idx = order.indexOf(current);
    if (idx >= 0) {
      for (let i = 0; i <= idx; i++) kept.add(order[i]);
    }
  }

  const toClose = order.filter((t) => !kept.has(t));
  if (toClose.length === 0) return;

  // Remove BEFORE invoking callbacks so React effect cleanups become no-ops (no double history ops).
  const fns: (() => void)[] = [];
  for (const t of toClose) {
    const fn = entries.get(t);
    if (fn) fns.push(fn);
    entries.delete(t);
  }
  order = order.filter((t) => kept.has(t));

  for (let i = fns.length - 1; i >= 0; i--) fns[i]();
}

function pushLayer(token: string, onClose: () => void) {
  window.history.pushState({ doktokLayer: token }, "", window.location.href);
  entries.set(token, onClose);
  order.push(token);
  if (!listenerInstalled) {
    window.addEventListener("popstate", handlePopOrHash);
    window.addEventListener("hashchange", handlePopOrHash);
    listenerInstalled = true;
  }
}

function releaseLayer(token: string) {
  if (!entries.has(token)) return; // already closed by history traversal
  entries.delete(token);
  order = order.filter((t) => t !== token);
  // If this layer's history entry is still the current top entry, clear its marker so Back from here
  // lands directly on the real underlying entry instead of a dead layer token.
  const raw = window.history.state as { doktokLayer?: unknown } | null;
  if (raw?.doktokLayer === token) {
    window.history.replaceState(null, "", window.location.href);
  }
}

export function useBackLayer(
  open: boolean,
  onClose: () => void,
  label: string,
): () => void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const tokenRef = useRef<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const token = `${label}-${++counter}`;
    tokenRef.current = token;
    pushLayer(token, () => onCloseRef.current());
    return () => {
      if (tokenRef.current === token) tokenRef.current = null;
      releaseLayer(token);
    };
  }, [open, label]);

  return useCallback(() => {
    const token = tokenRef.current;
    if (!token) {
      onCloseRef.current();
      return;
    }
    const raw = window.history.state as { doktokLayer?: unknown } | null;
    if (raw?.doktokLayer === token && order[order.length - 1] === token) {
      window.history.back();
    } else {
      releaseLayer(token);
      tokenRef.current = null;
      onCloseRef.current();
    }
  }, []);
}

/** Test-only reset of module-level stack state (listeners stay idempotent). */
export function _resetBackLayersForTests() {
  entries.clear();
  order = [];
}
