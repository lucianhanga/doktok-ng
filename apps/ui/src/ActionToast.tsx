import { useEffect, useRef, useState } from "react";

export interface ActionToastProps {
  open: boolean;
  message: string;
  detail?: string | null;
  actionLabel?: string | null;
  busyLabel?: string;
  onAction?: (() => void | Promise<unknown>) | null;
  actionBusy?: boolean;
  onClose: () => void;
  durationMs?: number;
  pauseOnHover?: boolean;
  showDrain?: boolean;
  showClose?: boolean;
  closeLabel?: string;
  ariaLabel?: string;
  variant?: "default" | "success" | "danger";
}

const TICK_MS = 50;

function defaultBusyLabel(actionLabel: string): string {
  if (actionLabel === "Undo") return "Undoing…";
  if (actionLabel === "Retry") return "Retrying…";
  return "Working…";
}

/**
 * Standard global action/undo toast (Option A, #1071): bottom-center spartan snackbar,
 * default 5s auto-dismiss, pauses on hover/focus and while an action runs, optional 2px drain line.
 * Reusable anywhere (merge undo, bulk actions, saved confirmations, retry-on-failure).
 */
export function ActionToast({
  open,
  message,
  detail = null,
  actionLabel,
  busyLabel,
  onAction = null,
  actionBusy = false,
  onClose,
  durationMs = 5000,
  pauseOnHover = true,
  showDrain = true,
  showClose = true,
  closeLabel = "Dismiss notification",
  ariaLabel,
  variant = "default",
}: ActionToastProps) {
  const resolvedActionLabel =
    actionLabel !== undefined ? actionLabel : onAction ? "Undo" : null;
  const resolvedBusyLabel =
    busyLabel ?? (resolvedActionLabel ? defaultBusyLabel(resolvedActionLabel) : "Working…");

  const remainingRef = useRef(durationMs);
  const onCloseRef = useRef(onClose);
  const [drainFrac, setDrainFrac] = useState(1);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [internalBusy, setInternalBusy] = useState(false);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    remainingRef.current = durationMs;
    setDrainFrac(1);
    setHovered(false);
    setFocused(false);
  }, [open, message, durationMs]);

  const paused =
    (pauseOnHover && (hovered || focused)) || actionBusy || internalBusy;

  useEffect(() => {
    if (!open || paused || durationMs <= 0) return;
    let last = Date.now();
    const id = window.setInterval(() => {
      const now = Date.now();
      const dt = Math.max(0, now - last);
      last = now;
      remainingRef.current = Math.max(0, remainingRef.current - dt);
      setDrainFrac(durationMs > 0 ? remainingRef.current / durationMs : 0);
      if (remainingRef.current <= 0) {
        window.clearInterval(id);
        onCloseRef.current();
      }
    }, TICK_MS);
    return () => window.clearInterval(id);
  }, [open, paused, durationMs]);

  if (!open) return null;

  const busy = actionBusy || internalBusy;

  async function handleAction() {
    if (!onAction || busy) return;
    setInternalBusy(true);
    try {
      await onAction();
      onCloseRef.current();
    } catch {
      // Keep toast visible so the user can retry after a failed action.
    } finally {
      setInternalBusy(false);
    }
  }

  const cls =
    variant === "default" ? "action-toast" : `action-toast action-toast--${variant}`;

  return (
    <div
      className={cls}
      role="status"
      aria-live="polite"
      aria-atomic="true"
      aria-label={ariaLabel}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocused(false);
      }}
    >
      <div className="action-toast-body">
        <span className="action-toast-msg">{message}</span>
        {detail ? <span className="action-toast-detail">{detail}</span> : null}
      </div>
      {resolvedActionLabel && onAction ? (
        <button
          type="button"
          className="action-toast-action"
          disabled={busy}
          onClick={() => void handleAction()}
        >
          {busy ? resolvedBusyLabel : resolvedActionLabel}
        </button>
      ) : null}
      {showClose ? (
        <button
          type="button"
          className="action-toast-close"
          aria-label={closeLabel}
          onClick={() => onCloseRef.current()}
        >
          ✕
        </button>
      ) : null}
      {showDrain ? (
        <span
          className="action-toast-drain"
          aria-hidden="true"
          data-testid="action-toast-drain"
          style={{ width: `${(Math.max(0, Math.min(1, drainFrac)) * 100).toFixed(1)}%` }}
        />
      ) : null}
    </div>
  );
}
