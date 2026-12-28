import { afterEach, beforeEach, expect, test, vi } from "vitest";

import {
  acquireThumbnail,
  clearThumbnailBlobCache,
  getCachedThumbnail,
  invalidateThumbnailCacheForDocument,
  MAX_THUMBNAIL_CONCURRENCY,
  releaseThumbnail,
  THUMBNAIL_CACHE_LIMIT,
  THUMBNAIL_PERSISTENT_CACHE_NAME,
  THUMBNAIL_PERSISTENT_TTL_MS,
} from "./authMedia";

const WEBP = new Blob([new Uint8Array([82, 73, 70, 70])], { type: "image/webp" });

let fetchMock: ReturnType<typeof vi.fn>;
let seq = 0;

beforeEach(() => {
  seq = 0;
  fetchMock = vi.fn(async () => new Response(WEBP, { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: vi.fn(() => `blob:thumb-${++seq}`),
    revokeObjectURL: vi.fn(),
  });
});

afterEach(() => {
  clearThumbnailBlobCache();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

test("burst of 30 acquires never exceeds MAX_THUMBNAIL_CONCURRENCY and resolves all of them", async () => {
  let inFlight = 0;
  let maxInFlight = 0;
  const gates: Array<() => void> = [];
  fetchMock.mockImplementation(() => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    const gate = deferred<void>();
    gates.push(() => {
      inFlight -= 1;
      gate.resolve();
    });
    return gate.promise.then(() => new Response(WEBP, { status: 200 }));
  });

  const keys = Array.from({ length: 30 }, (_, i) => `/api/v1/documents/burst-${i}/thumbnail`);
  const promises = keys.map((k) => acquireThumbnail(k));
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(MAX_THUMBNAIL_CONCURRENCY));

  for (let round = 0; round < 30; round++) {
    await vi.waitFor(() => expect(gates.length).toBeGreaterThan(0));
    gates.shift()!();
    // Let the fetch promise settle and refill the freed concurrency slot.
    await new Promise((r) => setTimeout(r, 1));
  }
  const urls = await Promise.all(promises);
  expect(urls).toHaveLength(30);
  expect(maxInFlight).toBeLessThanOrEqual(MAX_THUMBNAIL_CONCURRENCY);
  expect(fetchMock).toHaveBeenCalledTimes(30);
  keys.forEach((k) => releaseThumbnail(k));
});

test("queued entries cancelled on last release never hit the network when slots free up", async () => {
  vi.useFakeTimers();
  const pending: Array<() => void> = [];
  fetchMock.mockImplementation(() => {
    const gate = deferred<Response>();
    pending.push(() => gate.resolve(new Response(WEBP, { status: 200 })));
    return gate.promise;
  });

  const keys = Array.from({ length: 12 }, (_, i) => `/api/v1/documents/q-${i}/thumbnail`);
  const promises = keys.map((k) => acquireThumbnail(k, k).catch((e: unknown) => e));
  // Flush Cache Storage check microtasks so all 12 entries are either in-flight or queued.
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(MAX_THUMBNAIL_CONCURRENCY);

  // Release last reference for the 7 queued entries -> cancelled immediately.
  for (let i = MAX_THUMBNAIL_CONCURRENCY; i < keys.length; i++) releaseThumbnail(keys[i]);

  // Resolve the 5 in-flight requests.
  for (const done of pending) done();
  await vi.advanceTimersByTimeAsync(50);

  expect(fetchMock).toHaveBeenCalledTimes(MAX_THUMBNAIL_CONCURRENCY);
  for (let i = 0; i < MAX_THUMBNAIL_CONCURRENCY; i++) {
    expect(typeof (await promises[i])).toBe("string");
  }
  for (let i = MAX_THUMBNAIL_CONCURRENCY; i < keys.length; i++) {
    expect(((await promises[i]) as { name?: string }).name).toBe("AbortError");
  }
});

test("high-priority acquires jump ahead of queued normal-priority acquires", async () => {
  vi.useFakeTimers();
  const order: string[] = [];
  const resolveLatest: Array<() => void> = [];
  fetchMock.mockImplementation((url: string) => new Promise<Response>((done) => {
    order.push(url);
    resolveLatest.push(() => done(new Response(WEBP, { status: 200 })));
  }));

  // Start 5 normal-priority in-flight fetches.
  for (let i = 0; i < MAX_THUMBNAIL_CONCURRENCY; i++) {
    void acquireThumbnail(`/n${i}`, `/n${i}`, "normal");
  }
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(5);

  // Queue a normal one and a high-priority one.
  void acquireThumbnail("/normal-later", "/normal-later", "normal");
  void acquireThumbnail("/high-first", "/high-first", "high");
  await vi.advanceTimersByTimeAsync(0);

  resolveLatest[0]();
  await vi.advanceTimersByTimeAsync(10);
  expect(order[5]).toBe("/high-first");
});

test("transient 5xx and network errors retry with backoff and then resolve", async () => {
  vi.useFakeTimers();
  fetchMock
    .mockResolvedValueOnce(new Response("err", { status: 503 }))
    .mockRejectedValueOnce(new Error("network down"))
    .mockResolvedValueOnce(new Response(WEBP, { status: 200 }));

  const promise = acquireThumbnail("/api/v1/documents/transient/thumbnail");
  const guard = promise.then((u) => u, (e) => e);
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(1);

  await vi.advanceTimersByTimeAsync(249);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetchMock).toHaveBeenCalledTimes(2);

  // Second failure waits 750ms before the third attempt.
  await vi.advanceTimersByTimeAsync(749);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetchMock).toHaveBeenCalledTimes(3);

  await expect(guard).resolves.toMatch(/^blob:thumb-/);
});

