// Typed API calls for session revocation and self-service password change (#1204).
// Uses api.ts's exported friendlyHttpError so status/detail handling matches the rest of the SPA
// without touching api.ts. Relies on the global auth-fetch wrapper (installed in main.tsx) for
// bearer-token attachment and 401 session-expiry handling.

import { friendlyHttpError } from "./api";

export const MIN_PASSWORD_LENGTH = 12;
export const MAX_PASSWORD_LENGTH = 128;

export interface RevokeSessionsResult {
  user_id: string;
  token_version: number;
  revoked_api_tokens: number;
}

export interface ChangePasswordResult {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: {
    id: string;
    tenant_id: string;
    email: string;
    display_name: string;
    role: string;
  };
}

async function postJson<T>(url: string, body: unknown): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let detailMessage: string | undefined;
    try {
      const parsed = (await response.json()) as { detail?: unknown } | null;
      const detail = parsed?.detail;
      if (typeof detail === "string" && detail.trim()) detailMessage = detail;
      else if (Array.isArray(detail) && detail[0] && typeof detail[0] === "object") {
        const msg = (detail[0] as { msg?: unknown }).msg;
        if (typeof msg === "string") detailMessage = msg;
      }
    } catch {
      /* non-JSON error body */
    }
    throw friendlyHttpError(response.status, detailMessage);
  }
  return (await response.json()) as T;
}

export function revokeAdminUserSessions(
  userId: string,
  opts?: { revokeApiTokens?: boolean },
): Promise<RevokeSessionsResult> {
  return postJson<RevokeSessionsResult>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/revoke-sessions`,
    { revoke_api_tokens: opts?.revokeApiTokens ?? false },
  );
}

export function changeOwnPassword(
  currentPassword: string,
  newPassword: string,
): Promise<ChangePasswordResult> {
  return postJson<ChangePasswordResult>("/api/v1/auth/change-password", {
    current_password: currentPassword,
    new_password: newPassword,
  });
}
