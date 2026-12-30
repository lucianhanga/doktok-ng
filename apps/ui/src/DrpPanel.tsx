import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import {
  BackupExportBusyError,
  BackupPassphraseTooShortError,
  DrillRejectedError,
  DrpActionError,
  applyRestore,
  applyPointRecovery,
  downloadBackupArchive,
  fetchBackupExportStatus,
  fetchDrpHistory,
  fetchDrpStatus,
  fetchRestorePoints,
  fetchRestoreStatus,
  formatBytes,
  formatDuration,
  previewPointRecovery,
  previewRestore,
  refreshRestorePoints,
  runDrpBackup,
  startBackupExport,
  triggerDrill,
  type AzureRestorePoint,
  type BackupEvent,
  type BackupExportInfo,
  type BackupLegStatus,
  type DrpHistoryResponse,
  type DrpStatusResponse,
  type LocalRestorePoint,
  type RecoveryPreviewResponse,
  type RecoveryScope,
  type RestorePoint,
  type RestorePreview,
  type RestoreStatus,
  type RestorePointsResponse,
} from "./api";
import { ActionToast } from "./ActionToast";
import { useBackLayer } from "./backLayers";
import { HairlineProgress } from "./HairlineProgress";
import { loadUiMode, type UiMode } from "./mode";
import { useCallerInfo } from "./useCallerInfo";
import { useMediaQuery } from "./hooks";
import "./drpPanel.css";

const DRILL_FILTER_LEGS: { value: string; label: string }[] = [
  { value: "", label: "All" },
  { value: "pg", label: "DB" },
  { value: "files", label: "Files" },
  { value: "offsite", label: "Azure" },
  { value: "drill", label: "Drill" },
  { value: "restore", label: "Restore" },
  { value: "portable", label: "Portable" },
];

const LEG_DISPLAY: Record<string, string> = {
  pg: "Local DB",
  files: "Local files",
  offsite: "Azure",
  drill: "Drill",
  restore: "Restore",
  portable: "Portable",
  prune: "Prune",
};

function fmtRel(seconds: number | null | undefined): string {
  if (seconds == null || Number.isNaN(seconds)) return "never";
  const s = Math.max(0, Math.round(seconds));
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return m ? `${h}h ${m}m ago` : `${h} h ago`;
  }
  return `${Math.floor(s / 86400)} d ago`;
}