test("404 retries at gentle 2s/6s/15s backoff and recovers once thumbnail is generated", async () => {
  vi.useFakeTimers();
  fetchMock
    .mockResolvedValueOnce(new Response("missing", { status: 404 }))
    .mockResolvedValueOnce(new Response("missing", { status: 404 }))
    .mockResolvedValueOnce(new Response(WEBP, { status: 200 }));

  const promise = acquireThumbnail("/api/v1/documents/pending/thumbnail");
  await vi.advanceTimersByTimeAsync(0);
  expect(fetchMock).toHaveBeenCalledTimes(1);

  await vi.advanceTimersByTimeAsync(2000);
  expect(fetchMock).toHaveBeenCalledTimes(2);

  await vi.advanceTimersByTimeAsync(5999);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetchMock).toHaveBeenCalledTimes(3);
  await expect(promise).resolves.toMatch(/^blob:thumb-/);
});

test("404 gives up after bounded retries so hook can expose terminal error", async () => {
  vi.useFakeTimers();
  fetchMock.mockResolvedValue(new Response("missing", { status: 404 }));

  let outcome: unknown = "pending";
  void acquireThumbnail("/api/v1/documents/missing/thumbnail").then(
    (v) => { outcome = v; },
    (e) => { outcome = e; },
  );
  await vi.advanceTimersByTimeAsync(60_000);

  // Initial attempt + 3 retries = 4 network calls, then terminal rejection.
  expect(fetchMock).toHaveBeenCalledTimes(4);
  expect(outcome).toBeInstanceOf(Error);
  expect((outcome as { status?: number }).status).toBe(404);
});

