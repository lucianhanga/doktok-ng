import { type FormEvent, useEffect, useRef, useState } from "react";

import { MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, changeOwnPassword } from "./accountApi";
import "./accountApi.css";
import { currentUser, setSession } from "./session";

/** Self-service "Change password" modal (#1204), reachable from Admin Users (and legacy AdminPanel) without
 * route changes. Wrong current password shows an inline error (backend returns 400, never 401);
 * success swaps the session token to the freshly-minted JWT, keeps the user signed in, and clears
 * the password fields. */
export function ChangePasswordModal({ onClose }: { onClose: () => void }) {
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [busy, setBusy] = useState(false);
  const currentRef = useRef<HTMLInputElement>(null);

  useEffect(() => currentRef.current?.focus(), []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccess(false);
    if (!currentPw) {
      setError("Enter your current password.");
      return;
    }
    if (newPw.length < MIN_PASSWORD_LENGTH || newPw.length > MAX_PASSWORD_LENGTH) {
      setError(`New password must be between ${MIN_PASSWORD_LENGTH} and ${MAX_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (newPw !== confirmPw) {
      setError("New password and confirmation do not match.");
      return;
    }
    setBusy(true);
    try {
      const result = await changeOwnPassword(currentPw, newPw);
      const existing = currentUser();
      setSession(
        result.access_token,
        existing && existing.id === result.user.id
          ? { ...existing, role: result.user.role }
          : {
              id: result.user.id,
              email: result.user.email,
              role: result.user.role,
              tenant_id: result.user.tenant_id,
            },
      );
      setCurrentPw("");
      setNewPw("");
      setConfirmPw("");
      setSuccess(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change password. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="admin-dialog-backdrop"
      onClick={() => {
        if (!busy) onClose();
      }}
    >
      <div
        className="admin-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Change password"
        onClick={(e) => e.stopPropagation()}
      >
        <h4>Change password</h4>
        <form onSubmit={submit} aria-label="Change own password">
          <div className="account-modal-fields">
            <label className="account-modal-field">
              Current password
              <input
                ref={currentRef}
                type="password"
                autoComplete="current-password"
                aria-label="Current password"
                value={currentPw}
                onChange={(e) => setCurrentPw(e.target.value)}
                required
              />
            </label>
            <label className="account-modal-field">
              New password
              <input
                type="password"
                autoComplete="new-password"
                aria-label="New password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                required
              />
            </label>
            <label className="account-modal-field">
              Confirm new password
              <input
                type="password"
                autoComplete="new-password"
                aria-label="Confirm new password"
                value={confirmPw}
                onChange={(e) => setConfirmPw(e.target.value)}
                required
              />
            </label>
          </div>
          <p className="muted">At least {MIN_PASSWORD_LENGTH} characters.</p>
          {error && (
            <p className="status-error" role="alert">
              {error}
            </p>
          )}
          {success && (
            <p className="status-success" role="status">
              Password changed. Your other sessions have been signed out.
            </p>
          )}
          <div className="admin-dialog-actions">
            <button type="button" className="link-button" onClick={onClose} disabled={busy}>
              {success ? "Close" : "Cancel"}
            </button>
            <button type="submit" className="link-button" disabled={busy}>
              {busy ? "Changing…" : "Change password"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
