import { currentUser } from "./session";
import { flushPreferencesNow, hydratePreferences, loadJSON, saveJSON, scopedLocalStorageKey } from "./persist";

export interface FavoriteBucket {
  key: string;
  title: string;
  docIds: string[];
  description?: string;
  good: boolean;
  createdAt: number;
}

interface BucketPrefsState {
  good: Record<string, boolean>;
  notGood: Record<string, boolean>;
  favorites: FavoriteBucket[];
}

const EVENT_NAME = "doktok:bucket-prefs-changed";
const VIEW_KEY = "doktok.chat.bucketViewMode";

/** Per-principal localStorage + server user_preferences cache key (#1202). Keyed by
 * `tenant_id + principal id` so two users (or operator vs user) on one browser never read or
 * overwrite each other's favorites. */
export function bucketPrefsStorageKey(tenantId?: string, principalId?: string): string {
  const u = currentUser();
  const tid = tenantId ?? u?.tenant_id ?? "default";
  const pid = principalId ?? u?.id ?? "anon";
  return scopedLocalStorageKey("doktok.favorites.v3", tid, pid);
}

/** Previous per-user v2 key: still hydrated from server user_preferences on upgraded devices and
 * merged one-time into `bucketPrefsStorageKey()` so existing users never lose favorites. */
function legacyV2Key(): string {
  const u = currentUser();
  return `doktok.favorites.v2.${u?.tenant_id ?? "default"}.${u?.id ?? "anon"}`;
}

function legacyKey(): string {
  return `doktok.chat.buckets.v1.${currentUser()?.tenant_id ?? "default"}`;
}

function migratedFlagKey(): string {
  return `${bucketPrefsStorageKey()}.migrated`;
}

function sanitizeState(raw: unknown): BucketPrefsState {
  if (!raw || typeof raw !== "object") return { good: {}, notGood: {}, favorites: [] };
  const p = raw as Partial<BucketPrefsState>;
  const good: Record<string, boolean> = {};
  if (p.good && typeof p.good === "object") {
    for (const [k, v] of Object.entries(p.good)) {
      if (k.startsWith("msg:") && typeof v === "boolean") good[k] = v;
    }
  }
  const notGood: Record<string, boolean> = {};
  if (p.notGood && typeof p.notGood === "object") {
    for (const [k, v] of Object.entries(p.notGood)) {
      if (k.startsWith("msg:") && typeof v === "boolean") notGood[k] = v;
    }
  }
  for (const k of Object.keys(notGood)) {
    if (notGood[k]) delete good[k];
  }
  const favorites: FavoriteBucket[] = [];
  const seen = new Set<string>();
  if (Array.isArray(p.favorites)) {
    for (const item of p.favorites) {
      if (!item || typeof item !== "object") continue;
      const f = item as Partial<FavoriteBucket>;
      if (typeof f.key !== "string" || !f.key || seen.has(f.key)) continue;
      if (!Array.isArray(f.docIds)) continue;
      seen.add(f.key);
      favorites.push({
        key: f.key,
        title: typeof f.title === "string" && f.title.trim() ? f.title : f.key,
        docIds: f.docIds.filter((d): d is string => typeof d === "string" && Boolean(d)),
        ...(typeof f.description === "string" && f.description ? { description: f.description } : {}),
        good: Boolean(f.good),
        createdAt: typeof f.createdAt === "number" ? f.createdAt : Date.now(),
      });
    }
  }
  return { good, notGood, favorites };
}

/** One-time per-principal merge of the prior per-user v2 key (plus legacy tenant key for operator)
 * into the scoped v3 store. The migration flag is namespaced per (tenant_id, principal id) so one
 * user's migration never marks another user's bucket migrated on a shared browser. Scoped v3
 * items win on matching keys so server-hydrated edits aren't overwritten by stale local copies. */
