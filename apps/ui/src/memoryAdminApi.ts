// Admin content-free memory purge (#1255). Uses api.ts's friendlyHttpError so status/detail
// handling matches the rest of the SPA without touching api.ts. Relies on the global auth-fetch
// wrapper (installed in main.tsx) for bearer-token attachment. Never returns memory text.

import { friendlyHttpError } from "./api";

export interface PurgeUserMemoriesResult {
  deleted: number;
}

export async function purgeAdminUserMemories(
  userId: string,
): Promise<PurgeUserMemoriesResult> {
  const response = await fetch(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/memories`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    let detailMessage: string | undefined;
    try {
      const parsed = (await response.json()) as { detail?: unknown } | null;
      if (typeof parsed?.detail === "string" && parsed.detail.trim()) {
        detailMessage = parsed.detail;
      }
    } catch {
      /* non-JSON error body */
    }
    throw friendlyHttpError(response.status, detailMessage);
  }
  return (await response.json()) as PurgeUserMemoriesResult;
}
