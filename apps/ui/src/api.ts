import { currentToken } from "./session";
export interface HealthStatus {
  status: string;
  service: string;
  version: string;
  environment: string;
}

/**
 * Fetch backend health. Uses a relative path so the Vite dev proxy (or same-origin deploy)
 * routes it to the FastAPI backend.
 */
export async function fetchHealth(signal?: AbortSignal): Promise<HealthStatus> {
  const response = await fetch("/health", { signal });
  if (!response.ok) {
    throw new Error(`Health request failed: ${response.status}`);
  }
  return (await response.json()) as HealthStatus;
}


export interface DokDocument {
  id: string;
  original_filename: string;
  detected_mime: string | null;
  title: string | null;
  // Who owns the title (#537): 'auto' (metadata may re-derive) or 'manual' (user-renamed).
  title_source?: "auto" | "manual";
  status: string;
  created_at: string;
  ingested_at?: string | null;
  document_date?: string | null;
  location?: string | null;
  document_date_source?: string;
  location_source?: string;
  auto_document_date?: string | null;
  auto_location?: string | null;
  summary?: string | null;
  unidentifiable?: boolean | null;
  duplicate_of?: string | null;
  metadata: Record<string, unknown>;
}

/** Same-origin URL for the raw document file; the dev proxy injects the auth token. */
export function documentFileUrl(
  id: string,
  opts?: { variant?: "original" | "normalized"; disposition?: "inline" | "attachment" },
): string {
  const params = new URLSearchParams();
  if (opts?.variant) params.set("variant", opts.variant);
  if (opts?.disposition) params.set("disposition", opts.disposition);
  const qs = params.toString();
  return `/api/v1/documents/${encodeURIComponent(id)}/file${qs ? `?${qs}` : ""}`;
}

/** Same-origin URL for the document's first-page preview (WebP); the dev proxy injects the token.
 * 404 until the thumbnail feature has produced it, so callers should handle image load errors. */
export function documentThumbnailUrl(id: string): string {
  // v=3 cache-busts the 24h private HTTP cache for the 800px card thumbnails backfill (#1311).
  return `/api/v1/documents/${encodeURIComponent(id)}/thumbnail?v=3`;
}

export interface LayoutLine {
  text: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}
export interface LayoutPage {
  page_number: number;
  width_px: number;
  height_px: number;
  dpi: number | null;
  lines: LayoutLine[];
}
export interface DocumentLayout {
  document_id: string;
  pages: LayoutPage[];
}

/** Per-page OCR boxes for the overlay viewer (empty until a doc is OCR'd with box persistence). */
export function fetchDocumentLayout(id: string, signal?: AbortSignal): Promise<DocumentLayout> {
  return getJson<DocumentLayout>(`/api/v1/documents/${encodeURIComponent(id)}/layout`, signal);
}

/** Same-origin URL for a rendered page image (PNG) used under the box overlay. */
export function documentPageImageUrl(id: string, page: number, dpi = 150): string {
  return `/api/v1/documents/${encodeURIComponent(id)}/page/${page}/image?dpi=${dpi}`;
}

/** Compact per-document processing rollup for the Documents list chip tooltip (list response only).
 * All fields are best-effort: absent/empty values are omitted from the rendered tooltip line. */
export interface ProcessingSummary {
  extraction_method: string;
  ocr_outcome: "done" | "not_needed" | "failed";
  page_count: number | null;
  normalized_from_mime: string;
  status: string;
  features_done: number;
  features_failed: number;
}

export interface DocumentPage {
  items: DokDocument[];
  total: number;
  next_cursor: string | null;
  // Per-document processing summaries keyed by document id (sidecar map; list response only).
  // Old/absent docs are simply missing from the map - callers must tolerate `undefined`.
  processing?: Record<string, ProcessingSummary>;
  stats?: Record<
    string,
    { entity_count: number; chunk_count: number; category: string | null }
  >;
  // Per-document tags for the list/cards chips (#549); sidecar map, only on the list response.
  tags?: Record<string, { id: string; name: string; color: string }[]>;
  /** Document ids favorited by the current user principal (sidecar on list response, #1317). */
  favorites?: string[];
}

export type DocumentSort = "acquired" | "created" | "title" | "category";
export type SortDir = "asc" | "desc";
export type TokenMatch = "all" | "any";

/** The filter fields shared by the documents list and the "select all matching" id endpoint. */
export interface DocumentFilters {
  query?: string;
  category?: string;
  categories?: string[];
  status?: string;
  statuses?: string[];
  needsAttention?: boolean;
  unidentifiable?: boolean;
  title?: string;
  tokens?: string[];
  tokenMatch?: TokenMatch;
  /** Tag ids to filter by (rename-safe); combined per tagMatch (default all). */
  tags?: string[];
  tagMatch?: TokenMatch;
}

export interface DocumentQuery extends DocumentFilters {
  cursor?: string;
  limit?: number;
  sort?: DocumentSort;
  dir?: SortDir;
}

/** Build the shared filter query params used by BOTH the list and the id-selection endpoints, so a
 * "select all matching" snapshot is taken against the exact same filter the visible list shows. */
function documentFilterParams(opts: DocumentFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (opts.query?.trim()) params.set("q", opts.query.trim());
  if (opts.category) params.set("category", opts.category);
  (opts.categories ?? []).forEach((category) => params.append("category", category));
  if (opts.status) params.set("status", opts.status);
  (opts.statuses ?? []).forEach((status) => params.append("status", status));
  if (opts.needsAttention) params.set("needs_attention", "true");
  if (opts.unidentifiable) params.set("unidentifiable", "true");
  if (opts.title?.trim()) params.set("title", opts.title.trim());
  if (opts.tokenMatch) params.set("token_match", opts.tokenMatch);
  (opts.tokens ?? []).forEach((t) => params.append("token", t));
  if (opts.tagMatch) params.set("tag_match", opts.tagMatch);
  (opts.tags ?? []).forEach((t) => params.append("tag", t));
  return params;
}

export async function fetchDocuments(
  opts?: DocumentQuery,
  signal?: AbortSignal,
): Promise<DocumentPage> {
  const params = documentFilterParams(opts ?? {});
  if (opts?.cursor) params.set("cursor", opts.cursor);
  if (opts?.limit) params.set("limit", String(opts.limit));
  if (opts?.sort) params.set("sort", opts.sort);
  if (opts?.dir) params.set("dir", opts.dir);
  const qs = params.toString();
  const response = await fetch(`/api/v1/documents${qs ? `?${qs}` : ""}`, { signal });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as DocumentPage;
}

/** All document ids matching the filters, for "select all matching" cross-page bulk actions. Capped
 * server-side (10,000): when more match, `ids` holds the first cap and `truncated` is true. Takes the
 * SAME filter shape as `fetchDocuments` so the snapshot matches the visible list exactly. */
export interface DocumentIdSelection {
  ids: string[];
  total: number;
  truncated: boolean;
}

export async function fetchDocumentIds(
  opts?: DocumentFilters,
  signal?: AbortSignal,
): Promise<DocumentIdSelection> {
  const params = documentFilterParams(opts ?? {});
  const qs = params.toString();
  const response = await fetch(`/api/v1/documents/ids${qs ? `?${qs}` : ""}`, { signal });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as DocumentIdSelection;
}

export interface CategorySummary {
  name: string;
  document_count: number;
}

export function fetchCategories(signal?: AbortSignal): Promise<CategorySummary[]> {
  return getJson<CategorySummary[]>("/api/v1/categories", signal);
}

/** One unordered category pair and the number of documents that belong to both.
 * `(a_id, b_id)` is an opaque unordered pair — `a` is not necessarily first alphabetically.
 * The backend returns rows ordered by count desc. */
export interface CategoryCoOccurrence {
  a_id: string;
  a_name: string;
  b_id: string;
  b_name: string;
  count: number;
}

export function fetchCategoryCoOccurrence(
  signal?: AbortSignal,
): Promise<CategoryCoOccurrence[]> {
  return getJson<CategoryCoOccurrence[]>("/api/v1/categories/co-occurrence", signal);
}

export type ActivitySeverity = "info" | "warning" | "error";

export interface AuditEvent {
  id: string;
  event_type: string;
  actor: string;
  document_id: string | null;
  job_id: string | null;
  timestamp: string;
  metadata: Record<string, unknown>;
  // Enhanced activity log (M8). Older rows may omit these; treat as optional.
  severity?: ActivitySeverity;
  phase?: string;
  description?: string;
  actor_kind?: string;
  record_kind?: string | null;
  record_id?: string | null;
  doc_filename?: string | null;
  doc_title?: string | null;
}

export async function fetchActivity(
  opts: {
    documentId?: string;
    actor?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  } = {},
): Promise<AuditEvent[]> {
  const params = new URLSearchParams();
  if (opts.documentId) params.set("document_id", opts.documentId);
  if (opts.actor) params.set("actor", opts.actor);
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.offset) params.set("offset", String(opts.offset));
  const query = params.toString();
  const response = await fetch(`/api/v1/audit${query ? `?${query}` : ""}`, { signal: opts.signal });
  if (!response.ok) {
    throw new Error(`Activity request failed: ${response.status}`);
  }
  return (await response.json()) as AuditEvent[];
}

export interface SearchHit {
  document_id: string;
  chunk_id: string;
  original_filename: string | null;
  title: string | null;
  page_start: number | null;
  page_end: number | null;
  snippet: string;
  score: number;
}

export async function search(
  query: string,
  signal?: AbortSignal,
  options?: { record?: boolean; incognito?: boolean },
): Promise<SearchHit[]> {
  const params = new URLSearchParams({ q: query });
  if (options?.record !== undefined) params.set("record", String(options.record));
  if (options?.incognito !== undefined) params.set("incognito", String(options.incognito));
  const response = await fetch(`/api/v1/search?${params.toString()}`, { signal });
  if (!response.ok) {
    throw new Error(`Search request failed: ${response.status}`);
  }
  return (await response.json()) as SearchHit[];
}

export interface EntitySummary {
  entity_type: string;
  normalized_value: string;
  document_count: number;
  occurrences: number;
}

export async function fetchEntities(
  type?: string,
  signal?: AbortSignal,
  limit?: number,
): Promise<EntitySummary[]> {
  const params = new URLSearchParams();
  if (type) params.set("type", type);
  if (limit !== undefined) params.set("limit", String(limit));
  const qs = params.toString();
  const response = await fetch(`/api/v1/entities${qs ? `?${qs}` : ""}`, { signal });
  if (!response.ok) {
    throw new Error(`Entities request failed: ${response.status}`);
  }
  return (await response.json()) as EntitySummary[];
}

export async function fetchEntityDocuments(
  type: string,
  value: string,
  signal?: AbortSignal,
): Promise<DokDocument[]> {
  const url = `/api/v1/entities/documents?type=${encodeURIComponent(type)}&value=${encodeURIComponent(value)}`;
  const response = await fetch(url, { signal });
  if (!response.ok) {
    throw new Error(`Entity documents request failed: ${response.status}`);
  }
  return (await response.json()) as DokDocument[];
}

/**
 * Documents containing a KG node, resolved through its mentions (by node id, not value) so a
 * merged/folded entity still returns the documents that mentioned its aliases (#kg-docs fix).
 */
export async function fetchKgEntityDocuments(
  entityId: string,
  signal?: AbortSignal,
  opts?: { limit?: number; offset?: number },
): Promise<{ items: DokDocument[]; total: number }> {
  const params = new URLSearchParams();
  if (opts?.limit !== undefined) params.set("limit", String(opts.limit));
  if (opts?.offset !== undefined) params.set("offset", String(opts.offset));
  const qs = params.toString();
  const response = await fetch(
    `/api/v1/entities/${encodeURIComponent(entityId)}/documents${qs ? `?${qs}` : ""}`,
    { signal },
  );
  if (!response.ok) {
    throw new Error(`KG entity documents request failed: ${response.status}`);
  }
  return (await response.json()) as { items: DokDocument[]; total: number };
}

/** Typed HTTP error carrying status and parsed backend `detail` (and egress violations on 422). */
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail?: unknown,
    public code?: string,
    public violations?: unknown[],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** Map an HTTP status (plus optional backend message) to a user-facing error. Only 401 is session expiry. */
export function friendlyHttpError(status: number, detailMessage?: string): ApiError {
  if (status === 401) {
    return new ApiError(
      status,
      "Your session expired or is invalid - reload the page to sign in again.",
    );
  }
  if (status === 403) {
    return new ApiError(
      status,
      detailMessage || "You don't have permission for this action (requires higher role).",
    );
  }
  if (detailMessage) {
    return new ApiError(status, detailMessage);
  }
  if (status >= 500) {
    return new ApiError(status, "The server had a problem - please try again in a moment.");
  }
  return new ApiError(status, `Request failed (${status}).`);
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as T;
}

export interface DocEntity {
  entity_type: string;
  normalized_value: string | null;
  frequency: number;
}

export interface Stats {
  documents: number;
  jobs: Record<string, number>;
  entities: number;
  pending_ingest: number;
  documents_pending_features: number;
  documents_processing_features: number;
  /** Documents with documents.status = 'failed' / 'duplicate' (#920); absent on older backends. */
  documents_failed?: number;
  documents_duplicate?: number;
  /** Per-stage queue depths (extract, entities, relations, ...) for the advanced overview. */
  stage_queues?: StageQueue[];
}

export interface StageQueue {
  feature: string;
  /** Pending AND claimable now (prerequisites done). */
  queued: number;
  running: number;
  failed: number;
  /** Pending but waiting on an upstream stage - not in this queue yet. */
  blocked: number;
}

export function fetchDocument(id: string, signal?: AbortSignal): Promise<DokDocument> {
  return getJson<DokDocument>(`/api/v1/documents/${encodeURIComponent(id)}`, signal);
}

export async function fetchDocumentContent(id: string, signal?: AbortSignal): Promise<string> {
  const data = await getJson<{ document_id: string; content: string }>(
    `/api/v1/documents/${encodeURIComponent(id)}/content`,
    signal,
  );
  return data.content;
}

export function fetchDocumentEntities(id: string, signal?: AbortSignal): Promise<DocEntity[]> {
  return getJson<DocEntity[]>(`/api/v1/documents/${encodeURIComponent(id)}/entities`, signal);
}

/** Per-feature-run telemetry (duration + LLM token spend). Empty/zero for rows written before
 * metrics existed or for features that do not call an LLM (e.g. thumbnail/extract). */
export interface FeatureMetrics {
  duration_ms: number;
  prompt_tokens: number;
  answer_tokens: number;
  total_tokens: number;
  model: string;
  estimated: boolean;
}

export interface DocumentFeature {
  document_id: string;
  feature: string;
  status: string;
  feature_version: number;
  attempts: number;
  max_attempts: number;
  last_error?: string | null;
  // Per-run telemetry; absent on responses predating the metrics column (read defensively).
  metrics?: FeatureMetrics;
}

export function fetchDocumentFeatures(id: string, signal?: AbortSignal): Promise<DocumentFeature[]> {
  return getJson<DocumentFeature[]>(`/api/v1/documents/${encodeURIComponent(id)}/features`, signal);
}

export interface DocEntitySummary {
  total: number;
  by_type: { entity_type: string; count: number }[];
  top: DocEntity[];
}

