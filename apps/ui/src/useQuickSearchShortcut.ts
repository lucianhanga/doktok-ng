import { useEffect, useRef } from "react";

import { shouldHandleSlash } from "./quickSearchKeys";

export function useQuickSearchShortcut(open: boolean, onToggle: () => void): void {
  const openRef = useRef(open);
  openRef.current = open;
  const toggleRef = useRef(onToggle);
  toggleRef.current = onToggle;

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented) return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        toggleRef.current();
        return;
      }
      if (openRef.current || !shouldHandleSlash(e)) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      e.preventDefault();
      toggleRef.current();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
