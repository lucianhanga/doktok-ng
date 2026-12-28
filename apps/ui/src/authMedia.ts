import { useEffect, useState } from "react";

/**
 * Authenticated media loading for surfaces that cannot carry the session JWT themselves.
 *
 * The session token lives in memory + sessionStorage and is attached by the patched window.fetch
 * (session.ts). Raw /api/... URLs in <iframe>, <img>, <a target="_blank"> or download links go
 * out WITHOUT it, so with password login enabled (and no edge-injected token) they get a 401.
 * These helpers fetch the bytes through the patched fetch and hand out blob: object URLs, which
 * render/navigate same-origin without any credential.
 */

/** Load `url` via the authenticated fetch and expose it as a blob object URL. */
export function useAuthBlobUrl(url: string | null): { blobUrl: string | null; error: boolean } {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!url) {
      setBlobUrl(null);
      setError(false);
      return;
    }
    let cancelled = false;
    let created: string | null = null;
    setBlobUrl(null);
    setError(false);
    fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error(`media fetch failed: ${res.status}`);
        return res.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        created = URL.createObjectURL(blob);
        setBlobUrl(created);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      });
    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [url]);

  return { blobUrl, error };
}

async function fetchBlobUrl(url: string): Promise<string> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`media fetch failed: ${res.status}`);
  return URL.createObjectURL(await res.blob());
}

/** Open an authenticated API URL in a new tab. The window is opened synchronously (popup
 * blockers kill async window.open), then pointed at the blob URL once the bytes arrive. */
export function openInNewTab(url: string): void {
  // Passing "noopener" in the feature string makes window.open return null by spec, losing the
  // handle we need to navigate once bytes arrive. Open normally, then disown opener via the handle.
  const w = window.open("", "_blank");
  if (w) {
    try {
      w.opener = null;
    } catch {
      // Cross-origin or restricted window: location assignment still works below.
    }
  }
  fetchBlobUrl(url)
    .then((blobUrl) => {
      if (w) w.location.href = blobUrl;
      else URL.revokeObjectURL(blobUrl);
    })
    .catch(() => w?.close());
}

/** Download an authenticated API URL under its original filename. */
export function downloadFile(url: string, filename: string): void {
  fetchBlobUrl(url)
    .then((blobUrl) => {
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = filename;
      a.click();
      // The anchor click is synchronous; give the browser a moment before revoking.
      setTimeout(() => URL.revokeObjectURL(blobUrl), 10_000);
    })
    .catch(() => undefined);
}

/** Bounded, reference-aware, two-tier thumbnail blob cache (#899, #1085).
 * While refs > 0 a blob URL is pinned and never revoked. Unreferenced resolved URLs stay cached
 * in memory for instant scroll-back and also persist in Cache Storage (when available) so full
 * page reloads can reuse already-fetched thumbnails without a network round-trip. */
export const THUMBNAIL_CACHE_LIMIT = 500;
export const THUMBNAIL_ABORT_GRACE_MS = 1500;
export const MAX_THUMBNAIL_CONCURRENCY = 5;
export const THUMBNAIL_TRANSIENT_RETRY_DELAYS_MS = [250, 750, 1500] as const;
export const THUMBNAIL_NOT_FOUND_RETRY_DELAYS_MS = [2000, 6000, 15000] as const;
export const THUMBNAIL_PERSISTENT_CACHE_NAME = "doktok-thumbnails-v1";
export const THUMBNAIL_PERSISTENT_TTL_MS = 86_400_000;

export type ThumbnailPriority = "high" | "normal";

type ThumbEntry = {
  key: string;
  fetchUrl: string;
  version: string;
  priority: ThumbnailPriority;
  url: string | null;
  promise: Promise<string>;
  resolve: (url: string) => void;
  reject: (err: unknown) => void;
  controller: AbortController;
  refs: number;
  revoked: boolean;
  settled: boolean;
  cancelled: boolean;
  slotHeld: boolean;
  state: "cache-check" | "queued" | "inflight" | "retry-wait" | "done";
  retries: number;
  abortTimer?: ReturnType<typeof setTimeout>;
  retryTimer?: ReturnType<typeof setTimeout>;
};

class ThumbnailHttpError extends Error {
  constructor(public readonly status: number) {
    super(`thumbnail fetch failed: ${status}`);
    this.name = "ThumbnailHttpError";
  }
}

const thumbEntries = new Map<string, ThumbEntry>();
const thumbQueue: ThumbEntry[] = [];
let activeThumbnailFetches = 0;

function thumbnailAbortError(): DOMException {
  return new DOMException("Thumbnail request was cancelled", "AbortError");
}