/** One processing step in the per-document detail telemetry: a feature run with its outcome, timing
 * and (for LLM steps) token spend. Timestamps/durations/tokens/model are null/0 for rows processed
 * before metrics existed or for non-LLM features - the UI must render nothing for those. */
export interface ProcessingStep {
  feature: string;
  label: string;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  duration_ms: number | null;
  prompt_tokens: number | null;
  answer_tokens: number | null;
  total_tokens: number | null;
  model: string | null;
  estimated: boolean;
  attempts: number;
  last_error: string | null;
}

/** Per-document processing telemetry for the detail card: timestamps, extraction outcome, and a
 * per-step breakdown. Backward compatible: documents with no telemetry yield nulls/zeros and must
 * render exactly as before this feature shipped. */
export interface ProcessingTelemetry {
  received_at: string | null;
  activated_at: string | null;
  extraction_method: string;
  page_count: number | null;
  ocr_outcome: "done" | "not_needed" | "failed";
  ocr_confidence: number | null;
  normalized_from_mime: string;
  language: string;
  steps: ProcessingStep[];
  total_duration_ms: number;
  total_tokens: number;
}

/** A structured line item extracted from a document (the lazy Records tab). Mirrors the Python
 * `ExtractedRecord`. `confidence` is NULLABLE: null = UNSCORED (no model has scored this row), which
 * is the honest default today - the UI must show NO confidence chip for those rows (a 1.0 default
 * would dishonestly read as "100% confident"). `amount_minor` is integer minor units (cents). */
export interface ExtractedRecord {
  id: string;
  tenant_id: string;
  document_id: string;
  record_type: string;
  source_page: number | null;
  raw_text: string;
  occurred_on: string | null;
  amount_minor: number | null;
  currency: string | null;
  direction: "debit" | "credit" | null;
  merchant_raw: string | null;
  merchant_normalized: string | null;
  description: string | null;
  account_label: string | null;
  confidence: number | null;
}

/** A per-currency money rollup for one document's structured records. Money is NEVER summed across
 * currencies. Rows with a null direction count toward `count` but neither total. */
export interface RecordCurrencyRollup {
  currency: string | null;
  debit_minor: number; // spend
  credit_minor: number; // refunds / payments
  count: number;
}

/** A top merchant for one document, ranked by occurrence count. `total_minor` is a per-currency hint. */
export interface MerchantRollup {
  merchant: string;
  count: number;
  total_minor: number;
  currency: string | null;
}

export interface RecordTypeCount {
  record_type: string;
  count: number;
}

/** Extraction-confidence distribution. Only rows with a non-null confidence are bucketed; null
 * (never scored) rows are counted as `unscored`. Today nothing scores, so summaries are honestly
 * almost entirely `unscored`. */
export interface ConfidenceBuckets {
  high: number; // confidence >= CONFIDENCE_HIGH
  medium: number; // CONFIDENCE_MEDIUM <= confidence < CONFIDENCE_HIGH
  low: number; // confidence < CONFIDENCE_MEDIUM
  unscored: number; // confidence IS null
}

/** Compact structured-records rollup eager on the document detail card; the full row list is fetched
 * on demand via `fetchDocumentRecords`. All money rollups are per-currency - never summed across. */
export interface DocumentRecordSummary {
  total: number;
  by_currency: RecordCurrencyRollup[];
  by_type: RecordTypeCount[];
  date_from: string | null;
  date_to: string | null;
  top_merchants: MerchantRollup[];
  confidence: ConfidenceBuckets;
  // == confidence.low; surfaced flat for the trust strip (rows scored below CONFIDENCE_MEDIUM).
  low_confidence_count: number;
}

/** A page of a document's structured records (the lazy Records tab). Offset-paginated;
 * `next_offset` is null on the last page. */
export interface DocumentRecordPage {
  items: ExtractedRecord[];
  total: number;
  next_offset: number | null;
}

// Confidence-bucket thresholds, mirrored from contracts/doktok_contracts/schemas.py so the UI buckets
// rows the same way the backend summary does. high >= HIGH; MEDIUM <= medium < HIGH; low < MEDIUM.
export const CONFIDENCE_HIGH = 0.8;
export const CONFIDENCE_MEDIUM = 0.5;

export type ConfidenceLevel = "high" | "medium" | "low";

/** Bucket a record's confidence by the shared thresholds. Returns null for an UNSCORED (null) row so
 * the UI renders NO chip - the score is genuinely absent, not "low". The raw decimal must never be
 * presented as the headline claim; lead with the bucket word, keep the number for a tooltip only. */
export function confidenceLevel(confidence: number | null): ConfidenceLevel | null {
  if (confidence == null) return null;
  if (confidence >= CONFIDENCE_HIGH) return "high";
  if (confidence >= CONFIDENCE_MEDIUM) return "medium";
  return "low";
}

export interface DocumentDetailData {
  document: DokDocument;
  // Optional for resilience: a backend that has not been upgraded omits it, and the card degrades.
  processing?: ProcessingTelemetry;
  features: DocumentFeature[];
  categories: DokCategory[];
  entities: DocEntitySummary;
  content: { length: number; excerpt: string };
  recent_activity: AuditEvent[];
  // Structured-records rollup (additive; optional so a pre-records payload degrades to "no Records
  // tab" rather than a crash). Default-empty for record-less documents.
  records?: DocumentRecordSummary;
  // Index + extraction facts (#732); optional for pre-upgrade backends.
  chunk_count?: number;
  extraction?: { method: string; ocr_confidence: number | null };
  // The document's manual tags (#546); empty when untagged.
  tags?: { id: string; name: string; color: string }[];
}

/** Format a millisecond duration compactly: <1s -> "NNNms", <60s -> "N.Ns", >=60s -> "Nm Ns".
 * Returns null for absent/non-positive values so callers render nothing (no "0s"/"NaN"). */
export function formatDuration(ms: number | null | undefined): string | null {
  if (ms == null || !Number.isFinite(ms) || ms <= 0) return null;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds - mins * 60);
  return `${mins}m ${rem}s`;
}

/** Format a token count compactly: <1000 -> "NNN tok", >=1000 -> "N.Nk tok".
 * Returns null for absent/non-positive values so callers render nothing. */
export function formatTokens(tokens: number | null | undefined): string | null {
  if (tokens == null || !Number.isFinite(tokens) || tokens <= 0) return null;
  if (tokens < 1000) return `${Math.round(tokens)} tok`;
  return `${(tokens / 1000).toFixed(1)}k tok`;
}

/** Build the concise list-tooltip rollup line from a per-document processing summary, omitting any
 * absent/empty field. Returns null when nothing meaningful is known (caller appends nothing). */
export function processingRollup(summary: ProcessingSummary | undefined): string | null {
  if (!summary) return null;
  const parts: string[] = [];
  if (summary.ocr_outcome) parts.push(`OCR: ${summary.ocr_outcome}`);
  if (summary.page_count != null && summary.page_count > 0) {
    parts.push(`${summary.page_count} page${summary.page_count === 1 ? "" : "s"}`);
  }
  if (summary.normalized_from_mime) {
    parts.push(`from ${mimeExtension(summary.normalized_from_mime)}`);
  }
  // Always show the done/failed tally - it is the at-a-glance health signal (0/0 is meaningful).
  if (summary.features_done > 0 || summary.features_failed > 0) {
    parts.push(`${summary.features_done} done / ${summary.features_failed} failed`);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** Short, human extension for a MIME type used in the rollup ("application/...docx" -> ".docx"). */
function mimeExtension(mime: string): string {
  const known: Record<string, string> = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
  };
  if (known[mime]) return known[mime];
  const slash = mime.lastIndexOf("/");
  return slash >= 0 ? `.${mime.slice(slash + 1)}` : mime;
}

/** One-round-trip aggregate for the document detail card (full text/entities fetched lazily). */
export function fetchDocumentDetail(
  id: string,
  signal?: AbortSignal,
): Promise<DocumentDetailData> {
  return getJson<DocumentDetailData>(`/api/v1/documents/${encodeURIComponent(id)}/detail`, signal);
}

/** A page of a document's structured records (the lazy Records tab), offset-paginated. */
export function fetchDocumentRecords(
  id: string,
  opts: { limit: number; offset: number },
  signal?: AbortSignal,
): Promise<DocumentRecordPage> {
  const params = new URLSearchParams();
  params.set("limit", String(opts.limit));
  params.set("offset", String(opts.offset));
  return getJson<DocumentRecordPage>(
    `/api/v1/documents/${encodeURIComponent(id)}/records?${params.toString()}`,
    signal,
  );
}

/** Feature rows for the list badges, grouped by document_id. Scope to the documents on screen via
 * `documentIds` - the tenant-wide ledger is row-capped and would drop the newest docs' badges. */
export function fetchFeatures(
  documentIds?: string[],
  signal?: AbortSignal,
): Promise<DocumentFeature[]> {
  if (documentIds && documentIds.length === 0) return Promise.resolve([]);
  const qs = documentIds ? `?document_ids=${encodeURIComponent(documentIds.join(","))}` : "";
  return getJson<DocumentFeature[]>(`/api/v1/features${qs}`, signal);
}

export interface AiPurposeSettings {
  provider: string;
  model: string;
  num_ctx: number;
  reasoning: string;
  // Per-purpose Ollama server URL override (M13). null/"" = inherit the default. Only used for
  // ollama providers.
  ollama_base_url?: string | null;
}

export interface AiEmbeddingSettings {
  // Ollama server URL override for embeddings (M13). null/"" = inherit the default.
  ollama_base_url?: string | null;
}

export type AiPurpose = "pipeline" | "rag" | "quick" | "embedding" | "ner" | "keg" | "rerank";

// Why a purpose is unusable under the active egress policy (no-egress gate, ADR-0006/0008).
// "openai_selected"/"remote_ollama_url" are POLICY blocks (red, fix = flip the host env switch);
// "openai_key_missing" is NOT a policy block — it is a missing-credential state (yellow, fix = add
// a key in the OpenAI section). The two are never conflated. null = no problem.
export type EgressBlockedReason =
  | "openai_selected"
  | "remote_ollama_url"
  | "openai_key_missing";

// Resolved, per-purpose egress descriptor computed by the backend against the EFFECTIVE url (so the
// UI never reimplements loopback detection in JS). `usable` is false only for a real block.
export interface PurposeEgressStatus {
  requires_egress: boolean;
  usable: boolean;
  blocked_reason: EgressBlockedReason | null;
}

export interface AiSettings {
  pipeline: AiPurposeSettings;
  rag: AiPurposeSettings;
  ner: AiPurposeSettings;
  quick: AiPurposeSettings;
  keg: AiPurposeSettings;
  rerank: AiPurposeSettings;
  embedding: AiEmbeddingSettings;
  openai_api_key_set?: boolean;
  // Read-only: the embedding model + context that indexes the corpus (not user-selectable).
  embedding_model?: string;
  embedding_num_ctx?: number;
  // The effective default Ollama URL, shown as the placeholder + reset target (M13).
  ollama_base_url_default?: string;
  // True when a remote provider is active and content actually egresses to OpenAI (APP-11).
  egress_active?: boolean;
  // The effective no-egress posture (DOKTOK_NO_EGRESS, ADR-0006/0008), now user-configurable from
  // the UI. Optional so a pre-upgrade backend (which omits it) degrades to "no gate shown" rather
  // than a wrong posture.
  no_egress?: boolean;
  // True when an operator hard-locked the posture on the host (DOKTOK_NO_EGRESS_LOCK): the UI must
  // then DISABLE the toggle. Optional for pre-upgrade backends.
  no_egress_locked?: boolean;
  // Per-purpose resolved egress state from the backend. Optional for the same reason.
  purpose_status?: Record<AiPurpose, PurposeEgressStatus>;
  // Read-only (#696): the "original system values" (schema defaults + env-requested providers) -
  // what the Model stack defaults card shows. Optional for pre-upgrade backends.
  defaults?: AiSettings;
  // The tenant's DEFAULT layer (#721): console-global saved over env, WITHOUT the tenant's own
  // override - the per-purpose "Use default" target + the Save-diff baseline.
  tenant_defaults?: AiSettings;
  // The tenant's own override layer (epic #708); null when nothing is overridden.
  override?: TenantAiSettings | null;
  // True when the tenant has its OWN OpenAI key (#719); the key itself is never returned.
  tenant_openai_api_key_set?: boolean;
}

/** A tenant's PARTIAL model-stack override (epic #708): purposes set here win over the
 * console/env layers; null = inherit. no_egress is tri-state (null = inherit). */
export interface TenantAiSettings {
  pipeline?: AiPurposeSettings | null;
  ner?: AiPurposeSettings | null;
  keg?: AiPurposeSettings | null;
  quick?: AiPurposeSettings | null;
  rerank?: AiPurposeSettings | null;
  rag?: AiPurposeSettings | null;
  no_egress?: boolean | null;
}

/** Write body for the tenant override (#719): adds the tenant's OpenAI key, WRITE-ONLY
 * (undefined = unchanged, "" = clear → inherit, value = set; never returned). */
export interface TenantAiSettingsUpdate extends TenantAiSettings {
  openai_api_key?: string | null;
}

/** Body for PUT /settings/ai. Each field is optional: omit to leave it unchanged. `no_egress` sets
 * the posture (true/false); omit to leave it as-is. `openai_api_key`: omit/null = unchanged, "" =
 * clear, value = set. */
export type AiSettingsUpdate = Partial<AiSettings> & {
  openai_api_key?: string | null;
  no_egress?: boolean;
};

export interface ModelOption {
  provider: string;
  model: string;
  label: string;
  contexts: number[];
  supports_reasoning: boolean;
  // True for options that send content off this host (e.g. OpenAI). Disabled in the picker when
  // the no-egress policy is on. Optional so a pre-upgrade catalog degrades to "not gated".
  requires_egress?: boolean;
}

export interface ModelCatalog {
  pipeline: ModelOption[];
  rag: ModelOption[];
  ner: ModelOption[];
  keg: ModelOption[];
  quick?: ModelOption[];
  rerank: ModelOption[];
  reasoning_levels: string[];
  // The active no-egress policy, mirrored on the catalog so the picker can grey out forbidden
  // options without a second round-trip. Optional for pre-upgrade backends.
  no_egress?: boolean;
}

export function fetchAiSettings(signal?: AbortSignal): Promise<AiSettings> {
  return getJson<AiSettings>("/api/v1/settings/ai", signal);
}

/** Write the caller's tenant model-stack override (epic #708): per-purpose partial; validated
 * against the tenant's resulting egress posture (422 egress_not_permitted / no_egress_locked). */
export function putTenantAiOverride(body: TenantAiSettingsUpdate): Promise<AiSettings> {
  return sendJson<AiSettings>("/api/v1/settings/ai/override", "PUT", body);
}

/** Reset the tenant to the console/env default layers (epic #708). */
export function deleteTenantAiOverride(): Promise<AiSettings> {
  return sendJson<AiSettings>("/api/v1/settings/ai/override", "DELETE");
}

export function fetchModelCatalog(signal?: AbortSignal): Promise<ModelCatalog> {
  return getJson<ModelCatalog>("/api/v1/settings/ai/catalog", signal);
}

export interface OllamaTestResult {
  ok: boolean;
  detail: string;
  url: string;
  model: string;
  // installed? null when no model was checked or the server was unreachable.
  model_present: boolean | null;
}

/** Probe an Ollama server (the override, or the default if url is null/"") before saving (M13).
 * When `model` is given, the result also reports whether that model is installed (no model load). */
export async function testOllamaUrl(
  url: string | null,
  model?: string,
): Promise<OllamaTestResult> {
  const response = await fetch("/api/v1/settings/ai/test-ollama", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, model: model ?? "" }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as OllamaTestResult;
}

export interface OllamaWarmupResult {
  ok: boolean;
  detail: string;
  url: string;
  model: string;
}

/** Preload a model into an Ollama server so the first real request is not cold (M13 follow-up).
 * Unlike testOllamaUrl this deliberately loads the model and can take a while on a large model. */
export async function warmupOllama(url: string | null, model: string): Promise<OllamaWarmupResult> {
  const response = await fetch("/api/v1/settings/ai/warmup-ollama", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url, model }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as OllamaWarmupResult;
}

export interface OpenAiTestResult {
  ok: boolean;
  detail: string;
}

/** Validate an OpenAI key (the typed one, or the stored one if null/"") before saving (M13). */
export async function testOpenAiKey(apiKey: string | null): Promise<OpenAiTestResult> {
  const response = await fetch("/api/v1/settings/ai/test-openai", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: apiKey }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as OpenAiTestResult;
}

export interface IngestUploadResult {
  accepted: string[];
  rejected: string[];
}

export interface UploadBatchResult extends IngestUploadResult {
  aborted?: boolean;
}

export interface UploadProgress {
  loadedBytes: number;
  totalBytes: number;
  percent: number;
  processedFiles: number;
  acceptedCount: number;
  totalFiles: number;
  currentChunk: number;
  totalChunks: number;
  bytesPerSecond: number;
}

export interface UploadDocumentsOptions {
  signal?: AbortSignal;
  onProgress?: (progress: UploadProgress) => void;
  chunkMaxFiles?: number;
  chunkMaxBytes?: number;
  maxAttempts?: number;
  retryDelayMs?: number;
  chunkTimeoutMs?: number;
}

export const UPLOAD_CHUNK_MAX_FILES = 8;
export const UPLOAD_CHUNK_MAX_BYTES = 50 * 1024 * 1024;
const UPLOAD_CHUNK_TIMEOUT_MS = 5 * 60 * 1000;

export function chunkUploadFiles(
  files: File[],
  maxFiles: number = UPLOAD_CHUNK_MAX_FILES,
  maxBytes: number = UPLOAD_CHUNK_MAX_BYTES,
): File[][] {
  const filesPerChunk = Math.max(1, Math.floor(maxFiles));
  const bytesPerChunk = Math.max(1, maxBytes);
  const chunks: File[][] = [];
  let current: File[] = [];
  let currentBytes = 0;
  for (const file of files) {
    if (
      current.length > 0 &&
      (current.length >= filesPerChunk || currentBytes + file.size > bytesPerChunk)
    ) {
      chunks.push(current);
      current = [];
      currentBytes = 0;
    }
    current.push(file);
    currentBytes += file.size;
  }
  if (current.length > 0) chunks.push(current);
  return chunks;
}

function xhrUploadError(xhr: XMLHttpRequest): Error {
  try {
    const parsed = JSON.parse(xhr.responseText) as { detail?: unknown } | null;
    if (parsed && typeof parsed.detail === "string" && parsed.detail.trim()) {
      return new Error(parsed.detail);
    }
  } catch {
    // Non-JSON error body: use the status fallback below.
  }
  if (xhr.status === 413) return new Error("exceeds the server upload size limit (413)");
  return friendlyHttpError(xhr.status);
}

function postUploadChunk(
  files: File[],
  opts: { signal?: AbortSignal; onBytes: (loaded: number) => void; timeoutMs: number },
): Promise<IngestUploadResult> {
  return new Promise((resolve, reject) => {
    const abortError = () => {
      const err = new Error("Upload canceled");
      err.name = "AbortError";
      return err;
    };
    if (opts.signal?.aborted) {
      reject(abortError());
      return;
    }
    const xhr = new XMLHttpRequest();
    const onAbort = () => {
      xhr.abort();
    };
    const cleanup = () => {
      opts.signal?.removeEventListener("abort", onAbort);
    };
    xhr.open("POST", "/api/v1/ingestion/upload");
    const token = currentToken();
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.timeout = opts.timeoutMs;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onBytes(e.loaded);
    };
    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as IngestUploadResult);
        } catch {
          reject(new Error("Invalid upload response from server"));
        }
      } else {
        reject(xhrUploadError(xhr));
      }
    };
    xhr.onerror = () => {
      cleanup();
      reject(new Error("network error"));
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(new Error("upload timed out"));
    };
    xhr.onabort = () => {
      cleanup();
      reject(abortError());
    };
    opts.signal?.addEventListener("abort", onAbort, { once: true });
    const form = new FormData();
    for (const f of files) form.append("files", f);
    xhr.send(form);
  });
}

function delayWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  if (ms <= 0 || signal?.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    function done() {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      resolve();
    }
    const timer = setTimeout(done, ms);
    signal?.addEventListener("abort", done, { once: true });
  });
}

/** Upload documents in small sequential XHR chunks (#916): real byte progress, one retry per failed
 * chunk (later chunks continue), per-chunk timeout, and cancellation that keeps completed chunks.
 * Each chunk lands in the tenant ingest folder and is picked up by the normal worker pipeline. */
export async function uploadDocuments(
  files: File[],
  options: UploadDocumentsOptions = {},
): Promise<UploadBatchResult> {
  const totalBytes = files.reduce((sum, f) => sum + f.size, 0);
  const totalFiles = files.length;
  const chunks = chunkUploadFiles(
    files,
    options.chunkMaxFiles ?? UPLOAD_CHUNK_MAX_FILES,
    options.chunkMaxBytes ?? UPLOAD_CHUNK_MAX_BYTES,
  );
  const totalChunks = chunks.length;
  const maxAttempts = Math.max(1, options.maxAttempts ?? 2);
  const retryDelayMs = options.retryDelayMs ?? 600;
  const timeoutMs = options.chunkTimeoutMs ?? UPLOAD_CHUNK_TIMEOUT_MS;
  const startedAt = Date.now();

  const accepted: string[] = [];
  const rejected: string[] = [];
  let completedBytes = 0;
  let processedFiles = 0;

  const emit = (currentLoaded: number, chunkIndex: number) => {
    const loadedBytes = Math.min(totalBytes, completedBytes + currentLoaded);
    const elapsedSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
    options.onProgress?.({
      loadedBytes,
      totalBytes,
      percent: totalBytes > 0 ? Math.min(100, Math.round((loadedBytes / totalBytes) * 100)) : 0,
      processedFiles,
      acceptedCount: accepted.length,
      totalFiles,
      currentChunk: totalChunks > 0 ? Math.min(totalChunks, chunkIndex + 1) : 0,
      totalChunks,
      bytesPerSecond: loadedBytes / elapsedSec,
    });
  };

  emit(0, 0);

  for (let i = 0; i < chunks.length; i++) {
    if (options.signal?.aborted) return { accepted, rejected, aborted: true };
    const chunk = chunks[i];
    const chunkBytes = chunk.reduce((sum, f) => sum + f.size, 0);
    let chunkLoaded = 0;
    let done = false;
    let lastError: Error | null = null;

    for (let attempt = 1; attempt <= maxAttempts && !done; attempt++) {
      if (options.signal?.aborted) return { accepted, rejected, aborted: true };
      if (attempt > 1) {
        await delayWithSignal(retryDelayMs, options.signal);
        if (options.signal?.aborted) return { accepted, rejected, aborted: true };
      }
      try {
        const res = await postUploadChunk(chunk, {
          signal: options.signal,
          timeoutMs,
          onBytes: (loaded) => {
            chunkLoaded = Math.max(chunkLoaded, Math.min(chunkBytes, loaded));
            emit(chunkLoaded, i);
          },
        });
        accepted.push(...(res.accepted ?? []));
        rejected.push(...(res.rejected ?? []));
        done = true;
      } catch (e) {
        if (options.signal?.aborted || (e instanceof Error && e.name === "AbortError")) {
          return { accepted, rejected, aborted: true };
        }
        lastError = e instanceof Error ? e : new Error("upload failed");
      }
    }

    if (!done && lastError) {
      const reason = lastError.message || "upload failed";
      for (const f of chunk) rejected.push(`${f.name} (${reason})`);
    }
    completedBytes += chunkBytes;
    processedFiles += chunk.length;
    emit(0, i);
  }

  return { accepted, rejected };
}

// A single purpose the server refused to save because it would egress under no-egress. `reason` is
// the policy cause ("openai_key_missing" is never a violation — that is a credential state, not a
// policy block). `value` is the offending selection (model id or URL) for the inline message.
export interface EgressViolation {
  purpose: AiPurpose;
  reason: "openai_selected" | "remote_ollama_url";
  value: string;
}

/** Thrown by putAiSettings on HTTP 422 with a structured `egress_not_permitted` detail: the chosen
 * model(s)/URL(s) would send data off-host while no-egress is on. Carries the per-purpose
 * `violations` (for inline field errors) and the human `message` (for the form-level error). This is
 * the server-side lock behind the UI's grey-out gate. */
export class EgressNotPermittedError extends Error {
  readonly violations: EgressViolation[];
  constructor(message: string, violations: EgressViolation[]) {
    super(message);
    this.name = "EgressNotPermittedError";
    this.violations = violations;
  }
}

/** Thrown by putAiSettings on HTTP 422 with a structured `no_egress_locked` detail: the user tried
 * to change a posture an operator hard-locked on the host (DOKTOK_NO_EGRESS_LOCK). Unlike
 * EgressNotPermittedError this carries NO per-purpose violations — just the human `message` for a
 * form-level error. The toggle should already be disabled in that state; this is the defensive lock
 * behind it. */
export class NoEgressLockedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "NoEgressLockedError";
  }
}

/** Persist AI settings. openai_api_key: omit/null = unchanged, "" = clear, value = set. no_egress:
 * omit to leave unchanged, true/false to set the posture.
 * Throws EgressNotPermittedError on a 422 `egress_not_permitted` (per-purpose violations) and
 * NoEgressLockedError on a 422 `no_egress_locked` (host-locked posture) so the caller can surface
 * each distinctly. Both details are structured objects, NOT strings. */
export async function putAiSettings(body: AiSettingsUpdate): Promise<AiSettings> {
  // body already carries pipeline/rag/quick/ner/keg/embedding as AiSettingsUpdate fields.
  const response = await fetch("/api/v1/settings/ai", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (response.status === 422) {
    interface EgressDetailBody {
      detail?: { code?: string; message?: string; violations?: EgressViolation[] };
    }
    let parsed: EgressDetailBody | null = null;
    try {
      parsed = (await response.json()) as EgressDetailBody;
    } catch {
      // Non-JSON 422 — fall through to the generic error below.
    }
    const detail = parsed?.detail;
    if (detail?.code === "egress_not_permitted") {
      throw new EgressNotPermittedError(
        detail.message || "This selection is not permitted while no-egress is on.",
        detail.violations ?? [],
      );
    }
    if (detail?.code === "no_egress_locked") {
      throw new NoEgressLockedError(
        detail.message ||
          "The no-egress posture is enforced by the host and cannot be changed here.",
      );
    }
    throw friendlyHttpError(422);
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as AiSettings;
}

// ---- OCR settings (M7.6): parallel OCR processes; worker live-reloads it ----

export interface OcrSettings {
  ocr_concurrency: number;
  engine?: string; // "" inherits the server default; "paddleocr" | "rapidocr" | "glm-ocr" (M17)
  // Read-only (#696): the system defaults (env DOKTOK_OCR_ENGINE + env DOKTOK_OCR_CONCURRENCY) for the defaults card.
  defaults?: OcrSettings;
}

export const OCR_ENGINES = ["paddleocr", "rapidocr", "glm-ocr"] as const;

export function fetchOcrSettings(signal?: AbortSignal): Promise<OcrSettings> {
  return getJson<OcrSettings>("/api/v1/settings/ocr", signal);
}

export interface OcrRecommendation {
  engine: string;
  concurrency: number;
  reason: string;
}

/** Device-aware OCR suggestion for this host (M17): engine + concurrency + a short why. */
export function fetchOcrRecommendation(signal?: AbortSignal): Promise<OcrRecommendation> {
  return getJson<OcrRecommendation>("/api/v1/settings/ocr/recommendation", signal);
}

export async function putOcrSettings(body: OcrSettings): Promise<OcrSettings> {
  const response = await fetch("/api/v1/settings/ocr", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as OcrSettings;
}

// Disaster Recovery Plan (read-only; #368).
export interface BackupLegStatus {
  state: string; // ok | stale | failed | unknown
  last_run_at: string | null;
  age_seconds: number | null;
  detail: string;
  size: string; // human-readable backup/snapshot size, e.g. "662 MiB"
  file_count: number | null;
  backup_id: string; // restic snapshot id / pgBackRest backup label
}

export interface DrpStatus {
  files: BackupLegStatus;
  pg: BackupLegStatus;
  offsite: BackupLegStatus;
  drill: BackupLegStatus;
  wal_lag_seconds: number | null;
  status_source_available: boolean;
  offsite_files?: BackupLegStatus;
  offsite_db?: BackupLegStatus;
  next_local_at?: string | null;
  next_azure_at?: string | null;
  maintenance?: boolean;
  active_backup?: string | null;
  recovery_kit_ok?: boolean | null;
}

export interface DrpConfig {
  rpo_files_seconds: number;
  rpo_pg_seconds: number;
  rpo_offsite_seconds: number;
  rto_seconds: number;
  deploy_mode?: string;
  repo_location: string;
  azure_container: string;
  immutability_enabled: boolean;
  encryption_keys_configured: boolean;
  azure_credentials_configured: boolean;
  local_schedule_label?: string;
  azure_schedule_label?: string;
  versioning_enabled?: boolean;
}

export interface DrpStatusResponse {
  status: DrpStatus;
  config: DrpConfig;
  read_only: boolean;
}

export function fetchDrpStatus(signal?: AbortSignal): Promise<DrpStatusResponse> {
  return getJson<DrpStatusResponse>("/api/v1/settings/drp", signal);
}

// Backup/DRP hardening epic: append-only backup event log + on-demand recovery drill.
// One row in the tamper-evident backup history log. Numeric fields are nullable for events that
// do not carry them (e.g. a `start`/`prune` row has no item_count/duration); render nothing for
// absent/empty values rather than "0"/"NaN".
export interface BackupEvent {
  ts: string;
  leg: string; // files | pg | offsite | drill | prune
  event: string; // start | success | failure | drill_pass | drill_fail | prune
  ok: boolean;
  size: string; // human-readable, may be ""
  item_count: number | null;
  backup_id: string; // may be ""
  duration_ms: number | null;
  detail: string;
  seq: number | null;
}

export interface DrpHistoryResponse {
  events: BackupEvent[];
  // false on a fresh install where the log has never been written - a neutral empty state, NOT
  // an error.
  source_available: boolean;
  total_returned: number;
  // the server returned the most recent `total_returned`; older rows were rotated out.
  truncated: boolean;
  // false means the append-only log failed its integrity (hash-chain) check - surfaced prominently
  // as a tamper/corruption warning, not a normal state.
  integrity_ok: boolean;
}

export interface DrillTriggerResponse {
  accepted: boolean;
  detail: string;
  last_drill_at: string | null;
}

/** Recent backup events, newest first. `leg` filters to a single backup leg when given. */
export async function fetchDrpHistory(
  limit?: number,
  leg?: string,
  signal?: AbortSignal,
): Promise<DrpHistoryResponse> {
  const params = new URLSearchParams();
  if (limit != null) params.set("limit", String(limit));
  if (leg) params.set("leg", leg);
  const qs = params.toString();
  return getJson<DrpHistoryResponse>(`/api/v1/settings/drp/history${qs ? `?${qs}` : ""}`, signal);
}

/** Thrown by triggerDrill on HTTP 429 (a drill is already pending, or we are in the cooldown
 * window). Carries the server's `detail` so the UI can show "already pending"/cooldown as a
 * warning rather than a generic error. */
export class DrillRejectedError extends Error {
  readonly detail: string;
  constructor(detail: string) {
    super(detail);
    this.name = "DrillRejectedError";
    this.detail = detail;
  }
}

/** Request an on-demand recovery drill. Resolves with the server response on 200; throws
 * DrillRejectedError on 429 (pending/cooldown) so the caller can warn instead of error. */
export async function triggerDrill(scope: "local" | "azure" | "all" = "all"): Promise<DrillTriggerResponse> {
  const response = await fetch("/api/v1/settings/drp/drill", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope }),
  });
  if (response.status === 429) {
    let detail = "A drill is already pending or in its cooldown window.";
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // keep the default message if the 429 body is not JSON
    }
    throw new DrillRejectedError(detail);
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as DrillTriggerResponse;
}

