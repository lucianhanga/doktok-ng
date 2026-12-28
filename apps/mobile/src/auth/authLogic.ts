import { ApiError } from "../api/errors";
import type { AuthUser } from "../api/auth";

export interface SavedCredentials {
  tenantId: string;
  email: string;
  password: string;
}

export interface ColdStartDeps {
  getCredsRaw(): Promise<string | null>;
  deleteCreds(): Promise<void>;
  deleteToken(): Promise<void>;
  getSavedToken(): Promise<string | null>;
  saveToken(token: string): Promise<void>;
  login(creds: SavedCredentials): Promise<{ access_token: string; user: AuthUser }>;
  me(token: string): Promise<AuthUser>;
  timeoutMs?: number;
}

export interface ColdStartResult {
  status: "signedIn" | "signedOut";
  token: string | null;
  user: AuthUser | null;
  savedCredentials: SavedCredentials | null;
  offlineWarning: boolean;
}

export function isAuthRejection(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 401 || e.status === 403);
}

export function parseSavedCredentials(raw: string | null): SavedCredentials | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<SavedCredentials> | null;
    if (!parsed || typeof parsed !== "object") return null;
    if (typeof parsed.tenantId !== "string" || !parsed.tenantId.trim()) return null;
    if (typeof parsed.email !== "string" || !parsed.email.trim()) return null;
    if (typeof parsed.password !== "string" || !parsed.password) return null; // pragma: allowlist secret
    return { tenantId: parsed.tenantId, email: parsed.email, password: parsed.password }; // pragma: allowlist secret
  } catch {
    return null;
  }
}

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function base64UrlDecodeText(segment: string): string {
  const norm = segment.replace(/-/g, "+").replace(/_/g, "/");
  const out: number[] = [];
  let acc = 0;
  let bits = 0;
  for (const ch of norm) {
    if (ch === "=") break;
    const v = B64.indexOf(ch);
    if (v < 0) throw new Error("invalid base64url");
    acc = (acc << 6) | v;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out.push((acc >> bits) & 0xff);
    }
  }
  let bin = "";
  for (const b of out) bin += String.fromCharCode(b);
  // JWT payload is UTF-8; JSON ASCII fields decode fine and decodeURIComponent handles UTF-8 bytes.
  try {
    return decodeURIComponent(
      Array.from(out, (b) => `%${b.toString(16).padStart(2, "0")}`).join(""),
    );
  } catch {
    return bin;
  }
}

export function decodeJwtExpiryMs(token: string): number | null {
  try {
    const parts = token.split(".");
    if (parts.length < 2 || !parts[1]) return null;
    const payload = JSON.parse(base64UrlDecodeText(parts[1])) as { exp?: unknown };
    return typeof payload.exp === "number" && Number.isFinite(payload.exp)
      ? payload.exp * 1000
      : null;
  } catch {
    return null;
  }
}

export function shouldRefreshToken(
  token: string | null,
  nowMs: number,
  skewMs = 2 * 60 * 1000,
  loginAtMs?: number | null,
): boolean {
  if (!token) return false;
  const expMs = decodeJwtExpiryMs(token);
  if (expMs !== null) return expMs - nowMs < skewMs;
  if (loginAtMs != null) return nowMs - loginAtMs >= 55 * 60 * 1000;
  return false;
}

export function createSingleFlight<T>(fn: () => Promise<T>): () => Promise<T> {
  let inFlight: Promise<T> | null = null;
  return () => {
    if (inFlight) return inFlight;
    const p = fn();
    inFlight = p;
    const clear = () => {
      if (inFlight === p) inFlight = null;
    };
    void p.then(clear, clear);
    return p;
  };
}

function signedIn(
  token: string,
  user: AuthUser | null,
  savedCredentials: SavedCredentials | null,
  offlineWarning: boolean,
): ColdStartResult {
  return { status: "signedIn", token, user, savedCredentials, offlineWarning };
}

async function runColdStartInner(deps: ColdStartDeps): Promise<ColdStartResult> {
  let credsRaw: string | null = null;
  try {
    credsRaw = await deps.getCredsRaw();
  } catch {
    credsRaw = null;
  }

  let creds: SavedCredentials | null = null;
  if (credsRaw !== null) {
    creds = parseSavedCredentials(credsRaw);
    if (!creds) {
      await deps.deleteCreds().catch(() => {});
    }
  }

  let loginError: unknown = null;
  let hasLoginError = false;
  if (creds) {
    try {
      const res = await deps.login(creds);
      await deps.saveToken(res.access_token);
      return signedIn(res.access_token, res.user, creds, false);
    } catch (e) {
      loginError = e;
      hasLoginError = true;
    }
  }

  let savedToken: string | null = null;
  try {
    savedToken = await deps.getSavedToken();
  } catch {
    savedToken = null;
  }

  if (savedToken) {
    try {
      const u = await deps.me(savedToken);
      return signedIn(savedToken, u, creds, false);
    } catch (meErr) {
      if (isAuthRejection(meErr)) {
        await deps.deleteToken().catch(() => {});
        if (hasLoginError && isAuthRejection(loginError)) {
          await deps.deleteCreds().catch(() => {});
          return {
            status: "signedOut",
            token: null,
            user: null,
            savedCredentials: null,
            offlineWarning: false,
          };
        }
        return {
          status: "signedOut",
          token: null,
          user: null,
          savedCredentials: creds,
          offlineWarning: false,
        };
      }
      // Network / 5xx from apiMe: keep the saved token and credentials.
      return signedIn(savedToken, null, creds, true);
    }
  }

  if (hasLoginError && isAuthRejection(loginError) && creds) {
    await deps.deleteToken().catch(() => {});
    await deps.deleteCreds().catch(() => {});
    return { status: "signedOut", token: null, user: null, savedCredentials: null, offlineWarning: false };
  }

  return { status: "signedOut", token: null, user: null, savedCredentials: creds, offlineWarning: false };
}

export async function runColdStart(deps: ColdStartDeps): Promise<ColdStartResult> {
  const timeoutMs = deps.timeoutMs ?? 12_000;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      runColdStartInner(deps),
      new Promise<ColdStartResult>((resolve) => {
        timer = setTimeout(() => {
          void (async () => {
            let token: string | null = null;
            let creds: SavedCredentials | null = null;
            try {
              token = await deps.getSavedToken();
              creds = parseSavedCredentials(await deps.getCredsRaw());
            } catch {
              // keep fallback minimal
            }
            resolve(
              token
                ? signedIn(token, null, creds, true)
                : {
                    status: "signedOut",
                    token: null,
                    user: null,
                    savedCredentials: creds,
                    offlineWarning: false,
                  },
            );
          })();
        }, timeoutMs);
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}
