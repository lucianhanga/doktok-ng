import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { ChangeEvent } from "react";

import {
  dismissIngestionJob,
  fetchActivity,
  fetchCategories,
  fetchInflightDocuments,
  fetchIngestionJobs,
  fetchStats,
  formatBytes,
  retryIngestionJob,
  uploadDocuments,
  type AuditEvent,
  type UploadProgress,
  type CategorySummary,
  type InflightDocument,
  type IngestionJob,
  type Stats,
} from "./api";
import { INGEST_FILES_EVENT } from "./GlobalDropOverlay";
import { PhoneScanner } from "./PhoneScanner";
import { currentUser } from "./session";
import { useInterval, useMediaQuery } from "./hooks";
import type { UiMode } from "./mode";
import { StatusLegend } from "./StatusLegend";

// Max files per upload; mirrors the backend DOKTOK_MAX_UPLOAD_FILES so a too-large drop is refused
// up front instead of after a long upload. Per-file size is enforced + reported by the backend.
const MAX_UPLOAD_FILES = 101;

interface PendingUploadBatch {
  id: number;
  names: string[];
  knownJobIds: Set<string>;
  acknowledged: boolean;
  createdAt: number;
  acceptedAt: number;
  afterLoadId: number;
}

// Shared upload controller (#1033): ONE instance per OverviewPanel mount owns the hidden file
// inputs, byte progress, abort/cancel, result toast, 101-file cap and INGEST_FILES_EVENT listener.
// Simple (hairline CTA / phone source sheet) and Advanced (dropzone box) are both views over this
// single controller, so global drops never trigger two listeners and never upload twice.
function useDocumentUpload({
  onUploaded,
}: {
  onUploaded: (accepted: string[], startedAt: number) => void;
}) {
  const filesInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [canceling, setCanceling] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const sendingRef = useRef(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const messageTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  function showMessage(m: { ok: boolean; text: string }) {
    setMessage(m);
    if (messageTimer.current) clearTimeout(messageTimer.current);
    messageTimer.current = setTimeout(() => setMessage(null), 10_000);
  }
  useEffect(
    () => () => {
      if (messageTimer.current) clearTimeout(messageTimer.current);
    },
    [],
  );

  async function send(files: File[]) {
    if (files.length === 0 || sendingRef.current) return;
    if (files.length > MAX_UPLOAD_FILES) {
      showMessage({
        ok: false,
        text: `At most ${MAX_UPLOAD_FILES} files per upload — you dropped ${files.length}. Please split into smaller batches.`,
      });
      return;
    }
    const startedAt = Date.now();
    sendingRef.current = true;
    setBusy(true);
    setProgress(null);
    setCanceling(false);
    setMessage(null);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const res = await uploadDocuments(files, {
        signal: controller.signal,
        onProgress: setProgress,
      });
      if (res.aborted) {
        const text =
          res.accepted.length > 0
            ? `Upload canceled — ${res.accepted.length} file(s) queued before cancel`
            : "Upload canceled — no files queued";
        showMessage({ ok: false, text });
      } else {
        const parts: string[] = [];
        if (res.accepted.length) parts.push(`${res.accepted.length} file(s) queued for ingestion`);
        if (res.rejected.length) {
          const shown = res.rejected.slice(0, 4).join("; ");
          const more = res.rejected.length > 4 ? ` … (+${res.rejected.length - 4} more)` : "";
          parts.push(`${res.rejected.length} rejected: ${shown}${more}`);
        }
        showMessage({ ok: res.rejected.length === 0, text: parts.join(" · ") || "Nothing to upload" });
      }
      onUploaded(res.accepted, startedAt);
    } catch (e) {
      showMessage({ ok: false, text: e instanceof Error ? e.message : "upload failed" });
    } finally {
      sendingRef.current = false;
      abortRef.current = null;
      setBusy(false);
      setProgress(null);
      setCanceling(false);
    }
  }

  const sendRef = useRef(send);
  sendRef.current = send;
  useEffect(() => {
    function onIngest(e: Event) {
      const files = (e as CustomEvent<{ files?: File[] }>).detail?.files;
      if (files?.length) void sendRef.current(files);
    }
    window.addEventListener(INGEST_FILES_EVENT, onIngest);
    return () => window.removeEventListener(INGEST_FILES_EVENT, onIngest);
  }, []);

  const openFiles = useCallback(() => {
    if (!sendingRef.current) filesInputRef.current?.click();
  }, []);
  const openCamera = useCallback(() => {
    if (!sendingRef.current) cameraInputRef.current?.click();
  }, []);
  const cancel = useCallback(() => {
    setCanceling(true);
    abortRef.current?.abort();
  }, []);

  function onInputChange(e: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    void send(files);
  }

  return {
    busy,
    progress,
    canceling,
    message,
    filesInputRef,
    cameraInputRef,
    send,
    openFiles,
    openCamera,
    cancel,
    onInputChange,
  };
}

type UploadController = ReturnType<typeof useDocumentUpload>;

function UploadFileInputs({ upload }: { upload: UploadController }) {
  return (
    <>
      <input
        ref={upload.filesInputRef}
        type="file"
        multiple
        hidden
        onChange={upload.onInputChange}
      />
      <input
        ref={upload.cameraInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        hidden
        onChange={upload.onInputChange}
      />
    </>
  );
}

function UploadProgressBlock({ upload }: { upload: UploadController }) {
  const { busy, progress, canceling } = upload;
  if (!busy) return null;
  return (
    <>
      <strong>{canceling ? "Canceling upload…" : `Uploading ${progress?.percent ?? 0}%`}</strong>
      <div
        className="upload-progress"
        role="progressbar"
        aria-label="Upload progress"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress?.percent ?? 0}
      >
        <div
          className="upload-progress-fill"
          style={{ width: `${progress?.percent ?? 0}%` }}
        />
      </div>
      <span className="muted upload-progress-detail">
        {progress
          ? `${progress.processedFiles}/${progress.totalFiles} files · ${formatBytes(progress.loadedBytes)} / ${formatBytes(progress.totalBytes)}${
              progress.bytesPerSecond > 0 ? ` · ${formatBytes(progress.bytesPerSecond)}/s` : ""
            }`
          : "Starting upload…"}
      </span>
      <button
        type="button"
        className="upload-cancel-btn"
        disabled={canceling}
        onClick={(e) => {
          e.stopPropagation();
          if (canceling) return;
          upload.cancel();
        }}
        onKeyDown={(e) => e.stopPropagation()}
      >
        {canceling ? "Canceling…" : "Cancel"}
      </button>
    </>
  );
}