function touchThumbEntry(entry: ThumbEntry): void {
  thumbEntries.delete(entry.key);
  thumbEntries.set(entry.key, entry);
}

function evictUnreferencedThumbnails(): void {
  if (thumbEntries.size <= THUMBNAIL_CACHE_LIMIT) return;
  for (const [key, entry] of thumbEntries) {
    if (thumbEntries.size <= THUMBNAIL_CACHE_LIMIT) break;
    if (entry.refs > 0 || entry.revoked || entry.url === null) continue;
    entry.revoked = true;
    URL.revokeObjectURL(entry.url);
    thumbEntries.delete(key);
  }
}

export function getCachedThumbnail(key: string): string | null {
  const entry = thumbEntries.get(key);
  return entry && entry.url && !entry.revoked ? entry.url : null;
}

function getThumbnailCacheStorage(): CacheStorage | null {
  try {
    return typeof globalThis.caches !== "undefined" ? globalThis.caches : null;
  } catch {
    return null;
  }
}

function thumbnailCacheRequestUrl(fetchUrl: string, version: string): string {
  const sep = fetchUrl.includes("?") ? "&" : "?";
  return `${fetchUrl}${sep}_thumb_v=${encodeURIComponent(version)}`;
}

async function readPersistentThumbnail(entry: ThumbEntry): Promise<Blob | null> {
  const storage = getThumbnailCacheStorage();
  if (!storage) return null;
  try {
    const cache = await storage.open(THUMBNAIL_PERSISTENT_CACHE_NAME);
    const cacheKey = thumbnailCacheRequestUrl(entry.fetchUrl, entry.version);
    const res = await cache.match(cacheKey);
    if (!res || !res.ok) return null;
    const storedAt = Number(res.headers.get("x-stored-at") ?? "");
    if (Number.isFinite(storedAt) && storedAt > 0 && Date.now() - storedAt > THUMBNAIL_PERSISTENT_TTL_MS) {
      if (typeof cache.delete === "function") await cache.delete(cacheKey);
      return null;
    }
    const blob = await res.blob();
    if (!Number.isFinite(storedAt) || storedAt <= 0) {
      persistThumbnailBlob(entry, blob);
    }
    return blob;
  } catch {
    return null;
  }
}

function persistThumbnailBlob(entry: ThumbEntry, blob: Blob): void {
  const storage = getThumbnailCacheStorage();
  if (!storage || typeof Response === "undefined") return;
  void storage
    .open(THUMBNAIL_PERSISTENT_CACHE_NAME)
    .then((cache) =>
      cache.put(
        thumbnailCacheRequestUrl(entry.fetchUrl, entry.version),
        new Response(blob, {
          headers: { "Content-Type": blob.type || "image/webp", "x-stored-at": String(Date.now()) },
        }),
      ),
    )
    .catch(() => undefined);
}

function releaseSlot(entry: ThumbEntry): void {
  if (!entry.slotHeld) return;
  entry.slotHeld = false;
  activeThumbnailFetches = Math.max(0, activeThumbnailFetches - 1);
  pumpThumbnailQueue();
}

function settleResolve(entry: ThumbEntry, url: string): void {
  if (entry.settled) return;
  entry.settled = true;
  entry.resolve(url);
}

function settleReject(entry: ThumbEntry, err: unknown): void {
  if (entry.settled) return;
  entry.settled = true;
  entry.reject(err);
}

function cancelThumbEntry(entry: ThumbEntry): void {
  if (entry.settled) return;
  entry.cancelled = true;
  if (entry.abortTimer !== undefined) {
    clearTimeout(entry.abortTimer);
    entry.abortTimer = undefined;
  }
  if (entry.retryTimer !== undefined) {
    clearTimeout(entry.retryTimer);
    entry.retryTimer = undefined;
  }
  const qi = thumbQueue.indexOf(entry);
  if (qi >= 0) thumbQueue.splice(qi, 1);
  if (thumbEntries.get(entry.key) === entry) thumbEntries.delete(entry.key);
  entry.controller.abort();
  releaseSlot(entry);
  settleReject(entry, thumbnailAbortError());
}

function retryDelaysForError(err: unknown): readonly number[] | null {
  if (err instanceof ThumbnailHttpError) {
    if (err.status === 404) return THUMBNAIL_NOT_FOUND_RETRY_DELAYS_MS;
    if (err.status >= 500 && err.status < 600) return THUMBNAIL_TRANSIENT_RETRY_DELAYS_MS;
    return null;
  }
  if (err instanceof DOMException && err.name === "AbortError") return null;
  // Network-level failure (TypeError from fetch, etc.) or non-HTTP error: treat as transient.
  return THUMBNAIL_TRANSIENT_RETRY_DELAYS_MS;
}

