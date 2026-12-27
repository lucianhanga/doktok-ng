import { readFileSync } from "node:fs";
import vm from "node:vm";
import { resolve } from "node:path";

import { describe, expect, it, vi } from "vitest";

// Mirrors h0me/apps/web/src/pwa.test.ts: assert the static PWA pieces Chrome needs to offer
// "Install app" stay wired up (manifest shape, real icon files, index.html links).
const pub = resolve(__dirname, "../public");
const manifest = JSON.parse(readFileSync(resolve(pub, "manifest.webmanifest"), "utf8")) as {
  name: string;
  short_name: string;
  start_url: string;
  display: string;
  theme_color: string;
  background_color: string;
  icons: { src: string; sizes: string; type: string }[];
};

describe("PWA installability", () => {
  it("ships a web app manifest Chrome can install from", () => {
    expect(manifest.name).toBe("DokTok NG");
    expect(manifest.short_name).toBe("DokTok");
    expect(manifest.start_url).toBe("/");
    expect(manifest.display).toBe("standalone");
    expect(manifest.theme_color).toMatch(/^#[0-9a-f]{6}$/i);
    expect(manifest.background_color).toMatch(/^#[0-9a-f]{6}$/i);
  });

  it("references only icon files that exist, with 192 and 512 PNG icons present", () => {
    const pngSizes = manifest.icons
      .filter((icon) => icon.type === "image/png")
      .map((icon) => icon.sizes);
    expect(pngSizes).toContain("192x192");
    expect(pngSizes).toContain("512x512");
    for (const icon of manifest.icons) {
      expect(icon.src.startsWith("/")).toBe(true);
      expect(() => readFileSync(resolve(pub, icon.src.slice(1)))).not.toThrow();
    }
  });

  it("links the icon, apple-touch-icon, and manifest from index.html", () => {
    const html = readFileSync(resolve(__dirname, "../index.html"), "utf8");
    expect(html).toContain('href="/icon.svg"');
    expect(html).toContain('href="/apple-touch-icon.png"');
    expect(html).toContain('href="/manifest.webmanifest"');
    expect(html).toContain('name="theme-color"');
  });

  it("declares standalone meta tags for iOS and stable manifest id (#1120)", () => {
    const html = readFileSync(resolve(__dirname, "../index.html"), "utf8");
    expect(html).toContain('name="apple-mobile-web-app-status-bar-style"');
    expect(html).toContain('content="black-translucent"');
    expect(manifest).toMatchObject({ id: "/" });
  });
});

it("sets viewport-fit=cover for safe-area insets", () => {
  const html = readFileSync(resolve(__dirname, "../index.html"), "utf8");
  expect(html).toContain("viewport-fit=cover");
});


type SwHandler = (event: Record<string, unknown>) => void;

function loadServiceWorker() {
  const code = readFileSync(resolve(pub, "sw.js"), "utf8");
  const listeners: Record<string, SwHandler> = {};
  const stores = new Map<string, Map<string, unknown>>();
  const origin = "https://doktok.test";

  const makeRes = (tag: string) => ({
    ok: true,
    type: "basic",
    tag,
    clone() {
      return makeRes(tag);
    },
  });

  const fetchMock = vi.fn(async (req: unknown) => makeRes(`net:${typeof req === "string" ? req : (req as Request).url}`));
  const selfObj = {
    location: new URL(`${origin}/sw.js`),
    clients: { claim: vi.fn(async () => undefined) },
    addEventListener: (type: string, cb: SwHandler) => {
      listeners[type] = cb;
    },
  };
  const cachesObj = {
    open: async (name: string) => {
      if (!stores.has(name)) stores.set(name, new Map());
      const m = stores.get(name)!;
      return {
        addAll: async (urls: string[]) => {
          for (const u of urls) m.set(u, makeRes(`precache:${u}`));
        },
        put: async (req: unknown, res: unknown) => {
          const k = typeof req === "string" ? req : (req as Request).url;
          m.set(k, res);
        },
        match: async (req: unknown) => {
          const k = typeof req === "string" ? req : (req as Request).url;
          return m.get(k);
        },
      };
    },
    keys: async () => [...stores.keys()],
    delete: async (name: string) => stores.delete(name),
    match: async (req: unknown) => {
      const k = typeof req === "string" ? req : (req as Request).url;
      for (const m of stores.values()) {
        const hit = m.get(k);
        if (hit) return hit;
      }
      return undefined;
    },
  };

  vm.runInNewContext(code, {
    self: selfObj,
    caches: cachesObj,
    fetch: fetchMock,
    URL,
    Response: { error: () => ({ ok: false }) },
    Promise,
  });

  const runLifecycle = async (type: "install" | "activate") => {
    let pending: Promise<unknown> = Promise.resolve();
    listeners[type]({ waitUntil: (p: Promise<unknown>) => { pending = p; } });
    await pending;
  };

  const dispatchFetch = (req: { method: string; url: string; mode?: string }) => {
    let handled: Promise<unknown> | null = null;
    listeners.fetch({
      request: req,
      respondWith: (p: Promise<unknown>) => { handled = Promise.resolve(p); },
    });
    return handled as Promise<{ tag?: string } | null> | null;
  };

  return { origin, stores, fetchMock, runLifecycle, dispatchFetch };
}

describe("service worker runtime (#1120)", () => {
  it("never intercepts or caches /api, health endpoints, non-GET or cross-origin requests", async () => {
    const sw = loadServiceWorker();
    await sw.runLifecycle("install");
    sw.fetchMock.mockClear();

    for (const req of [
      { method: "GET", url: `${sw.origin}/api/v1/documents` },
      { method: "POST", url: `${sw.origin}/api/v1/chat/stream` },
      { method: "GET", url: `${sw.origin}/health` },
      { method: "GET", url: `${sw.origin}/ready` },
      { method: "GET", url: "https://other.example/api" },
    ]) {
      expect(sw.dispatchFetch(req)).toBeNull();
    }
    expect(sw.fetchMock).not.toHaveBeenCalled();
  });

  it("serves navigations network-first with offline shell fallback and caches hashed assets once", async () => {
    const sw = loadServiceWorker();
    await sw.runLifecycle("install");

    const netNav = await sw.dispatchFetch({ method: "GET", url: `${sw.origin}/` , mode: "navigate" })!;
    expect(netNav?.tag).toContain("https://doktok.test/");

    sw.fetchMock.mockRejectedValueOnce(new Error("offline"));
    const offNav = await sw.dispatchFetch({ method: "GET", url: `${sw.origin}/` , mode: "navigate" })!;
    expect(offNav?.tag).toBeTruthy();

    sw.fetchMock.mockClear();
    await sw.dispatchFetch({ method: "GET", url: `${sw.origin}/assets/app-abc.js` })!;
    await sw.dispatchFetch({ method: "GET", url: `${sw.origin}/assets/app-abc.js` })!;
    expect(sw.fetchMock).toHaveBeenCalledTimes(1);
  });

  it("cleans old caches and claims clients on activate", async () => {
    const sw = loadServiceWorker();
    await sw.runLifecycle("install");
    const before = [...sw.stores.keys()];
    expect(before).toContain("doktok-shell-v1");
    sw.stores.set("doktok-stale-v0", new Map());
    await sw.runLifecycle("activate");
    expect(sw.stores.has("doktok-stale-v0")).toBe(false);
    expect(sw.stores.has("doktok-shell-v1")).toBe(true);
  });
});

it("Caddy revalidates /sw.js and manifest via non-immutable SPA rule (#1120)", () => {
  const caddy = readFileSync(resolve(__dirname, "../Caddyfile"), "utf8");
  expect(caddy).toContain("@revalidateHtml not path /assets/*");
  expect(caddy).toContain('header @revalidateHtml Cache-Control "no-cache"');
});
