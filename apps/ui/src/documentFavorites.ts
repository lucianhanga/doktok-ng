import { bulkUpdateDocumentFavorites, fetchFavoriteDocumentIds } from "./api";
import { currentUser } from "./session";

/** Shared client cache for per-principal single-document favorites (#1371), backed by the
 * user_document_favorites server store so Documents tiles, DocumentDetail star and Favorites all agree. */

export const DOC_FAVORITES_EVENT = "doktok:doc-favorites-changed";
const TTL_MS = 15_000;

export interface DocFavoritesChangeDetail {
  ids?: string[];
  favorite?: boolean;
}

let cacheScope = "";
let cacheIds = new Set<string>();
let cacheAt = 0;
let inflight: Promise<Set<string>> | null = null;

function scopeKey(): string {
  const u = currentUser();
  return `${u?.tenant_id ?? "default"}:${u?.id ?? "anon"}`;
}

function ensureScope(): void {
  const k = scopeKey();
  if (k !== cacheScope) {
    cacheScope = k;
    cacheIds = new Set();
    cacheAt = 0;
    inflight = null;
  }
}

function dispatch(detail: DocFavoritesChangeDetail | null): void {
  window.dispatchEvent(new CustomEvent(DOC_FAVORITES_EVENT, { detail }));
}

function sameSet(a: Set<string>, b: Set<string>): boolean {
  if (a.size !== b.size) return false;
  for (const x of a) if (!b.has(x)) return false;
  return true;
}

export function getFavoriteDocIdsSync(): Set<string> {
  ensureScope();
  return new Set(cacheIds);
}

export function loadFavoriteDocIds(force = false): Promise<Set<string>> {
  ensureScope();
  if (!force && cacheAt > 0 && Date.now() - cacheAt < TTL_MS) {
    return Promise.resolve(new Set(cacheIds));
  }
  if (inflight) return inflight;
  const reqScope = cacheScope;
  inflight = fetchFavoriteDocumentIds()
    .then((ids) => {
      ensureScope();
      if (cacheScope === reqScope) {
        const next = new Set(ids);
        const changed = !sameSet(cacheIds, next);
        cacheIds = next;
        cacheAt = Date.now();
        if (changed) dispatch(null);
      }
      return new Set(cacheIds);
    })
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

/** Optimistic local cache update + subscriber notification (no network). */
export function applyLocalFavoriteChange(ids: string[], favorite: boolean): void {
  ensureScope();
  const next = new Set(cacheIds);
  for (const id of ids) {
    if (!id) continue;
    if (favorite) next.add(id);
    else next.delete(id);
  }
  cacheIds = next;
  cacheAt = Date.now();
  dispatch({ ids, favorite });
}

/** Persist favorite flag on the server, then update shared cache and notify subscribers. */
export async function writeDocumentFavorites(ids: string[], favorite: boolean): Promise<void> {
  const clean = Array.from(new Set(ids.filter(Boolean)));
  for (let i = 0; i < clean.length; i += 500) {
    await bulkUpdateDocumentFavorites(clean.slice(i, i + 500), favorite);
  }
  applyLocalFavoriteChange(clean, favorite);
}

export function subscribeDocumentFavorites(
  cb: (detail: DocFavoritesChangeDetail | null) => void,
): () => void {
  const handler = (ev: Event) => cb((ev as CustomEvent<DocFavoritesChangeDetail | null>).detail ?? null);
  window.addEventListener(DOC_FAVORITES_EVENT, handler);
  return () => window.removeEventListener(DOC_FAVORITES_EVENT, handler);
}