function ensureMigrated(): void {
  const flag = migratedFlagKey();
  const scopedKey = bucketPrefsStorageKey();
  try {
    if (localStorage.getItem(flag) === "1") return;
  } catch {
    return;
  }
  const base = sanitizeState(loadJSON<unknown>(scopedKey, null));
  const prevV2Raw = loadJSON<unknown>(legacyV2Key(), null);
  const legacyV1Raw = loadJSON<unknown>(legacyKey(), null);
  // Only pull per-tenant legacy v1 favorites into a user bucket when there was no prior per-user v2
  // bucket for this principal; otherwise legacy per-tenant data could bleed across users.
  const includeV1 = prevV2Raw === null && legacyV1Raw !== null && currentUser() === null;
  const legacy = includeV1 ? sanitizeState(legacyV1Raw) : null;
  const prevV2 = prevV2Raw !== null ? sanitizeState(prevV2Raw) : null;

  const favs = [...base.favorites];
  const keys = new Set(favs.map((f) => f.key));
  for (const source of [prevV2, legacy]) {
    if (!source) continue;
    for (const f of source.favorites) {
      if (!keys.has(f.key)) {
        keys.add(f.key);
        favs.push(f);
      }
    }
  }
  const next: BucketPrefsState = {
    favorites: favs,
    good: { ...(legacy?.good ?? {}), ...(prevV2?.good ?? {}), ...base.good },
    notGood: { ...(legacy?.notGood ?? {}), ...(prevV2?.notGood ?? {}), ...base.notGood },
  };
  if (prevV2 || legacy || favs.length > 0) {
    saveJSON(scopedKey, next);
  }
  try {
    localStorage.setItem(flag, "1");
  } catch {
    /* ignore */
  }
}

function readState(): BucketPrefsState {
  ensureMigrated();
  const raw = loadJSON<unknown>(bucketPrefsStorageKey(), null);
  const clean = sanitizeState(raw);
  if (raw && typeof raw === "object") {
    const p = raw as Partial<BucketPrefsState>;
    const hasLegacy =
      (p.good &&
        typeof p.good === "object" &&
        Object.keys(p.good).some((k) => !k.startsWith("msg:"))) ||
      (p.notGood &&
        typeof p.notGood === "object" &&
        Object.keys(p.notGood).some((k) => !k.startsWith("msg:")));
    if (hasLegacy) saveJSON(bucketPrefsStorageKey(), clean);
  }
  return clean;
}

function writeState(s: BucketPrefsState): void {
  saveJSON(bucketPrefsStorageKey(), s);
  window.dispatchEvent(new CustomEvent(EVENT_NAME));
}

export function bucketKeyForDocs(docIds: string[]): string {
  return [...docIds].sort().join("|");
}

export function messageRatingKey(messageId: string): string {
  return `msg:${messageId}`;
}

export function isBucketGood(key: string): boolean {
  const s = readState();
  if (key.startsWith("msg:")) return Boolean(s.good[key]);
  return Boolean(s.favorites.find((f) => f.key === key)?.good);
}

export function getMessageRating(messageId: string): "good" | "bad" | null {
  const s = readState();
  const key = messageRatingKey(messageId);
  if (s.notGood[key]) return "bad";
  if (s.good[key]) return "good";
  return null;
}

export function isMessageRatedGood(messageId: string): boolean {
  return getMessageRating(messageId) === "good";
}

export function isMessageRatedNotGood(messageId: string): boolean {
  return getMessageRating(messageId) === "bad";
}

export function setMessageRating(messageId: string, rating: "good" | "bad" | null): void {
  setBucketRating(messageRatingKey(messageId), rating);
}

export function isBucketFavorite(key: string): boolean {
  return readState().favorites.some((f) => f.key === key);
}

export function getFavoriteBuckets(): FavoriteBucket[] {
  return readState().favorites.slice().sort((a, b) => b.createdAt - a.createdAt);
}

export function getFavoriteBucketByKey(key: string): FavoriteBucket | undefined {
  return readState().favorites.find((f) => f.key === key);
}

/** Upsert a favorite bucket by stable key, preserving createdAt/good on update (#1109). */
export function saveFavoriteFromChat(input: {
  key: string;
  title: string;
  docIds: string[];
  description?: string;
}): void {
  const title = input.title.trim() || input.key;
  const docIds = Array.from(new Set(input.docIds.filter(Boolean)));
  const description = input.description?.trim() || undefined;
  const s = readState();
  const idx = s.favorites.findIndex((f) => f.key === input.key);
  if (idx >= 0) {
    const next = { ...s.favorites[idx], title, docIds };
    if (description) next.description = description;
    else delete next.description;
    s.favorites[idx] = next;
  } else {
    s.favorites = [
      {
        key: input.key,
        title,
        docIds,
        ...(description ? { description } : {}),
        good: Boolean(s.good[input.key]),
        createdAt: Date.now(),
      },
      ...s.favorites,
    ];
  }
  writeState(s);
}

export function updateFavoriteBucketDescription(key: string, description: string): void {
  const s = readState();
  s.favorites = s.favorites.map((f) =>
    f.key === key ? { ...f, description: description.trim() || undefined } : f,
  );
  writeState(s);
}

export function toggleBucketGood(key: string): void {
  setBucketRating(key, isBucketGood(key) ? null : "good");
}

