import { useEffect, useRef, useState } from "react";

import "./accountApi.css";

/** Confirmation dialog for admin "Revoke sessions" (#1204). Explains immediate logout on other
 * devices and offers optional revocation of user-owned API tokens (default off). */
export function RevokeSessionsDialog({
  userEmail,
  busy = false,
  error = null,
  onConfirm,
  onCancel,
}: {
  userEmail: string;
  busy?: boolean;
  error?: string | null;
  onConfirm: (revokeApiTokens: boolean) => void;
  onCancel: () => void;
}) {
  const [alsoTokens, setAlsoTokens] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);
  useEffect(() => cancelRef.current?.focus(), []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [busy, onCancel]);

  return (
    <div
      className="admin-dialog-backdrop"
      onClick={() => {
        if (!busy) onCancel();
      }}
    >
      <div
        className="admin-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={`Revoke sessions for ${userEmail}`}
        onClick={(e) => e.stopPropagation()}
      >
        <h4>Revoke sessions for {userEmail}?</h4>
        <p>
          All active login sessions on other devices for {userEmail} will be logged out immediately.
          Their password stays unchanged and they can sign back in.
        </p>
        <label className="account-check-row">
          <input
            type="checkbox"
            checked={alsoTokens}
            onChange={(e) => setAlsoTokens(e.target.checked)}
          />
          Also revoke user&apos;s API tokens
        </label>
        {error && (
          <p className="status-error" role="alert">
            {error}
          </p>
        )}
        <div className="admin-dialog-actions">
          <button
            type="button"
            className="link-button"
            ref={cancelRef}
            onClick={onCancel}
            disabled={busy}
          >
            Cancel
          </button>
          <button
            type="button"
            className="link-button admin-danger"
            onClick={() => onConfirm(alsoTokens)}
            disabled={busy}
          >
            {busy ? "Revoking…" : "Revoke sessions"}
          </button>
        </div>
      </div>
    </div>
  );
}