// ---- Portable backup export (M12 #380, Phase 1: download a single encrypted archive) ----
// One encrypted, self-contained archive of the whole system (Postgres + documents) for moving or
// restoring on another device. Built asynchronously, then downloaded with a user-set passphrase.
export interface BackupExportInfo {
  export_id: string;
  status: "building" | "ready" | "failed";
  created_at: string | null;
  // null until the build finishes; humanize with formatBytes for display.
  size_bytes: number | null;
  app_version: string;
  pg_version: string;
  member_count: number;
  error: string;
}

/** Humanize a byte count to a binary unit (e.g. 694157312 -> "662 MiB"). Returns "" for null. */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i += 1;
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[i]}`;
}

/** Thrown by startBackupExport on HTTP 429: a build is already running (or one started <60s ago).
 * The caller should attach to the existing build by polling status instead of treating it as an
 * error. */
export class BackupExportBusyError extends Error {
  constructor() {
    super("A backup is already being built.");
    this.name = "BackupExportBusyError";
  }
}

/** Start building a portable backup archive. Resolves with the initial (status "building") info on
 * 200; throws BackupExportBusyError on 429 so the caller can attach to the in-flight build. */
export async function startBackupExport(): Promise<BackupExportInfo> {
  const response = await fetch("/api/v1/settings/backup/export", { method: "POST" });
  if (response.status === 429) {
    throw new BackupExportBusyError();
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as BackupExportInfo;
}

/** Poll the status of a backup build. Omit `exportId` for the most recent build. */
export function fetchBackupExportStatus(exportId?: string): Promise<BackupExportInfo> {
  const qs = exportId ? `?export_id=${encodeURIComponent(exportId)}` : "";
  return getJson<BackupExportInfo>(`/api/v1/settings/backup/export/status${qs}`);
}

/** Thrown by downloadBackupArchive on HTTP 422: the passphrase is shorter than 8 characters. */
export class BackupPassphraseTooShortError extends Error {
  constructor() {
    super("passphrase must be at least 8 characters");
    this.name = "BackupPassphraseTooShortError";
  }
}

/** Parse the filename from a Content-Disposition header, or "" if absent/unparseable. */
function filenameFromDisposition(header: string | null): string {
  if (!header) return "";
  // RFC 5987 filename*=UTF-8''... takes precedence over a plain filename="...".
  const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(header);
  if (star?.[1]) {
    try {
      return decodeURIComponent(star[1].replace(/^"|"$/g, ""));
    } catch {
      // fall through to the plain form
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain?.[1]?.trim() ?? "";
}

/** Download the encrypted archive: POST the passphrase, read the response blob, and trigger a
 * browser save using the server's Content-Disposition filename (falling back to a timestamped
 * default). The passphrase is sent once over the request body and never stored or logged.
 * Throws BackupPassphraseTooShortError on 422 so the caller can show an inline validation message. */
export async function downloadBackupArchive(exportId: string, passphrase: string): Promise<void> {
  const response = await fetch(
    `/api/v1/settings/backup/export/${encodeURIComponent(exportId)}/download`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ passphrase }),
    },
  );
  if (response.status === 422) {
    throw new BackupPassphraseTooShortError();
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  const blob = await response.blob();
  const filename =
    filenameFromDisposition(response.headers.get("Content-Disposition")) ||
    `doktok-backup-${new Date().toISOString().replace(/[:.]/g, "-")}.tgz.enc`;
  const objectUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

// ---- Portable backup RESTORE (M12 #380, Phase 2b: validate + apply an uploaded archive) ----
// Restore is DESTRUCTIVE: applying replaces ALL current data with the backup's contents. The flow is
// deliberately staged: upload+preview (validate, no mutation) -> review -> explicit confirm -> apply
// (the backend goes into maintenance, 503s mutating requests, may restart) -> poll status.

/** Result of validating an uploaded archive. `ok` gates the whole flow: when false, `errors[]`
 * explains why (wrong passphrase / corrupt / incompatible) and apply must be blocked. When true,
 * `staged_id` identifies the validated archive for the apply step. `compatible=false` blocks apply
 * (version mismatch). `secrets_key_match=false` means DOKTOK_SECRETS_KEY differs from the archive's:
 * the keyed manifest HMAC cannot verify, so `ok=false` and apply is refused by default (explicit
 * break-glass env override required; member SHA-256s are still verified, stored OpenAI key won't
 * decrypt). `warnings[]` are non-blocking notes. */
export interface RestorePreview {
  staged_id: string;
  ok: boolean;
  compatible: boolean;
  app_version: string;
  pg_version: string;
  created_at: string | null;
  member_count: number;
  total_bytes: number;
  secrets_key_match: boolean;
  warnings: string[];
  errors: string[];
}

export interface RestoreResult {
  accepted: boolean;
  restore_id: string;
  detail: string;
}

/** Server-side restore progress. `state` drives the UI; `step`/`detail` are human progress lines.
 * Poll until `done` (success) or `failed` (the system rolled back to its pre-restore state). */
export interface RestoreStatus {
  state: "idle" | "validating" | "applying" | "done" | "failed";
  step: string;
  started_at: string | null;
  finished_at: string | null;
  detail: string;
  restore_id: string;
  kind?: string;
  progress?: number | null;
  steps?: { key: string; label: string; state: string }[];
}

// ---- Scheduled-backup DRP controls & point-in-time recovery (#1348 / #1349) ----

export interface LocalRestorePoint {
  id: string;
  short_id: string;
  files_snapshot_id: string | null;
  created_at: string | null;
  age_seconds: number | null;
  size_bytes: number | null;
  migration_head: string;
  secrets_key_match: boolean;
}

export interface AzureRestorePoint {
  id: string;
  created_at: string | null;
  age_seconds: number | null;
  manifest_blob: string;
  archive_blob: string;
  archive_bytes: number;
  archive_sha256: string;
  migration_head: string;
  secrets_key_match: boolean;
}

export type RestorePoint =
  | (LocalRestorePoint & { source: "local" })
  | (AzureRestorePoint & { source: "azure" });

export interface RestorePointsResponse {
  source_available: boolean;
  updated_at: string | null;
  local: LocalRestorePoint[];
  azure: AzureRestorePoint[];
}

export function fetchRestorePoints(
  source?: "local" | "azure",
  signal?: AbortSignal,
): Promise<RestorePointsResponse> {
  const q = source ? `?source=${source}` : "";
  return getJson<RestorePointsResponse>(`/api/v1/settings/drp/restore-points${q}`, signal);
}

export async function refreshRestorePoints(): Promise<{ accepted: boolean; detail: string }> {
  return sendJson<{ accepted: boolean; detail: string }>(
    "/api/v1/settings/drp/restore-points/refresh",
    "POST",
  );
}

/** Error from a DRP action endpoint carrying the server's human-readable detail (409/422/429/403). */
export class DrpActionError extends Error {
  readonly detail: string;
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "DrpActionError";
    this.detail = message;
    this.status = status;
  }
}

async function postDrpAction<T>(url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string" && payload.detail) detail = payload.detail;
      else if (Array.isArray(payload.detail) && payload.detail.length) detail = "Invalid request (check inputs)";
    } catch {
      // keep fallback message
    }
    throw new DrpActionError(detail, response.status);
  }
  return (await response.json()) as T;
}

export function runDrpBackup(
  leg: "local" | "azure",
): Promise<{ accepted: boolean; leg: string; detail: string; request_id: string }> {
  return postDrpAction("/api/v1/settings/drp/backup", { leg });
}

export type RecoveryScope = "database" | "files" | "both";

export interface RecoveryPreviewResponse {
  ok: boolean;
  preview_token: string;
  source: string;
  point_id: string;
  scope: string;
  point_label: string;
  secrets_key_match: boolean;
  free_disk_bytes: number | null;
  estimated_bytes: number | null;
  warnings: string[];
  steps: string[];
  confirmation: string;
}

export function previewPointRecovery(
  body: { source: "local" | "azure"; point_id: string; scope: RecoveryScope },
  signal?: AbortSignal,
): Promise<RecoveryPreviewResponse> {
  return fetch("/api/v1/settings/drp/recovery/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  }).then(async (response) => {
    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const payload = (await response.json()) as { detail?: unknown };
        if (typeof payload.detail === "string" && payload.detail) detail = payload.detail;
      } catch {
        // keep fallback
      }
      throw new DrpActionError(detail, response.status);
    }
    return (await response.json()) as RecoveryPreviewResponse;
  });
}

export function applyPointRecovery(body: {
  source: "local" | "azure";
  point_id: string;
  scope: RecoveryScope;
  preview_token: string;
  confirm: true;
  confirmation: string;
}): Promise<RestoreResult> {
  return postDrpAction("/api/v1/settings/drp/recovery/apply", body);
}

/** Thrown by previewRestore on HTTP 413: the uploaded archive exceeds the restore size limit. */
export class RestoreFileTooLargeError extends Error {
  constructor() {
    super("This file exceeds the restore size limit.");
    this.name = "RestoreFileTooLargeError";
  }
}

/** Thrown by previewRestore on HTTP 422: the passphrase is missing or shorter than the minimum. */
export class RestorePassphraseError extends Error {
  constructor() {
    super("A passphrase is required to check this backup.");
    this.name = "RestorePassphraseError";
  }
}

/** Thrown by applyRestore on HTTP 409: the staged archive is no longer valid to apply (it was never
 * validated, expired, or another restore is already applying). Carries the server detail. */
export class RestoreConflictError extends Error {
  readonly detail: string;
  constructor(detail: string) {
    super(detail);
    this.name = "RestoreConflictError";
    this.detail = detail;
  }
}

/** Thrown by applyRestore on HTTP 422: the destructive confirmation was missing. */
export class RestoreNotConfirmedError extends Error {
  constructor() {
    super("Restore was not confirmed.");
    this.name = "RestoreNotConfirmedError";
  }
}

/** Upload an archive + passphrase to VALIDATE it without mutating anything. The passphrase is sent
 * once in the multipart body and never stored or logged. Resolves with a RestorePreview on 200
 * (which may itself carry ok=false + errors[] for a wrong passphrase / corrupt / incompatible
 * archive — that is NOT an HTTP error). Throws RestoreFileTooLargeError on 413 and
 * RestorePassphraseError on 422 so the caller can show inline validation. */
export async function previewRestore(file: File, passphrase: string): Promise<RestorePreview> {
  const form = new FormData();
  form.append("file", file);
  form.append("passphrase", passphrase);
  const response = await fetch("/api/v1/settings/backup/restore/preview", {
    method: "POST",
    body: form,
  });
  if (response.status === 413) {
    throw new RestoreFileTooLargeError();
  }
  if (response.status === 422) {
    throw new RestorePassphraseError();
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as RestorePreview;
}

/** Apply a previously validated archive — DESTRUCTIVE: this replaces all current data. `confirm:true`
 * is always sent (the UI gates this behind an explicit user gesture). Resolves with a RestoreResult
 * on 200; throws RestoreNotConfirmedError on 422 and RestoreConflictError on 409 (not validated /
 * already applying) so the caller can message each precisely. */
export async function applyRestore(stagedId: string): Promise<RestoreResult> {
  const response = await fetch(
    `/api/v1/settings/backup/restore/${encodeURIComponent(stagedId)}/apply`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: true }),
    },
  );
  if (response.status === 422) {
    throw new RestoreNotConfirmedError();
  }
  if (response.status === 409) {
    let detail = "This backup is no longer ready to apply, or a restore is already running.";
    try {
      const body = (await response.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // keep the default message if the 409 body is not JSON
    }
    throw new RestoreConflictError(detail);
  }
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as RestoreResult;
}

/** Poll the server-side restore progress. The caller must TOLERATE transient fetch failures here:
 * during an apply the backend may 503 mutating requests and even restart, so a rejected promise is
 * expected and should be retried, not surfaced as a hard error. */
export function fetchRestoreStatus(): Promise<RestoreStatus> {
  return getJson<RestoreStatus>("/api/v1/settings/backup/restore/status");
}

export interface FeatureCatalogEntry {
  name: string;
  version: number;
  label: string;
  description: string;
}

/** The features that can be reprocessed on demand (drives the reprocess dropdown). */
export function fetchFeatureCatalog(signal?: AbortSignal): Promise<FeatureCatalogEntry[]> {
  return getJson<FeatureCatalogEntry[]>("/api/v1/features/catalog", signal);
}

export interface DokCategory {
  id: string;
  name: string;
}

export function fetchDocumentCategories(id: string, signal?: AbortSignal): Promise<DokCategory[]> {
  return getJson<DokCategory[]>(`/api/v1/documents/${encodeURIComponent(id)}/categories`, signal);
}

export async function retryDocumentFeature(id: string, feature: string): Promise<void> {
  const response = await fetch(
    `/api/v1/documents/${encodeURIComponent(id)}/features/${encodeURIComponent(feature)}/retry`,
    { method: "POST" },
  );
  if (!response.ok) {
    throw new Error(`Retry request failed: ${response.status}`);
  }
}

export async function reprocessAllFeature(
  feature: string,
): Promise<{ status: string; count: number }> {
  const response = await fetch(
    `/api/v1/documents/features/${encodeURIComponent(feature)}/reprocess-all`,
    { method: "POST" },
  );
  if (!response.ok) {
    throw new Error(`Reprocess all request failed: ${response.status}`);
  }
  return response.json() as Promise<{ status: string; count: number }>;
}

/** A group of features that are collapsed into a single badge chip in the document list and tiles.
 * badge_members lists the individual feature names that belong to the group. */
export interface FeatureGroup {
  id: string;
  label: string;
  badge_members: string[];
  /** The full set of features reset on a group reprocess - wider than badge_members when
   * re-extraction auto-invalidates downstream features (Entities also rebuilds the graph). Used so
   * a per-document group reprocess chains the same features as the all-documents action. */
  reprocess_set: string[];
}

/** Fetch the feature groups used to collapse badges (e.g. "entities" groups entities+ner). */
export function fetchFeatureGroups(signal?: AbortSignal): Promise<FeatureGroup[]> {
  return getJson<FeatureGroup[]>("/api/v1/features/groups", signal);
}

/** Reprocess all documents for a feature group (e.g. "entities" or "knowledge_graph"). Returns
 * the count of documents queued and the list of feature names that were reset. */
export async function reprocessFeatureGroup(
  groupId: string,
): Promise<{ status: string; count: number; features: string[] }> {
  const response = await fetch(
    `/api/v1/documents/features/group/${encodeURIComponent(groupId)}/reprocess-all`,
    { method: "POST" },
  );
  if (!response.ok) {
    throw new Error(`Reprocess group failed: ${response.status}`);
  }
  return response.json() as Promise<{ status: string; count: number; features: string[] }>;
}

/** Re-ingest (re-OCR) a document. profile="enhanced" uses the slower, higher-quality OCR pass. */
export async function reingestDocument(
  id: string,
  profile: "standard" | "enhanced" = "standard",
): Promise<void> {
  const response = await fetch(
    `/api/v1/documents/${encodeURIComponent(id)}/reingest?profile=${profile}`,
    { method: "POST" },
  );
  if (!response.ok) {
    throw new Error(`Re-ingest request failed: ${response.status}`);
  }
}

/** Rotate a document clockwise (90/180/270) and re-ingest it upright. */
export async function rotateDocument(id: string, degrees = 90): Promise<void> {
  const response = await fetch(
    `/api/v1/documents/${encodeURIComponent(id)}/rotate?degrees=${degrees}`,
    { method: "POST" },
  );
  if (!response.ok) {
    throw new Error(`Rotate request failed: ${response.status}`);
  }
}

/** Rename a document (#537): marks title_source='manual' so reprocessing never clobbers it. */
export function renameDocument(id: string, title: string): Promise<DokDocument> {
  return sendJson<DokDocument>(
    `/api/v1/documents/${encodeURIComponent(id)}/title`,
    "PATCH",
    { title },
  );
}

/** Hand a renamed title back to the auto path (#537); the next metadata run re-derives it. */
export function resetDocumentTitle(id: string): Promise<DokDocument> {
  return sendJson<DokDocument>(`/api/v1/documents/${encodeURIComponent(id)}/title`, "DELETE");
}

/** Edit or reset Location / Document Date (#1095). Only send keys the user changed: the backend
 * uses model_fields_set, so an explicit `null` sets a manual None while omission leaves it alone. */
export function updateDocumentMetadata(
  id: string,
  body: {
    location?: string | null;
    document_date?: string | null;
    reset_location?: boolean;
    reset_document_date?: boolean;
  },
): Promise<DokDocument> {
  return sendJson<DokDocument>(
    `/api/v1/documents/${encodeURIComponent(id)}/metadata`,
    "PATCH",
    body,
  );
}

export type DocumentActivityCategory = "all" | "processing" | "access" | "edits" | "chat";

export interface DocumentActivityItem {
  id: string;
  category: "processing" | "access" | "edits" | "chat";
  event_type: string;
  severity: string;
  actor: string;
  actor_kind: string;
  timestamp: string;
  summary: string;
  phase: string;
  details: Record<string, unknown>;
  thread_id: string | null;
  thread_title: string | null;
  agent_mode: string | null;
  page_start: number | null;
}

export interface DocumentActivityPage {
  items: DocumentActivityItem[];
  total: number;
  counts: {
    all: number;
    processing: number;
    access: number;
    edits: number;
    chat: number;
  };
  limit: number;
  offset: number;
}

/** Per-document filterable activity timeline (#1096). */
export function fetchDocumentActivity(
  id: string,
  params?: {
    category?: DocumentActivityCategory;
    limit?: number;
    offset?: number;
  },
  signal?: AbortSignal,
): Promise<DocumentActivityPage> {
  const q = new URLSearchParams();
  q.set("category", params?.category ?? "all");
  q.set("limit", String(params?.limit ?? 50));
  q.set("offset", String(params?.offset ?? 0));
  return getJson<DocumentActivityPage>(
    `/api/v1/documents/${encodeURIComponent(id)}/activity?${q.toString()}`,
    signal,
  );
}

/** A semantic neighbor of a document (#730), ranked by chunk-embedding cosine closeness. */
export interface SimilarDocument {
  document_id: string;
  title: string | null;
  original_filename: string;
  score: number;
}

/** The document's most similar documents (empty when it has no neighbors). */
export function fetchSimilarDocuments(id: string): Promise<SimilarDocument[]> {
  return getJson<SimilarDocument[]>(`/api/v1/documents/${encodeURIComponent(id)}/similar`);
}

/** The document's knowledge-graph footprint (#731). */
export interface DocumentRelations {
  entities: {
    mention_value: string;
    entity_type: string;
    node_id: string;
    node_label: string;
  }[];
  relations: {
    subject: string;
    predicate: string;
    object: string;
    evidence_count: number;
  }[];
}

/** The document's entity mentions resolved to canonical KG nodes + the edges touching them. */
export function fetchDocumentRelations(id: string): Promise<DocumentRelations> {
  return getJson<DocumentRelations>(`/api/v1/documents/${encodeURIComponent(id)}/relations`);
}

/** A tag as returned by the tags API (#545/#547): the tag plus its document count. */
export interface TagOut {
  id: string;
  tenant_id: string;
  name: string;
  normalized: string;
  description: string;
  color: string;
  status: string;
  merged_into: string | null;
  scope: string;
  owner_user_id: string | null;
  created_at: string;
  updated_at: string | null;
  document_count: number;
}

export function fetchTags(q?: string): Promise<TagOut[]> {
  return getJson<TagOut[]>(`/api/v1/tags${q ? `?q=${encodeURIComponent(q)}` : ""}`);
}

export type CreateTagResult =
  | { ok: true; tag: TagOut }
  | { ok: false; code: "duplicate"; existing?: { id: string; name: string } }
  | { ok: false; code: "similar"; similar: { id: string; name: string }[] }
  | { ok: false; code: "error"; message: string };

/** Create a tag; 409s (duplicate / near-miss) come back as typed results so the UI can warn. */
export async function createTag(body: {
  name: string;
  color: string;
  description?: string;
  allow_similar?: boolean;
}): Promise<CreateTagResult> {
  const response = await fetch("/api/v1/tags", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (response.status === 201) return { ok: true, tag: (await response.json()) as TagOut };
  const payload = (await response.json().catch(() => ({}))) as {
    detail?: { code?: string; existing?: { id: string; name: string }; similar?: { id: string; name: string }[] } | string;
  };
  if (response.status === 409 && typeof payload.detail === "object" && payload.detail) {
    if (payload.detail.code === "duplicate")
      return { ok: false, code: "duplicate", existing: payload.detail.existing };
    if (payload.detail.code === "similar")
      return { ok: false, code: "similar", similar: payload.detail.similar ?? [] };
  }
  const message =
    typeof payload.detail === "string" ? payload.detail : `Request failed (${response.status})`;
  return { ok: false, code: "error", message };
}

export function patchTag(
  id: string,
  body: { name?: string; color?: string; description?: string },
): Promise<TagOut> {
  return sendJson<TagOut>(`/api/v1/tags/${encodeURIComponent(id)}`, "PATCH", body);
}

/** Merge one tag into a survivor (#550): repoints the documents and folds the loser away. */
export function mergeTag(id: string, survivorId: string): Promise<void> {
  return sendJson<void>(`/api/v1/tags/${encodeURIComponent(id)}/merge`, "POST", {
    survivor_id: survivorId,
  });
}

export type DeleteTagResult =
  | { ok: true }
  | { ok: false; code: "in_use"; document_count: number }
  | { ok: false; code: "error"; message: string };

/** Delete a tag; the in-use 409 comes back as a typed result (count) so the UI can confirm. */
export async function deleteTag(id: string, force = false): Promise<DeleteTagResult> {
  const response = await fetch(
    `/api/v1/tags/${encodeURIComponent(id)}${force ? "?force=true" : ""}`,
    { method: "DELETE" },
  );
  if (response.status === 204) return { ok: true };
  if (response.status === 409) {
    const payload = (await response.json().catch(() => ({}))) as {
      detail?: { code?: string; document_count?: number };
    };
    if (payload.detail?.code === "in_use")
      return { ok: false, code: "in_use", document_count: payload.detail.document_count ?? 0 };
  }
  return { ok: false, code: "error", message: `Request failed (${response.status})` };
}

/** Assign a tag to a document (#548); idempotent, 204 on success. */
export function assignDocumentTag(documentId: string, tagId: string): Promise<void> {
  return sendJson<void>(
    `/api/v1/documents/${encodeURIComponent(documentId)}/tags/${encodeURIComponent(tagId)}`,
    "PUT",
  );
}

/** Remove a tag from a document (#548); idempotent, 204 on success. */
export function unassignDocumentTag(documentId: string, tagId: string): Promise<void> {
  return sendJson<void>(
    `/api/v1/documents/${encodeURIComponent(documentId)}/tags/${encodeURIComponent(tagId)}`,
    "DELETE",
  );
}

/** Bulk assign/unassign tag sets across documents (#548); returns {updated}. */
export function bulkUpdateDocumentTags(
  documentIds: string[],
  add: string[],
  remove: string[],
): Promise<{ updated: number }> {
  return sendJson<{ updated: number }>("/api/v1/documents/tags:bulk", "POST", {
    document_ids: documentIds,
    add,
    remove,
  });
}

/** Bulk set/unset per-user document favorite flags (#1317); returns {updated}. */
export function bulkUpdateDocumentFavorites(
  documentIds: string[],
  favorite: boolean,
): Promise<{ updated: number }> {
  return sendJson<{ updated: number }>("/api/v1/documents/favorites:bulk", "POST", {
    document_ids: documentIds,
    favorite,
  });
}

/** All document ids favorited by the current principal (#1371), most recently favorited first. */
export async function fetchFavoriteDocumentIds(signal?: AbortSignal): Promise<string[]> {
  const res = await getJson<{ document_ids?: string[] }>("/api/v1/documents/favorites/ids", signal);
  return Array.isArray(res.document_ids) ? res.document_ids : [];
}

/** Favorite documents for the current principal (#1371), most recently favorited first. */
export function fetchFavoriteDocuments(
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<{ items: DokDocument[]; total: number }> {
  const qs = new URLSearchParams();
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  const suffix = qs.size ? `?${qs.toString()}` : "";
  return getJson<{ items: DokDocument[]; total: number }>(`/api/v1/documents/favorites${suffix}`, signal);
}

/** A user-authored, timestamped note on a document (#736; immutable entry). */
export interface DocumentNote {
  id: string;
  tenant_id: string;
  document_id: string;
  author_id: string;
  author_email: string;
  body: string;
  created_at: string;
}

/** The document's notes, newest first (any authenticated reader). */
export function fetchDocumentNotes(id: string): Promise<DocumentNote[]> {
  return getJson<DocumentNote[]>(`/api/v1/documents/${encodeURIComponent(id)}/notes`);
}

/** Add a note (editor role). Returns the created entry. */
export function addDocumentNote(id: string, body: string): Promise<DocumentNote> {
  return sendJson<DocumentNote>(`/api/v1/documents/${encodeURIComponent(id)}/notes`, "POST", {
    body,
  });
}

/** Delete a note (author or admin); 204 on success. */
export function deleteDocumentNote(id: string, noteId: string): Promise<void> {
  return sendJson<void>(
    `/api/v1/documents/${encodeURIComponent(id)}/notes/${encodeURIComponent(noteId)}`,
    "DELETE",
  );
}

/** Delete a document and its files. */
export async function deleteDocument(id: string): Promise<void> {
  const response = await fetch(`/api/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!response.ok) {
    throw new Error(`Delete request failed: ${response.status}`);
  }
}