function fmtShortAge(seconds: number | null | undefined): string {
  if (seconds == null || Number.isNaN(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

function fmtClock(tsIso: string | null | undefined): string {
  if (!tsIso) return "—";
  const d = new Date(tsIso);
  if (Number.isNaN(d.getTime())) return "—";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function fmtDateTimeLabel(tsIso: string | null | undefined): string {
  if (!tsIso) return "—";
  const d = new Date(tsIso);
  if (Number.isNaN(d.getTime())) return tsIso;
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function shortId(id: string | undefined): string {
  if (!id) return "—";
  return /^[0-9a-f]{12,}$/i.test(id) ? id.slice(0, 8) : id;
}

function ageOfLeg(leg: BackupLegStatus | undefined, nowMs: number): number | null {
  if (!leg) return null;
  if (typeof leg.age_seconds === "number") return leg.age_seconds;
  if (!leg.last_run_at) return null;
  const t = Date.parse(leg.last_run_at);
  if (Number.isNaN(t)) return null;
  return Math.max(0, Math.round((nowMs - t) / 1000));
}

type Tone = "ok" | "warn" | "bad" | "run" | "mut";

interface LegHealth {
  state: "ok" | "stale" | "failed" | "unknown" | "running";
  tone: Tone;
  word: string;
  wordClass: string;
  ageSec: number | null;
  detail: string;
}

function combineLegStates(states: string[]): string {
  if (states.includes("failed")) return "failed";
  if (states.includes("stale")) return "stale";
  if (states.includes("unknown")) return "unknown";
  return "ok";
}

function legHealth(state: string, ageSec: number | null, detail: string, running = false): LegHealth {
  if (running) return { state: "running", tone: "run", word: "Running", wordClass: "run", ageSec, detail };
  if (state === "failed") return { state: "failed", tone: "bad", word: "Failed", wordClass: "bad", ageSec, detail };
  if (state === "stale") return { state: "stale", tone: "warn", word: "Stale", wordClass: "warn", ageSec, detail };
  if (state === "ok") return { state: "ok", tone: "ok", word: "Healthy", wordClass: "ok", ageSec, detail };
  return { state: "unknown", tone: "mut", word: "Unknown", wordClass: "mut", ageSec, detail };
}

function localHealth(drp: DrpStatusResponse | null, running: boolean, nowMs: number): LegHealth {
  const s = drp?.status;
  const pg = s?.pg;
  const files = s?.files;
  const st = combineLegStates([pg?.state ?? "unknown", files?.state ?? "unknown"]);
  const ages = [ageOfLeg(pg, nowMs), ageOfLeg(files, nowMs)].filter((x): x is number => x != null);
  const age = ages.length ? Math.max(...ages) : null;
  const detail = files?.detail || pg?.detail || "";
  return legHealth(st, age, detail, running || s?.active_backup === "local");
}

function azureHealth(drp: DrpStatusResponse | null, running: boolean, nowMs: number): LegHealth {
  const s = drp?.status;
  const af = s?.offsite_files ?? s?.offsite;
  const ad = s?.offsite_db ?? s?.offsite;
  const st = combineLegStates([af?.state ?? "unknown", ad?.state ?? "unknown"]);
  const ages = [ageOfLeg(af, nowMs), ageOfLeg(ad, nowMs)].filter((x): x is number => x != null);
  const age = ages.length ? Math.max(...ages) : null;
  return legHealth(st, age, s?.offsite?.detail || "", running || s?.active_backup === "azure");
}

function drillHealth(drp: DrpStatusResponse | null, busy: boolean, nowMs: number): LegHealth & { ok: boolean } {
  const d = drp?.status.drill;
  const age = ageOfLeg(d, nowMs);
  const st = legHealth(d?.state ?? "unknown", age, d?.detail || "", busy);
  return { ...st, ok: d?.state === "ok" };
}

function nextLocalLabel(drp: DrpStatusResponse | null, nowMs: number): string {
  const iso = drp?.status.next_local_at;
  let ts: number | null = iso ? Date.parse(iso) : null;
  if (ts != null && Number.isNaN(ts)) ts = null;
  if (ts == null) {
    const d = new Date(nowMs);
    const next = new Date(d);
    next.setMinutes(10, 0, 0);
    next.setHours(d.getHours() - (d.getHours() % 4) + 4, 10, 0, 0);
    ts = next.getTime();
  }
  const diffSec = Math.max(0, Math.round((ts - nowMs) / 1000));
  const h = Math.floor(diffSec / 3600);
  const m = Math.floor((diffSec % 3600) / 60);
  return h ? `in ${h}h ${m}m` : `in ${m}m`;
}

function pointTitle(p: RestorePoint): string {
  return fmtDateTimeLabel(p.created_at);
}

function pointSizeText(p: RestorePoint): string {
  if (p.source === "local") {
    if (p.size_bytes != null && p.size_bytes > 0) return formatBytes(p.size_bytes);
    return "local snapshot";
  }
  return p.archive_bytes > 0 ? `${formatBytes(p.archive_bytes)} DB` : "Azure daily";
}

function isTerminalRestore(st: RestoreStatus | null): boolean {
  return st?.state === "done" || st?.state === "failed";
}

/* ---------------- Dialog shell (portal, Escape, hardware Back, focus restore) ---------------- */
function DrpDialog({
  title,
  onClose,
  children,
  footer,
  wide = false,
  closable = true,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  footer?: React.ReactNode;
  wide?: boolean;
  closable?: boolean;
}) {
  const sheetRef = useRef<HTMLDivElement | null>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useBackLayer(closable, () => {
    if (closable) closeRef.current();
  }, "drp-dialog");

  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    sheetRef.current?.focus({ preventScroll: true });
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape" && closable) {
        e.stopPropagation();
        closeRef.current();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (prev && prev.isConnected) prev.focus({ preventScroll: true });
    };
  }, [closable]);

  return createPortal(
    <div
      className="drp2-scrim"
      onMouseDown={(e) => {
        if (closable && e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={sheetRef}
        tabIndex={-1}
        className={wide ? "drp2-sheet drp2-sheet-wide" : "drp2-sheet"}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="drp2-sh-h">
          <span className="drp2-sh-title">{title}</span>
          {closable && (
            <button type="button" className="drp2-x" aria-label="Close dialog" onClick={onClose}>
              ✕
            </button>
          )}
        </div>
        <div className="drp2-sh-b">{children}</div>
        {footer && <div className="drp2-sh-f">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/* ---------------- Live recovery progress (shared by point, portable, banner reopen) ---------------- */
const FALLBACK_STEPS: { key: string; label: string }[] = [
  { key: "snapshot", label: "Pre-restore safety snapshot (local restic)" },
  { key: "quiesce", label: "Maintenance ON · quiesce & stop worker" },
  { key: "db", label: "Restore database (pg_restore)" },
  { key: "files", label: "Restore files volume" },
  { key: "verify", label: "Verify table counts · migrate · ANALYZE" },
  { key: "finish", label: "Restart worker · lift maintenance" },
];

function stepsFromStatus(st: RestoreStatus | null): { label: string; state: string }[] {
  if (!st) return FALLBACK_STEPS.map((s) => ({ label: s.label, state: "pending" }));
  if (Array.isArray(st.steps) && st.steps.length > 0) {
    return st.steps.map((s) => ({ label: s.label || s.key, state: s.state }));
  }
  const idx = FALLBACK_STEPS.findIndex((s) => s.key === st.step);
  const doneAll = st.state === "done";
  return FALLBACK_STEPS.map((s, i) => ({
    label: s.label,
    state: doneAll || (idx >= 0 && i < idx) ? "done" : i === idx && !isTerminalRestore(st) ? "running" : "pending",
  }));
}

function LiveRecoveryView({
  onSettled,
  onViewLog,
  onClose,
  expectedRestoreId = null,
}: {
  onSettled: (ok: boolean) => void;
  onViewLog: () => void;
  onClose: () => void;
  expectedRestoreId?: string | null;
}) {
  const [st, setSt] = useState<RestoreStatus | null>(null);
  const [connErr, setConnErr] = useState(false);
  const settledRef = useRef(false);
  const onSettledRef = useRef(onSettled);
  onSettledRef.current = onSettled;

  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        const res = await fetchRestoreStatus();
        if (cancelled) return;
        if (expectedRestoreId && res.restore_id !== expectedRestoreId) return;
        setSt(res);
        setConnErr(false);
        if (isTerminalRestore(res)) {
          if (!settledRef.current) {
            settledRef.current = true;
            onSettledRef.current(res.state === "done");
          }
        }
      } catch {
        if (!cancelled) setConnErr(true);
      }
    };
    void poll();
    const id = window.setInterval(() => void poll(), 2000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, [expectedRestoreId]);

  const terminal = isTerminalRestore(st);
  const steps = stepsFromStatus(st);
  const doneCount = steps.filter((s) => s.state === "done").length;
  const runningCount = steps.filter((s) => s.state === "running").length;
  const frac =
    typeof st?.progress === "number" && !Number.isNaN(st.progress)
      ? st.progress
      : steps.length > 0
        ? (doneCount + runningCount * 0.35) / steps.length
        : 0;
  const rollback = st?.step === "rollback" && !terminal;
  const lineColor = terminal
    ? st?.state === "done"
      ? "var(--success)"
      : "var(--danger)"
    : rollback
      ? "var(--warning)"
      : "var(--accent)";
  const stepLabel =
    steps.find((s) => s.state === "running")?.label ||
    FALLBACK_STEPS.find((s) => s.key === st?.step)?.label ||
    st?.step ||
    "Preparing";

  if (st && st.state === "done") {
    return (
      <div>
        <div className="drp2-banner">
          <div>
            <div style={{ fontWeight: 600 }}><span className="drp2-ok-txt">✓</span> Recovery completed</div>
            {st?.detail && <div className="drp2-muted" style={{ marginTop: 4 }}>{st.detail}</div>}
          </div>
        </div>
        <p className="drp2-muted">Backup history and audit trail were updated. Restore point indexes refresh automatically.</p>
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "8px -16px -12px" }}>
          <button type="button" className="drp2-btn" onClick={onViewLog}>Open event log</button>
          <button type="button" className="drp2-btn drp2-btn-primary" onClick={onClose}>Done</button>
        </div>
      </div>
    );
  }

  if (st && st.state === "failed") {
    const rolledBack = /rolled back/i.test(st.detail);
    return (
      <div>
        <div className="drp2-banner drp2-banner-bad" role="alert">
          <div>
            <div style={{ fontWeight: 600 }}>Recovery failed{rolledBack ? " — rolled back" : ""}</div>
            {st.detail && <div style={{ marginTop: 4 }}>{st.detail}</div>}
          </div>
        </div>
        <p className="drp2-muted">
          {rolledBack
            ? "The pre-restore database and files were restored from the rollback copy. Details are in the event log."
            : "Inspect the event log and host restore status. Maintenance may remain ON for manual intervention if rollback could not complete."}
        </p>
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "8px -16px -12px" }}>
          <button type="button" className="drp2-btn" onClick={onViewLog}>Open event log</button>
          <button type="button" className="drp2-btn drp2-btn-primary" onClick={onClose}>Close</button>
        </div>
      </div>
    );
  }

  return (
    <div>
      <div className="drp2-small drp2-muted">
        {rollback ? "Rolling back to pre-restore state" : st?.state === "validating" ? "Validating restore request…" : stepLabel}
      </div>
      <div className="mt6" style={{ marginTop: 8 }}>
        <HairlineProgress
          frac={rollback ? frac : st?.progress == null ? 1 : frac}
          color={lineColor}
          breathe={st?.progress == null && !rollback}
          tooltip={`Recovery progress: ${stepLabel}${typeof st?.progress === "number" ? ` (${Math.round(st.progress * 100)}%)` : ""}`}
          testId="drp-recovery-progress"
        />
      </div>
      <div className="drp2-steps" data-testid="drp-recovery-steps">
        {steps.map((s, i) => {
          const cls =
            s.state === "failed"
              ? "drp2-step-failed"
              : s.state === "done"
                ? "drp2-step-done"
                : s.state === "running"
                  ? "drp2-step-cur"
                  : "";
          const mark = s.state === "done" ? "✓" : s.state === "failed" ? "✕" : s.state === "running" ? "▸" : "·";
          return (
            <div key={`${s.label}-${i}`} className={`drp2-step ${cls}`}>
              <span>{mark}</span>
              <span>{s.label}</span>
            </div>
          );
        })}
      </div>
      {st?.detail && <div className="drp2-muted small">{st.detail}</div>}
      <p className="drp2-muted drp2-small">
        Maintenance mode is ON — normal API writes return 503 while data is restored. Runs out-of-band on the server: closing this window does not cancel recovery.
      </p>
      {connErr && <p className="drp2-muted drp2-small">Reconnecting to status endpoint…</p>}
      <div className="drp2-sh-f" style={{ margin: "8px -16px -12px" }}>
        <button type="button" className="drp2-btn" onClick={onClose}>Hide (runs in background)</button>
      </div>
    </div>
  );
}

/* ---------------- Point-in-time recovery flow (preview -> confirm -> live) ---------------- */
function PointRecoveryFlow({
  point,
  inMaint,
  onClose,
  onViewLog,
  onStarted,
  onSettled,
}: {
  point: RestorePoint;
  inMaint: boolean;
  onClose: () => void;
  onViewLog: () => void;
  onStarted: (restoreId: string) => void;
  onSettled: (ok: boolean) => void;
}) {
  const [scope, setScope] = useState<RecoveryScope>("both");
  const [phase, setPhase] = useState<"preview" | "confirm" | "live">("preview");
  const [preview, setPreview] = useState<RecoveryPreviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [applyBusy, setApplyBusy] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);

  useEffect(() => {
    if (phase !== "preview") return;
    const c = new AbortController();
    let cancelled = false;
    setLoading(true);
    setPreview(null);
    setError(null);
    previewPointRecovery({ source: point.source, point_id: point.id, scope }, c.signal)
      .then((res) => {
        if (cancelled) return;
        setPreview(res);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) return;
        setError(err instanceof Error ? err.message : "Precheck failed");
        setLoading(false);
      });
    return () => {
      cancelled = true;
      c.abort();
    };
  }, [point.source, point.id, scope, phase]);

  async function startApply() {
    if (!preview || applyBusy) return;
    setApplyBusy(true);
    setError(null);
    try {
      const res = await applyPointRecovery({
        source: point.source,
        point_id: preview.point_id || point.id,
        scope,
        preview_token: preview.preview_token,
        confirm: true,
        confirmation: confirmText.trim(),
      });
      setRunId(res.restore_id || null);
      onStarted(res.restore_id || "");
      setPhase("live");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not start recovery");
    } finally {
      setApplyBusy(false);
    }
  }

  if (phase === "live") {
    return <LiveRecoveryView expectedRestoreId={runId} onSettled={onSettled} onViewLog={onViewLog} onClose={onClose} />;
  }

  if (phase === "confirm" && preview) {
    const expected = preview.confirmation || "RESTORE";
    const ok = confirmText.trim() === expected;
    return (
      <>
        <div className="drp2-banner drp2-banner-warn drp2-small">
          <div>
            This replaces the <b>{scope === "both" ? "database and files" : scope === "database" ? "database" : "files"}</b> on this server with{" "}
            <b>{preview.point_label || pointTitle(point)}</b>. A pre-restore safety snapshot is taken first so the operation can be rolled back.
          </div>
        </div>
        <div className="drp2-small">
          Type exactly: <code className="drp2-mono drp2-word-run">{expected}</code>
        </div>
        <input
          type="text"
          className="drp2-inp"
          aria-label="Recovery confirmation phrase"
          value={confirmText}
          onChange={(e) => setConfirmText(e.target.value)}
          placeholder={expected}
          autoComplete="off"
          spellCheck={false}
        />
        {error && <p role="alert" className="drp2-alert">{error}</p>}
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
          <button type="button" className="drp2-btn" disabled={applyBusy} onClick={() => setPhase("preview")}>
            Back
          </button>
          <button type="button" className="drp2-btn drp2-btn-primary" disabled={!ok || applyBusy || inMaint} onClick={() => void startApply()}>
            {applyBusy ? "Starting…" : "Start recovery"}
          </button>
        </div>
      </>
    );
  }

  const canContinue = !!preview?.ok && preview.secrets_key_match && !inMaint;
  return (
    <>
      <div className="drp2-kv"><span>Source</span><span>{point.source === "azure" ? "Azure daily backup" : "Local restic snapshot"}</span></div>
      <div className="drp2-kv"><span>Point in time</span><span>{pointTitle(point)}{point.age_seconds != null ? ` (${fmtRel(point.age_seconds)})` : ""}</span></div>
      <div className="drp2-kv"><span>Identifier</span><span className="drp2-mono">{point.source === "local" ? shortId(point.id) : point.id}</span></div>

      <div className="drp2-sec-h"><span className="drp2-sec-title">What to restore</span></div>
      <div className="drp2-radio-group" role="radiogroup" aria-label="Recovery scope">
        {([
          ["both", "Database + files (full recovery)", "Tags, history, favorites, chats and documents together"],
          ["database", "Database only", "Keeps current files on disk — use when only DB was affected"],
          ["files", "Files only", "Keeps current database — restores originals and searchable files"],
        ] as const).map(([k, label, sub]) => (
          <button
            key={k}
            type="button"
            role="radio"
            aria-checked={scope === k}
            className="drp2-radio"
            onClick={() => setScope(k)}
          >
            <span style={{ flex: 1 }}>
              <span style={{ display: "block", fontWeight: scope === k ? 600 : 500 }}>{label}</span>
              <span className="drp2-muted drp2-small">{sub}</span>
            </span>
          </button>
        ))}
      </div>

      <div className="drp2-sec-h">
        <span className="drp2-sec-title">Non-destructive prechecks</span>
        <span className="drp2-muted drp2-small">{loading ? "checking…" : error ? "failed" : "done"}</span>
      </div>
      <ul className="drp2-check-list">
        <li><span>Restore point exists in index</span><span className={preview ? "drp2-ok-txt" : "drp2-muted"}>{loading ? "…" : preview ? "OK ✓" : "—"}</span></li>
        <li>
          <span>Secrets key matches backup</span>
          <span className={!preview || loading ? "drp2-muted" : preview.secrets_key_match ? "drp2-ok-txt" : "drp2-bad-txt"}>
            {loading ? "…" : preview ? (preview.secrets_key_match ? "Match ✓" : "Mismatch ✕") : "—"}
          </span>
        </li>
        <li>
          <span>Free disk space</span>
          <span className={preview?.free_disk_bytes != null ? "drp2-ok-txt" : "drp2-muted"}>
            {preview?.free_disk_bytes != null ? `${formatBytes(preview.free_disk_bytes)} free` : loading ? "…" : "Unknown"}
          </span>
        </li>
        <li><span>Pre-restore safety snapshot</span><span>Will be taken automatically</span></li>
      </ul>
      {preview?.steps && preview.steps.length > 0 && (
        <div className="drp2-muted drp2-small">Plan: {preview.steps.join(" → ")}</div>
      )}
      {preview?.warnings?.map((w, i) => (
        <p key={i} className="drp2-small drp2-warn-txt" style={{ margin: "6px 0 0" }}>{w}</p>
      ))}
      {preview && (!preview.ok || !preview.secrets_key_match) && (
        <div className="drp2-banner drp2-banner-bad drp2-small" style={{ marginTop: 10 }}>
          {preview.secrets_key_match ? "Precheck failed — review warnings above before continuing." : "DOKTOK_SECRETS_KEY fingerprint mismatch — encrypted settings could not be decrypted. Recovery is blocked."}
        </div>
      )}
      {error && <p role="alert" className="drp2-alert">{error}{inMaint ? " (maintenance in progress)" : ""}</p>}
      <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
        <button type="button" className="drp2-btn" onClick={onClose}>Cancel</button>
        <button type="button" className="drp2-btn drp2-btn-primary" disabled={!canContinue || loading} onClick={() => { setConfirmText(""); setError(null); setPhase("confirm"); }}>
          Continue to confirmation
        </button>
      </div>
    </>
  );
}