async function runThumbnailAttempt(entry: ThumbEntry): Promise<void> {
  try {
    if (entry.cancelled || thumbEntries.get(entry.key) !== entry) return;
    const res = await fetch(entry.fetchUrl, { signal: entry.controller.signal });
    if (!res.ok) throw new ThumbnailHttpError(res.status);
    const blob = await res.blob();
    if (entry.cancelled || entry.controller.signal.aborted || thumbEntries.get(entry.key) !== entry) {
      settleReject(entry, thumbnailAbortError());
      return;
    }
    persistThumbnailBlob(entry, blob);
    const url = URL.createObjectURL(blob);
    entry.url = url;
    entry.state = "done";
    evictUnreferencedThumbnails();
    settleResolve(entry, url);
  } catch (err) {
    if (entry.cancelled || thumbEntries.get(entry.key) !== entry) {
      settleReject(entry, thumbnailAbortError());
      return;
    }
    const delays = retryDelaysForError(err);
    const delay = delays && entry.retries < delays.length ? delays[entry.retries] : null;
    if (delay !== null && entry.refs > 0) {
      entry.retries += 1;
      entry.state = "retry-wait";
      entry.retryTimer = setTimeout(() => {
        entry.retryTimer = undefined;
        if (entry.cancelled || thumbEntries.get(entry.key) !== entry || entry.refs === 0) return;
        entry.state = "queued";
        thumbQueue.push(entry);
        pumpThumbnailQueue();
      }, delay);
      return;
    }
    if (thumbEntries.get(entry.key) === entry) thumbEntries.delete(entry.key);
    settleReject(entry, err);
  } finally {
    releaseSlot(entry);
  }
}

function nextQueueIndex(): number {
  const highIdx = thumbQueue.findIndex((e) => e.priority === "high");
  return highIdx >= 0 ? highIdx : 0;
}

function pumpThumbnailQueue(): void {
  while (activeThumbnailFetches < MAX_THUMBNAIL_CONCURRENCY && thumbQueue.length > 0) {
    const entry = thumbQueue.splice(nextQueueIndex(), 1)[0];
    if (!entry || entry.cancelled || entry.settled || thumbEntries.get(entry.key) !== entry) continue;
    if (entry.refs === 0) {
      cancelThumbEntry(entry);
      continue;
    }
    entry.state = "inflight";
    activeThumbnailFetches += 1;
    entry.slotHeld = true;
    void runThumbnailAttempt(entry);
  }
}

async function startThumbEntry(entry: ThumbEntry): Promise<void> {
  const cachedBlob = await readPersistentThumbnail(entry);
  if (entry.cancelled || thumbEntries.get(entry.key) !== entry) return;
  if (cachedBlob) {
    const url = URL.createObjectURL(cachedBlob);
    entry.url = url;
    entry.state = "done";
    evictUnreferencedThumbnails();
    settleResolve(entry, url);
    return;
  }
  if (entry.refs === 0) {
    cancelThumbEntry(entry);
    return;
  }
  entry.state = "queued";
  thumbQueue.push(entry);
  pumpThumbnailQueue();
}

export function acquireThumbnail(
  key: string,
  fetchUrl = key,
  priority: ThumbnailPriority = "high",
): Promise<string> {
  const existing = thumbEntries.get(key);
  if (existing) {
    if (existing.abortTimer !== undefined) {
      clearTimeout(existing.abortTimer);
      existing.abortTimer = undefined;
    }
    if (priority === "high" && existing.priority !== "high") {
      existing.priority = "high";
    }
    existing.refs += 1;
    touchThumbEntry(existing);
    return existing.promise;
  }

  const version = key.startsWith(`${fetchUrl}|`) ? key.slice(fetchUrl.length + 1) : "";
  let resolveEntry!: (url: string) => void;
  let rejectEntry!: (err: unknown) => void;
  const promise = new Promise<string>((resolve, reject) => {
    resolveEntry = resolve;
    rejectEntry = reject;
  });
  // Shared promise may outlive individual callers (or be ignored on cache clear); mark rejections
  // handled internally while still rejecting for every caller that awaits/subscribes.
  void promise.catch(() => undefined);
  const entry: ThumbEntry = {
    key,
    fetchUrl,
    version,
    priority,
    url: null,
    promise,
    resolve: resolveEntry,
    reject: rejectEntry,
    controller: new AbortController(),
    refs: 1,
    revoked: false,
    settled: false,
    cancelled: false,
    slotHeld: false,
    state: "cache-check",
    retries: 0,
  };
  thumbEntries.set(key, entry);
  touchThumbEntry(entry);
  void startThumbEntry(entry);
  return promise;
}

