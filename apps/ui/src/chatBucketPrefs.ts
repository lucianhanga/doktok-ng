import { currentUser } from "./session";

export interface FavoriteBucket {
  key: string;
  title: string;
  docIds: string[];
  good: boolean;
  createdAt: number;
}

interface BucketPrefsState {
  good: Record<string, boolean>;
  favorites: FavoriteBucket[];
}

const EVENT_NAME = "doktok:bucket-prefs-changed";
const VIEW_KEY = "doktok.chat.bucketViewMode";

function storageKey(): string {
  const tenant = currentUser()?.tenant_id ?? "default";
  return `doktok.chat.buckets.v1.${tenant}`;
}

export function bucketKeyForDocs(docIds: string[]): string {
  return [...docIds].sort().join("|");
}

function readState(): BucketPrefsState {
  try {
    const raw = localStorage.getItem(storageKey());
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<BucketPrefsState>;
      return {
        good: parsed.good && typeof parsed.good === "object" ? parsed.good : {},
        favorites: Array.isArray(parsed.favorites) ? parsed.favorites : [],
      };
    }
  } catch {
    // fall through to empty state
  }
  return { good: {}, favorites: [] };
}

function writeState(s: BucketPrefsState): void {
  try {
    localStorage.setItem(storageKey(), JSON.stringify(s));
  } catch {
    // best-effort persistence
  }
  window.dispatchEvent(new CustomEvent(EVENT_NAME));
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

export function toggleBucketGood(key: string): void {
  const s = readState();
  const next = !s.good[key];
  s.good[key] = next;
  s.favorites = s.favorites.map((f) => (f.key === key ? { ...f, good: next } : f));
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

export function subscribeBucketPrefs(cb: () => void): () => void {
  const handler = () => cb();
  window.addEventListener(EVENT_NAME, handler);
  window.addEventListener("storage", handler);
  return () => {
    window.removeEventListener(EVENT_NAME, handler);
    window.removeEventListener("storage", handler);
  };
}
