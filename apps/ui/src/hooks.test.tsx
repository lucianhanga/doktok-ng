import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { keyboardOffsetPx, useMediaQuery } from "./hooks";

afterEach(() => {
  vi.restoreAllMocks();
});

test("useMediaQuery tracks initial match, change events and unsubscribes on unmount", () => {
  let listener: ((e: MediaQueryListEvent) => void) | null = null;
  const removeEventListener = vi.fn();
  const addEventListener = vi.fn((_type: string, cb: (e: MediaQueryListEvent) => void) => {
    listener = cb;
  });
  const mql = {
    matches: true,
    media: "(max-width: 640px)",
    onchange: null,
    addEventListener,
    removeEventListener,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: () => false,
  } as unknown as MediaQueryList;
  vi.spyOn(window, "matchMedia").mockImplementation(() => mql);

  const { result, unmount } = renderHook(() => useMediaQuery("(max-width: 640px)"));
  expect(result.current).toBe(true);

  act(() => {
    listener?.({ matches: false, media: "(max-width: 640px)" } as MediaQueryListEvent);
  });
  expect(result.current).toBe(false);

  unmount();
  expect(removeEventListener).toHaveBeenCalledTimes(1);
});

test("useMediaQuery falls back to legacy addListener/removeListener", () => {
  let legacy: ((e: MediaQueryListEvent) => void) | null = null;
  const removeListener = vi.fn();
  const mql = {
    matches: false,
    media: "(max-width: 640px)",
    onchange: null,
    addListener: (cb: (e: MediaQueryListEvent) => void) => {
      legacy = cb;
    },
    removeListener,
    dispatchEvent: () => false,
  } as unknown as MediaQueryList;
  vi.spyOn(window, "matchMedia").mockImplementation(() => mql);

  const { result, unmount } = renderHook(() => useMediaQuery("(max-width: 640px)"));
  expect(result.current).toBe(false);
  act(() => {
    legacy?.({ matches: true, media: "(max-width: 640px)" } as MediaQueryListEvent);
  });
  expect(result.current).toBe(true);
  unmount();
  expect(removeListener).toHaveBeenCalledTimes(1);
});

test("keyboardOffsetPx computes keyboard coverage and clamps non-keyboard states to 0", () => {
  expect(keyboardOffsetPx(undefined, 0, 800)).toBe(0);
  expect(keyboardOffsetPx(null, 0, 800)).toBe(0);
  expect(keyboardOffsetPx(800, 0, 800)).toBe(0);
  expect(keyboardOffsetPx(820, 0, 800)).toBe(0);
  expect(keyboardOffsetPx(500, 0, 800)).toBe(300);
  expect(keyboardOffsetPx(480, 20, 800)).toBe(300);
  expect(keyboardOffsetPx(480.4, 19.8, 800)).toBe(300);
  expect(keyboardOffsetPx(500, 0, null)).toBe(0);
});
