import { currentUser } from "./session";
import { flushPreferencesNow, hydratePreferences, loadJSON, saveJSON } from "./persist";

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

/** Scope local cache by tenant+user AND use the same key in user_preferences (which is also
 * server-scoped by tenant_id + actor_identity). That prevents two users sharing a browser from
 * seeing each other's favorites, while giving real server per-user sync across devices (#1100 S2). */
function v2Key(): string {
  const u = currentUser();
  return `doktok.favorites.v2.${u?.tenant_id ?? "default"}.${u?.id ?? "anon"}`;
}

function legacyKey(): string {
  return `doktok.chat.buckets.v1.${currentUser()?.tenant_id ?? "default"}`;
}

function migratedFlagKey(): string {
  return `${v2Key()}.migrated`;
}

function sanitizeState(raw: unknown): BucketPrefsState {
  if (!raw || typeof raw !== "object") return { good: {}, notGood: {}, favorites: [] };
  const p = raw as Partial<BucketPrefsState>;
  const good: Record<string, boolean> = {};
  if (p.good && typeof p.good === "object") {
    for (const [k, v] of Object.entries(p.good)) if (typeof v === "boolean") good[k] = v;
  }
  const notGood: Record<string, boolean> = {};
  if (p.notGood && typeof p.notGood === "object") {
    for (const [k, v] of Object.entries(p.notGood)) if (typeof v === "boolean") notGood[k] = v;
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

/** One-time merge of legacy per-tenant localStorage favorites into the per-user v2 store.
 * Server-hydrated v2 items win on matching keys (so remote edits/removals aren't overwritten by
 * stale local copies); legacy-only favorites are kept so nothing saved locally disappears. */
function ensureMigrated(): void {
  const flag = migratedFlagKey();
  try {
    if (localStorage.getItem(flag) === "1") return;
  } catch {
    return;
  }
  const legacyRaw = loadJSON<unknown>(legacyKey(), null);
  const hasV2 = (() => {
    try {
      return localStorage.getItem(v2Key()) !== null;
    } catch {
      return false;
    }
  })();
  let next: BucketPrefsState;
  if (!hasV2 && legacyRaw) {
    next = sanitizeState(legacyRaw);
  } else {
    const base = sanitizeState(loadJSON<unknown>(v2Key(), null));
    const legacy = sanitizeState(legacyRaw);
    const keys = new Set(base.favorites.map((f) => f.key));
    const mergedFavs = [...base.favorites, ...legacy.favorites.filter((f) => !keys.has(f.key))];
    next = { favorites: mergedFavs, good: { ...legacy.good, ...base.good }, notGood: { ...legacy.notGood, ...base.notGood } };
  }
  if (legacyRaw || !hasV2) {
    saveJSON(v2Key(), next);
  }
  try {
    localStorage.setItem(flag, "1");
  } catch {
    /* ignore */
  }
}

function readState(): BucketPrefsState {
  ensureMigrated();
  return sanitizeState(loadJSON<unknown>(v2Key(), null));
}

function writeState(s: BucketPrefsState): void {
  saveJSON(v2Key(), s);
  window.dispatchEvent(new CustomEvent(EVENT_NAME));
}

export function bucketKeyForDocs(docIds: string[]): string {
  return [...docIds].sort().join("|");
}

export function isBucketGood(key: string): boolean {
  return Boolean(readState().good[key]);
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
  return Boolean(readState().notGood[key]);
}

/** Mutually exclusive Good / Not good rating for a bucket (#1124). */
export function setBucketRating(key: string, rating: "good" | "bad" | null): void {
  const s = readState();
  const isGood = rating === "good";
  s.good[key] = isGood;
  s.notGood[key] = rating === "bad";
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
  flushPreferencesNow();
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