test("non-transient 4xx (401/403) fails immediately without retries", async () => {
  vi.useFakeTimers();
  fetchMock.mockResolvedValue(new Response("nope", { status: 401 }));
  await expect(acquireThumbnail("/api/v1/documents/unauth/thumbnail")).rejects.toThrow("401");
  await vi.advanceTimersByTimeAsync(60_000);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("persistent Cache Storage serves thumbnails after memory eviction and keys by version", async () => {
  const blobs = new Map<string, Blob>();
  const fakeCache = {
    match: vi.fn(async (url: string) => {
      const blob = blobs.get(String(url));
      return blob ? new Response(blob, { status: 200, headers: { "Content-Type": blob.type } }) : undefined;
    }),
    put: vi.fn(async (url: string, res: Response) => {
      blobs.set(String(url), await res.blob());
    }),
  };
  const fakeCaches = {
    open: vi.fn(async () => fakeCache),
    delete: vi.fn(async () => true),
  };
  vi.stubGlobal("caches", fakeCaches);

  const src = "/api/v1/documents/persist/thumbnail";
  const key = `${src}|v1`;
  const url1 = await acquireThumbnail(key, src);
  releaseThumbnail(key);
  await vi.waitFor(() => expect(fakeCache.put).toHaveBeenCalled());
  expect(fakeCaches.open).toHaveBeenCalledWith(THUMBNAIL_PERSISTENT_CACHE_NAME);

  // Push enough other resolved thumbnails through the cache to evict this unreferenced entry from memory.
  for (let i = 0; i < THUMBNAIL_CACHE_LIMIT + 5; i++) {
    const k = `/api/v1/documents/other-${i}/thumbnail`;
    await acquireThumbnail(k);
    releaseThumbnail(k);
  }
  expect(getCachedThumbnail(key)).toBeNull();

  fetchMock.mockClear();
  // Memory miss -> Cache Storage hit -> zero network calls.
  const url2 = await acquireThumbnail(key, src);
  expect(url2).toMatch(/^blob:thumb-/);
  expect(url2).not.toBe(url1);
  expect(fetchMock).not.toHaveBeenCalled();
  releaseThumbnail(key);

  // A different cacheKey version must not serve stale v1 bytes from Cache Storage.
  const urlV2 = await acquireThumbnail(`${src}|v2`, src);
  expect(urlV2).toMatch(/^blob:thumb-/);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  releaseThumbnail(`${src}|v2`);

  // Full clear purges Cache Storage best-effort as well.
  clearThumbnailBlobCache();
  expect(fakeCaches.delete).toHaveBeenCalledWith(THUMBNAIL_PERSISTENT_CACHE_NAME);
});

function makeFakeCacheStorage() {
  const store = new Map<string, { body: Blob; headers: Record<string, string> }>();
  const urlOf = (req: unknown) => (typeof req === "string" ? req : (req as Request).url);
  const cache = {
    match: vi.fn(async (req: unknown) => {
      const entry = store.get(urlOf(req));
      return entry
        ? new Response(entry.body, { status: 200, headers: entry.headers })
        : undefined;
    }),
    put: vi.fn(async (req: unknown, res: Response) => {
      store.set(urlOf(req), {
        body: await res.blob(),
        headers: Object.fromEntries(res.headers.entries()),
      });
    }),
    delete: vi.fn(async (req: unknown) => store.delete(urlOf(req))),
    keys: vi.fn(async () => Array.from(store.keys()).map((url) => ({ url }) as Request)),
  };
  const storage = {
    open: vi.fn(async () => cache),
    delete: vi.fn(async () => true),
  };
  return { store, cache, storage };
}

test("invalidateThumbnailCacheForDocument removes only matching doc cache and memory entries", async () => {
  const { store, storage } = makeFakeCacheStorage();
  vi.stubGlobal("caches", storage);

  const srcA = "/api/v1/documents/doc-target/thumbnail";
  const srcB = "/api/v1/documents/doc-target2/thumbnail";
  const keyA = `${srcA}|v1`;
  const keyB = `${srcB}|v1`;
  await acquireThumbnail(keyA, srcA);
  await acquireThumbnail(keyB, srcB);
  await vi.waitFor(() => expect(store.size).toBe(2));
  releaseThumbnail(keyA);
  releaseThumbnail(keyB);
  expect(getCachedThumbnail(keyA)).not.toBeNull();

  await invalidateThumbnailCacheForDocument("doc-target");

  expect(getCachedThumbnail(keyA)).toBeNull();
  expect(getCachedThumbnail(keyB)).not.toBeNull();
  const remaining = Array.from(store.keys()).join(" ");
  expect(remaining).not.toContain("/documents/doc-target/");
  expect(remaining).toContain("/documents/doc-target2/");
});

test("persistent thumbnail TTL expires entries older than 24h and stamps fresh stores", async () => {
  const { store, cache, storage } = makeFakeCacheStorage();
  vi.stubGlobal("caches", storage);

  const src = "/api/v1/documents/doc-ttl/thumbnail";
  const key = `${src}|v1`;
  const persistentKey = `${src}?_thumb_v=v1`;
  store.set(persistentKey, {
    body: WEBP,
    headers: { "Content-Type": "image/webp", "x-stored-at": String(Date.now() - THUMBNAIL_PERSISTENT_TTL_MS - 5_000) },
  });

  const url = await acquireThumbnail(key, src);
  expect(url).toMatch(/^blob:thumb-/);
  expect(fetchMock).toHaveBeenCalledWith(src, expect.anything());
  expect(cache.delete).toHaveBeenCalledWith(persistentKey);
  releaseThumbnail(key);

  await vi.waitFor(() => {
    const stored = store.get(persistentKey);
    expect(Number(stored?.headers["x-stored-at"])).toBeGreaterThan(Date.now() - 60_000);
  });
});