export function fetchStats(signal?: AbortSignal): Promise<Stats> {
  return getJson<Stats>("/api/v1/stats", signal);
}

export interface IngestionJob {
  id: string;
  tenant_id: string;
  /** null while the job has not become a repository document yet (pre-intake). */
  document_id: string | null;
  source_path: string;
  status: string;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  /** Carries original_ingest_path - the file's real name before the workdir rename. */
  metadata?: Record<string, unknown>;
}

export function fetchIngestionJobs(signal?: AbortSignal): Promise<IngestionJob[]> {
  return getJson<IngestionJob[]>("/api/v1/ingestion/jobs", signal);
}

/** Requeue a failed/quarantined job: the backend moves its stranded file back into the tenant
 * ingest folder; the worker's next scan picks it up as a fresh job (#848). */
export async function retryIngestionJob(jobId: string): Promise<void> {
  const response = await fetch(`/api/v1/ingestion/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(detail.detail ?? `retry failed (${response.status})`);
  }
}

/** Delete a terminal job row: tombstone cleanup for failures whose file is long gone (#848). */
export async function dismissIngestionJob(jobId: string): Promise<void> {
  const response = await fetch(`/api/v1/ingestion/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
  });
  if (!response.ok && response.status !== 404) {
    // 404 = already gone, which is the desired end state - not an error.
    const detail = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new Error(detail.detail ?? `dismiss failed (${response.status})`);
  }
}

export interface InflightDocument {
  document_id: string;
  filename: string;
  title: string | null;
  created_at: string;
  /** When this run actually started feature processing; null while only queued (#920). */
  processing_started_at?: string | null;
  features: { feature: string; status: string }[];
}

/** Documents still moving through the stage ledger (staged ingestion), with per-stage states. */
export function fetchInflightDocuments(signal?: AbortSignal): Promise<InflightDocument[]> {
  return getJson<InflightDocument[]>("/api/v1/features/inflight", signal);
}

export interface Citation {
  index: number;
  document_id: string;
  chunk_id: string;
  original_filename?: string | null;
  title?: string | null;
  page_start?: number | null;
  page_end?: number | null;
  snippet: string;
  relevance?: number | null;
  // How this source reached the model (ADR-0022): passage | graph | document | transaction.
  source_kind?: string | null;
  // True when explicitly cited inline with [n]; false when also retrieved into context (#961).
  cited?: boolean;
  // External URL for web sources (source_kind='web'); opens in a new tab, never internal preview.
  url?: string | null;
}

export interface QueryFilters {
  category?: string | null;
  date_from?: string | null;
  date_to?: string | null;
}

export interface RankedChunk {
  chunk_id: string;
  document_id: string;
  original_filename?: string | null;
  page_start?: number | null;
  retrieval_score: number;
  relevance?: number | null;
  selected: boolean;
  cited: boolean;
}

export interface ContextSegment {
  label: string;
  chars: number;
  tokens: number;
}

export interface TurnMetrics {
  prompt_tokens: number;
  answer_tokens: number;
  reasoning_tokens: number;
  overhead_tokens: number;
  reasoning_ms: number;
  answer_ms: number;
  total_ms: number;
  reused_previous_results: boolean;
  rewritten_query?: string | null;
  estimated: boolean;
  total_tokens?: number; // convenience; backend computes via property (not serialized) - sum locally
  // Context transparency (ADR-0022): how the prompt was composed + the chat context budget.
  context?: ContextSegment[];
  context_limit?: number;
}

/** Sum the token fields locally (the backend's total_tokens is a property, not serialized). */
export function metricsTotalTokens(m: TurnMetrics): number {
  return (
    (m.prompt_tokens ?? 0) +
    (m.answer_tokens ?? 0) +
    (m.reasoning_tokens ?? 0) +
    (m.overhead_tokens ?? 0)
  );
}

