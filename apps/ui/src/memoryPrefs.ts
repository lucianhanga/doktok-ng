import { loadJSON, saveJSON } from "./persist";

export const MEMORY_READ_KEY = "chat-memory-read";
export const MEMORY_WRITE_KEY = "chat-memory-write";

const PREFS_EVENT = "doktok-memory-prefs-changed";

export function loadMemoryRead(): boolean {
  return loadJSON<boolean>(MEMORY_READ_KEY, true) !== false;
}

export function loadMemoryWrite(): boolean {
  return loadJSON<boolean>(MEMORY_WRITE_KEY, true) !== false;
}

function emitChanged(): void {
  try {
    window.dispatchEvent(new Event(PREFS_EVENT));
  } catch {
    /* ignore non-DOM test environments */
  }
}

export function saveMemoryRead(value: boolean): void {
  saveJSON(MEMORY_READ_KEY, value);
  emitChanged();
}

export function saveMemoryWrite(value: boolean): void {
  saveJSON(MEMORY_WRITE_KEY, value);
  emitChanged();
}

export function subscribeMemoryPrefs(cb: () => void): () => void {
  window.addEventListener(PREFS_EVENT, cb);
  return () => window.removeEventListener(PREFS_EVENT, cb);
}

export const MEMORY_CATEGORY_LABELS: Record<string, string> = {
  all: "All",
  preference: "Preference",
  profile: "Profile",
  instruction: "Instruction",
  explicit: "Explicit",
  general: "General",
};

export function categoryLabel(cat: string | undefined): string {
  if (!cat) return "General";
  return MEMORY_CATEGORY_LABELS[cat] ?? cat;
}
