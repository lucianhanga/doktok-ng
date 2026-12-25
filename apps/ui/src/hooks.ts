import { useEffect, useRef, useState } from "react";

/** Call `callback` every `ms` milliseconds. Pass `ms = null` to disable. */
export function useInterval(callback: () => void, ms: number | null): void {
  const saved = useRef(callback);
  useEffect(() => {
    saved.current = callback;
  }, [callback]);
  useEffect(() => {
    if (ms === null) return;
    const id = setInterval(() => saved.current(), ms);
    return () => clearInterval(id);
  }, [ms]);
}

/** Measure an element's content box via ResizeObserver ({width:0, height:0} until observed). */
export function useMeasure<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      setSize({ width: entry.contentRect.width, height: entry.contentRect.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, size] as const;
}

/** Reactively track a CSS media query. Supports modern and legacy MediaQueryList listeners. */
export function useMediaQuery(query: string): boolean {
  const getMatch = () =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia(query).matches
      : false;
  const [matches, setMatches] = useState<boolean>(getMatch);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(query);
    setMatches(mql.matches);
    const handler = (e: MediaQueryListEvent) => setMatches(e.matches);
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", handler);
      return () => mql.removeEventListener("change", handler);
    }
    mql.addListener(handler);
    return () => mql.removeListener(handler);
  }, [query]);
  return matches;
}

/** Pixels by which the layout viewport bottom is covered by an on-screen keyboard (0 when none). */
export function keyboardOffsetPx(
  vvHeight: number | null | undefined,
  vvOffsetTop?: number | null,
  layoutHeight?: number | null,
): number {
  if (vvHeight == null || layoutHeight == null) return 0;
  const offsetTop = vvOffsetTop ?? 0;
  return Math.max(0, Math.round(layoutHeight - vvHeight - offsetTop));
}