export function isBucketNotGood(key: string): boolean {
  return key.startsWith("msg:") ? Boolean(readState().notGood[key]) : false;
}

/** Mutually exclusive Good / Not good rating. Answer ratings live under `msg:` keys only;
 * favorite-level Good toggles on legacy keys update `FavoriteBucket.good` without entering maps. */
export function setBucketRating(key: string, rating: "good" | "bad" | null): void {
  const s = readState();
  const isGood = rating === "good";
  if (key.startsWith("msg:")) {
    if (rating === "good") {
      s.good[key] = true;
      delete s.notGood[key];
    } else if (rating === "bad") {
      s.notGood[key] = true;
      delete s.good[key];
    } else {
      delete s.good[key];
      delete s.notGood[key];
    }
  }
  s.favorites = s.favorites.map((f) => (f.key === key ? { ...f, good: isGood } : f));
  writeState(s);
}

export function toggleBucketFavorite(item: {
  key: string;
  title: string;
  docIds: string[];
}): void {
  const s = readState();
  if (s.favorites.some((f) => f.key === item.key)) {
    s.favorites = s.favorites.filter((f) => f.key !== item.key);
  } else {
    s.favorites = [
      {
        key: item.key,
        title: item.title,
        docIds: [...item.docIds],
        good: Boolean(s.good[item.key]),
        createdAt: Date.now(),
      },
      ...s.favorites,
    ];
  }
  writeState(s);
}

export function renameFavoriteBucket(key: string, title: string): void {
  const clean = title.trim();
  if (!clean) return;
  const s = readState();
  s.favorites = s.favorites.map((f) => (f.key === key ? { ...f, title: clean } : f));
  writeState(s);
}

export function updateFavoriteBucketDocs(key: string, docIds: string[]): void {
  const s = readState();
  s.favorites = s.favorites.map((f) =>
    f.key === key ? { ...f, docIds: Array.from(new Set(docIds)) } : f,
  );
  writeState(s);
}

/** Appends non-duplicate ids and returns the ids actually added (useful for Undo). */
export function addDocsToFavoriteBucket(key: string, docIds: string[]): string[] {
  const s = readState();
  const f = s.favorites.find((x) => x.key === key);
  if (!f) return [];
  const have = new Set(f.docIds);
  const added = docIds.filter((d) => d && !have.has(d));
  if (added.length) {
    f.docIds = [...f.docIds, ...added];
    writeState(s);
  }
  return added;
}

export function removeFavoriteBucket(
  key: string,
): { bucket: FavoriteBucket; index: number } | null {
  const s = readState();
  const index = s.favorites.findIndex((f) => f.key === key);
  if (index < 0) return null;
  const [bucket] = s.favorites.splice(index, 1);
  writeState(s);
  return { bucket, index };
}

export function restoreFavoriteBucket(
  snapshot: { bucket: FavoriteBucket; index: number },
): void {
  const s = readState();
  if (s.favorites.some((f) => f.key === snapshot.bucket.key)) return;
  const idx = Math.max(0, Math.min(snapshot.index, s.favorites.length));
  s.favorites.splice(idx, 0, {
    ...snapshot.bucket,
    docIds: [...snapshot.bucket.docIds],
  });
  writeState(s);
}

/** Single-document favorite uses the docId itself as key so it is idempotent. */
export function isDocumentStarred(docId: string): boolean {
  return readState().favorites.some((f) => f.key === docId);
}

export function toggleDocumentFavorite(docId: string, title: string): void {
  if (!docId) return;
  toggleBucketFavorite({
    key: docId,
    title: title || docId,
    docIds: [docId],
  });
}

export function getBucketViewMode(): "big" | "list" {
  try {
    return localStorage.getItem(VIEW_KEY) === "list" ? "list" : "big";
  } catch {
    return "big";
  }
}

export function setBucketViewMode(mode: "big" | "list"): void {
  try {
    localStorage.setItem(VIEW_KEY, mode);
  } catch {
    // ignore
  }
}

/** Flush pending local edits, then pull latest server state into cache and notify subscribers. */
export async function refreshFavoritesFromServer(): Promise<void> {
  await flushPreferencesNow();
  await hydratePreferences();
  window.dispatchEvent(new CustomEvent(EVENT_NAME));
}

export function subscribeBucketPrefs(cb: () => void): () => void {
  const handler = () => cb();
  window.addEventListener(EVENT_NAME, handler);
  window.addEventListener("storage", handler);
  return () => {
    window.removeEventListener(EVENT_NAME, handler);
    window.removeEventListener("storage", handler);
  };
}
