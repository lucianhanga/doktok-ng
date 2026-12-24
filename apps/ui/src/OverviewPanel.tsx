import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";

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
import { useInterval } from "./hooks";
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

// Drag-and-drop (or click-to-browse) document upload (M14 #370). Dropped files are sent to the
// backend, which writes them into the tenant ingest folder; the normal worker pipeline takes over.
function UploadDropZone({
  hero,
  onUploaded,
}: {
  hero?: boolean;
  onUploaded: (accepted: string[], startedAt: number) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const dropzoneRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [canceling, setCanceling] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const sendingRef = useRef(false);
  // On phone Overview the dropzone sits below the fold; align its bottom above the status bar.
  useEffect(() => {
    if (!busy) return;
    dropzoneRef.current?.scrollIntoView?.({ block: "end", behavior: "instant" });
    const raf = requestAnimationFrame(() => {
      dropzoneRef.current?.scrollIntoView?.({ block: "end", behavior: "instant" });
    });
    return () => cancelAnimationFrame(raf);
  }, [busy]);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  // Upload feedback is a toast, not a permanent label: it clears itself after a few seconds,
  // otherwise it lingers forever and reads as "the stats never updated".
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
    // Refuse the whole batch above the count cap (you can't pick which to keep); clear message.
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

  // Files forwarded by the GlobalDropOverlay (a drop anywhere in the app) land here, so they go
  // through the exact same path as a drop on this dropzone.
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

  return (
    <div
      ref={dropzoneRef}
      className={`upload-dropzone${hero ? " hero" : ""}${dragging ? " is-dragging" : ""}${busy ? " is-uploading" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        if (!busy) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        void send(Array.from(e.dataTransfer.files));
      }}
      onClick={() => {
        if (!sendingRef.current) inputRef.current?.click();
      }}
      role="button"
      tabIndex={0}
      aria-busy={busy || undefined}
      onKeyDown={(e) => {
        if (!busy && (e.key === "Enter" || e.key === " ")) inputRef.current?.click();
      }}
      aria-label="Upload documents for ingestion"
    >
      <input
        ref={inputRef}
        type="file"
        multiple
        hidden
        onChange={(e) => {
          void send(Array.from(e.target.files ?? []));
          e.target.value = "";
        }}
      />
      {busy ? (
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
              setCanceling(true);
              abortRef.current?.abort();
            }}
            onKeyDown={(e) => e.stopPropagation()}
          >
            {canceling ? "Canceling…" : "Cancel"}
          </button>
        </>
      ) : (
        <>
          <strong>Drag documents here to ingest</strong>
          <span className="muted">or click to browse — they appear in Documents as they process</span>
        </>
      )}
      {message && (
        <span role="status" className={message.ok ? "upload-ok" : "upload-fail"}>
          {message.text}
        </span>
      )}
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

/** Segmented per-stage bar for a document moving through the feature ledger (#848): done
 * segments gradient from accent blue toward green as the document advances; the running stage is
 * accent; failed is red; pending stays on the track. */
function FeatureStageBar({ features }: { features: InflightDocument["features"] }) {
  const ordered = [...features].sort(
    (a, b) =>
      (FEATURE_STAGE_ORDER.indexOf(a.feature) === -1
        ? 99
        : FEATURE_STAGE_ORDER.indexOf(a.feature)) -
      (FEATURE_STAGE_ORDER.indexOf(b.feature) === -1
        ? 99
        : FEATURE_STAGE_ORDER.indexOf(b.feature)),
  );
  const n = ordered.length;
  return (
    <div className="flow-bar stage-bar">
      {ordered.map((f, i) => {
        // Done segments shade blue -> green as the document advances; the running stage pulses
        // accent; a failed stage turns red; pending stays on the bare track.
        const frac = n > 1 ? i / (n - 1) : 1;
        let cls = "stage-seg";
        let style: CSSProperties | undefined;
        if (f.status === "failed") {
          cls += " filled seg-failed";
        } else if (f.status === "running") {
          cls += " filled seg-running";
        } else if (f.status === "done") {
          cls += " filled stage-grad";
          style = {
            background: `color-mix(in oklab, var(--accent) ${Math.round((1 - frac) * 100)}%, var(--success))`,
          };
        }
        const label = FEATURE_STAGE_LABELS[f.feature] ?? f.feature;
        return <i key={f.feature} className={cls} style={style} title={`${label}: ${f.status}`} />;
      })}
    </div>
  );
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
}: {
  jobs: IngestionJob[];
  docs: InflightDocument[];
  departed: InflightDocument[];
  onChanged: () => void;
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
    <div className="panel-box">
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
                <span className="inflight-elapsed muted">
                  {isBroken ? "" : elapsed(job.started_at)}
                </span>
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
            <div className="flow-bar stage-bar">
              {doc.features.map((f) => (
                <i
                  key={f.feature}
                  className="stage-seg filled seg-done"
                  title={`${FEATURE_STAGE_LABELS[f.feature] ?? f.feature}: done`}
                />
              ))}
            </div>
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
                <span className="inflight-elapsed muted">{elapsed(doc.created_at)}</span>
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
      <p className="muted inflight-summary">
        {moving.length + docs.length} in flight
        {broken.length > 0 ? ` · ${broken.length} need${broken.length === 1 ? "s" : ""} a decision` : ""}{" "}
        — done segments shade from blue to green as each document advances.
      </p>
    </div>
  );
}

export function OverviewPanel({
  mode = "simple",
  onShowPendingFeatures,
  onOpenActivity,
}: {
  mode?: UiMode;
  onShowPendingFeatures?: () => void;
  onOpenActivity?: (eventId: string) => void;
}) {
  const [stats, setStats] = useState<Stats | null>(null);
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

  const load = useCallback(() => {
    nextLoadId.current += 1;
    const requestId = nextLoadId.current;
    Promise.all([
      fetchStats(),
      fetchActivity(),
      fetchCategories(),
      fetchIngestionJobs(),
      fetchInflightDocuments(),
    ])
      .then(([s, a, c, j, d]) => {
        setRefreshId(requestId);
        setStats(s);
        setRecent(a.slice(0, 8));
        setCategories(c);
        setJobs(j);
        const prevDocs = inflightRef.current;
        inflightRef.current = d;
        setInflightDocs(d);
        const byId = new Map(d.map((x) => [x.document_id, x]));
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
        setError(null);
      })
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "unknown error"),
      );
  }, []);

  useEffect(load, [load]);
  useInterval(load, 5000);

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

  const allJobs = stats?.jobs ?? {};
  const TERMINAL_JOB = new Set(["active", "failed", "quarantined", "duplicate"]);
  // "Processing" covers only pre-intake jobs: once a document exists it is visible in Documents
  // and stays out of the overview (#848) - so reprocessing features are deliberately NOT added.
  const processing = Object.entries(allJobs).reduce(
    (sum, [status, n]) => (TERMINAL_JOB.has(status) ? sum : sum + n),
    0,
  );
  const failed = (allJobs.failed ?? 0) + (allJobs.quarantined ?? 0);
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
  const duplicates = allJobs.duplicate ?? 0;

  // In flight = jobs that have not become documents yet.
  const inFlight = jobs.filter((j) => j.document_id === null);

  const tiles = [
    { value: stats?.documents ?? "-", label: "Documents", cls: "" },
    { value: stats?.entities ?? "-", label: "Entities", cls: "" },
    { value: stats ? categories.length : "-", label: "Categories", cls: "" },
  ];
  if (mode === "advanced") {
    tiles.push(
      { value: failed, label: "Failed", cls: failed > 0 ? "alert" : "" },
      { value: pendingFeatures, label: "Needs attention", cls: pendingFeatures > 0 ? "warn" : "" },
    );
  }

  const pipelineRows = [
    { name: "Processing", count: processing, cls: "seg-processing" },
    { name: "Waiting", count: waiting, cls: "seg-waiting" },
    { name: "Failed", count: failed, cls: "seg-failed" },
    { name: "Duplicates", count: duplicates, cls: "seg-waiting" },
    { name: "Needs attention", count: pendingFeatures, cls: "seg-attention" },
  ];

  const stageQueues = [...(stats?.stage_queues ?? [])].sort(
    (a, b) =>
      (FEATURE_STAGE_ORDER.indexOf(a.feature) === -1 ? 99 : FEATURE_STAGE_ORDER.indexOf(a.feature)) -
      (FEATURE_STAGE_ORDER.indexOf(b.feature) === -1 ? 99 : FEATURE_STAGE_ORDER.indexOf(b.feature)),
  );

  return (
    <section aria-label="Overview" className="panel">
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

      {mode === "simple" && <UploadDropZone hero onUploaded={handleUploaded} />}

      {mode === "advanced" && (
        <div className="stat-tiles t5">
          {tiles.map((t) => (
            <div key={t.label} className={`stat-tile ${t.cls}`.trim()}>
              <div className="stat-value">{t.value}</div>
              <div className="stat-label">{t.label}</div>
            </div>
          ))}
        </div>
      )}

      <div className="doc-section">
        <div className="section-head">
          <h3>In flight</h3>
          <StatusLegend />
        </div>
        {hasPendingIngest && (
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
        )}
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

      {mode === "advanced" && stageQueues.length > 0 && (
        <div className="doc-section">
          <h3>Stage queues</h3>
          <div className="panel-box pipeline-totals">
            {stageQueues.map((q) => {
              // One segment per queue item, like the per-document feature bars: running pulses
              // in the stage's own hue, queued uses the same softened stage hue, upstream-blocked
              // is track gray, failed red. The spelled-out counts live in tooltips: per segment
              // ("<stage>: <state>") and the full summary on the total.
              const blocked = q.blocked ?? 0;
              const total = q.queued + q.running + q.failed + blocked;
              const stageLabel = FEATURE_STAGE_LABELS[q.feature] ?? q.feature;
              const runningCls = FEATURE_STAGE_ORDER.includes(q.feature)
                ? `seg-f-${q.feature}`
                : "seg-processing";
              const segments: { cls: string; title: string }[] = [
                ...Array.from({ length: q.running }, () => ({
                  cls: runningCls,
                  title: `${stageLabel}: running`,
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
                        className={`queue-seg ${s.cls}${s.title.endsWith(": running") ? " seg-running" : ""}`}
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

      {mode === "advanced" && (
        <div className="doc-section">
          <h3>Pipeline</h3>
          <div className="panel-box pipeline-totals">
            {pipelineRows.map((row) => (
              <div key={row.name} className="pipeline-total-row">
                <span className="pipeline-total-name muted">{row.name}</span>
                <div
                  className="flow-bar queue-bar"
                  tabIndex={0}
                  role="region"
                  aria-label={`${row.name}: ${row.count}`}
                >
                  {Array.from({ length: row.count }, (_, i) => (
                    <i key={i} className={`queue-seg ${row.cls}`} title={`${row.name}: ${row.count}`} />
                  ))}
                </div>
                <strong>{row.count}</strong>
              </div>
            ))}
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

      {mode === "advanced" && (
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

      {mode === "simple" && (
        <div className="doc-section">
          <h3>Library</h3>
          <div className="stat-tiles t3">
            {tiles.map((t) => (
              <div key={t.label} className={`stat-tile ${t.cls}`.trim()}>
                <div className="stat-value">{t.value}</div>
                <div className="stat-label">{t.label}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {mode === "advanced" && <UploadDropZone onUploaded={handleUploaded} />}
    </section>
  );
}
