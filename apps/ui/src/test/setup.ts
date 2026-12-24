import "@testing-library/jest-dom";

// jsdom does not implement IntersectionObserver (used for the chat jump-to-latest sentinel). A
// no-op stand-in keeps components that observe an element from crashing under test.
if (typeof globalThis.IntersectionObserver === "undefined") {
  globalThis.IntersectionObserver = class {
    private cb?: IntersectionObserverCallback;
    constructor(cb?: IntersectionObserverCallback) {
      this.cb = cb;
    }
    observe(target: Element) {
      const cb = this.cb;
      if (cb) queueMicrotask(() => cb([{ isIntersecting: true, intersectionRatio: 1, target } as IntersectionObserverEntry], this as unknown as IntersectionObserver));
    }
    unobserve() {}
    disconnect() {}
    takeRecords() {
      return [];
    }
    root = null;
    rootMargin = "";
    thresholds = [];
  } as unknown as typeof globalThis.IntersectionObserver;
}

// jsdom does not implement matchMedia; the theme toggle uses it. Provide a no-op (dark default).
if (typeof globalThis.matchMedia === "undefined") {
  globalThis.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof globalThis.matchMedia;
}

// jsdom does not implement URL.createObjectURL/revokeObjectURL; AuthImg (authenticated media
// loading via fetch -> blob) needs them whenever a test renders an image.
if (typeof URL.createObjectURL === "undefined") {
  URL.createObjectURL = () => "blob:mock";
  URL.revokeObjectURL = () => {};
}

// jsdom in this setup does not expose a working localStorage; provide a minimal in-memory one so
// UI code that persists settings (and tests that assert it) works under test.
if (typeof globalThis.localStorage === "undefined") {
  const store = new Map<string, string>();
  globalThis.localStorage = {
    getItem: (k: string) => (store.has(k) ? (store.get(k) as string) : null),
    setItem: (k: string, v: string) => {
      store.set(k, String(v));
    },
    removeItem: (k: string) => {
      store.delete(k);
    },
    clear: () => {
      store.clear();
    },
    key: (i: number) => Array.from(store.keys())[i] ?? null,
    get length() {
      return store.size;
    },
  } as Storage;
}

import { afterEach } from "vitest";
import { clearThumbnailBlobCache } from "../authMedia";

afterEach(() => {
  clearThumbnailBlobCache();
});
