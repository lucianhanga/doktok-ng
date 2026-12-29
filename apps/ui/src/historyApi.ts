import { friendlyHttpError } from "./api";

export interface SearchHistoryItem {
  id: string;
  query: string;
  filters: Record<string, unknown>;
  result_count: number | null;
  created_at: string;
}

export interface RecentDocumentItem {
  id: string;
  document_id: string;
  title: string;
  doc_filename?: string | null;
  occurred_at: string;
}

export interface RecentThreadItem {
  id: string;
  title: string;
  updated_at: string;
  message_count: number;
}

export interface UserHistoryResponse {
  searches: SearchHistoryItem[];
  recent_documents: RecentDocumentItem[];
  recent_threads: RecentThreadItem[];
}

export interface DeletedCountResponse {
  deleted: number;
}

export interface RestoreSearchItem {
  query: string;
  filters?: Record<string, unknown> | null;
  result_count?: number | null;
  created_at?: string | null;
}

export interface RestoredCountResponse {
  restored: number;
}

function normalizeHistory(raw: unknown): UserHistoryResponse {
  const data = (raw && typeof raw === "object" ? raw : {}) as Partial<UserHistoryResponse>;
  return {
    searches: Array.isArray(data.searches) ? data.searches : [],
    recent_documents: Array.isArray(data.recent_documents) ? data.recent_documents : [],
    recent_threads: Array.isArray(data.recent_threads) ? data.recent_threads : [],
  };
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const body = (await response.json()) as { detail?: unknown } | null;
      if (body && typeof body.detail === "string") detail = body.detail;
    } catch {
      // non-JSON error body - fall back to status-based message
    }
    throw friendlyHttpError(response.status, detail);
  }
  return (await response.json()) as T;
}

function historyQuery(opts?: { limit?: number; offset?: number }): string {
  const params = new URLSearchParams();
  params.set("limit", String(opts?.limit ?? 50));
  params.set("offset", String(opts?.offset ?? 0));
  return params.toString();
}

export async function fetchMyHistory(
  opts?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<UserHistoryResponse> {
  const raw = await requestJson<unknown>(`/api/v1/me/history?${historyQuery(opts)}`, { signal });
  return normalizeHistory(raw);
}

export function deleteMySearch(id: string): Promise<DeletedCountResponse> {
  return requestJson<DeletedCountResponse>(
    `/api/v1/me/history/searches/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  );
}

export function clearMySearches(): Promise<DeletedCountResponse> {
  return requestJson<DeletedCountResponse>("/api/v1/me/history/searches", { method: "DELETE" });
}

export function restoreMySearches(items: RestoreSearchItem[]): Promise<RestoredCountResponse> {
  return requestJson<RestoredCountResponse>("/api/v1/me/history/searches/restore", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });
}

export async function fetchAdminUserHistory(
  userId: string,
  opts?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<UserHistoryResponse> {
  const raw = await requestJson<unknown>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/history?${historyQuery(opts)}`,
    { signal },
  );
  return normalizeHistory(raw);
}

export function deleteAdminUserSearch(
  userId: string,
  searchId: string,
): Promise<DeletedCountResponse> {
  return requestJson<DeletedCountResponse>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/history/searches/${encodeURIComponent(searchId)}`,
    { method: "DELETE" },
  );
}

export function clearAdminUserSearches(userId: string): Promise<DeletedCountResponse> {
  return requestJson<DeletedCountResponse>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/history/searches`,
    { method: "DELETE" },
  );
}

export function formatRelativeTime(iso: string, nowMs = Date.now()): string {
  const ms = new Date(iso).getTime();
  if (Number.isNaN(ms)) return iso;
  const diff = Math.max(0, nowMs - ms);
  const mins = Math.floor(diff / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24 && diff < 86_400_000) return `${hours}h ago`;
  const days = Math.floor(diff / 86_400_000);
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days}d ago`;
  return new Date(ms).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}