/* ---------------- Portable encrypted export (build server-side, download encrypted) ---------------- */
function ExportFlow({
  onClose,
  onNotify,
}: {
  onClose: () => void;
  onNotify: (message: string, variant?: "default" | "success" | "danger") => void;
}) {
  const [phase, setPhase] = useState<"form" | "building" | "ready">("form");
  const [info, setInfo] = useState<BackupExportInfo | null>(null);
  const exportIdRef = useRef("");
  const [pass, setPass] = useState("");
  const [pass2, setPass2] = useState("");
  const [showPass, setShowPass] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [downloading, setDownloading] = useState(false);
  const [downloaded, setDownloaded] = useState(false);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  useEffect(() => {
    if (phase !== "building") return;
    setElapsed(0);
    const tick = window.setInterval(() => setElapsed((s) => s + 1), 1000);
    const runPoll = () => {
      fetchBackupExportStatus(exportIdRef.current || undefined)
        .then((res) => {
          if (!aliveRef.current) return;
          if (res.status === "ready") {
            exportIdRef.current = res.export_id;
            setInfo(res);
            setPhase("ready");
          } else if (res.status === "failed") {
            setError(res.error || "Backup archive build failed on the server.");
            setPhase("form");
          }
        })
        .catch(() => {
          // transient fetch failure during long build — keep polling
        });
    };
    runPoll();
    const poll = window.setInterval(runPoll, 2000);
    return () => {
      window.clearInterval(tick);
      window.clearInterval(poll);
    };
  }, [phase]);

  async function startBuild() {
    setError(null);
    setDownloaded(false);
    setPhase("building");
    try {
      const started = await startBackupExport();
      if (!aliveRef.current) return;
      exportIdRef.current = started.export_id;
      if (started.status === "ready") {
        setInfo(started);
        setPhase("ready");
      } else if (started.status === "failed") {
        setError(started.error || "Backup archive build failed.");
        setPhase("form");
      }
    } catch (err: unknown) {
      if (err instanceof BackupExportBusyError) return; // attach to in-flight build via status poll
      if (!aliveRef.current) return;
      setError(err instanceof Error ? err.message : "Could not start backup build");
      setPhase("form");
    }
  }

  function generatePass() {
    const words = ["river", "stone", "amber", "north", "coral", "linen", "orbit", "maple", "harbor", "plume"];
    const bytes = new Uint32Array(4);
    crypto.getRandomValues(bytes);
    const val = `${words[bytes[0] % words.length]}-${bytes[1] % 10000}-${words[bytes[2] % words.length]}-${bytes[3] % 10000}`;
    setPass(val);
    setPass2(val);
    setShowPass(true);
    void navigator.clipboard?.writeText(val).then(
      () => onNotify("Passphrase generated & copied — store it in your password manager", "success"),
      () => onNotify("Passphrase generated — copy it before closing", "default"),
    );
  }

  async function doDownload() {
    const id = info?.export_id || exportIdRef.current;
    if (!id || pass.length < 12 || downloading) return;
    setDownloading(true);
    setError(null);
    try {
      await downloadBackupArchive(id, pass);
      setDownloaded(true);
      onNotify("Backup archive download started", "success");
    } catch (err: unknown) {
      if (err instanceof BackupPassphraseTooShortError) {
        setError("Passphrase is too short (minimum 12 characters).");
      } else {
        setError(err instanceof Error ? err.message : "Download failed");
      }
    } finally {
      if (aliveRef.current) setDownloading(false);
    }
  }

  if (phase === "building") {
    return (
      <>
        <p className="drp2-small" style={{ marginTop: 0 }}>
          Building encrypted archive on the server (pg_dump + document files + checksums). Large corpora can take several minutes — you can hide this window and keep working.
        </p>
        <HairlineProgress frac={1} color="var(--accent)" breathe tooltip={`Building portable archive — elapsed ${elapsed}s`} testId="drp-export-progress" />
        <p className="drp2-muted drp2-small">Elapsed: {elapsed}s · polling build status every 2s</p>
      </>
    );
  }

  if (phase === "ready" && info) {
    const validPass = pass.length >= 12;
    return (
      <>
        <div className="drp2-banner drp2-small"><div><span className="drp2-ok-txt">✓</span> Archive built and ready to download</div></div>
        <div className="drp2-kv"><span>Size</span><span>{info.size_bytes != null ? formatBytes(info.size_bytes) : "—"}</span></div>
        <div className="drp2-kv"><span>Contents</span><span>{info.member_count} checksummed entries (DB + files)</span></div>
        <div className="drp2-kv"><span>Versions</span><span>App {info.app_version || "—"} · Postgres {info.pg_version || "—"}</span></div>
        <div className="drp2-kv"><span>Created</span><span>{info.created_at ? fmtDateTimeLabel(info.created_at) : "—"}</span></div>
        <label className="drp2-label" htmlFor="drp-exp-dl-pass">Passphrase to encrypt download (min 12 chars)</label>
        <input
          id="drp-exp-dl-pass"
          type={showPass ? "text" : "password"}
          className="drp2-inp"
          value={pass}
          onChange={(e) => setPass(e.target.value)}
          autoComplete="new-password"
        />
        <div style={{ display: "flex", gap: 10, marginTop: 4 }}>
          <button type="button" className="drp2-link" onClick={() => setShowPass((v) => !v)}>{showPass ? "Hide passphrase" : "Show passphrase"}</button>
          <button type="button" className="drp2-link" onClick={generatePass}>Generate new</button>
        </div>
        <p className="drp2-muted drp2-small">Encryption with your passphrase happens during download (AES-256 + manifest HMAC). Your passphrase is never stored on the server.</p>
        {error && <p role="alert" className="drp2-alert">{error}</p>}
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
          <button type="button" className="drp2-btn" onClick={onClose}>Done</button>
          <button type="button" className="drp2-btn drp2-btn-primary" disabled={!validPass || downloading} onClick={() => void doDownload()}>
            {downloading ? "Encrypting & downloading…" : downloaded ? "Download again" : "Download archive"}
          </button>
        </div>
      </>
    );
  }

  const valid = pass.length >= 12 && pass === pass2;
  return (
    <>
      <p className="drp2-muted drp2-small" style={{ marginTop: 0 }}>
        Builds a self-contained snapshot (Postgres + all document files). On download it is encrypted with a passphrase you choose — store the passphrase somewhere safe, it cannot be recovered.
      </p>
      <label className="drp2-label" htmlFor="drp-exp-pass">Passphrase (min 12 characters)</label>
      <input id="drp-exp-pass" type={showPass ? "text" : "password"} className="drp2-inp" value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="new-password" />
      <label className="drp2-label" htmlFor="drp-exp-pass2">Repeat passphrase</label>
      <input id="drp-exp-pass2" type={showPass ? "text" : "password"} className="drp2-inp" value={pass2} onChange={(e) => setPass2(e.target.value)} autoComplete="new-password" />
      <div style={{ display: "flex", gap: 12, marginTop: 6 }}>
        <button type="button" className="drp2-link" onClick={generatePass}>Generate strong passphrase</button>
        <button type="button" className="drp2-link" onClick={() => setShowPass((v) => !v)}>{showPass ? "Hide" : "Show"}</button>
      </div>
      {pass && pass2 && pass !== pass2 && <p className="drp2-bad-txt drp2-small" style={{ margin: "6px 0 0" }}>Passphrases do not match</p>}
      {pass && pass.length < 12 && <p className="drp2-muted drp2-small" style={{ margin: "6px 0 0" }}>Needs at least 12 characters ({pass.length}/12)</p>}
      {error && <p role="alert" className="drp2-alert">{error}</p>}
      <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
        <button type="button" className="drp2-btn" onClick={onClose}>Cancel</button>
        <button type="button" className="drp2-btn drp2-btn-primary" disabled={!valid} onClick={() => void startBuild()}>Build archive</button>
      </div>
    </>
  );
}

