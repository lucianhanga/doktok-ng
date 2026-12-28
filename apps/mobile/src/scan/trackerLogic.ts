export type TrackedState = "queued" | "processing" | "ready" | "failed" | "timeout";

export interface TrackedUpload {
  id: string;
  filename: string;
  state: TrackedState;
  detail?: string;
  createdAt: number;
  uploadStartedAt: number;
  jobId?: string;
  documentId?: string;
}

export interface IngestionJobInfo {
  id: string;
  document_id?: string | null;
  source_path: string;
  status: string;
  error_message?: string | null;
  error_code?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  metadata?: Record<string, unknown>;
}

export interface TrackedDoc {
  id: string;
  status: string;
}

export interface TrackedFeatureRow {
  feature: string;
  status: string;
  last_error?: string | null;
}

export interface TrackerPollDeps {
  fetchDocument(id: string, token: string): Promise<TrackedDoc>;
  fetchFeatures(ids: string[], token: string): Promise<TrackedFeatureRow[]>;
  now?(): number;
  timeoutMs?: number;
}

export const TRACK_TIMEOUT_MS = 15 * 60 * 1000;
export const JOB_MATCH_MARGIN_MS = 60 * 1000;

const FAILED_JOB_STATUSES = new Set(["failed", "quarantined"]);

export function isTerminalTrackedState(state: TrackedState): boolean {
  return state === "ready" || state === "failed" || state === "timeout";
}

function basename(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

export function jobIngestFilename(job: IngestionJobInfo): string {
  const orig = job.metadata?.original_ingest_path;
  if (typeof orig === "string" && orig.trim()) return basename(orig);
  return basename(job.source_path || "");
}

function jobCreatedMs(job: IngestionJobInfo): number | null {
  const raw = job.started_at;
  if (!raw) return null;
  const ms = Date.parse(raw);
  return Number.isNaN(ms) ? null : ms;
}

export function selectJobForItem(
  item: TrackedUpload,
  jobs: IngestionJobInfo[],
  claimedJobIds: ReadonlySet<string> = new Set(),
): IngestionJobInfo | undefined {
  const minMs = item.uploadStartedAt - JOB_MATCH_MARGIN_MS;
  return jobs
    .filter((j) => {
      if (claimedJobIds.has(j.id)) return false;
      if (jobIngestFilename(j) !== item.filename) return false;
      const ms = jobCreatedMs(j);
      return ms !== null && ms >= minMs;
    })
    .sort((a, b) => (jobCreatedMs(b) ?? 0) - (jobCreatedMs(a) ?? 0))[0];
}

export async function pollTrackedItem(
  item: TrackedUpload,
  jobs: IngestionJobInfo[],
  claimedJobIds: ReadonlySet<string>,
  token: string,
  deps: TrackerPollDeps,
): Promise<TrackedUpload> {
  if (isTerminalTrackedState(item.state)) return item;
  const now = deps.now ? deps.now() : Date.now();
  if (now - item.createdAt > (deps.timeoutMs ?? TRACK_TIMEOUT_MS)) {
    return {
      ...item,
      state: "timeout",
      detail: "timed out after 15 min waiting for ingestion",
    };
  }

  const job = item.jobId
    ? jobs.find((j) => j.id === item.jobId)
    : selectJobForItem(item, jobs, claimedJobIds);

  if (!job && !item.documentId) return item;

  const documentId = job?.document_id ?? item.documentId;
  if (job && FAILED_JOB_STATUSES.has(job.status)) {
    return {
      ...item,
      jobId: job.id,
      documentId: documentId ?? undefined,
      state: "failed",
      detail: job.error_message || job.error_code || `ingestion job ${job.status}`,
    };
  }

  if (documentId) {
    const [doc, rows] = await Promise.all([
      deps.fetchDocument(documentId, token),
      deps.fetchFeatures([documentId], token),
    ]);
    const failedRow = rows.find((r) => r.status === "failed");
    const busy = rows.some((r) => r.status === "pending" || r.status === "running");
    if (failedRow || doc.status === "failed" || doc.status === "quarantined") {
      return {
        ...item,
        jobId: job?.id ?? item.jobId,
        documentId,
        state: "failed",
        detail: failedRow
          ? failedRow.last_error ?? `${failedRow.feature} failed`
          : `document ${doc.status}`,
      };
    }
    if (doc.status === "active" && rows.length > 0 && !busy) {
      return { ...item, jobId: job?.id ?? item.jobId, documentId, state: "ready" };
    }
    return {
      ...item,
      jobId: job?.id ?? item.jobId,
      documentId,
      state: job?.status === "queued" ? "queued" : "processing",
    };
  }

  return {
    ...item,
    jobId: job?.id ?? item.jobId,
    state: job?.status === "queued" ? "queued" : "processing",
  };
}