export interface RagAnswer {
  answer: string;
  citations: Citation[];
  grounded: boolean;
  rewritten_query?: string | null;
  filters?: QueryFilters | null;
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  memories?: MemorySource[];
  saved_memories?: MemorySource[];
  message_id?: string | null;
  learning_status?: string | null;
  answer_origin?: string | null;
}

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface TokenSuggestion {
  value: string;
  document_count: number;
}

export function suggestTokens(
  prefix: string,
  selected: string[],
  signal?: AbortSignal,
): Promise<TokenSuggestion[]> {
  const params = new URLSearchParams();
  params.set("prefix", prefix);
  selected.forEach((t) => params.append("token", t));
  return getJson<TokenSuggestion[]>(`/api/v1/tokens/suggest?${params.toString()}`, signal);
}

export function searchByTokens(tokens: string[], signal?: AbortSignal): Promise<DokDocument[]> {
  if (tokens.length === 0) return Promise.resolve([]);
  const params = new URLSearchParams();
  tokens.forEach((t) => params.append("token", t));
  return getJson<DokDocument[]>(`/api/v1/tokens/search?${params.toString()}`, signal);
}

export async function chat(
  question: string,
  history: ChatTurn[] = [],
  signal?: AbortSignal,
  asrAlternatives?: string[],
): Promise<RagAnswer> {
  const response = await fetch("/api/v1/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question,
      history,
      ...(asrAlternatives?.length ? { asr_alternatives: asrAlternatives.slice(0, 6) } : {}),
    }),
    signal,
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as RagAnswer;
}

// ---- Streaming chat (M6.4, ADR-0018 Phase 3): Server-Sent Events over a fetch POST ----

/** One chronological step in a turn's activity trace (ADR-0022): emitted live during streaming and
 * persisted with the assistant message so a resumed thread re-shows the composition bar. `kind` is a
 * coarse category (understand|retrieve|graph|count|aggregate|recall|compose|plan|...) used for
 * styling; `label` is the human line; `detail` is an optional one-line elaboration. Shared by the
 * single-agent loop and the multi-agent graph. */
export interface TraceStep {
  kind: string;
  label: string;
  detail?: string;
  at?: string | null; // ISO-8601 UTC when the step was emitted (null on legacy rows)
  // Multi-agent graph fields (issue #495 Phase 1 backend; null/absent on single-agent turns)
  role?: string | null;    // "planner" | "researcher" | "critic" | "verifier"
  verdict?: string | null; // "pass" | "revise" | "fail" (verification steps only)
  attempt?: number | null; // draft attempt number (1, 2, …); only on draft steps
  // Live lifecycle + per-step telemetry (#922); optional for legacy persisted rows.
  id?: string;
  status?: string; // "running" | "done" | "failed"
  duration_ms?: number | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  tokens_estimated?: boolean;
  hit_count?: number | null;
  input_summary?: string;
  output_summary?: string;
}

export interface ChatEvent {
  type: string; // meta | step | reasoning | token | sources | ranking | metrics | done | error
  delta?: string;
  // Structured step payload on a `step` event (newer backends). Older frames carry only `delta`.
  trace_step?: TraceStep | null;
  rewritten_query?: string | null;
  filters?: QueryFilters | null;
  citations?: Citation[];
  grounded?: boolean;
  message?: string;
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  step_id?: string;
  memories?: MemorySource[];
  saved_memories?: MemorySource[];  agent_mode?: string | null;
  message_id?: string | null;
  learning_status?: string | null;
  answer_origin?: string | null;
}

/** Coerce a `step` SSE frame to a TraceStep, tolerating older delta-only frames (label = delta). */
export function eventToTraceStep(event: ChatEvent): TraceStep | null {
  if (event.trace_step) return event.trace_step;
  if (event.delta) return { kind: "step", label: event.delta };
  return null;
}

/**
 * Parse accumulated SSE text into complete `event:`/`data:` frames, returning the events and any
 * trailing partial frame to carry into the next read. Pure (no I/O) so it is unit-testable.
 */
/** Extract the `data:` payload of one SSE block: strip ONE optional leading space after `data:`,
 * skip comments (`:`) and unknown fields, and join multiple `data:` lines with `"\n"`. */
export function extractSseData(block: string): string | null {
  const dataLines: string[] = [];
  for (const line of block.split(/\r\n|\n|\r/)) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("data:")) {
      let value = line.slice(5);
      if (value.startsWith(" ")) value = value.slice(1);
      dataLines.push(value);
    }
  }
  return dataLines.length > 0 ? dataLines.join("\n") : null;
}

export function parseSse(buffer: string): { events: ChatEvent[]; rest: string } {
  // Parse complete lines; hold a trailing lone "\r" in `rest` because the next chunk may start
  // with "\n" (a split CRLF must be one terminator, never an early blank line).
  const lines: Array<{ text: string; end: number }> = [];
  let start = 0;
  let i = 0;
  while (i < buffer.length) {
    const ch = buffer[i];
    if (ch === "\n") {
      lines.push({ text: buffer.slice(start, i), end: i + 1 });
      i += 1;
      start = i;
    } else if (ch === "\r") {
      if (i + 1 >= buffer.length) break;
      const nextIsLf = buffer[i + 1] === "\n";
      lines.push({ text: buffer.slice(start, i), end: nextIsLf ? i + 2 : i + 1 });
      i = nextIsLf ? i + 2 : i + 1;
      start = i;
    } else {
      i += 1;
    }
  }
  // Frames end at a blank line; anything after the last blank line stays in rest verbatim.
  let lastFrameEnd = 0;
  let blockStart = 0;
  const blocks: string[][] = [];
  for (let li = 0; li < lines.length; li++) {
    if (lines[li].text === "") {
      blocks.push(lines.slice(blockStart, li).map((l) => l.text));
      lastFrameEnd = lines[li].end;
      blockStart = li + 1;
    }
  }
  const rest = buffer.slice(lastFrameEnd);
  const events: ChatEvent[] = [];
  for (const blockLines of blocks) {
    const data = extractSseData(blockLines.join("\n"));
    if (!data) continue;
    try {
      events.push(JSON.parse(data) as ChatEvent);
    } catch {
      // ignore a malformed frame rather than tearing down the whole stream
    }
  }
  return { events, rest };
}

export interface ChatStreamHandlers {
  onMeta?: (rewrittenQuery: string | null, filters: QueryFilters | null) => void;
  onStepStart?: (step: TraceStep) => void;
  onStep?: (step: TraceStep) => void;
  onStepProgress?: (stepId: string, delta: string) => void;
  onReasoning?: (delta: string) => void;
  onToken?: (delta: string) => void;
  onSources?: (citations: Citation[]) => void;
  onRanking?: (ranking: RankedChunk[]) => void;
  onMetrics?: (metrics: TurnMetrics) => void;
  onMemory?: (memories: MemorySource[], savedMemories: MemorySource[]) => void;
  onError?: (message: string) => void;
}

/** Stream a conversational answer, dispatching SSE events to handlers. Resolves when `done`. */
/** Retrieval Explorer (ADR-0022): fetch the evidence the agent would ground on for `question`,
 * without generating an answer. Returns the fused, source-kind-labelled citations. */
export async function exploreRetrieval(question: string): Promise<Citation[]> {
  const response = await fetch("/api/v1/chat/retrieve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!response.ok) throw friendlyHttpError(response.status);
  const data = (await response.json()) as { citations?: Citation[] };
  return data.citations ?? [];
}

export async function chatStream(
  question: string,
  history: ChatTurn[],
  // undefined = follow the configured Document-interrogation reasoning (Settings); true forces it on.
  reasoning: boolean | undefined,
  handlers: ChatStreamHandlers,
  signal?: AbortSignal,
  threadId?: string | null,
  // Chat level (#942): "quick" | "deep" | "agentic" (backend also accepts legacy aliases).
  mode?: string,
  // Long-term memory: legacy master flag fallback when `memoryOpts` is omitted.
  remember?: boolean,
  // Fine-grained controls (ADR-0027): recall saved memories vs learn new ones, plus incognito.
  memoryOpts?: {
    memory_read: boolean;
    memory_write: boolean;
    incognito: boolean;
    query_language?: string;
    asrAlternatives?: string[];
  },
  // Heavy-process controls (#1152): force_agentic runs Agentic + extended budget; targetUserMessageId
  // re-runs an existing threaded turn in place and archives the prior answer in previous_answers.
  heavyOpts?: {
    forceAgentic?: boolean;
    targetUserMessageId?: string;
  },
): Promise<{
  grounded: boolean;
  agentMode: string | null;
  completed: boolean;
  error?: string;
  messageId?: string | null;
  learningStatus?: string | null;
  answerOrigin?: string | null;
}> {
  const response = await fetch("/api/v1/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // With a thread_id the server loads history from the DB and persists this turn.
    // `reasoning` is omitted when undefined so the server falls back to the configured setting.
    body: JSON.stringify({
      question,
      history,
      reasoning,
      thread_id: threadId ?? null,
      agent_mode: mode ?? "classic",
      ...(heavyOpts?.forceAgentic ? { force_agentic: true } : {}),
      ...(heavyOpts?.targetUserMessageId ? { target_user_message_id: heavyOpts.targetUserMessageId } : {}),
      remember: memoryOpts ? memoryOpts.memory_read || memoryOpts.memory_write : remember ?? false,
      ...(memoryOpts
        ? {
            memory_read: memoryOpts.memory_read,
            memory_write: memoryOpts.memory_write,
            incognito: memoryOpts.incognito,
            ...(memoryOpts.query_language ? { query_language: memoryOpts.query_language } : {}),
            ...(memoryOpts.asrAlternatives?.length
              ? { asr_alternatives: memoryOpts.asrAlternatives.slice(0, 6) }
              : {}),
          }
        : {}),
    }),
    signal,
  });
  if (!response.ok || !response.body) {
    const err = friendlyHttpError(response.status) as Error & { status: number };
    err.status = response.status;
    if (!response.ok) {
      const detail = await readErrorDetail(response);
      if (detail) err.message = `${err.message} ${detail}`;
    }
    throw err;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let grounded = false;
  let agentMode: string | null = null;
  let sawDone = false;
  let sawError = false;
  let errorMessage: string | undefined;
  let messageId: string | null | undefined;
  let learningStatus: string | null | undefined;
  let answerOrigin: string | null | undefined;

  const handleEvent = (event: ChatEvent) => {
    switch (event.type) {
      case "meta":
        if (event.agent_mode) agentMode = event.agent_mode;
        handlers.onMeta?.(event.rewritten_query ?? null, event.filters ?? null);
        break;
      case "step_start": {
        const s = event.trace_step ?? (event.delta ? { kind: "step", label: event.delta } : null);
        if (s) handlers.onStepStart?.({ status: "running", ...s });
        break;
      }
      case "step": {
        const traceStep = eventToTraceStep(event);
        if (traceStep) handlers.onStep?.(traceStep);
        break;
      }
      case "step_progress":
        if (event.step_id && event.delta) handlers.onStepProgress?.(event.step_id, event.delta);
        break;
      case "reasoning":
        if (event.delta) handlers.onReasoning?.(event.delta);
        break;
      case "token":
        if (event.delta) handlers.onToken?.(event.delta);
        break;
      case "sources":
        handlers.onSources?.(event.citations ?? []);
        break;
      case "memory":
        handlers.onMemory?.(event.memories ?? [], event.saved_memories ?? []);
        break;
      case "ranking":
        handlers.onRanking?.(event.ranking ?? []);
        break;
      case "metrics":
        if (event.metrics) handlers.onMetrics?.(event.metrics);
        break;
      case "error": {
        const msg = event.message ?? "the model failed while answering";
        sawError = true;
        errorMessage = errorMessage ?? msg;
        handlers.onError?.(msg);
        break;
      }
      case "done":
        sawDone = true;
        grounded = event.grounded ?? false;
        if (event.agent_mode) agentMode = event.agent_mode;
        if (event.message_id !== undefined) messageId = event.message_id;
        if (event.learning_status !== undefined) learningStatus = event.learning_status;
        if (event.answer_origin !== undefined) answerOrigin = event.answer_origin;
        break;
    }
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parsed = parseSse(buffer);
    buffer = parsed.rest;
    for (const event of parsed.events) handleEvent(event);
    if (sawDone) break; // `done` terminates the answer; don't wait for proxy EOF
  }
  if (!sawDone) {
    // Flush any residual complete frame left in the buffer at EOF.
    buffer += decoder.decode();
    for (const event of parseSse(buffer + "\n\n").events) handleEvent(event);
  }
  try {
    await reader.cancel();
  } catch {
    /* stream already closed or errored */
  }
  const completed = sawDone && !sawError;
  const failureText =
    errorMessage ?? (completed ? undefined : "Answer stream ended before completion.");
  return {
    grounded: completed ? grounded : false,
    agentMode,
    completed,
    ...(messageId !== undefined ? { messageId } : {}),
    ...(learningStatus !== undefined ? { learningStatus } : {}),
    ...(answerOrigin !== undefined ? { answerOrigin } : {}),
    ...(failureText ? { error: failureText } : {}),
  };
}

/** Read bounded error JSON and format a string or FastAPI validation-list `detail`. */
async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const text = (await response.text()).slice(0, 32768);
    const body = JSON.parse(text) as { detail?: unknown } | null;
    const detail = body && typeof body === "object" ? body.detail : undefined;
    if (typeof detail === "string") return detail.trim().slice(0, 2000) || null;
    if (Array.isArray(detail)) {
      const parts = detail
        .map((item: unknown) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const rec = item as { msg?: unknown; loc?: unknown };
            const loc = Array.isArray(rec.loc)
              ? rec.loc.filter((x) => x !== "body").map(String).join(".")
              : "";
            const msg = typeof rec.msg === "string" ? rec.msg : JSON.stringify(item);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(item);
        })
        .filter(Boolean);
      return parts.join("; ").slice(0, 2000) || null;
    }
    return null;
  } catch {
    return null;
  }
}

// ---- Chat threads (M6.4 #248): server-side conversation persistence ----

export interface ChatThread {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  preview?: string | null;
  title_source?: "auto" | "manual";
  total_tokens?: number;
  total_inference_ms?: number;
}

export interface ChatAnswerVersion {
  content: string;
  reasoning?: string;
  citations?: Citation[];
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  steps?: TraceStep[];
  memories?: MemorySource[];
  agent_mode?: string | null;
  created_at?: string | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  // Persisted assistant-turn extras so a resumed thread re-shows reasoning + the source cards.
  reasoning?: string;
  citations?: Citation[];
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  // The persisted per-turn activity trace, so a resumed turn re-shows the composition bar.
  steps?: TraceStep[];
  memories?: MemorySource[];
  // Effective pipeline used ("structured" | "auto" | "quick" | "deep" | "agentic"), #1151.
  agent_mode?: string | null;
  // Oldest -> newest prior answer snapshots; active answer is the top-level fields (#1152).
  previous_answers?: ChatAnswerVersion[];
  grounded?: boolean | null;
  learning_status?: string | null;
  answer_origin?: string | null;
}

export interface MemorySource {
  id: string;
  text: string;
  score?: number | null;
}