const PORTABLE_CONFIRM_WORD = "RESTORE";

function ImportFlow({
  inMaint,
  onClose,
  onStarted,
  onSettled,
  onViewLog,
}: {
  inMaint: boolean;
  onClose: () => void;
  onStarted: (restoreId: string) => void;
  onSettled: (ok: boolean) => void;
  onViewLog: () => void;
}) {
  const [phase, setPhase] = useState<"pick" | "validating" | "preview" | "confirm" | "live">("pick");
  const [file, setFile] = useState<File | null>(null);
  const [pass, setPass] = useState("");
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [applyBusy, setApplyBusy] = useState(false);
  const [ackKey, setAckKey] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);

  async function doValidate() {
    if (!file || pass.length < 12) return;
    setError(null);
    setPhase("validating");
    try {
      const res = await previewRestore(file, pass);
      if (!aliveRef.current) return;
      setPreview(res);
      setAckKey(false);
      setPhase("preview");
    } catch (err: unknown) {
      if (!aliveRef.current) return;
      setError(err instanceof Error ? err.message : "Validation failed");
      setPhase("pick");
    }
  }

  async function doApply() {
    if (!preview || applyBusy) return;
    setApplyBusy(true);
    setError(null);
    try {
      const res = await applyRestore(preview.staged_id);
      if (!aliveRef.current) return;
      setRunId(res.restore_id || null);
      onStarted(res.restore_id || "");
      setPhase("live");
    } catch (err: unknown) {
      if (!aliveRef.current) return;
      setError(err instanceof Error ? err.message : "Could not apply restore");
    } finally {
      if (aliveRef.current) setApplyBusy(false);
    }
  }

  if (phase === "live") {
    return (
      <LiveRecoveryView
        expectedRestoreId={runId}
        onSettled={onSettled}
        onViewLog={onViewLog}
        onClose={onClose}
      />
    );
  }

  if (phase === "validating") {
    return (
      <>
        <p className="drp2-small" style={{ marginTop: 0 }}>Streaming archive to staging, decrypting and verifying HMAC, per-member SHA-256 and version compatibility. Nothing is applied yet.</p>
        <HairlineProgress frac={1} color="var(--accent)" breathe tooltip="Validating archive (non-destructive)" testId="drp-import-validate-progress" />
      </>
    );
  }

  if (phase === "preview" && preview) {
    const keyOk = preview.secrets_key_match || ackKey;
    const canContinue = preview.ok && preview.compatible && keyOk && !inMaint;
    return (
      <>
        <div className="drp2-small drp2-mono drp2-muted" style={{ marginBottom: 8 }}>{file?.name || "Archive"}</div>
        <div className="drp2-kv"><span>Created</span><span>{preview.created_at ? fmtDateTimeLabel(preview.created_at) : "—"}</span></div>
        <div className="drp2-kv"><span>App / Postgres</span><span>{preview.app_version || "—"} · PostgreSQL {preview.pg_version || "—"}</span></div>
        <div className="drp2-kv"><span>Size / members</span><span>{formatBytes(preview.total_bytes)} · {preview.member_count}</span></div>
        <ul className="drp2-check-list">
          <li><span>Integrity / manifest check</span><span className={preview.ok ? "drp2-ok-txt" : "drp2-bad-txt"}>{preview.ok ? "Verified ✓" : "FAILED ✕"}</span></li>
          <li><span>Version compatible</span><span className={preview.compatible ? "drp2-ok-txt" : "drp2-bad-txt"}>{preview.compatible ? "Yes ✓" : "No ✕"}</span></li>
          <li><span>Secrets key</span><span className={preview.secrets_key_match ? "drp2-ok-txt" : "drp2-warn-txt"}>{preview.secrets_key_match ? "Matches ✓" : "Different key ⚠"}</span></li>
        </ul>
        {Array.isArray(preview.errors) && preview.errors.length > 0 && (
          <div role="alert" className="drp2-banner drp2-banner-bad drp2-small">
            <div>{preview.errors.map((e, i) => <div key={i}>{e}</div>)}</div>
          </div>
        )}
        {Array.isArray(preview.warnings) && preview.warnings.map((w, i) => (
          <p key={i} className="drp2-small drp2-warn-txt" style={{ margin: "4px 0" }}>{w}</p>
        ))}
        {preview.ok && !preview.secrets_key_match && (
          <label className="drp2-small drp2-warn-txt" style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 8 }}>
            <input type="checkbox" checked={ackKey} onChange={(e) => setAckKey(e.target.checked)} />
            I understand secrets-encrypted settings must be re-entered
          </label>
        )}
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
          <button type="button" className="drp2-btn" onClick={() => { setPhase("pick"); setPreview(null); }}>Back</button>
          {preview.ok && (
            <button type="button" className="drp2-btn drp2-btn-primary" disabled={!canContinue} onClick={() => { setConfirmText(""); setError(null); setPhase("confirm"); }}>
              Continue
            </button>
          )}
        </div>
      </>
    );
  }

  if (phase === "confirm" && preview) {
    const ok = confirmText.trim() === PORTABLE_CONFIRM_WORD;
    return (
      <>
        <div className="drp2-banner drp2-banner-warn drp2-small">
          This replaces the current database and files on this server with the validated archive. A pre-restore safety snapshot and rollback dump are created first.
        </div>
        <div className="drp2-small">Type exactly: <code className="drp2-mono drp2-word-run">{PORTABLE_CONFIRM_WORD}</code></div>
        <input
          type="text"
          className="drp2-inp"
          aria-label="Restore confirmation phrase"
          value={confirmText}
          onChange={(e) => setConfirmText(e.target.value)}
          placeholder={PORTABLE_CONFIRM_WORD}
          autoComplete="off"
        />
        {error && <p role="alert" className="drp2-alert">{error}</p>}
        <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
          <button type="button" className="drp2-btn" disabled={applyBusy} onClick={() => setPhase("preview")}>Back</button>
          <button type="button" className="drp2-btn drp2-btn-primary" disabled={!ok || applyBusy || inMaint} onClick={() => void doApply()}>
            {applyBusy ? "Starting…" : "Start restore"}
          </button>
        </div>
      </>
    );
  }

  const ready = !!file && pass.length >= 12;
  return (
    <>
      <p className="drp2-muted drp2-small" style={{ marginTop: 0 }}>
        Upload a previously exported encrypted archive. Validation runs completely non-destructively first; you review the preview before anything is restored.
      </p>
      <input
        ref={fileRef}
        type="file"
        aria-label="Archive file"
        style={{ display: "none" }}
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
      />
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 6, flexWrap: "wrap" }}>
        <button type="button" className="drp2-btn drp2-btn-sm" onClick={() => fileRef.current?.click()}>Choose archive…</button>
        <span className="drp2-small drp2-mono">{file ? file.name : <span className="drp2-muted">No file selected</span>}</span>
      </div>
      <label className="drp2-label" htmlFor="drp-imp-pass">Archive passphrase (min 12 chars)</label>
      <input id="drp-imp-pass" type="password" className="drp2-inp" value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="off" />
      {error && <p role="alert" className="drp2-alert">{error}</p>}
      <div className="drp2-sh-f drp2-sh-f-between" style={{ margin: "12px -16px -12px" }}>
        <button type="button" className="drp2-btn" onClick={onClose}>Cancel</button>
        <button type="button" className="drp2-btn drp2-btn-primary" disabled={!ready} onClick={() => void doValidate()}>Validate archive</button>
      </div>
    </>
  );
}

