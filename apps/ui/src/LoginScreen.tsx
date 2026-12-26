import { type FormEvent, useEffect, useRef, useState } from "react";

import { LoginError, loginRequest } from "./api";
import { setSession } from "./session";

const LAST_TENANT_KEY = "doktok.login.lastTenant";
const LAST_EMAIL_KEY = "doktok.login.lastEmail";
const MAX_REMEMBERED_LEN = 200;

function readRemembered(key: string): string {
  try {
    const raw = localStorage.getItem(key);
    if (typeof raw === "string" && raw.length <= MAX_REMEMBERED_LEN) return raw;
  } catch {
    /* localStorage unavailable: degrade to empty fields */
  }
  return "";
}

function writeRemembered(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* best-effort local-only persistence */
  }
}

/** The login gate shown when the server has password login enabled and there is no active session
 * (Phase 3). Remembers only the last non-sensitive tenant + email locally (never the password), so
 * returning users only type their password; on success stores session and calls onLoggedIn. */
export function LoginScreen({ onLoggedIn }: { onLoggedIn: () => void }) {
  const [tenant, setTenant] = useState(() => readRemembered(LAST_TENANT_KEY));
  const [email, setEmail] = useState(() => readRemembered(LAST_EMAIL_KEY));
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const passwordRef = useRef<HTMLInputElement>(null);

  // Focus password on mount when both identifiers were remembered; user only types password.
  useEffect(() => {
    if (readRemembered(LAST_TENANT_KEY) && readRemembered(LAST_EMAIL_KEY)) {
      passwordRef.current?.focus();
    }
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const cleanTenant = tenant.trim();
      const cleanEmail = email.trim();
      const result = await loginRequest(cleanTenant, cleanEmail, password);
      // Persist identifiers ONLY after a successful login; password is never persisted.
      writeRemembered(LAST_TENANT_KEY, cleanTenant);
      writeRemembered(LAST_EMAIL_KEY, cleanEmail);
      setSession(result.access_token, {
        id: result.user.id,
        email: result.user.email,
        role: result.user.role,
        tenant_id: result.user.tenant_id,
      });
      onLoggedIn();
    } catch (err) {
      setError(err instanceof LoginError ? err.message : "Login failed. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-screen">
      <form className="login-card" onSubmit={submit} aria-label="Sign in">
        <h1>DokTok NG</h1>
        <p className="muted">Sign in to continue.</p>
        {error && (
          <p className="status-error" role="alert">
            {error}
          </p>
        )}
        <label>
          Tenant
          <input
            type="text"
            autoComplete="organization"
            value={tenant}
            onChange={(e) => setTenant(e.target.value)}
            required
          />
        </label>
        <label>
          Email
          <input
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        <label>
          Password
          <input
            ref={passwordRef}
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        <button
          type="submit"
          className="login-submit"
          disabled={busy || !tenant.trim() || !email.trim() || !password}
        >
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