/** A stored long-term memory (ADR-0027, Mem0-backed). */
export interface Memory {
  id: string;
  kind: string;
  text: string;
  confidence: number;
  superseded: boolean;
  source: Record<string, unknown>;
  created_at?: string | null;
  category?: string;
  score?: number | null;
  updated_at?: string | null;
  metadata?: Record<string, unknown>;
}

export interface MemoryRevision {
  id: string;
  memory_id: string;
  old_text?: string | null;
  new_text?: string | null;
  event: string;
  created_at?: string | null;
  updated_at?: string | null;
  is_deleted?: boolean;
}

export interface MemoryStatusInfo {
  engine: string;
  last_error: string | null;
  last_consolidation_at: string | null;
  total_saved: number;
  principal_scope?: string;
}

/** List the caller's own long-term memories (newest first). */
export async function fetchMemories(
  opts: { q?: string; category?: string; limit?: number; offset?: number; signal?: AbortSignal } = {},
): Promise<{ items: Memory[]; total: number }> {
  const p = new URLSearchParams();
  if (opts.q?.trim()) p.set("q", opts.q.trim());
  if (opts.category && opts.category !== "all") p.set("category", opts.category);
  if (opts.limit !== undefined) p.set("limit", String(opts.limit));
  if (opts.offset !== undefined) p.set("offset", String(opts.offset));
  const qs = p.toString();
  const r = await fetch(`/api/v1/chat/memories${qs ? `?${qs}` : ""}`, { signal: opts.signal });
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as { items: Memory[]; total: number };
}

