import { BACKEND_URL } from "../config";
import { ApiError } from "./errors";

export { ApiError } from "./errors";

export interface AuthInterceptors {
  refreshSession: () => Promise<string>;
  getCurrentToken?: () => string | null;
}

let authInterceptors: AuthInterceptors | null = null;

/** Registered by AuthProvider while mounted (#1232); all authenticated apiFetch calls use it. */
export function setAuthInterceptors(handlers: AuthInterceptors | null): void {
  authInterceptors = handlers;
}

export async function apiFetch<T>(
  path: string,
  opts: { method?: string; body?: unknown; token?: string } = {},
): Promise<T> {
  const doFetch = async (bearer?: string): Promise<Response> => {
    const headers: Record<string, string> = {};
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (bearer) headers.Authorization = `Bearer ${bearer}`;
    try {
      return await fetch(`${BACKEND_URL}${path}`, {
        method: opts.method ?? "GET",
        headers,
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      });
    } catch {
      throw new ApiError(0, `cannot reach the backend at ${BACKEND_URL}`);
    }
  };

  let resp: Response;
  try {
    resp = await doFetch(opts.token);
  } catch (e) {
    throw e;
  }

  const isAuthEndpoint = path.startsWith("/api/v1/auth/");
  if (resp.status === 401 && opts.token && authInterceptors && !isAuthEndpoint) {
    const interceptors = authInterceptors;
    const current = interceptors.getCurrentToken?.() ?? null;
    const nextToken =
      current && current !== opts.token ? current : await interceptors.refreshSession();
    resp = await doFetch(nextToken);
  }

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const body = (await resp.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // keep the status text
    }
    throw new ApiError(resp.status, detail);
  }
  if (resp.status === 204) return undefined as T; // No Content (deletes)
  return (await resp.json()) as T;
}
