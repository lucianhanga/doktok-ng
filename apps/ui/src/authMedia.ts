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

/** Bounded, reference-aware thumbnail blob cache shared by lazy thumbnails (#899).
 * While refs > 0 a blob URL is pinned and never revoked. Unreferenced resolved URLs stay cached
 * for reuse (no re-download on background polls or scroll-back) until evicted past the LRU cap. */
export const THUMBNAIL_CACHE_LIMIT = 120;
export const THUMBNAIL_ABORT_GRACE_MS = 1500;

type ThumbEntry = {
  key: string;
  url: string | null;
  promise: Promise<string>;
  controller: AbortController;
  refs: number;
  revoked: boolean;
  abortTimer?: ReturnType<typeof setTimeout>;
};

const thumbEntries = new Map<string, ThumbEntry>();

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

export function acquireThumbnail(key: string, fetchUrl = key): Promise<string> {
  const existing = thumbEntries.get(key);
  if (existing) {
    if (existing.abortTimer !== undefined) {
      clearTimeout(existing.abortTimer);
      existing.abortTimer = undefined;
    }
    existing.refs += 1;
    touchThumbEntry(existing);
    return existing.promise;
  }

  const controller = new AbortController();
  const promise = fetch(fetchUrl, { signal: controller.signal })
    .then((res) => {
      if (!res.ok) throw new Error(`thumbnail fetch failed: ${res.status}`);
      return res.blob();
    })
    .then((blob) => {
      if (controller.signal.aborted || thumbEntries.get(key) !== entry) {
        throw new DOMException("Thumbnail request was cancelled", "AbortError");
      }
      const url = URL.createObjectURL(blob);
      entry.url = url;
      evictUnreferencedThumbnails();
      return url;
    })
    .catch((err: unknown) => {
      if (thumbEntries.get(key) === entry) thumbEntries.delete(key);
      throw err;
    });

  const entry: ThumbEntry = {
    key,
    url: null,
    promise,
    controller,
    refs: 1,
    revoked: false,
  };
  thumbEntries.set(key, entry);
  touchThumbEntry(entry);
  return promise;
}

export function releaseThumbnail(key: string): void {
  const entry = thumbEntries.get(key);
  if (!entry) return;
  entry.refs = Math.max(0, entry.refs - 1);
  if (entry.refs === 0 && entry.url === null) {
    // Brief grace window prevents abort+refetch churn when React briefly remounts cards
    // (row re-chunking, refresh reconciliation). Genuine unmounts abort shortly after.
    if (entry.abortTimer === undefined) {
      entry.abortTimer = setTimeout(() => {
        entry.abortTimer = undefined;
        const current = thumbEntries.get(entry.key);
        if (current === entry && current.refs === 0 && current.url === null) {
          thumbEntries.delete(key);
          entry.controller.abort();
        }
      }, THUMBNAIL_ABORT_GRACE_MS);
    }
    return;
  }
}

export function clearThumbnailBlobCache(): void {
  for (const [, entry] of thumbEntries) {
    if (entry.abortTimer !== undefined) clearTimeout(entry.abortTimer);
    if (!entry.url) entry.controller.abort();
    if (entry.url && !entry.revoked) {
      entry.revoked = true;
      URL.revokeObjectURL(entry.url);
    }
  }
  thumbEntries.clear();
}

/** Lazy+cached counterpart of useAuthBlobUrl for thumbnails. Pass src=null until near viewport. */
export function useLazyAuthBlobUrl(
  src: string | null,
  versionKey = "",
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
    setBlobUrl(getCachedThumbnail(key));
    setError(false);
    acquireThumbnail(key, src)
      .then((url) => {
        if (live) setBlobUrl(url);
      })
      .catch((err: unknown) => {
        if (!live) return;
        if ((err as { name?: string } | null)?.name === "AbortError") return;
        setError(true);
      });
    return () => {
      live = false;
      releaseThumbnail(key);
    };
  }, [key, src]);

  return { blobUrl, error };
}
