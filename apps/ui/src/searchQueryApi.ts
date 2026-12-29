import { friendlyHttpError } from "./api";
import type { SearchGroup } from "./searchAst";

export interface SearchResultItem {
  document_id: string;
  title: string | null;
  original_filename: string;
  document_date: string | null;
  ingested_at: string | null;
  summary: string | null;
  tags: string[];
  entities: string[];
  matched_fields: string[];
}

export interface SearchQueryResponse {
  items: SearchResultItem[];
  total: number;
  elapsed_ms: number;
}

export interface SearchRefineRequest {
  current_ast: SearchGroup | null;
  utterance: string;
  language?: string | null;
  history?: string[];
}

export interface SearchRefineResponse {
  ast: SearchGroup;
  applied_summary: string;
  no_change: boolean;
  model?: string | null;
  usage?: Record<string, unknown> | null;
}

async function requestJson<T>(url: string, init: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const body = (await response.json()) as { detail?: unknown } | null;
      if (body && typeof body.detail === "string") detail = body.detail;
    } catch {
      // non-JSON error body - friendlyHttpError builds status-based message
    }
    throw friendlyHttpError(response.status, detail);
  }
  return (await response.json()) as T;
}

export function postSearchQuery(
  ast: SearchGroup,
  opts?: { limit?: number; offset?: number; record?: boolean; incognito?: boolean },
  signal?: AbortSignal,
): Promise<SearchQueryResponse> {
  return requestJson<SearchQueryResponse>("/api/v1/search/query", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ast,
      limit: opts?.limit ?? 30,
      offset: opts?.offset ?? 0,
      record: opts?.record ?? false,
      incognito: opts?.incognito ?? false,
    }),
    signal,
  });
}

export function postSearchRefine(
  body: SearchRefineRequest,
  signal?: AbortSignal,
): Promise<SearchRefineResponse> {
  return requestJson<SearchRefineResponse>("/api/v1/search/refine", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      current_ast: body.current_ast,
      utterance: body.utterance,
      language: body.language ?? null,
      history: body.history ?? [],
    }),
    signal,
  });
}