/* ---------------- Main Option B panel ---------------- */
type SheetWhich = "local" | "azure" | "drill" | "portable";

type DrpModal =
  | { kind: "sheet"; which: SheetWhich }
  | { kind: "point-recovery"; point: RestorePoint }
  | { kind: "export" }
  | { kind: "import" }
  | { kind: "live" };

interface ToastState {
  key: number;
  message: string;
  variant: "default" | "success" | "danger";
  actionLabel?: string | null;
  onAction?: (() => void) | null;
}

export function DrpPanel({
  mode = loadUiMode(),
  onChangeUiMode,
}: {
  mode?: UiMode;
  onChangeUiMode?: (mode: UiMode) => void;
}) {
  const [localMode, setLocalMode] = useState<UiMode | null>(null);
  const effectiveMode: UiMode = onChangeUiMode ? mode : (localMode ?? mode);
  const isPhone = useMediaQuery("(max-width: 640px)");
  const caller = useCallerInfo(true);
  const canOperate = caller?.drp_operator ?? caller?.platform_admin ?? false;

  const [drp, setDrp] = useState<DrpStatusResponse | null>(null);
  const [statusErr, setStatusErr] = useState(false);
  const [history, setHistory] = useState<DrpHistoryResponse | null>(null);
  const [historyErr, setHistoryErr] = useState(false);
  const [points, setPoints] = useState<RestorePointsResponse | null>(null);
  const [legFilter, setLegFilter] = useState("");
  const [showAllPoints, setShowAllPoints] = useState(false);
  const [pointSource, setPointSource] = useState<"local" | "azure">("local");
  const [showAllLog, setShowAllLog] = useState(false);
  const [expandedLogs, setExpandedLogs] = useState<Set<number>>(() => new Set());
  const [drillScope, setDrillScope] = useState<"local" | "azure" | "all">("all");
  const [modal, setModal] = useState<DrpModal | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const toastSeq = useRef(0);

  const [localBusy, setLocalBusy] = useState(false);
  const [azureBusy, setAzureBusy] = useState(false);
  const [drillBusy, setDrillBusy] = useState(false);
  const [restoreInFlight, setRestoreInFlight] = useState(false);
  const localRunRef = useRef<{ prevAt: string | null; startedMs: number } | null>(null);
  const azureRunRef = useRef<{ prevAt: string | null; startedMs: number } | null>(null);
  const drillRunRef = useRef<{ prevAt: string | null; startedMs: number } | null>(null);
  const restoreStartedMsRef = useRef(0);

  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 30000);
    return () => window.clearInterval(id);
  }, []);

  const inMaint = Boolean(drp?.status.maintenance) || restoreInFlight;

  const notify = useCallback(
    (message: string, variant: "default" | "success" | "danger" = "default", action?: { label: string; run: () => void }) => {
      toastSeq.current += 1;
      setToast({
        key: toastSeq.current,
        message,
        variant,
        actionLabel: action?.label ?? null,
        onAction: action?.run ?? null,
      });
    },
    [],
  );

  const loadStatus = useCallback(async () => {
    try {
      const res = await fetchDrpStatus();
      setDrp(res);
      setStatusErr(false);
    } catch {
      setStatusErr(true);
    }
  }, []);

  const loadHistory = useCallback(async () => {
    try {
      const res = await fetchDrpHistory(200, legFilter || undefined);
      setHistory(res);
      setHistoryErr(false);
    } catch {
      setHistoryErr(true);
    }
  }, [legFilter]);

  const loadPoints = useCallback(async () => {
    try {
      const res = await fetchRestorePoints();
      setPoints(res);
    } catch {
      setPoints(null);
    }
  }, []);

  const refreshAll = useCallback(() => {
    void loadStatus();
    void loadHistory();
    void loadPoints();
  }, [loadStatus, loadHistory, loadPoints]);

  const activePolling = localBusy || azureBusy || drillBusy || inMaint;
  useEffect(() => {
    void loadStatus();
    const id = window.setInterval(() => void loadStatus(), activePolling ? 3000 : 45000);
    return () => window.clearInterval(id);
  }, [loadStatus, activePolling]);

  useEffect(() => {
    void loadHistory();
    const id = window.setInterval(() => void loadHistory(), activePolling ? 6000 : 45000);
    return () => window.clearInterval(id);
  }, [loadHistory, activePolling]);

  useEffect(() => {
    void loadPoints();
  }, [loadPoints]);

  // Poll restore.json while a restore is running so maintenance banner clears and data refreshes.
  useEffect(() => {
    if (!restoreInFlight && !drp?.status.maintenance) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const st = await fetchRestoreStatus();
        if (cancelled) return;
        if (isTerminalRestore(st)) {
          if (!restoreInFlight) return; // only maintenance.flag from old restore — status poll refreshes it
          const finishedMs = st.finished_at ? Date.parse(st.finished_at) : 0;
          if (finishedMs >= restoreStartedMsRef.current - 3000 || Date.now() - restoreStartedMsRef.current > 12000) {
            setRestoreInFlight(false);
            refreshAll();
          }
        }
      } catch {
        // tolerate transient poll failure during restore
      }
    };
    void poll();
    const id = window.setInterval(() => void poll(), 3000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, [restoreInFlight, drp?.status.maintenance, refreshAll]);

  // Job completion detectors from host sentinels
  useEffect(() => {
    if (localBusy && localRunRef.current && drp) {
      const ref = localRunRef.current;
      const cur = drp.status.pg?.last_run_at ?? null;
      if (cur && cur !== ref.prevAt) {
        setLocalBusy(false);
        localRunRef.current = null;
        refreshAll();
        const failed = localHealth(drp, false, nowMs).state === "failed";
        notify(
          failed ? "Local backup failed — check log" : "Local backup completed",
          failed ? "danger" : "success",
          { label: "View log", run: scrollToHistory },
        );
      } else if (Date.now() - ref.startedMs > 20 * 60000) {
        setLocalBusy(false);
        localRunRef.current = null;
      }
    }
    if (azureBusy && azureRunRef.current && drp) {
      const ref = azureRunRef.current;
      const cur = drp.status.offsite?.last_run_at ?? null;
      if (cur && cur !== ref.prevAt) {
        setAzureBusy(false);
        azureRunRef.current = null;
        refreshAll();
        const failed = azureHealth(drp, false, nowMs).state === "failed";
        notify(
          failed ? "Azure backup reported failure — check log" : "Azure offsite backup completed",
          failed ? "danger" : "success",
          { label: "View log", run: scrollToHistory },
        );
      } else if (Date.now() - ref.startedMs > 30 * 60000) {
        setAzureBusy(false);
        azureRunRef.current = null;
      }
    }
    if (drillBusy && drillRunRef.current && drp) {
      const ref = drillRunRef.current;
      const cur = drp.status.drill?.last_run_at ?? null;
      if (cur && cur !== ref.prevAt) {
        setDrillBusy(false);
        drillRunRef.current = null;
        refreshAll();
        const failed = (drp.status.drill?.state ?? "unknown") !== "ok";
        notify(
          failed ? "Restore drill failed — evidence in log" : "Restore drill passed",
          failed ? "danger" : "success",
          { label: "View log", run: scrollToHistory },
        );
      } else if (Date.now() - ref.startedMs > 25 * 60000) {
        setDrillBusy(false);
        drillRunRef.current = null;
      }
    }
  }, [drp, localBusy, azureBusy, drillBusy, refreshAll, nowMs, notify]);

  function scrollToHistory() {
    setModal(null);
    const el = document.querySelector(".drp2-history-section");
    el?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  }

  async function runBackup(leg: "local" | "azure") {
    if (!canOperate || inMaint) return;
    try {
      if (leg === "local") {
        localRunRef.current = { prevAt: drp?.status.pg?.last_run_at ?? null, startedMs: Date.now() };
        setLocalBusy(true);
      } else {
        azureRunRef.current = { prevAt: drp?.status.offsite?.last_run_at ?? null, startedMs: Date.now() };
        setAzureBusy(true);
      }
      await runDrpBackup(leg);
      notify(`${leg === "local" ? "Local" : "Azure"} backup started on the server`);
    } catch (err: unknown) {
      if (leg === "local") { setLocalBusy(false); localRunRef.current = null; }
      else { setAzureBusy(false); azureRunRef.current = null; }
      const msg = err instanceof DrpActionError || err instanceof DrillRejectedError ? err.detail : err instanceof Error ? err.message : "Backup request failed";
      notify(msg, "danger");
    }
  }

  async function runDrill() {
    if (!canOperate || inMaint || drillBusy) return;
    drillRunRef.current = { prevAt: drp?.status.drill?.last_run_at ?? null, startedMs: Date.now() };
    setDrillBusy(true);
    try {
      await triggerDrill(drillScope);
      notify("Restore drill requested — running into a scratch database");
    } catch (err: unknown) {
      setDrillBusy(false);
      drillRunRef.current = null;
      const msg = err instanceof DrillRejectedError || err instanceof DrpActionError ? err.detail : err instanceof Error ? err.message : "Drill request failed";
      notify(msg, "danger");
    }
  }

  async function refreshPointsNow() {
    try {
      await refreshRestorePoints();
      notify("Restore points index refresh queued");
      window.setTimeout(() => void loadPoints(), 4000);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : "Could not refresh restore points", "danger");
    }
  }

  function switchMode(next: UiMode) {
    if (onChangeUiMode) onChangeUiMode(next);
    else setLocalMode(next);
  }

  function onRestoreStarted() {
    restoreStartedMsRef.current = Date.now();
    setRestoreInFlight(true);
  }

  function onRestoreSettled(ok: boolean) {
    setRestoreInFlight(false);
    refreshAll();
    notify(ok ? "Recovery completed — services resumed" : "Recovery failed — check details", ok ? "success" : "danger", {
      label: "View log",
      run: scrollToHistory,
    });
  }

  const lHealth = localHealth(drp, localBusy, nowMs);
  const aHealth = azureHealth(drp, azureBusy, nowMs);
  const dHealth = drillHealth(drp, drillBusy, nowMs);

  function renderMaintenanceBanner() {
    if (!inMaint) return null;
    return (
      <div className="drp2-banner drp2-banner-maint" role="status">
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 600 }}><span className="drp2-dot drp2-dot-run" style={{ marginRight: 6 }} />Maintenance mode · restore in progress</div>
          <div className="drp2-muted drp2-small" style={{ marginTop: 2 }}>Read-only API · services resume automatically</div>
        </div>
        <button type="button" className="drp2-btn drp2-btn-sm" onClick={() => setModal({ kind: "live" })}>View</button>
      </div>
    );
  }

  function renderSimple() {
    const busyAny = localBusy || azureBusy || inMaint;
    let heroTitle = "Protected";
    let heroSub = "All backups within RPO · local every 4 h, Azure daily";
    let heroTone: Tone = "ok";
    if (inMaint) {
      heroTitle = "Restoring data";
      heroSub = "Maintenance mode is ON while data is restored";
      heroTone = "run";
    } else if (lHealth.state === "running" || aHealth.state === "running") {
      heroTitle = "Backing up…";
      heroSub = "Backup job running in the background";
      heroTone = "run";
    } else if (lHealth.state === "failed" || aHealth.state === "failed" || dHealth.state === "failed") {
      heroTitle = "Attention needed";
      heroSub = lHealth.state === "failed" ? "Local backup failed" : aHealth.state === "failed" ? "Azure offsite failed" : "Last restore drill failed";
      heroTone = "bad";
    } else if (lHealth.state === "stale" || aHealth.state === "stale") {
      heroTitle = "Backup overdue";
      heroSub = "One or more backups are older than 3× their schedule target";
      heroTone = "warn";
    }
    const localBig = lHealth.state === "running" ? "…" : fmtShortAge(lHealth.ageSec);
    const azBig = aHealth.state === "running" ? "…" : fmtShortAge(aHealth.ageSec);
    const dWord = dHealth.state === "unknown" ? "Unknown" : dHealth.word === "Healthy" ? "Passed" : dHealth.word;
    return (
      <>
        {renderMaintenanceBanner()}
        {statusErr && <p role="alert" className="drp2-alert">Could not load DRP status.</p>}
        <div className="drp2-hero">
          <h3 className="drp2-hero-title"><span className={`drp2-dot drp2-dot-${heroTone}`} />{heroTitle}</h3>
          <div className="drp2-hero-sub">{heroSub}</div>
        </div>
        <div className="drp2-tiles2">
          <div className="drp2-tile" title={lHealth.detail || "Local backup (every 4h)"}>
            <div className="drp2-t-k"><span>Local (4h)</span><span className={`drp2-dot drp2-dot-${lHealth.tone}`} /></div>
            <div className="drp2-t-big">{localBig}{lHealth.state !== "running" && <span className="drp2-t-unit">ago</span>}</div>
            <div className="drp2-t-sub">{lHealth.word}</div>
          </div>
          <div className="drp2-tile" title={aHealth.detail || "Azure offsite backup"}>
            <div className="drp2-t-k"><span>Azure (24h)</span><span className={`drp2-dot drp2-dot-${aHealth.tone}`} /></div>
            <div className="drp2-t-big">{azBig}{aHealth.state !== "running" && <span className="drp2-t-unit">ago</span>}</div>
            <div className="drp2-t-sub">{aHealth.word}</div>
          </div>
          <div className="drp2-tile" title={dHealth.detail || "Last restore drill"}>
            <div className="drp2-t-k"><span>Drill</span><span className={`drp2-dot drp2-dot-${dHealth.tone}`} /></div>
            <div className="drp2-t-big">{dWord}</div>
            <div className="drp2-t-sub">Last {fmtRel(dHealth.ageSec)}</div>
          </div>
          <div className="drp2-tile" title="Next scheduled local backup">
            <div className="drp2-t-k"><span>Next local</span></div>
            <div className="drp2-t-big" style={{ fontSize: 18 }}>{nextLocalLabel(drp, nowMs)}</div>
            <div className="drp2-t-sub">every 4 h · :10</div>
          </div>
        </div>
        {canOperate ? (
          <div style={{ marginTop: 12 }}>
            <button type="button" className="drp2-btn drp2-btn-accent drp2-btn-block drp2-btn-main" disabled={busyAny} onClick={() => void runBackup("local")}>
              {localBusy ? "Backup running…" : "Back up now"}
            </button>
            <div className="drp2-muted drp2-small" style={{ textAlign: "center", marginTop: 6 }}>
              {inMaint ? "Unavailable during restore" : "Runs local backup now (database + files)"}
            </div>
          </div>
        ) : (
          <p className="drp2-muted drp2-small" style={{ marginTop: 12 }}>Read-only view — platform administrator required to run backups.</p>
        )}
        {canOperate ? (
          <p className="drp2-muted drp2-small" style={{ margin: "8px 0 0" }}>
            Restore &amp; recovery tools are in <button type="button" className="drp2-link" onClick={() => switchMode("advanced")}>Advanced</button>.
          </p>
        ) : (
          <p className="drp2-muted drp2-small" style={{ margin: "8px 0 0" }}>
            Full status and history in <button type="button" className="drp2-link" onClick={() => switchMode("advanced")}>Advanced</button>.
          </p>
        )}
      </>
    );
  }

  function localLegRows() {
    const s = drp?.status;
    return (
      <>
        <div className="drp2-kv"><span>Status</span><span className={`drp2-word drp2-word-${lHealth.wordClass}`}>{lHealth.word}</span></div>
        <div className="drp2-kv"><span>Database (restic)</span><span>{s?.pg?.size || "—"} · {fmtRel(ageOfLeg(s?.pg, nowMs))}</span></div>
        <div className="drp2-kv"><span>Files (docs.active)</span><span>{s?.files?.size || "—"} · {fmtRel(ageOfLeg(s?.files, nowMs))}</span></div>
        <div className="drp2-kv"><span>Last DB snapshot</span><span className="drp2-mono">{shortId(s?.pg?.backup_id)}</span></div>
        <div className="drp2-kv"><span>Retention</span><span>12 last · 7 daily · 4 weekly</span></div>
      </>
    );
  }

  function azureLegRows() {
    const s = drp?.status;
    const af = s?.offsite_files ?? s?.offsite;
    const ad = s?.offsite_db ?? s?.offsite;
    return (
      <>
        <div className="drp2-kv"><span>Status</span><span className={`drp2-word drp2-word-${aHealth.wordClass}`}>{aHealth.word}</span></div>
        <div className="drp2-kv"><span>Objects sync</span><span>{fmtRel(ageOfLeg(af, nowMs))} · <span className={af?.state === "failed" ? "drp2-bad-txt" : ""}>{af?.state === "failed" ? "FAILED" : af?.size || "ok"}</span></span></div>
        <div className="drp2-kv"><span>DB archive</span><span>{fmtRel(ageOfLeg(ad, nowMs))} · <span className={ad?.state === "failed" ? "drp2-bad-txt" : ""}>{ad?.state === "failed" ? "FAILED" : ad?.size || "ok"}</span></span></div>
        <div className="drp2-kv"><span>Protection</span><span>Blob versioning ON · never deletes</span></div>
        <div className="drp2-kv"><span>Recovery kit</span><span>{s?.recovery_kit_ok == null ? "Encrypted in kit/" : s.recovery_kit_ok ? "Uploaded ✓" : "Pending / failed"}</span></div>
      </>
    );
  }

  function sheetRestorePointList(source: "local" | "azure") {
    const list = source === "local" ? (points?.local ?? []) : (points?.azure ?? []);
    const rows: RestorePoint[] = list.slice(0, 6).map((p) => source === "local"
      ? { ...(p as LocalRestorePoint), source: "local" as const }
      : { ...(p as AzureRestorePoint), source: "azure" as const });
    if (!rows.length) {
      return <p className="drp2-muted drp2-small">No restore points indexed yet — run a backup first.</p>;
    }
    return (
      <div>
        {rows.map((p) => (
          <div key={p.id} className="drp2-row">
            <div className="drp2-row-l">
              <div className="drp2-row-t">{pointTitle(p)}</div>
              <div className="drp2-row-s">{p.age_seconds != null ? fmtRel(p.age_seconds) : ""} · {pointSizeText(p)}</div>
            </div>
            {canOperate && (
              <button type="button" className="drp2-btn drp2-btn-sm" disabled={inMaint} onClick={() => setModal({ kind: "point-recovery", point: p })}>
                Restore…
              </button>
            )}
          </div>
        ))}
      </div>
    );
  }

  function renderDrillBlock() {
    const scopeDisabled = drillBusy || inMaint;
    return (
      <>
        <div className="drp2-sec-h" style={{ marginTop: 0 }}>
          <span className="drp2-sec-title">Restore drill</span>
          <span className={`drp2-word drp2-word-${dHealth.wordClass}`}>
            {dHealth.state === "ok" ? "Passed" : dHealth.word} · {fmtRel(dHealth.ageSec)}
          </span>
        </div>
        <div className="drp2-muted drp2-small">{dHealth.detail || "Verifies backups into a throwaway database and checks table counts + file hashes."}</div>
        {drillBusy && (
          <div style={{ marginTop: 8 }}>
            <HairlineProgress frac={1} color="var(--accent)" breathe tooltip="Restore drill running on the server" testId="drp-drill-progress" />
          </div>
        )}
        {canOperate && (
          <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
            <select className="drp2-select" aria-label="Drill scope" value={drillScope} onChange={(e) => setDrillScope(e.target.value as "local" | "azure" | "all")}>
              <option value="all">Scope: local + Azure</option>
              <option value="local">Scope: local only</option>
              <option value="azure">Scope: Azure only</option>
            </select>
            <button type="button" className="drp2-btn drp2-btn-sm" disabled={scopeDisabled} onClick={() => void runDrill()}>
              {drillBusy ? "Drill running…" : "Run drill"}
            </button>
          </div>
        )}
      </>
    );
  }

  function renderTargets() {
    const cfg = drp?.config;
    return (
      <>
        <div className="drp2-kv"><span>Local schedule</span><span>{cfg?.local_schedule_label || "Every 4 hours"} · RPO {cfg ? Math.round(cfg.rpo_pg_seconds / 3600) : 4} h</span></div>
        <div className="drp2-kv"><span>Azure schedule</span><span>{cfg?.azure_schedule_label || "Daily 03:30"} · RPO {cfg ? Math.round(cfg.rpo_offsite_seconds / 3600) : 24} h</span></div>
        <div className="drp2-kv"><span>Encryption</span><span className={cfg?.encryption_keys_configured ? "drp2-ok-txt" : "drp2-muted"}>{cfg?.encryption_keys_configured ? "Configured ✓" : "Check keys"}</span></div>
        <div className="drp2-kv"><span>Azure protection</span><span>{cfg?.versioning_enabled === false ? "Versioning unknown" : "Versioning ON · no-delete sync"}</span></div>
        <div className="drp2-kv"><span>Secrets recovery kit</span><span>{drp?.status.recovery_kit_ok ? "Backed up encrypted ✓" : "kit/ encrypted backup"}</span></div>
      </>
    );
  }

  function renderSheet(which: SheetWhich) {
    if (which === "local") {
      return (
        <>
          {canOperate && (
            <div style={{ marginBottom: 8 }}>
              <button type="button" className="drp2-btn drp2-btn-accent" disabled={localBusy || inMaint} onClick={() => void runBackup("local")}>
                {localBusy ? "Local backup running…" : "Run local backup now"}
              </button>
            </div>
          )}
          {localBusy && <HairlineProgress frac={1} color="var(--accent)" breathe tooltip="Local backup running" />}
          {localLegRows()}
          <div className="drp2-sec-h"><span className="drp2-sec-title">Local restore points</span></div>
          {sheetRestorePointList("local")}
        </>
      );
    }
    if (which === "azure") {
      return (
        <>
          {canOperate && (
            <div style={{ marginBottom: 8 }}>
              <button type="button" className="drp2-btn drp2-btn-accent" disabled={azureBusy || inMaint} onClick={() => void runBackup("azure")}>
                {azureBusy ? "Azure backup running…" : "Run Azure backup now"}
              </button>
            </div>
          )}
          {azureBusy && <HairlineProgress frac={1} color="var(--accent)" breathe tooltip="Azure backup running" />}
          {azureLegRows()}
          <div className="drp2-sec-h"><span className="drp2-sec-title">Azure daily restore points</span></div>
          {sheetRestorePointList("azure")}
        </>
      );
    }
    if (which === "drill") {
      return (
        <>
          {renderDrillBlock()}
          <div className="drp2-sec-h"><span className="drp2-sec-title">Schedule &amp; protection</span></div>
          {renderTargets()}
        </>
      );
    }
    return (
      <>
        <p className="drp2-muted drp2-small" style={{ marginTop: 0 }}>
          One encrypted archive (PostgreSQL + all document files) protected by your passphrase. Use it for an offline copy or to move the system to another machine.
        </p>
        {canOperate ? (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
            <button type="button" className="drp2-btn drp2-btn-accent" disabled={inMaint} onClick={() => setModal({ kind: "export" })}>Export &amp; download</button>
            <button type="button" className="drp2-btn" disabled={inMaint} onClick={() => setModal({ kind: "import" })}>Import archive…</button>
          </div>
        ) : (
          <p className="drp2-muted drp2-small">Platform administrator required for export or import.</p>
        )}
      </>
    );
  }

  function renderAdvanced() {
    const azBig = aHealth.state === "running" ? "Running" : aHealth.state === "ok" ? fmtShortAge(aHealth.ageSec) : aHealth.word;
    const dBig = dHealth.state === "ok" ? "Passed" : dHealth.word;
    const ptListRaw = pointSource === "local" ? (points?.local ?? []) : (points?.azure ?? []);
    const ptList: RestorePoint[] = ptListRaw.map((p) => pointSource === "local"
      ? { ...(p as LocalRestorePoint), source: "local" as const }
      : { ...(p as AzureRestorePoint), source: "azure" as const });
    const shownPts = showAllPoints ? ptList : ptList.slice(0, 4);
    return (
      <>
        {renderMaintenanceBanner()}
        {statusErr && <p role="alert" className="drp2-alert">Could not load DRP status.</p>}
        <div className="drp2-tiles4">
          <button type="button" className="drp2-tile drp2-tile-btn" aria-label="Open Local backup details and actions" onClick={() => setModal({ kind: "sheet", which: "local" })}>
            <div className="drp2-t-k"><span>Local (4h)</span><span className={`drp2-dot drp2-dot-${lHealth.tone}`} /></div>
            <div className="drp2-t-big">{lHealth.state === "running" ? "Running" : fmtShortAge(lHealth.ageSec)}</div>
            <div className="drp2-t-sub">{lHealth.word} · DB + files</div>
          </button>
          <button type="button" className="drp2-tile drp2-tile-btn" aria-label="Open Azure offsite details and actions" onClick={() => setModal({ kind: "sheet", which: "azure" })}>
            <div className="drp2-t-k"><span>Azure (24h)</span><span className={`drp2-dot drp2-dot-${aHealth.tone}`} /></div>
            <div className="drp2-t-big">{azBig}</div>
            <div className="drp2-t-sub">Versioned + encrypted DB</div>
          </button>
          <button type="button" className="drp2-tile drp2-tile-btn" aria-label="Open Restore drill details and actions" onClick={() => setModal({ kind: "sheet", which: "drill" })}>
            <div className="drp2-t-k"><span>Drill</span><span className={`drp2-dot drp2-dot-${dHealth.tone}`} /></div>
            <div className="drp2-t-big">{dBig}</div>
            <div className="drp2-t-sub">Last {fmtRel(dHealth.ageSec)}</div>
          </button>
          <button type="button" className="drp2-tile drp2-tile-btn" aria-label="Open Portable archive details and actions" onClick={() => setModal({ kind: "sheet", which: "portable" })}>
            <div className="drp2-t-k"><span>Portable</span></div>
            <div className="drp2-t-big">Archive</div>
            <div className="drp2-t-sub">Export / import encrypted</div>
          </button>
        </div>

        <div className="drp2-sec-h">
          <span className="drp2-sec-title">Restore points</span>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            {canOperate && <button type="button" className="drp2-link" onClick={() => void refreshPointsNow()}>Refresh</button>}
            <div className="drp2-seg" role="group" aria-label="Restore point source">
              <button type="button" aria-pressed={pointSource === "local"} onClick={() => { setPointSource("local"); setShowAllPoints(false); }}>Local</button>
              <button type="button" aria-pressed={pointSource === "azure"} onClick={() => { setPointSource("azure"); setShowAllPoints(false); }}>Azure</button>
            </div>
          </div>
        </div>
        {shownPts.length === 0 ? (
          <p className="drp2-muted drp2-small">
            {points?.source_available === false
              ? "Restore points index has not been written yet — run a backup first."
              : "No restore points indexed for this source yet."}
          </p>
        ) : (
          shownPts.map((p) => (
            <div key={p.id} className="drp2-row">
              <div className="drp2-row-l">
                <div className="drp2-row-t">{pointTitle(p)}</div>
                <div className="drp2-row-s">
                  {p.age_seconds != null ? fmtRel(p.age_seconds) : ""} · {pointSizeText(p)}
                  {p.source === "local" && <span> · <span className="drp2-mono">{shortId(p.id)}</span></span>}
                </div>
              </div>
              {canOperate && (
                <button type="button" className="drp2-btn drp2-btn-sm" disabled={inMaint} onClick={() => setModal({ kind: "point-recovery", point: p })}>
                  Restore…
                </button>
              )}
            </div>
          ))
        )}
        {ptList.length > 4 && (
          <div style={{ paddingTop: 6 }}>
            <button type="button" className="drp2-link" onClick={() => setShowAllPoints((v) => !v)}>
              {showAllPoints ? "Show fewer" : `All ${ptList.length} restore points`}
            </button>
          </div>
        )}

        {renderHistory()}
      </>
    );
  }

  function renderHistory() {
    const events: BackupEvent[] = Array.isArray(history?.events) ? history.events : [];
    const cap = showAllLog ? 200 : isPhone ? 6 : 9;
    const shown = events.slice(0, cap);
    return (
      <div className="drp2-history-section">
        <div className="drp2-sec-h">
          <h4 className="drp2-sec-title">Backup history</h4>
          <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
            {history && history.integrity_ok && <span className="drp2-muted drp2-small" title="Append-only hash-chained history.jsonl outside Postgres">✓ chain verified</span>}
            <button type="button" className="drp2-link" onClick={() => void loadHistory()}>Refresh</button>
          </span>
        </div>
        <div className="drp2-chips" role="group" aria-label="Filter backup history">
          {DRILL_FILTER_LEGS.map((f) => (
            <button key={f.value} type="button" className="drp2-chip" aria-pressed={legFilter === f.value} onClick={() => { setLegFilter(f.value); setShowAllLog(false); }}>
              {f.label}
            </button>
          ))}
        </div>
        {historyErr && <p role="alert" className="drp2-alert">Could not load backup history.</p>}
        {history && !history.integrity_ok && (
          <p role="alert" className="drp2-banner drp2-banner-bad">
            Backup history integrity check failed — the log may be tampered or corrupt.
          </p>
        )}
        {history && !history.source_available ? (
          <p className="drp2-muted drp2-small">No backup history yet.</p>
        ) : history && events.length === 0 ? (
          <p className="drp2-muted drp2-small">No backup events{legFilter ? ` for ${LEG_DISPLAY[legFilter] ?? legFilter}` : ""} yet.</p>
        ) : (
          shown.map((ev, i) => {
            const isFail = !ev.ok && (ev.event === "failure" || ev.event === "drill_fail");
            const dotTone: Tone = ev.event === "start" ? "mut" : isFail ? "bad" : ev.ok ? "ok" : "mut";
            const evWord = ev.event === "drill_pass" ? "passed" : ev.event === "drill_fail" ? "failed" : ev.event === "failure" ? "failed" : ev.event === "start" ? "started" : ev.event;
            const open = expandedLogs.has(i);
            const rightText = ev.size || (ev.duration_ms != null ? formatDuration(ev.duration_ms) || "" : "");
            return (
              <div key={`${ev.seq ?? i}-${ev.ts}`} className="drp2-log-row">
                <button
                  type="button"
                  className="drp2-log-main"
                  aria-expanded={open}
                  onClick={() =>
                    setExpandedLogs((prev) => {
                      const next = new Set(prev);
                      if (next.has(i)) next.delete(i);
                      else next.add(i);
                      return next;
                    })
                  }
                >
                  <span className="drp2-muted drp2-small" title={ev.ts}>{fmtClock(ev.ts)}</span>
                  <span className="drp2-log-mid">
                    <span className={`drp2-dot drp2-dot-${dotTone}`} />
                    <span className="drp2-small" style={{ fontWeight: 500 }}>{LEG_DISPLAY[ev.leg] ?? ev.leg}</span>
                    <span className={isFail ? "drp2-small drp2-bad-txt" : "drp2-small drp2-muted"}>{evWord}</span>
                  </span>
                  <span className="drp2-log-right" title={ev.size}>{rightText}</span>
                </button>
                {open && (
                  <div className="drp2-log-det">
                    <div>{ev.detail || "—"}</div>
                    <div style={{ marginTop: 4, display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
                      <span>{fmtDateTimeLabel(ev.ts)}</span>
                      {ev.duration_ms != null && <span>Duration {formatDuration(ev.duration_ms)}</span>}
                      {ev.item_count != null && <span>Items {ev.item_count.toLocaleString()}</span>}
                      {ev.backup_id && (
                        <>
                          <span className="drp2-mono">ID {shortId(ev.backup_id)}</span>
                          <button type="button" className="drp2-link" onClick={() => void navigator.clipboard?.writeText(ev.backup_id)}>Copy ID</button>
                        </>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
        {events.length > (isPhone ? 6 : 9) && (
          <div style={{ paddingTop: 6 }}>
            <button type="button" className="drp2-link" onClick={() => setShowAllLog((v) => !v)}>
              {showAllLog ? "Show recent only" : `Show all (${events.length})`}
            </button>
          </div>
        )}
      </div>
    );
  }

  const sheetTitles: Record<SheetWhich, string> = {
    local: "Local backup",
    azure: "Azure offsite",
    drill: "Restore drill",
    portable: "Portable archive",
  };

  return (
    <div className="drp-panel" data-testid="drp-panel" data-mode={effectiveMode}>
      {effectiveMode === "simple" ? renderSimple() : renderAdvanced()}

      {modal?.kind === "sheet" && (
        <DrpDialog title={sheetTitles[modal.which]} onClose={() => setModal(null)} footer={<button type="button" className="drp2-btn drp2-btn-primary" onClick={() => setModal(null)}>Done</button>}>
          {renderSheet(modal.which)}
        </DrpDialog>
      )}
      {modal?.kind === "point-recovery" && (
        <DrpDialog title="Recover from backup point" wide onClose={() => setModal(null)}>
          <PointRecoveryFlow
            point={modal.point}
            inMaint={inMaint}
            onClose={() => setModal(null)}
            onViewLog={scrollToHistory}
            onStarted={onRestoreStarted}
            onSettled={onRestoreSettled}
          />
        </DrpDialog>
      )}
      {modal?.kind === "export" && (
        <DrpDialog title="Export encrypted backup" onClose={() => setModal(null)}>
          <ExportFlow onClose={() => setModal(null)} onNotify={(m, v) => notify(m, v)} />
        </DrpDialog>
      )}
      {modal?.kind === "import" && (
        <DrpDialog title="Import encrypted archive" wide onClose={() => setModal(null)}>
          <ImportFlow inMaint={inMaint} onClose={() => setModal(null)} onStarted={onRestoreStarted} onSettled={onRestoreSettled} onViewLog={scrollToHistory} />
        </DrpDialog>
      )}
      {modal?.kind === "live" && (
        <DrpDialog title="Restore progress" wide onClose={() => setModal(null)}>
          <LiveRecoveryView onSettled={onRestoreSettled} onViewLog={scrollToHistory} onClose={() => setModal(null)} />
        </DrpDialog>
      )}

      <ActionToast
        key={toast?.key ?? 0}
        open={toast !== null}
        message={toast?.message ?? ""}
        variant={toast?.variant ?? "default"}
        actionLabel={toast?.actionLabel ?? null}
        onAction={toast?.onAction ? () => toast.onAction?.() : null}
        onClose={() => setToast(null)}
      />
    </div>
  );
}