export async function createMemory(text: string, category = "explicit"): Promise<Memory> {
  const r = await fetch("/api/v1/chat/memories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, category }),
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as Memory;
}

export async function updateMemory(id: string, text: string): Promise<Memory> {
  const r = await fetch(`/api/v1/chat/memories/${encodeURIComponent(id)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as Memory;
}

export async function fetchMemoryHistory(id: string): Promise<MemoryRevision[]> {
  const r = await fetch(`/api/v1/chat/memories/${encodeURIComponent(id)}/history`);
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as MemoryRevision[];
}

export async function fetchMemoryStatus(): Promise<MemoryStatusInfo> {
  const r = await fetch("/api/v1/chat/memories/status");
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as MemoryStatusInfo;
}

export async function deleteMemory(id: string): Promise<void> {
  const r = await fetch(`/api/v1/chat/memories/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!r.ok) throw friendlyHttpError(r.status);
}

export async function fetchTurnMemorySaves(body: {
  question: string;
  answer: string;
}): Promise<MemorySource[]> {
  const r = await fetch("/api/v1/chat/memories/turn-saves", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  return (await r.json()) as MemorySource[];
}

export interface TurnStatus {
  message_id: string;
  items: MemorySource[];
  rating: "good" | "bad" | null;
  suppressed: boolean;
  learning_status: string | null;
  answer_origin?: string | null;
  grounded?: boolean | null;
}

export function normalizeTurnStatusItems(raw: unknown): MemorySource[] {
  if (!Array.isArray(raw)) return [];
  const out: MemorySource[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as { id?: unknown; text?: unknown; content?: unknown; score?: unknown };
    if (typeof rec.id !== "string" || !rec.id) continue;
    const text =
      typeof rec.text === "string"
        ? rec.text
        : typeof rec.content === "string"
          ? rec.content
          : "";
    if (!text) continue;
    out.push({
      id: rec.id,
      text,
      ...(typeof rec.score === "number" ? { score: rec.score } : {}),
    });
  }
  return out;
}

function normalizeTurnStatus(messageId: string, raw: unknown): TurnStatus {
  const obj = (raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {}) as Record<string, unknown>;
  const rating = obj.rating === "good" || obj.rating === "bad" ? obj.rating : null;
  return {
    message_id: typeof obj.message_id === "string" && obj.message_id ? obj.message_id : messageId,
    items: normalizeTurnStatusItems(obj.items),
    rating,
    suppressed: Boolean(obj.suppressed),
    learning_status: typeof obj.learning_status === "string" ? obj.learning_status : null,
    ...(typeof obj.answer_origin === "string" || obj.answer_origin === null
      ? { answer_origin: obj.answer_origin as string | null }
      : {}),
    ...(typeof obj.grounded === "boolean" ? { grounded: obj.grounded } : {}),
  };
}

export async function fetchTurnStatus(
  body: { message_id: string },
  signal?: AbortSignal,
): Promise<TurnStatus> {
  const r = await fetch("/api/v1/chat/memories/turn-status", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  return normalizeTurnStatus(body.message_id, await r.json());
}

export async function setTurnRating(
  body: { message_id: string; thread_id?: string | null; rating: "good" | "bad" | null },
  signal?: AbortSignal,
): Promise<TurnStatus> {
  const r = await fetch("/api/v1/chat/memories/turn-rating", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  return normalizeTurnStatus(body.message_id, await r.json());
}

export async function restoreTurnMemories(
  body: { message_id: string; previous_rating?: "good" | null },
  signal?: AbortSignal,
): Promise<Memory[]> {
  const r = await fetch("/api/v1/chat/memories/restore-turn", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  const data: unknown = await r.json();
  return Array.isArray(data) ? (data as Memory[]) : [];
}

export async function forgetTurnMemories(
  body: {
    question?: string;
    answer?: string;
    message_id?: string;
    thread_id?: string | null;
    explicit_memory_ids?: string[];
  },
  signal?: AbortSignal,
): Promise<Memory[]> {
  const r = await fetch("/api/v1/chat/memories/forget-turn", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw friendlyHttpError(r.status);
  const data: unknown = await r.json();
  return Array.isArray(data) ? (data as Memory[]) : [];
}

export async function unsuppressTurnMemories(
  body: {
    question?: string;
    answer?: string;
    message_id?: string;
    thread_id?: string | null;
  },
  signal?: AbortSignal,
): Promise<void> {
  const r = await fetch("/api/v1/chat/memories/unsuppress-turn", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw friendlyHttpError(r.status);
}

export async function forgetAllMemories(): Promise<void> {
  const r = await fetch("/api/v1/chat/memories", { method: "DELETE" });
  if (!r.ok) throw friendlyHttpError(r.status);
}

export function listChatThreads(signal?: AbortSignal): Promise<ChatThread[]> {
  return getJson<ChatThread[]>("/api/v1/chat/threads", signal);
}

export async function createChatThread(): Promise<ChatThread> {
  const response = await fetch("/api/v1/chat/threads", { method: "POST" });
  if (!response.ok) throw friendlyHttpError(response.status);
  return (await response.json()) as ChatThread;
}

export function getThreadMessages(threadId: string, signal?: AbortSignal): Promise<ChatMessage[]> {
  return getJson<ChatMessage[]>(`/api/v1/chat/threads/${threadId}/messages`, signal);
}

export async function deleteChatThread(threadId: string): Promise<void> {
  const response = await fetch(`/api/v1/chat/threads/${threadId}`, { method: "DELETE" });
  if (!response.ok && response.status !== 404) throw friendlyHttpError(response.status);
}

export async function renameChatThread(threadId: string, title: string): Promise<ChatThread> {
  const response = await fetch(`/api/v1/chat/threads/${threadId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!response.ok) throw friendlyHttpError(response.status);
  return (await response.json()) as ChatThread;
}

/** Truncate a thread: delete this message and everything after it (for deleting/editing a turn). */
export async function deleteMessagesFrom(threadId: string, messageId: string): Promise<void> {
  const response = await fetch(
    `/api/v1/chat/threads/${threadId}/messages/${messageId}/after`,
    { method: "DELETE" },
  );
  if (!response.ok && response.status !== 404) throw friendlyHttpError(response.status);
}

/** Format signed minor units with an EXPLICIT leading +/- sign, e.g. credit +€12.42 / debit -€12.42.
 * The sign is always shown so direction is never conveyed by colour alone (accessibility). Zero is
 * rendered without a sign. */
export function formatSignedMoneyMinor(amountMinor: number, currency: string | null): string {
  const magnitude = formatMoneyMinor(Math.abs(amountMinor), currency);
  if (amountMinor > 0) return `+${magnitude}`;
  if (amountMinor < 0) return `-${magnitude}`;
  return magnitude;
}

/** Format integer minor units (e.g. cents) as a currency string, e.g. 1242022 EUR -> "12,420.22 EUR". */
export function formatMoneyMinor(totalMinor: number, currency: string | null): string {
  const major = totalMinor / 100;
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency: currency ?? "EUR",
    }).format(major);
  } catch {
    return `${major.toFixed(2)} ${currency ?? ""}`.trim();
  }
}

// --- Embedding-space visualization (Insights tab, M7.1) -------------------------------------

export interface VizPoint {
  chunk_id: string;
  document_id: string;
  x: number;
  y: number;
  z: number | null;
  category: string;
  cluster: number | null;
  snippet: string;
}

export interface VizLegendEntry {
  category: string;
  color: string;
}

export interface ProjectionMeta {
  dim: number;
  algorithm: string;
  version: number;
  computed_at: string;
  n_points: number;
  truncated: boolean;
  stale: boolean;
}

export interface EmbeddingMap {
  dim: number;
  computed: boolean;
  recompute_pending: boolean;
  points: VizPoint[];
  legend: VizLegendEntry[];
  meta: ProjectionMeta | null;
}

export interface ProjectionDimStatus {
  dim: number;
  computed: boolean;
  stale: boolean;
  n_points: number;
  computed_at: string | null;
}

export interface ProjectionStatus {
  recompute_pending: boolean;
  dims: ProjectionDimStatus[];
}

export function fetchEmbeddingMap(dim: 2 | 3, signal?: AbortSignal): Promise<EmbeddingMap> {
  return getJson<EmbeddingMap>(`/api/v1/visualizations/embeddings?dim=${dim}`, signal);
}

export function fetchProjectionStatus(signal?: AbortSignal): Promise<ProjectionStatus> {
  return getJson<ProjectionStatus>("/api/v1/visualizations/embeddings/status", signal);
}

/** Enqueue a recompute of the tenant's 2D + 3D projections (the worker fits them). */
export async function requestProjectionRecompute(): Promise<void> {
  const response = await fetch("/api/v1/visualizations/embeddings/recompute", { method: "POST" });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
}

// ---- Knowledge graph: entities, edges, neighborhoods (issue #465 Phase 1 API) ----

export interface KgEntity {
  id: string;
  tenant_id: string;
  entity_type: string;
  normalized_value: string;
  /** Display-name override (rename); shown instead of normalized_value when set. */
  display_name?: string | null;
  /** Present on alias entities that have been merged into a canonical. */
  canonical_id?: string | null;
  metadata: Record<string, unknown>;
}

/** The name to show for an entity: the rename override if set, else the normalized value. */
export function entityDisplayName(e: {
  display_name?: string | null;
  normalized_value: string;
}): string {
  return e.display_name && e.display_name.trim() ? e.display_name : e.normalized_value;
}

/**
 * Split a fused entity into two nodes + a directed edge (e.g. "Muenchen 222" -> "Muenchen" + "222").
 * Part A (same type as the source) keeps the source's documents/edges; part B is created/reused.
 */
export async function decomposeEntity(
  entityId: string,
  partA: { value: string; entity_type: string },
  partB: { value: string; entity_type: string },
  predicate: string,
): Promise<KgEntity> {
  const response = await fetch(`/api/v1/entities/${encodeURIComponent(entityId)}/decompose`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ part_a: partA, part_b: partB, predicate }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as KgEntity;
}

/** Set (or clear, with an empty string) a display-name override on a KG entity. */
export async function renameEntity(entityId: string, displayName: string): Promise<KgEntity> {
  const response = await fetch(`/api/v1/entities/${encodeURIComponent(entityId)}/rename`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ display_name: displayName }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as KgEntity;
}

export interface KgEdge {
  id: string;
  tenant_id: string;
  src_entity_id: string;
  predicate: string;
  dst_entity_id: string;
  evidence_count: number;
  metadata: Record<string, unknown>;
}

export interface KgStats {
  entity_count: number;
  edge_count: number;
  by_type: { entity_type: string; count: number }[];
}

export interface KgNeighborhood {
  focus: KgEntity;
  nodes: KgEntity[];
  edges: KgEdge[];
}

/** Browse entities; all params are optional. `limit` defaults to 50 server-side. */
export function fetchKgNodes(
  params: { type?: string; q?: string; limit?: number; offset?: number; connected_only?: boolean } = {},
  signal?: AbortSignal,
): Promise<KgEntity[]> {
  const p = new URLSearchParams();
  if (params.type) p.set("type", params.type);
  if (params.q?.trim()) p.set("q", params.q.trim());
  if (params.limit != null) p.set("limit", String(params.limit));
  if (params.offset != null) p.set("offset", String(params.offset));
  if (params.connected_only) p.set("connected_only", "true");
  const qs = p.toString();
  return getJson<KgEntity[]>(`/api/v1/entities/nodes${qs ? `?${qs}` : ""}`, signal);
}

export function fetchKgStats(signal?: AbortSignal): Promise<KgStats> {
  return getJson<KgStats>("/api/v1/entities/stats", signal);
}

export function fetchKgEntity(id: string, signal?: AbortSignal): Promise<KgEntity> {
  return getJson<KgEntity>(`/api/v1/entities/${encodeURIComponent(id)}`, signal);
}

export function fetchKgNeighborhood(
  id: string,
  opts: { hops?: number; edge_limit?: number } = {},
  signal?: AbortSignal,
): Promise<KgNeighborhood> {
  const p = new URLSearchParams();
  if (opts.hops != null) p.set("hops", String(opts.hops));
  if (opts.edge_limit != null) p.set("edge_limit", String(opts.edge_limit));
  const qs = p.toString();
  return getJson<KgNeighborhood>(
    `/api/v1/entities/${encodeURIComponent(id)}/neighborhood${qs ? `?${qs}` : ""}`,
    signal,
  );
}

export interface KgPathBetween {
  found: boolean;
  src_id: string;
  dst_id: string;
  max_hops: number;
  path_node_ids: string[];
  edges: KgEdge[];
  nodes: KgEntity[];
}

export function fetchKgPathBetween(
  srcId: string,
  dstId: string,
  maxHops: number = 4,
  signal?: AbortSignal,
): Promise<KgPathBetween> {
  const p = new URLSearchParams({
    src_id: srcId,
    dst_id: dstId,
    max_hops: String(maxHops),
  });
  return getJson<KgPathBetween>(`/api/v1/entities/path-between?${p.toString()}`, signal);
}

// ---- Knowledge graph: entity resolution (merge/split, issue #508 Wave 2b) ----

export interface KgMergeSuggestion {
  tenant_id: string;
  entity_type: string;
  canonical_id: string;
  canonical_value: string;
  alias_id: string;
  alias_value: string;
  /** Matching algorithm that produced this suggestion (free text on backend). */
  method: string;
  /** Similarity score in the range 0..1. */
  score: number;
  llm_same?: boolean | null;
  llm_confidence?: number | null;
  llm_reason?: string | null;
}

/** Fetch entity merge suggestions from the resolution queue. */
export function fetchMergeSuggestions(
  limit = 50,
  signal?: AbortSignal,
): Promise<KgMergeSuggestion[]> {
  return getJson<KgMergeSuggestion[]>(
    `/api/v1/entities/merge-suggestions?limit=${limit}`,
    signal,
  );
}

/**
 * Fold alias_id into canonical_id.
 * Returns the updated canonical KgEntity on success.
 */
export async function mergeEntities(
  canonicalId: string,
  aliasId: string,
  method?: string,
  score?: number,
): Promise<KgEntity> {
  const body: { alias_id: string; method?: string; score?: number } = { alias_id: aliasId };
  if (method !== undefined) body.method = method;
  if (score !== undefined) body.score = score;
  const response = await fetch(`/api/v1/entities/${encodeURIComponent(canonicalId)}/merge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as KgEntity;
}

/**
 * Persist a rejected merge suggestion so it is not re-proposed (#530). Keyed on the two entity
 * values (order-independent on the backend), so a later reload no longer surfaces the pair.
 */
export async function rejectMergeSuggestion(
  canonicalValue: string,
  aliasValue: string,
): Promise<void> {
  const response = await fetch("/api/v1/entities/merge-suggestions/reject", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ canonical_value: canonicalValue, alias_value: aliasValue }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
}

/** Undo a merge by splitting alias_id back into a standalone entity. */
export async function splitEntity(aliasId: string): Promise<void> {
  const response = await fetch(`/api/v1/entities/${encodeURIComponent(aliasId)}/split`, {
    method: "POST",
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
}

// ---- Knowledge graph: possible-family shared-surname hints (issue #532) ----

/** A set of canonical PERSON nodes that share a parsed surname. A WEAK hint, never a fact. */
export interface KgSurnameGroup {
  family_name: string;
  members: KgEntity[];
  /**
   * Member pairs already resolved and hidden from the panel: already linked by a RELATED_TO edge
   * (#608) or dismissed as "not family" (#609). Each is a sorted [id_a, id_b].
   */
  hidden_pairs: string[][];
  /** Present when a focus list is active (#1148): only these undecided pairs qualify. */
  focus_pairs?: string[][] | null;
}

/** A user-curated person on the family-hints focus list (#1148). */
export interface FamilyFocusPerson {
  id: string;
  label: string;
  entity_id: string | null;
}

export function fetchFamilyFocus(signal?: AbortSignal): Promise<FamilyFocusPerson[]> {
  return getJson<FamilyFocusPerson[]>("/api/v1/entities/family-focus", signal);
}

export async function addFamilyFocus(
  label: string,
  entityId?: string | null,
): Promise<FamilyFocusPerson> {
  const response = await fetch("/api/v1/entities/family-focus", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label, entity_id: entityId || null }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as FamilyFocusPerson;
}

export async function removeFamilyFocus(focusId: string): Promise<void> {
  const response = await fetch(
    `/api/v1/entities/family-focus/${encodeURIComponent(focusId)}`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
}

/** Fetch shared-surname "possible family" hint groups (each has >= 2 members). */
export function fetchFamilySuggestions(
  limit = 100,
  signal?: AbortSignal,
): Promise<KgSurnameGroup[]> {
  return getJson<KgSurnameGroup[]>(
    `/api/v1/entities/family-suggestions?limit=${limit}`,
    signal,
  );
}

/**
 * Confirm a shared-surname pair as family: asserts a manual RELATED_TO edge between the two PERSON
 * nodes. Idempotent and direction-independent (the backend canonicalizes the pair).
 */
export async function confirmFamilyRelation(srcId: string, dstId: string): Promise<KgEdge> {
  const response = await fetch("/api/v1/entities/family-suggestions/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ src_id: srcId, dst_id: dstId }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as KgEdge;
}

/**
 * Dismiss a shared-surname pair as "not family" so it is never re-offered (#609). Persisted and
 * direction-independent; asserts nothing in the graph.
 */
export async function dismissFamilyPair(srcId: string, dstId: string): Promise<void> {
  const response = await fetch("/api/v1/entities/family-suggestions/dismiss", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ src_id: srcId, dst_id: dstId }),
  });
  if (!response.ok) {
    throw friendlyHttpError(response.status);
  }
}

// --- Tenant / member administration (#559, #557) -------------------------------------------------
// Admin-only endpoints. The dev proxy / deploy proxy injects a tenant-scoped bearer token which
// resolves to admin, so the single operator reaches these without an in-browser login.

export interface AdminUser {
  id: string;
  email: string;
  display_name: string;
  role: string; // viewer | editor | admin
  status: string; // active | deactivated | invited
}

export interface AdminTokenView {
  id: string;
  user_id: string | null;
  name: string;
  token_prefix: string;
  role: string; // viewer | editor | admin (governs user-less machine tokens; #645)
  active: boolean;
}

export interface AdminIssuedToken {
  id: string;
  token: string; // shown ONCE
  token_prefix: string;
  user_id: string | null;
  name: string;
  role: string;
}

export interface AdminIssuedInvitation {
  user_id: string;
  email: string;
  role: string;
  token: string; // the one-time acceptance token
  expires_at: string;
}

export interface AdminContext {
  tenant_id: string;
  tenant_name: string;
  user_id: string | null;
  email: string | null;
  role: string;
}

export function fetchAdminContext(signal?: AbortSignal): Promise<AdminContext> {
  return getJson<AdminContext>("/api/v1/admin/context", signal);
}

export interface CallerInfo {
  user_id: string | null;
  actor_id: string;
  role: string;
  no_egress: boolean;
  platform_admin?: boolean;
  drp_operator?: boolean;
  maintenance?: boolean;
}

/** Non-sensitive caller identity/posture readable by any authenticated caller (#1223). */
export function fetchCallerInfo(signal?: AbortSignal): Promise<CallerInfo> {
  return getJson<CallerInfo>("/api/v1/caller/info", signal);
}

/** POST/PUT/DELETE JSON with a shared error path; returns the parsed body (or undefined for 204). */
async function sendJson<T>(
  url: string,
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  body?: unknown,
): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const status = response.status;
    let text = "";
    try {
      text = await response.text();
    } catch {
      text = "";
    }
    let detail: unknown;
    let parsed = false;
    if (text) {
      try {
        const body = JSON.parse(text) as { detail?: unknown } | null;
        detail = body?.detail;
        parsed = true;
      } catch {
        detail = undefined;
      }
    }
    let detailMessage: string | undefined;
    let code: string | undefined;
    let violations: unknown[] | undefined;
    if (typeof detail === "string" && detail.trim()) {
      detailMessage = detail;
    } else if (Array.isArray(detail)) {
      const parts = detail
        .slice(0, 3)
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            const msg = String((item as { msg: unknown }).msg);
            const loc = (item as { loc?: unknown }).loc;
            const last = Array.isArray(loc) && loc.length > 0 ? loc[loc.length - 1] : undefined;
            return last !== undefined && typeof last !== "number" ? `${String(last)}: ${msg}` : msg;
          }
          return item == null ? "" : String(item);
        })
        .filter(Boolean);
      if (parts.length > 0) detailMessage = parts.join("; ");
    } else if (detail && typeof detail === "object") {
      const d = detail as { code?: unknown; message?: unknown; violations?: unknown };
      if (typeof d.code === "string") code = d.code;
      if (typeof d.message === "string" && d.message.trim()) detailMessage = d.message;
      if (Array.isArray(d.violations)) violations = d.violations;
    }
    if (!detailMessage && text.trim()) {
      detailMessage = parsed ? undefined : text.trim().slice(0, 200);
    }
    throw new ApiError(
      status,
      friendlyHttpError(status, detailMessage).message,
      detail,
      code,
      violations,
    );
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function fetchAdminUsers(signal?: AbortSignal): Promise<AdminUser[]> {
  return getJson<AdminUser[]>("/api/v1/admin/users", signal);
}

export function createAdminUser(body: {
  email: string;
  display_name?: string;
  role?: string;
  password?: string;
}): Promise<AdminUser> {
  return sendJson<AdminUser>("/api/v1/admin/users", "POST", body);
}

export function setAdminUserRole(userId: string, role: string): Promise<AdminUser> {
  return sendJson<AdminUser>(`/api/v1/admin/users/${encodeURIComponent(userId)}/role`, "POST", {
    role,
  });
}

export function resetAdminUserPassword(userId: string, password: string): Promise<void> {
  return sendJson<void>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/password`,
    "POST",
    { password },
  );
}

export function deactivateAdminUser(userId: string): Promise<AdminUser> {
  return sendJson<AdminUser>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/deactivate`,
    "POST",
  );
}

export function reactivateAdminUser(userId: string): Promise<AdminUser> {
  return sendJson<AdminUser>(
    `/api/v1/admin/users/${encodeURIComponent(userId)}/reactivate`,
    "POST",
  );
}

export function inviteAdminUser(body: {
  email: string;
  role?: string;
  display_name?: string;
}): Promise<AdminIssuedInvitation> {
  return sendJson<AdminIssuedInvitation>("/api/v1/admin/invitations", "POST", body);
}

export function fetchAdminTokens(signal?: AbortSignal): Promise<AdminTokenView[]> {
  return getJson<AdminTokenView[]>("/api/v1/admin/tokens", signal);
}

export function createAdminToken(body: {
  name?: string;
  user_id?: string | null;
  role?: string;
}): Promise<AdminIssuedToken> {
  return sendJson<AdminIssuedToken>("/api/v1/admin/tokens", "POST", body);
}

export function revokeAdminToken(tokenId: string): Promise<void> {
  return sendJson<void>(`/api/v1/admin/tokens/${encodeURIComponent(tokenId)}`, "DELETE");
}

// --- Per-user preferences (#558) -----------------------------------------------------------------
// Server-side UI preference store so settings sync across devices. persist.ts uses these to mirror
// its localStorage cache to the server (subject = the proxy-injected identity).

export function fetchPreferences(signal?: AbortSignal): Promise<Record<string, unknown>> {
  return getJson<Record<string, unknown>>("/api/v1/preferences", signal);
}

export function putPreferences(values: Record<string, unknown>): Promise<Record<string, unknown>> {
  return sendJson<Record<string, unknown>>("/api/v1/preferences", "PUT", values);
}

// --- User login (Phase 3) ------------------------------------------------------------------------

export interface AuthConfig {
  login_enabled: boolean;
}

export interface LoginResult {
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

/** Whether password login is available (a signing secret is configured). Unauthenticated. */
export function fetchAuthConfig(signal?: AbortSignal): Promise<AuthConfig> {
  return getJson<AuthConfig>("/api/v1/auth/config", signal);
}

/** Raised on a login rejection so the UI can show the right message (429 vs bad credentials). */
export class LoginError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "LoginError";
  }
}

export async function loginRequest(
  tenantId: string,
  email: string,
  password: string,
): Promise<LoginResult> {
  const response = await fetch("/api/v1/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenant_id: tenantId, email, password }),
  });
  if (!response.ok) {
    if (response.status === 429) {
      throw new LoginError("Too many login attempts. Please wait and try again.", 429);
    }
    if (response.status === 503) {
      throw new LoginError("Login is not configured on this server.", 503);
    }
    throw new LoginError("Invalid tenant, email, or password.", response.status);
  }
  return (await response.json()) as LoginResult;
}

// ---- Knowledge graph: tiered resolution preview/run, manual unite & bulk review (#970, #973) ----

export interface KgResolutionCluster {
  canonical_id: string;
  canonical_label: string;
  canonical_value: string;
  alias_ids: string[];
  alias_labels: string[];
  alias_values?: string[];
  canonical_docs?: number;
  alias_docs?: number[];
  methods: string[];
  tier: string;
}

export interface KgResolutionReport {
  applied: boolean;
  person_node_count: number;
  merge_count: number;
  clusters: KgResolutionCluster[];
  review: KgMergeSuggestion[];
  adjudicated_count: number;
  auto_merged_groups?: number;
  auto_merged_aliases?: number;
}

async function postEntityJson<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    // Surface the backend's human-readable `detail` instead of a bare "Request failed (400)".
    // Keep the friendly session-expired text for auth failures; format 422 field-error arrays.
    if (response.status !== 401 && response.status !== 403) {
      try {
        const data = (await response.clone().json()) as { detail?: unknown };
        if (typeof data.detail === "string" && data.detail.trim()) {
          throw new Error(data.detail);
        }
        if (Array.isArray(data.detail)) {
          const msgs = data.detail
            .map((d: unknown) =>
              d && typeof d === "object" && "msg" in d
                ? String((d as { msg: unknown }).msg)
                : "",
            )
            .filter(Boolean);
          if (msgs.length) throw new Error(msgs.join("; "));
        }
      } catch (err) {
        if (err instanceof Error && err.message !== "" && !(err instanceof SyntaxError)) throw err;
      }
    }
    throw friendlyHttpError(response.status);
  }
  return (await response.json()) as T;
}

export async function previewKgResolution(
  opts: { use_llm?: boolean; max_llm_calls?: number } = {},
  signal?: AbortSignal,
): Promise<KgResolutionReport> {
  return postEntityJson<KgResolutionReport>(
    "/api/v1/entities/resolution/preview",
    { use_llm: opts.use_llm ?? false, max_llm_calls: opts.max_llm_calls ?? 200 },
    signal,
  );
}

export async function autoMergeSuggestedDuplicates(
  opts: { minDocsExclusive?: number; minSurvivorShareExclusive?: number } = {},
  signal?: AbortSignal,
): Promise<KgResolutionReport> {
  return postEntityJson<KgResolutionReport>(
    "/api/v1/entities/resolution/auto-merge",
    {
      min_docs_exclusive: opts.minDocsExclusive ?? 3,
      min_survivor_share_exclusive: opts.minSurvivorShareExclusive ?? 0.7,
    },
    signal,
  );
}

export interface ResolutionScheduleStatus {
  running: boolean;
  run_phase: string | null;
  run_progress: number;
  run_started_at: string | null;
  next_run_at: string | null;
  server_time: string;
  interval_seconds: number;
  guard_active: boolean;
  last_duration_ms: number | null;
  last_finished_at: string | null;
  last_scheduled_finished_at: string | null;
  last_merged_groups: number;
  last_merged_aliases: number;
  last_trigger: string | null;
  last_error: string | null;
  enabled: boolean;
}

export async function fetchResolutionScheduleStatus(
  signal?: AbortSignal,
): Promise<ResolutionScheduleStatus> {
  return getJson<ResolutionScheduleStatus>("/api/v1/entities/resolution/status", signal);
}

export async function runKgResolution(
  opts: { use_llm?: boolean; max_llm_calls?: number } = {},
): Promise<KgResolutionReport> {
  return postEntityJson<KgResolutionReport>(
    "/api/v1/entities/resolution/run",
    { use_llm: opts.use_llm ?? false, max_llm_calls: opts.max_llm_calls ?? 200 },
  );
}

export interface KgUniteResult {
  canonical: KgEntity;
  merged_count: number;
  skipped: number;
  warnings: string[];
}

export function uniteKgEntities(body: {
  canonical_id: string;
  alias_ids: string[];
  display_name?: string | null;
}): Promise<KgUniteResult> {
  return postEntityJson<KgUniteResult>("/api/v1/entities/unite", body);
}

export interface BulkMergeDecision {
  canonical_id: string;
  alias_id: string;
  action: "approve" | "reject";
  method?: string;
  score?: number;
  canonical_value?: string;
  alias_value?: string;
}

export function bulkMergeDecisions(
  decisions: BulkMergeDecision[],
): Promise<{ approved: number; rejected: number; skipped: number }> {
  return postEntityJson<{ approved: number; rejected: number; skipped: number }>(
    "/api/v1/entities/merge-suggestions/bulk",
    { decisions },
  );
}