function UploadToast({ upload }: { upload: UploadController }) {
  if (!upload.message) return null;
  return (
    <span role="status" className={upload.message.ok ? "upload-ok" : "upload-fail"}>
      {upload.message.text}
    </span>
  );
}

// Click-to-browse / drop box used in Advanced mode; Simple uses the hairline CTA instead.
function UploadDropZone({ upload }: { upload: UploadController }) {
  const dropzoneRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);
  const { busy } = upload;
  useEffect(() => {
    if (!busy) return;
    dropzoneRef.current?.scrollIntoView?.({ block: "end", behavior: "instant" });
    const raf = requestAnimationFrame(() => {
      dropzoneRef.current?.scrollIntoView?.({ block: "end", behavior: "instant" });
    });
    return () => cancelAnimationFrame(raf);
  }, [busy]);

  return (
    <div
      ref={dropzoneRef}
      className={`upload-dropzone${dragging ? " is-dragging" : ""}${busy ? " is-uploading" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        if (!busy) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        void upload.send(Array.from(e.dataTransfer.files));
      }}
      onClick={() => upload.openFiles()}
      role="button"
      tabIndex={0}
      aria-busy={busy || undefined}
      onKeyDown={(e) => {
        if (!busy && (e.key === "Enter" || e.key === " ")) upload.openFiles();
      }}
      aria-label="Upload documents for ingestion"
    >
      {busy ? (
        <UploadProgressBlock upload={upload} />
      ) : (
        <>
          <strong>Drag documents here to ingest</strong>
          <span className="muted">or click to browse — they appear in Documents as they process</span>
        </>
      )}
      <UploadToast upload={upload} />
    </div>
  );
}

function activityLabel(ev: AuditEvent): string {
  return ev.doc_title || ev.doc_filename || (ev.document_id ? ev.document_id.slice(0, 8) : "");
}

function activityDetail(ev: AuditEvent): string {
  if (ev.description) return ev.description;
  const m = ev.metadata ?? {};
  return String(m.summary ?? m.error_code ?? m.filename ?? "");
}

function fmtCount(n: number | string): string {
  return typeof n === "number" ? n.toLocaleString("en-US") : n;
}

function fileName(job: IngestionJob): string {
  // The workdir rename (in.process/<job>/source.pdf) is meaningless in the UI - show the name the
  // file had when the user dropped it.
  const original = job.metadata?.original_ingest_path;
  const raw = typeof original === "string" && original ? original : job.source_path;
  return raw.split(/[\\/]/).pop() || raw;
}

function elapsed(startedAt: string | null): string {
  if (!startedAt) return "—";
  const s = Math.max(0, Math.floor((Date.now() - new Date(startedAt).getTime()) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// The intake stage flow (JobStatus order, ADR-0004) with its human label + color group. Under
// staged ingestion the job goes terminal at the handoff, so the extract-onward stages show only
// on the non-staged path; either way the bar always reflects the job's real stage.
const STAGE_FLOW = [
  "queued",
  "detecting",
  "hashing",
  "normalizing",
  "extracting",
  "chunking",
  "embedding",
  "indexing",
  "activating",
] as const;

const STAGE_META: Record<string, { label: string; cls: string }> = {
  queued: { label: "queued", cls: "seg-waiting" },
  detecting: { label: "reading file type", cls: "seg-intake" },
  hashing: { label: "hashing", cls: "seg-intake" },
  normalizing: { label: "converting to PDF", cls: "seg-intake" },
  extracting: { label: "extracting text / OCR", cls: "seg-processing" },
  chunking: { label: "chunking", cls: "seg-index" },
  embedding: { label: "embedding", cls: "seg-index" },
  indexing: { label: "indexing", cls: "seg-index" },
  activating: { label: "finishing up", cls: "seg-done" },
};

function stageOf(status: string): { label: string; index: number } {
  const index = STAGE_FLOW.indexOf(status as (typeof STAGE_FLOW)[number]);
  if (index >= 0) return { label: STAGE_META[status].label, index };
  return { label: status, index: 0 }; // unknown stage: show it verbatim at the start of the bar
}

// Terminal-but-broken pre-intake states: these jobs never became documents, so Documents cannot
// show them - they stay pinned here until the user deals with them.
const BROKEN_JOB = new Set(["failed", "quarantined"]);

function brokenStage(job: IngestionJob): string {
  return job.error_message || job.error_code || "failed";
}

// The feature stages in pipeline order (#848): per-document progress bars and the stage-queues
// section share this ordering and the labels.
const FEATURE_STAGE_ORDER = [
  "extract",
  "thumbnail",
  "chunk_embed",
  "entities",
  "ner",
  "entity_graph",
  "relations",
  "doc_metadata",
  "doc_classify",
  "structured_records",
];
const FEATURE_STAGE_LABELS: Record<string, string> = {
  extract: "Extract / OCR",
  thumbnail: "Thumbnails",
  chunk_embed: "Chunk & embed",
  entities: "Entities (patterns)",
  ner: "Entities (NER)",
  entity_graph: "Entity graph",
  relations: "Relations",
  doc_metadata: "Metadata",
  doc_classify: "Classification",
  structured_records: "Records",
};

const MAX_BAR_TICKS = 32;

/** Adaptive tick sampling (#920): every item gets a tick up to `max`, otherwise `max` evenly-spaced
 * representative items — bounded tick count with no out-of-bounds indices. */
export function sampleQueueTicks<T>(items: readonly T[], max: number = MAX_BAR_TICKS): T[] {
  const cap = Math.max(0, Math.floor(max));
  if (cap === 0 || items.length === 0) return [];
  if (items.length <= cap) return [...items];
  return Array.from({ length: cap }, (_, i) => items[Math.floor((i * items.length) / cap)]);
}

/** Group-aware tick sampling (#920): reserves >=1 tick per non-empty group so rare failed/running
 * groups are never sampled away inside a huge queue, then distributes the rest proportionally. */
export function sampleGroupedTicks<T>(
  groups: readonly (readonly T[])[],
  max: number = MAX_BAR_TICKS,
): T[] {
  const cap = Math.max(0, Math.floor(max));
  const nonEmpty = groups.map((g) => [...g]).filter((g) => g.length > 0);
  const total = nonEmpty.reduce((sum, g) => sum + g.length, 0);
  if (cap === 0 || total === 0) return [];
  if (total <= cap) return nonEmpty.flat();
  const budgets = nonEmpty.map(() => 1);
  let assigned = nonEmpty.length;
  while (assigned < Math.min(cap, total)) {
    let best = 0;
    for (let i = 1; i < nonEmpty.length; i++) {
      if (budgets[i] / nonEmpty[i].length < budgets[best] / nonEmpty[best].length) best = i;
    }
    budgets[best] += 1;
    assigned += 1;
  }
  return nonEmpty.flatMap((g, i) => sampleQueueTicks(g, budgets[i]));
}

/** Segmented per-stage bar for a document moving through the feature ledger (#920): fixed 10 stage
 * slots sharing Stage queues' exact seg-f-* stage hues. Done = full stage hue, running = stage hue
 * with pulse, failed = red, pending = bare track. */
function FeatureStageBar({ features }: { features: InflightDocument["features"] }) {
  const byFeature = new Map(features.map((f) => [f.feature, f.status]));
  return (
    <div className="flow-bar stage-bar">
      {FEATURE_STAGE_ORDER.map((feature) => {
        const status = byFeature.get(feature) ?? "pending";
        let cls = "stage-seg";
        if (status === "failed") {
          cls += " seg-failed";
        } else if (status === "running") {
          cls += ` seg-f-${feature} stage-running-pulse`;
        } else if (status === "done") {
          cls += ` seg-f-${feature}`;
        }
        const label = FEATURE_STAGE_LABELS[feature] ?? feature;
        return <i key={feature} className={cls} title={`${label}: ${status}`} />;
      })}
    </div>
  );
}

function PipelineMetricRows({
  rows,
}: {
  rows: { label: string; count: number; cls: string; hint: string; onClick?: () => void }[];
}) {
  return (
    <>
      {rows.map((row) => (
        <div key={row.label} className={`pipeline-total-row${row.onClick ? " pipeline-total-row--clickable" : ""}`.trim()}>
          <span className="pipeline-total-name muted">{row.label}</span>
          <div
            className="flow-bar queue-bar"
            tabIndex={0}
            role="region"
            aria-label={`${row.label}: ${row.count}`}
            title={`${row.hint} (${row.count})`}
          >
            {Array.from(
              { length: Math.min(Math.max(0, row.count), MAX_BAR_TICKS) },
              (_, i) => (
                <i key={i} className={`queue-seg ${row.cls}`} title={`${row.label}: ${row.count}`} />
              ),
            )}
          </div>
          <strong>{row.count}</strong>
          {row.onClick && (
            <button
              type="button"
              className="pipeline-row-hit"
              aria-label={`Filter documents: ${row.label}`}
              title={row.hint}
              onClick={row.onClick}
            />
          )}
        </div>
      ))}
    </>
  );
}

function ElapsedLabel({ start }: { start: string | null }) {
  const [, setTick] = useState(0);
  useInterval(() => setTick((n) => n + 1), start ? 1000 : null);
  return <span className="inflight-elapsed muted">{elapsed(start)}</span>;
}

function docStage(features: InflightDocument["features"]): { label: string; failed: boolean } {
  // The ledger rows arrive unordered; the label must follow PIPELINE order, not array order -
  // otherwise a fresh document reads "next: Chunk & embed" when it has not even had OCR.
  const ordered = [...features].sort(
    (a, b) =>
      (FEATURE_STAGE_ORDER.indexOf(a.feature) === -1
        ? 99
        : FEATURE_STAGE_ORDER.indexOf(a.feature)) -
      (FEATURE_STAGE_ORDER.indexOf(b.feature) === -1
        ? 99
        : FEATURE_STAGE_ORDER.indexOf(b.feature)),
  );
  const failed = ordered.find((f) => f.status === "failed");
  if (failed) {
    return { label: `failed: ${FEATURE_STAGE_LABELS[failed.feature] ?? failed.feature}`, failed: true };
  }
  const running = ordered.find((f) => f.status === "running");
  if (running) return { label: FEATURE_STAGE_LABELS[running.feature] ?? running.feature, failed: false };
  if (ordered.length > 0 && ordered.every((f) => f.status === "done")) {
    return { label: "finishing up", failed: false };
  }
  // Pending-but-gated rows are scheduled for their stage once upstream finishes; the FIRST
  // pending stage in pipeline order is what the document is scheduled for.
  const next = ordered.find((f) => f.status === "pending");
  return {
    label: next
      ? `scheduled for ${FEATURE_STAGE_LABELS[next.feature] ?? next.feature}`
      : "scheduled",
    failed: false,
  };
}

/** In-flight work (#848): pre-intake jobs (intake stage bar) plus documents moving through the
 * feature ledger (gradient stage bar). A row leaves the moment its work is terminal - active,
 * failed, duplicate, quarantined - terminal outcomes live in Documents. */
function InFlightList({
  jobs,
  docs,
  departed,
  onChanged,
  compact = false,
}: {
  jobs: IngestionJob[];
  docs: InflightDocument[];
  departed: InflightDocument[];
  onChanged: () => void;
  compact?: boolean;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const moving = jobs.filter((j) => !BROKEN_JOB.has(j.status));
  const broken = jobs.filter((j) => BROKEN_JOB.has(j.status));

  async function act(job: IngestionJob, action: (id: string) => Promise<void>, what: string) {
    setBusyId(job.id);
    setActionError(null);
    try {
      await action(job.id);
      onChanged();
    } catch (e) {
      setActionError(`${what} failed: ${e instanceof Error ? e.message : "unknown error"}`);
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className={compact ? "ov-broken-box" : "panel-box"}>
      <ul className="inflight">
        {[...moving, ...broken].map((job) => {
          const isBroken = BROKEN_JOB.has(job.status);
          const stage = stageOf(job.status);
          return (
            <li key={job.id}>
              <div className="inflight-top">
                <span className="inflight-name" title={fileName(job)}>
                  {fileName(job)}
                </span>
                <span className={isBroken ? "inflight-stage is-failed" : "inflight-stage muted"}>
                  {isBroken ? brokenStage(job) : stage.label}
                </span>
                {isBroken ? (
                  <span className="inflight-elapsed muted" />
                ) : (
                  <ElapsedLabel start={job.started_at} />
                )}
                {isBroken && (
                  <>
                    <button
                      type="button"
                      className="inflight-retry"
                      disabled={busyId === job.id}
                      onClick={() => void act(job, retryIngestionJob, "Retry")}
                    >
                      {busyId === job.id ? "…" : "Retry"}
                    </button>
                    <button
                      type="button"
                      className="inflight-dismiss"
                      disabled={busyId === job.id}
                      title="Remove this entry (the file is gone or no longer wanted)"
                      onClick={() => void act(job, dismissIngestionJob, "Dismiss")}
                    >
                      Dismiss
                    </button>
                  </>
                )}
              </div>
              {isBroken ? (
                <div className="flow-bar">
                  <i className="seg-failed" style={{ width: "100%" }} />
                </div>
              ) : (
                <div className="flow-bar stage-bar" aria-label={`stage: ${stage.label}`}>
                  {STAGE_FLOW.map((s, i) => (
                    <i
                      key={s}
                      className={`stage-seg${i <= stage.index ? ` filled ${STAGE_META[s].cls}` : ""}`}
                    />
                  ))}
                </div>
              )}
            </li>
          );
        })}
        {departed.map((doc) => (
          <li key={`done-${doc.document_id}`}>
            <div className="inflight-top">
              <span className="inflight-name" title={doc.title ?? doc.filename}>
                {doc.title ?? doc.filename}
              </span>
              <span className="inflight-stage" style={{ color: "var(--success)" }}>
                done
              </span>
              <span className="inflight-elapsed muted" />
            </div>
            <FeatureStageBar
              features={doc.features.map((f) => ({ ...f, status: "done" }))}
            />
          </li>
        ))}
        {docs.map((doc) => {
          const stage = docStage(doc.features);
          return (
            <li key={doc.document_id}>
              <div className="inflight-top">
                <span className="inflight-name" title={doc.title ?? doc.filename}>
                  {doc.title ?? doc.filename}
                </span>
                <span className={stage.failed ? "inflight-stage is-failed" : "inflight-stage muted"}>
                  {stage.label}
                </span>
                <ElapsedLabel start={doc.processing_started_at ?? null} />
              </div>
              <FeatureStageBar features={doc.features} />
            </li>
          );
        })}
      </ul>
      {actionError && (
        <p role="alert" className="status-error">
          {actionError}
        </p>
      )}
      {!compact && (
        <p className="muted inflight-summary">
          {moving.length + docs.length} in flight
          {broken.length > 0 ? ` · ${broken.length} need${broken.length === 1 ? "s" : ""} a decision` : ""}{" "}
          — bars are colored by stage hue (pulsing = running stage).
        </p>
      )}
    </div>
  );
}

interface CachedStatsSnapshot {
  stats: Stats;
  updatedAt: number;
}

function readStatsSnapshot(key: string): CachedStatsSnapshot | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedStatsSnapshot>;
    if (!parsed || typeof parsed !== "object" || !parsed.stats || typeof parsed.updatedAt !== "number") {
      return null;
    }
    return { stats: parsed.stats, updatedAt: parsed.updatedAt };
  } catch {
    return null;
  }
}

function writeStatsSnapshot(key: string, stats: Stats, updatedAt: number): void {
  try {
    sessionStorage.setItem(key, JSON.stringify({ stats, updatedAt }));
  } catch {
    // sessionStorage unavailable or full - cached state in memory still works
  }
}

const OV_QUICK_TILES: Array<{ key: string; label: string; icon: ReactNode }> = [
  {
    key: "search",
    label: "Search",
    icon: (
      <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="11" cy="11" r="7" />
        <line x1="16.5" y1="16.5" x2="21" y2="21" />
      </svg>
    ),
  },
  {
    key: "chat",
    label: "Chat",
    icon: (
      <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M20 15a2 2 0 0 1-2 2H8l-5 4V5a2 2 0 0 1 2-2h13a2 2 0 0 1 2 2z" />
      </svg>
    ),
  },
  {
    key: "favorites",
    label: "Favorites",
    icon: (
      <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
      </svg>
    ),
  },
  {
    key: "history",
    label: "History",
    icon: (
      <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3.5 12a8.5 8.5 0 1 0 2.4-5.9L3.5 8.2" />
        <path d="M3.5 4v4.2h4.2" />
        <path d="M12 7.5V12l3 1.8" />
      </svg>
    ),
  },
];

export function OverviewPanel({
  mode = "simple",
  active = true,
  onShowPendingFeatures,
  onShowDocumentsFilter,
  onOpenActivity,
  onStatsRefreshChange,
  onOpenChat,
  onOpenFavorites,
  onOpenSearch,
  onOpenHistory,
}: {
  mode?: UiMode;
  active?: boolean;
  onShowPendingFeatures?: () => void;
  onShowDocumentsFilter?: (preset: { needsAttention?: boolean; statuses?: string[] }) => void;
  onOpenActivity?: (eventId: string) => void;
  onStatsRefreshChange?: (refreshing: boolean) => void;
  onOpenChat?: () => void;
  onOpenFavorites?: () => void;
  onOpenSearch?: () => void;
  onOpenHistory?: () => void;
  onOpenDocument?: (id: string) => void;
}) {
  const statsCacheKey = `doktok.ov.stats.${currentUser()?.tenant_id ?? "default"}`;
  const [initialSnapshot] = useState(() => readStatsSnapshot(statsCacheKey));
  const isPhone = useMediaQuery("(max-width: 640px)");
  const [sourceSheetOpen, setSourceSheetOpen] = useState(false);
  const [scannerOpen, setScannerOpen] = useState(false);
  const [, setLoading] = useState(false);
  const [stats, setStats] = useState<Stats | null>(initialSnapshot?.stats ?? null);
  const [statsUpdatedAt, setStatsUpdatedAt] = useState<number | null>(initialSnapshot?.updatedAt ?? null);
  const [statsRefreshing, setStatsRefreshing] = useState(true);
  const [statsError, setStatsError] = useState<string | null>(null);
  const statsInFlightRef = useRef(false);
  const [recent, setRecent] = useState<AuditEvent[]>([]);
  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [jobs, setJobs] = useState<IngestionJob[]>([]);
  const [pendingUploads, setPendingUploads] = useState<PendingUploadBatch[]>([]);
  const [pendingAdjustment, setPendingAdjustment] = useState(0);
  const [refreshId, setRefreshId] = useState(0);
  const nextLoadId = useRef(0);
  const nextUploadId = useRef(0);
  const pendingUploadsRef = useRef<PendingUploadBatch[]>([]);
  pendingUploadsRef.current = pendingUploads;
  const [inflightDocs, setInflightDocs] = useState<InflightDocument[]>([]);
  // Documents whose ledger just completed linger 30s with a full green bar so the completion is
  // visible, then leave (#848). Failed departures leave immediately (Documents shows them).
  const [departed, setDeparted] = useState<Map<string, { doc: InflightDocument; leftAt: number }>>(
    new Map(),
  );
  const inflightRef = useRef<InflightDocument[]>([]);
  const [error, setError] = useState<string | null>(null);

  function handleUploaded(accepted: string[], startedAt: number) {
    if (accepted.length > 0) {
      nextUploadId.current += 1;
      const batch: PendingUploadBatch = {
        id: nextUploadId.current,
        names: accepted,
        knownJobIds: new Set(jobs.map((job) => job.id)),
        acknowledged: false,
        createdAt: startedAt,
        acceptedAt: Date.now(),
        afterLoadId: nextLoadId.current,
      };
      setPendingUploads((prev) => [...prev, batch]);
      setPendingAdjustment(0);
    }
    load();
  }

  // Stats load independently from the other endpoints: never gated behind slow /inflight, never
  // overlapping a previous /stats request, and cached values stay visible (dimmed) until it answers.
  const loadStats = useCallback(() => {
    if (statsInFlightRef.current) return;
    statsInFlightRef.current = true;
    setStatsRefreshing(true);
    fetchStats()
      .then((s) => {
        const now = Date.now();
        setStats(s);
        setStatsUpdatedAt(now);
        setStatsError(null);
        writeStatsSnapshot(statsCacheKey, s, now);
      })
      .catch((err: unknown) => {
        setStatsError(err instanceof Error ? err.message : "unknown error");
      })
      .finally(() => {
        statsInFlightRef.current = false;
        setStatsRefreshing(false);
      });
  }, [statsCacheKey]);

  const load = useCallback(() => {
    loadStats();
    const requestId = ++nextLoadId.current;
    setLoading(true);
    Promise.allSettled([
      fetchActivity(),
      fetchCategories(),
      fetchIngestionJobs(),
      fetchInflightDocuments(),
    ]).then(([a, c, j, d]) => {
      if (requestId !== nextLoadId.current) return;
      setRefreshId((cur) => Math.max(cur, requestId));
      if (a.status === "fulfilled") setRecent(a.value.slice(0, 8));
      if (c.status === "fulfilled") setCategories(c.value);
      if (j.status === "fulfilled") setJobs(j.value);
      if (d.status === "fulfilled") {
        const nextDocs = d.value;
        const prevDocs = inflightRef.current;
        inflightRef.current = nextDocs;
        setInflightDocs(nextDocs);
        const byId = new Map(nextDocs.map((x) => [x.document_id, x]));
        const now = Date.now();
        setDeparted((prev) => {
          const next = new Map(prev);
          for (const old of prevDocs) {
            const hadFailed = old.features.some((f) => f.status === "failed");
            if (!byId.has(old.document_id) && !hadFailed && !next.has(old.document_id)) {
              next.set(old.document_id, { doc: old, leftAt: now });
            }
          }
          for (const [id, entry] of next) {
            if (byId.has(id) || now - entry.leftAt >= 30_000) next.delete(id);
          }
          return next;
        });
      }
      const failed = [a, c, j, d].find((r) => r.status === "rejected");
      setError(failed ? (failed.reason instanceof Error ? failed.reason.message : "unknown error") : null);
      setLoading(false);
    });
  }, [loadStats]);
  const upload = useDocumentUpload({ onUploaded: handleUploaded });

  // Load on mount and when becoming the visible tab again; pause polling while hidden so cached
  // values stay in memory and background CPU/DB is not wasted on non-visible screens.
  useEffect(() => {
    if (active) load();
  }, [active, load]);
  useInterval(load, active ? 5000 : null);

  useEffect(() => {
    const scheduledJobIds = new Set<string>();
    for (const batch of pendingUploadsRef.current) {
      if (refreshId <= batch.afterLoadId) continue;
      for (const job of jobs) {
        if (batch.knownJobIds.has(job.id) || scheduledJobIds.has(job.id)) continue;
        const startedAt = job.started_at ? Date.parse(job.started_at) : null;
        if (startedAt === null || startedAt + 300_000 < batch.createdAt) continue;
        if (batch.names.includes(fileName(job))) scheduledJobIds.add(job.id);
      }
    }
    setPendingAdjustment(scheduledJobIds.size);
    setPendingUploads((prev) => {
      let changed = false;
      const next: PendingUploadBatch[] = [];
      const claimedJobIds = new Set<string>();
      for (const batch of prev) {
        if (refreshId <= batch.afterLoadId) {
          next.push(batch);
          continue;
        }
        const names = [...batch.names];
        const knownJobIds = new Set(batch.knownJobIds);
        for (const job of jobs) {
          if (knownJobIds.has(job.id) || claimedJobIds.has(job.id)) continue;
          const startedAt = job.started_at ? Date.parse(job.started_at) : null;
          if (startedAt === null || startedAt + 300_000 < batch.createdAt) continue;
          const index = names.indexOf(fileName(job));
          if (index < 0) continue;
          names.splice(index, 1);
          knownJobIds.add(job.id);
          claimedJobIds.add(job.id);
        }
        const observedNewJob = names.length !== batch.names.length;
        const expired = Date.now() - batch.acceptedAt >= 30_000;
        if (expired || ((stats?.pending_ingest ?? 0) === 0 && observedNewJob)) {
          changed = true;
          continue;
        }
        if (names.length === 0) {
          changed = true;
          continue;
        }
        if (names.length !== batch.names.length || knownJobIds.size !== batch.knownJobIds.size || !batch.acknowledged) {
          changed = true;
        }
        next.push({ ...batch, names, knownJobIds, acknowledged: true });
      }
      return changed ? next : prev;
    });
  }, [stats, jobs, refreshId]);

  const waiting = stats?.pending_ingest ?? 0;
  const remainingUploads = pendingUploads.reduce((sum, batch) => sum + batch.names.length, 0);
  const unacknowledgedUploads = pendingUploads
    .filter((batch) => !batch.acknowledged)
    .reduce((sum, batch) => sum + batch.names.length, 0);
  const pendingCount = unacknowledgedUploads > 0
    ? Math.max(0, waiting - pendingAdjustment) + unacknowledgedUploads
    : Math.max(0, waiting - pendingAdjustment, remainingUploads);
  const hasPendingIngest = pendingCount > 0 || pendingUploads.some((batch) => batch.names.length > 0);
  const pendingFeatures = stats?.documents_pending_features ?? 0;
  const docsFailed = stats?.documents_failed ?? 0;
  const docsDuplicate = stats?.documents_duplicate ?? 0;
  const docsProcessing = stats?.documents_processing_features ?? 0;

  // In flight = jobs that have not become documents yet.
  const inFlight = jobs.filter((j) => j.document_id === null);

  const tiles: {
    value: number | string;
    label: string;
    cls: string;
    filter?: { needsAttention?: boolean; statuses?: string[] };
  }[] = [
    { value: stats?.documents ?? "-", label: "Documents", cls: "" },
    { value: stats?.entities ?? "-", label: "Entities", cls: "" },
    { value: stats ? categories.length : "-", label: "Categories", cls: "" },
  ];
  if (mode === "advanced") {
    tiles.push(
      { value: docsFailed, label: "Failed", cls: docsFailed > 0 ? "alert" : "", filter: { statuses: ["failed"] } },
      { value: pendingFeatures, label: "Needs attention", cls: pendingFeatures > 0 ? "warn" : "", filter: { needsAttention: true } },
    );
  }

  const rawQueues = stats?.stage_queues ?? [];
  const taskSums = rawQueues.reduce(
    (acc, q) => ({
      running: acc.running + q.running,
      queued: acc.queued + q.queued,
      blocked: acc.blocked + (q.blocked ?? 0),
      failed: acc.failed + q.failed,
    }),
    { running: 0, queued: 0, blocked: 0, failed: 0 },
  );
  const docPipelineRows = [
    { label: "Processing", count: docsProcessing, cls: "seg-processing", hint: "Documents with queued or running features" },
    { label: "Files waiting intake", count: waiting, cls: "seg-waiting", hint: "Files in the ingest folder waiting to be scheduled" },
    { label: "Needs attention", count: pendingFeatures, cls: "seg-attention", hint: "Documents with at least one failed feature", onClick: onShowDocumentsFilter ? () => onShowDocumentsFilter({ needsAttention: true }) : undefined },
    { label: "Failed (docs)", count: docsFailed, cls: "seg-failed", hint: "Documents with status failed", onClick: onShowDocumentsFilter ? () => onShowDocumentsFilter({ statuses: ["failed"] }) : undefined },
    { label: "Duplicates (docs)", count: docsDuplicate, cls: "seg-waiting", hint: "Documents marked as duplicate" },
  ];
  const taskPipelineRows = [
    { label: "Running tasks", count: taskSums.running, cls: "seg-processing", hint: "Feature tasks running right now" },
    { label: "Queued now", count: taskSums.queued, cls: "seg-waiting", hint: "Claimable feature tasks in queues" },
    { label: "Blocked upstream", count: taskSums.blocked, cls: "seg-blocked", hint: "Feature tasks waiting on upstream stages" },
    { label: "Failed tasks", count: taskSums.failed, cls: "seg-failed", hint: "Failed feature tasks across stages" },
  ];

  const stageQueues = [...(stats?.stage_queues ?? [])].sort(
    (a, b) =>
      (FEATURE_STAGE_ORDER.indexOf(a.feature) === -1 ? 99 : FEATURE_STAGE_ORDER.indexOf(a.feature)) -
      (FEATURE_STAGE_ORDER.indexOf(b.feature) === -1 ? 99 : FEATURE_STAGE_ORDER.indexOf(b.feature)),
  );

  const renderTile = (t: { value: number | string; label: string; cls: string; filter?: { needsAttention?: boolean; statuses?: string[] } }) => {
    const classes = `stat-tile ${t.cls}${t.filter ? " stat-tile-link" : ""}`.trim();
    if (t.filter && onShowDocumentsFilter) {
      return (
        <button
          key={t.label}
          type="button"
          className={classes}
          aria-label={`${t.label}: ${t.value} — open filtered documents`}
          title={`Show ${t.label === "Failed" ? "failed documents" : "documents needing attention"} in Documents`}
          onClick={() => onShowDocumentsFilter(t.filter!)}
        >
          <span className="stat-value">{t.value}</span>
          <span className="stat-label">{t.label}</span>
        </button>
      );
    }
    return (
      <div key={t.label} className={classes}>
        <div className="stat-value">{t.value}</div>
        <div className="stat-label">{t.label}</div>
      </div>
    );
  };

  const brokenJobs = inFlight.filter((j) => BROKEN_JOB.has(j.status));
  const activeCount = Math.max(docsProcessing, inflightDocs.length) + inFlight.length;
  const statusCount = Math.max(activeCount, hasPendingIngest ? pendingCount : 0);
  const isActive = statusCount > 0;
  const warnParts = [
    docsFailed > 0 ? `${docsFailed} failed` : null,
    pendingFeatures > 0 ? `${pendingFeatures} need attention` : null,
  ].filter(Boolean);
  const warnText = warnParts.join(" · ");
  const statsBusy = statsRefreshing;

  useEffect(() => {
    onStatsRefreshChange?.(statsRefreshing);
  }, [statsRefreshing, onStatsRefreshChange]);

  const doneFeatureCount = inflightDocs.reduce(
    (sum, d) => sum + d.features.filter((f) => f.status === "done").length,
    0,
  );
  const totalFeatureCount = inflightDocs.reduce((sum, d) => sum + Math.max(1, d.features.length), 0);
  const progressPct =
    totalFeatureCount > 0
      ? Math.min(98, Math.max(4, Math.round((doneFeatureCount / totalFeatureCount) * 100)))
      : taskSums.running + taskSums.queued > 0
        ? Math.min(98, Math.max(4, Math.round((taskSums.running / (taskSums.running + taskSums.queued)) * 100)))
        : 35;

  const metaFreshContent = statsError && !statsBusy ? (
    <span className="ov-live-label ov-stale-offline" role="alert">
      <span className="ov-dot ov-dot-danger" aria-hidden="true" />
      {statsUpdatedAt
        ? `Offline — values from ${new Date(statsUpdatedAt).toLocaleTimeString([], { hour12: false })}, refresh failed`
        : `Offline — refresh failed (${statsError})`}
    </span>
  ) : null;

  const openUploadCta = () => {
    if (upload.busy) return;
    if (isPhone) setSourceSheetOpen(true);
    else upload.openFiles();
  };

  useEffect(() => {
    if (mode !== "simple" || !active) return;
    function onKey(e: KeyboardEvent) {
      if (scannerOpen) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.key === "Escape") setSourceSheetOpen(false);
      else if ((e.key === "u" || e.key === "U") && !upload.busy) {
        if (isPhone) setSourceSheetOpen(true);
        else upload.openFiles();
      } else if (e.key === "r" || e.key === "R") {
        load();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mode, active, upload.busy, upload.openFiles, isPhone, load, scannerOpen]);

  const pendingIngestBlock = hasPendingIngest ? (
    <div className="pending-ingest" role="status">
      <strong>{pendingCount} file{pendingCount === 1 ? "" : "s"} waiting to be scheduled</strong>
      {pendingUploads.some((batch) => batch.names.length > 0) && (
        <span
          className="pending-ingest-files muted"
          title={pendingUploads.flatMap((batch) => batch.names).join(", ")}
        >
          {pendingUploads.flatMap((batch) => batch.names).join(" · ")}
        </span>
      )}
    </div>
  ) : null;

  if (mode === "simple") {
    return (
      <section aria-label="Overview" className="panel ov-simple-panel">
        <h2 className="ov-sr-only">Overview</h2>
        <UploadFileInputs upload={upload} />
        <div className={`ov-simple${isPhone ? " ov-phone" : ""}`} data-device={isPhone ? "phone" : "laptop"}>
          {(error || (!stats && statsError)) && (
            <p role="alert" className="status-error">
              Could not load overview: {error ?? statsError}
            </p>
          )}

          <div className={statsBusy ? "ov-values-wrap ov-values-dim" : "ov-values-wrap"}>
          <div className="ov-hero">
            <div className="ov-big-line">
              {onShowDocumentsFilter ? (
                <button
                  type="button"
                  className="ov-big-num-btn"
                  aria-label={`All documents: ${fmtCount(stats?.documents ?? "-")} — open document list`}
                  title="Show all documents"
                  onClick={() => onShowDocumentsFilter({})}
                >
                  <span className="ov-big-num">{fmtCount(stats?.documents ?? "-")}</span>
                  <span className="ov-big-chev" aria-hidden="true">›</span>
                </button>
              ) : (
                <span className="ov-big-num">{fmtCount(stats?.documents ?? "-")}</span>
              )}
              <span className="ov-big-unit">documents</span>
            </div>
            <div className="ov-hero-sub muted">
              {fmtCount(stats?.entities ?? "-")} entities · {stats ? categories.length : "-"} categories
            </div>
          </div>

          {(docsFailed > 0 || pendingFeatures > 0) &&
            (onShowDocumentsFilter ? (
              <button
                type="button"
                className="ov-warn-line"
                aria-label={`${warnText} — open filtered documents`}
                onClick={() => {
                  if (docsFailed > 0 && pendingFeatures === 0) onShowDocumentsFilter({ statuses: ["failed"] });
                  else onShowDocumentsFilter({ needsAttention: true });
                }}
              >
                <span className="ov-warn-left">
                  <span
                    className={`ov-dot ${docsFailed > 0 ? "ov-dot-danger" : "ov-dot-warn"}`}
                    aria-hidden="true"
                  />
                  {warnText}
                </span>
                <span className="ov-chev" aria-hidden="true">›</span>
              </button>
            ) : (
              <div className="ov-warn-line">
                <span className="ov-warn-left">
                  <span className="ov-dot ov-dot-warn" aria-hidden="true" />
                  {warnText}
                </span>
              </div>
            ))}

          <div className="ov-live-block">
            {upload.busy ? (
              <div className="ov-upload-live">
                <UploadProgressBlock upload={upload} />
              </div>
            ) : (
              <>
                <div className="ov-p1-status ov-status-plain">
                  <span className="ov-status-left">
                    <span className={`ov-dot ${isActive ? "ov-dot-acc" : "ov-dot-ok"}`} aria-hidden="true" />
                    {isActive ? `Processing ${statusCount} ${statusCount === 1 ? "file" : "files"}` : "All caught up"}
                  </span>
                </div>
                <div className={`ov-p1-track${isActive ? " is-active" : ""}`} aria-hidden="true">
                  <div className="ov-p1-fill" style={{ width: `${isActive ? progressPct : 100}%` }} />
                </div>
              </>
            )}
          </div>
          </div>

          {pendingIngestBlock}

          {brokenJobs.length > 0 && (
            <div className="ov-broken-section">
              <div className="ov-mini-head muted">Needs a decision</div>
              <InFlightList
                jobs={brokenJobs}
                docs={[]}
                departed={[]}
                onChanged={load}
                compact
              />
            </div>
          )}

          {metaFreshContent && <div className="ov-meta-row">{metaFreshContent}</div>}

          <div className="ov-quick-tiles" role="group" aria-label="Quick tiles">
            {OV_QUICK_TILES.map((t) => (
              <button
                key={t.key}
                type="button"
                className="ov-quick-tile"
                onClick={
                  t.key === "chat"
                    ? onOpenChat
                    : t.key === "favorites"
                      ? onOpenFavorites
                      : t.key === "search"
                        ? onOpenSearch
                        : t.key === "history"
                          ? onOpenHistory
                          : undefined
                }
              >
                {t.icon}
                <span className="ov-quick-tile-label">{t.label}</span>
              </button>
            ))}
          </div>

          <UploadToast upload={upload} />

          <div className="ov-cta-wrap">
            <button
              type="button"
              className="ov-cta-hairline"
              onClick={openUploadCta}
              disabled={upload.busy}
              title="Upload documents (U)"
            >
              + Upload documents
            </button>
          </div>

          {isPhone && sourceSheetOpen && (
            <div
              className="ov-sheet-backdrop"
              onClick={(e) => {
                if (e.target === e.currentTarget) setSourceSheetOpen(false);
              }}
            >
              <div className="ov-source-sheet" role="dialog" aria-modal="true" aria-label="Add documents">
                <div className="ov-grabber" aria-hidden="true" />
                <div className="ov-sheet-head">
                  <strong>Add documents</strong>
                  <button
                    type="button"
                    className="ov-sheet-close"
                    aria-label="Close upload menu"
                    onClick={() => setSourceSheetOpen(false)}
                  >
                    ✕
                  </button>
                </div>
                <button
                  type="button"
                  className="ov-src-opt"
                  onClick={() => {
                    setSourceSheetOpen(false);
                    upload.openFiles();
                  }}
                >
                  <span className="ov-src-title">Upload from Files</span>
                  <span className="ov-src-sub muted">PDF, JPG, PNG, DOCX from device storage</span>
                </button>
                <button
                  type="button"
                  className="ov-src-opt"
                  onClick={() => {
                    setSourceSheetOpen(false);
                    setScannerOpen(true);
                  }}
                >
                  <span className="ov-src-title">Take photo / scan</span>
                  <span className="ov-src-sub muted">Multi-page scanner — auto crop, order pages into one PDF</span>
                </button>
                <button
                  type="button"
                  className="ov-src-cancel"
                  onClick={() => setSourceSheetOpen(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
          {scannerOpen && (
            <PhoneScanner
              onCancel={() => setScannerOpen(false)}
              onUpload={(files) => {
                setScannerOpen(false);
                void upload.send(files);
              }}
            />
          )}
        </div>
      </section>
    );
  }

  return (
    <section aria-label="Overview" className="panel">
      <UploadFileInputs upload={upload} />
      <div className="result-head">
        <h2>Overview</h2>
        <button type="button" onClick={load}>
          Refresh
        </button>
      </div>
      {error && (
        <p role="alert" className="status-error">
          Could not load overview: {error}
        </p>
      )}

      <div className={statsBusy ? "stat-tiles t5 ov-kpi-tiles ov-values-dim" : "stat-tiles t5 ov-kpi-tiles"}>
        {tiles.map(renderTile)}
      </div>

      <div className="doc-section">
        <div className="section-head">
          <h3>In flight</h3>
          <StatusLegend />
        </div>
        {pendingIngestBlock}
        {inFlight.length === 0 && inflightDocs.length === 0 && departed.size === 0 && !hasPendingIngest ? (
          <p className="muted">Pipeline idle - every document is fully processed.</p>
        ) : (
          <InFlightList
            jobs={inFlight}
            docs={inflightDocs}
            departed={[...departed.values()].map((e) => e.doc)}
            onChanged={load}
          />
        )}
      </div>
      {stageQueues.length > 0 && (
        <div className="doc-section">
          <h3>Stage queues</h3>
          <div className="panel-box pipeline-totals">
            {stageQueues.map((q) => {
              // Adaptive ticks (#920): <=32 ticks (one per item on small queues, evenly sampled
              // above that); exact counts stay in the total, summary label, and tooltips.
              const blocked = q.blocked ?? 0;
              const total = q.queued + q.running + q.failed + blocked;
              const stageLabel = FEATURE_STAGE_LABELS[q.feature] ?? q.feature;
              const runningCls = FEATURE_STAGE_ORDER.includes(q.feature)
                ? `seg-f-${q.feature}`
                : "seg-processing";
              const items: { cls: string; title: string; isRunning?: boolean }[] = [
                ...Array.from({ length: q.running }, () => ({
                  cls: runningCls,
                  title: `${stageLabel}: running`,
                  isRunning: true,
                })),
                ...Array.from({ length: q.queued }, () => ({
                  cls: `${runningCls} seg-queued`,
                  title: `${stageLabel}: queued`,
                })),
                ...Array.from({ length: q.failed }, () => ({
                  cls: "seg-failed",
                  title: `${stageLabel}: failed`,
                })),
                ...Array.from({ length: blocked }, () => ({
                  cls: "seg-blocked",
                  title: `${stageLabel}: upstream-blocked`,
                })),
              ];
              const segments = sampleGroupedTicks(
                [
                  items.slice(0, q.running),
                  items.slice(q.running, q.running + q.queued),
                  items.slice(q.running + q.queued, q.running + q.queued + q.failed),
                  items.slice(q.running + q.queued + q.failed),
                ],
                MAX_BAR_TICKS,
              );
              const summary = [
                `${q.running} running`,
                `${q.queued} queued`,
                ...(q.failed > 0 ? [`${q.failed} failed`] : []),
                ...(blocked > 0 ? [`+${blocked} upstream`] : []),
              ].join(" · ");
              return (
                <div key={q.feature} className="pipeline-total-row">
                  <span className="pipeline-total-name muted">{stageLabel}</span>
                  <div
                    className="flow-bar queue-bar"
                    tabIndex={0}
                    role="region"
                    aria-label={`${stageLabel}: ${summary}`}
                  >
                    {segments.map((s, i) => (
                      <i
                        key={i}
                        className={`queue-seg ${s.cls}${s.isRunning ? " seg-running" : ""}`}
                        title={s.title}
                      />
                    ))}
                  </div>
                  <strong title={summary}>{total}</strong>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {(
        <div className="doc-section">
          <h3>Pipeline</h3>
          <div className="panel-box pipeline-totals">
            <div className="pipeline-subhead muted">Documents &amp; files</div>
            <PipelineMetricRows rows={docPipelineRows} />
            <div className="pipeline-subhead muted">Feature tasks</div>
            <PipelineMetricRows rows={taskPipelineRows} />
          </div>
          {pendingFeatures > 0 && (
            <button
              type="button"
              className="link-button"
              onClick={onShowPendingFeatures}
              disabled={!onShowPendingFeatures}
              title="Show documents with a failed feature"
            >
              Show documents that need attention
            </button>
          )}
        </div>
      )}

      {(
        <div className="doc-section">
          <h3>Recent activity</h3>
          {recent.length === 0 ? (
            <p className="empty">No activity yet.</p>
          ) : (
            <ul className="timeline">
              {recent.map((ev) => {
                const label = activityLabel(ev);
                const detail = activityDetail(ev);
                // Tint error/warning rows with the SAME colors as the Activity tab (severity-*).
                const sev = ev.severity ?? "info";
                const sevClass =
                  sev === "error"
                    ? " timeline-entry--error"
                    : sev === "warning"
                      ? " timeline-entry--warning"
                      : "";
                return (
                  <li key={ev.id}>
                    <button
                      type="button"
                      className={`timeline-entry link-button${sevClass}`}
                      onClick={() => onOpenActivity?.(ev.id)}
                      disabled={!onOpenActivity}
                      title="Open in the Activity tab"
                    >
                      <time className="muted timeline-time" dateTime={ev.timestamp}>
                        {new Date(ev.timestamp).toLocaleString()}
                      </time>
                      <span className="badge">{ev.event_type}</span>
                      {label && (
                        <span className="timeline-doc" title={label}>
                          {label}
                        </span>
                      )}
                      {detail && <span className="muted timeline-detail">{detail}</span>}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}

      {mode === "advanced" && categories.length > 0 && (
        <div className="doc-section">
          <h3>Documents by category</h3>
          <ul className="entity-chips">
            {categories.map((c) => (
              <li key={c.name}>
                <span className="chip" title={c.name}>
                  {c.name}
                </span>{" "}
                {c.document_count}
              </li>
            ))}
          </ul>
        </div>
      )}

      <UploadDropZone upload={upload} />
    </section>
  );
}