export function releaseThumbnail(key: string): void {
  const entry = thumbEntries.get(key);
  if (!entry) return;
  entry.refs = Math.max(0, entry.refs - 1);
  if (entry.refs !== 0 || entry.url !== null) return;
  if (entry.state === "queued") {
    cancelThumbEntry(entry);
    return;
  }
  if (entry.retryTimer !== undefined) {
    clearTimeout(entry.retryTimer);
    entry.retryTimer = undefined;
  }
  // Brief grace window prevents abort+refetch churn when React briefly remounts cards
  // (row re-chunking, refresh reconciliation). Genuine unmounts abort shortly after.
  if (entry.abortTimer === undefined) {
    entry.abortTimer = setTimeout(() => {
      entry.abortTimer = undefined;
      const current = thumbEntries.get(entry.key);
      if (current === entry && current.refs === 0 && current.url === null) {
        cancelThumbEntry(entry);
      }
    }, THUMBNAIL_ABORT_GRACE_MS);
  }
}

export function clearThumbnailBlobCache(): void {
  thumbQueue.length = 0;
  for (const [, entry] of thumbEntries) {
    if (entry.abortTimer !== undefined) clearTimeout(entry.abortTimer);
    if (entry.retryTimer !== undefined) clearTimeout(entry.retryTimer);
    entry.cancelled = true;
    entry.abortTimer = undefined;
    entry.retryTimer = undefined;
    if (!entry.url) entry.controller.abort();
    entry.slotHeld = false;
    if (entry.url && !entry.revoked) {
      entry.revoked = true;
      URL.revokeObjectURL(entry.url);
    }
    settleReject(entry, thumbnailAbortError());
  }
  activeThumbnailFetches = 0;
  thumbEntries.clear();
  try {
    const storage = getThumbnailCacheStorage();
    if (storage) {
      void storage.delete(THUMBNAIL_PERSISTENT_CACHE_NAME).catch(() => undefined);
    }
  } catch {
    // Best-effort persistent cache purge.
  }
}

export async function invalidateThumbnailCacheForDocument(docId: string): Promise<void> {
  const rawSegment = `/documents/${docId}/`;
  const encodedSegment = `/documents/${encodeURIComponent(docId)}/`;
  const matches = (url: string) => url.includes(rawSegment) || url.includes(encodedSegment);
  for (const [key, entry] of Array.from(thumbEntries)) {
    if (!matches(entry.fetchUrl)) continue;
    if (entry.abortTimer !== undefined) clearTimeout(entry.abortTimer);
    if (entry.retryTimer !== undefined) clearTimeout(entry.retryTimer);
    entry.cancelled = true;
    if (entry.refs === 0 && entry.url && !entry.revoked) {
      entry.revoked = true;
      URL.revokeObjectURL(entry.url);
    }
    thumbEntries.delete(key);
  }
  const storage = getThumbnailCacheStorage();
  if (!storage) return;
  try {
    const cache = await storage.open(THUMBNAIL_PERSISTENT_CACHE_NAME);
    if (typeof cache.keys !== "function") return;
    const requests = await cache.keys();
    for (const req of requests) {
      const raw: unknown = req;
      const url = typeof raw === "string" ? raw : (raw as Request).url;
      if (matches(url)) await cache.delete(url);
    }
  } catch {
    // Best-effort persistent cache invalidation.
  }
}

/** Lazy+cached counterpart of useAuthBlobUrl for thumbnails. Pass src=null until near viewport. */
export function useLazyAuthBlobUrl(
  src: string | null,
  versionKey = "",
  priority: ThumbnailPriority = "normal",
): { blobUrl: string | null; error: boolean } {
  const key = src ? `${src}|${versionKey}` : null;
  const [blobUrl, setBlobUrl] = useState<string | null>(() =>
    key ? getCachedThumbnail(key) : null,
  );
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!key || !src) {
      setBlobUrl(null);
      setError(false);
      return;
    }
    let live = true;
    let abortReattaches = 0;
    setBlobUrl(getCachedThumbnail(key));
    setError(false);
    const load = () => {
      acquireThumbnail(key, src, priority)
        .then((url) => {
          if (!live) return;
          setBlobUrl(url);
          setError(false);
        })
        .catch((err: unknown) => {
          if (!live) return;
          if ((err as { name?: string } | null)?.name === "AbortError") {
            // Never strand a still-mounted consumer on a shared abort: re-attach cleanly.
            if (abortReattaches < 3) {
              abortReattaches += 1;
              load();
            } else {
              setError(true);
            }
            return;
          }
          setError(true);
        });
    };
    load();
    return () => {
      live = false;
      releaseThumbnail(key);
    };
  }, [key, src, priority]);

  return { blobUrl, error };
}
