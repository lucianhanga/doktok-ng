import { useCallback, useEffect, useRef, useState } from "react";

import {
  addDocumentNote,
  assignDocumentTag,
  confidenceLevel,
  createTag,
  deleteDocumentNote,
  documentFileUrl,
  documentThumbnailUrl,
  fetchDocumentContent,
  fetchDocumentDetail,
  fetchDocumentEntities,
  fetchDocumentLayout,
  fetchDocumentNotes,
  fetchDocumentRecords,
  fetchDocumentRelations,
  fetchSimilarDocuments,
  fetchTags,
  formatBytes,
  formatDuration,
  formatMoneyMinor,
  formatSignedMoneyMinor,
  formatTokens,
  reingestDocument,
  renameDocument,
  resetDocumentTitle,
  rotateDocument,
  retryDocumentFeature,
  unassignDocumentTag,
  updateDocumentMetadata,
  type DocEntity,
  type DocumentDetailData,
  type DocumentNote,
  type DocumentRecordSummary,
  type DocumentRelations,
  type ExtractedRecord,
  type LayoutPage,
  type ProcessingStep,
  type ProcessingTelemetry,
  type SimilarDocument,
  type TagOut,
} from "./api";
import { AuthImg } from "./AuthImg";
import { downloadFile, openInNewTab } from "./authMedia";
import { ActionToast } from "./ActionToast";
import {
  applyLocalFavoriteChange,
  loadFavoriteDocIds,
  subscribeDocumentFavorites,
  writeDocumentFavorites,
} from "./documentFavorites";
import { DocumentActivityTimeline } from "./DocumentActivityTimeline";
import { DocumentPreviewModal, hasNormalizedPdf } from "./DocumentPreviewModal";
import { useBackLayer } from "./backLayers";
import { OcrBoxOverlay } from "./OcrBoxOverlay";
import { useMediaQuery } from "./hooks";
import {
  InspectorResizeHandle,
  LaptopContinuousPages,
  clampInspectorWidth,
  readInspectorWidth,
  saveInspectorWidth,
} from "./LaptopDocViewer";
import type { UiMode } from "./mode";
import { entityTypeMeta } from "./entityTypes";
import { currentUser } from "./session";
import { tagChipStyle, tagColor } from "./tagPalette";
import { useCallerInfo } from "./useCallerInfo";

type Tab = "content" | "text" | "info" | "entities" | "records" | "activity" | "notes" | "more";

// Named-entity types (PERSON/ORG/GPE/LOCATION/EMAIL/URL) get typed chips; CUSTOM_TOKEN is the
// keyword/tag set. Anything that is NOT a keyword is treated as a named entity, so an unexpected new
// type is surfaced rather than silently dropped.
const KEYWORD_TYPE = "CUSTOM_TOKEN";

// How many records to pull per page from the lazy records endpoint.
const RECORDS_PAGE_SIZE = 50;

const FEATURE_LABELS: Record<string, string> = {
  extract: "Text",
  chunk_embed: "RAG index",
  doc_metadata: "Metadata",
  doc_classify: "Categories",
  entities: "Entities",
  structured_records: "Records",
  thumbnail: "Thumbnail",
};

// Pipeline order for the per-step rows (IA decision). Features not listed here sort after these,
// alphabetically, so an unknown/new feature still appears rather than being dropped.
const STEP_ORDER = [
  "extract",
  "doc_metadata",
  "doc_classify",
  "entities",
  "ner",
  "structured_records",
  "chunk_embed",
  "thumbnail",
];

function stepRank(feature: string): number {
  const i = STEP_ORDER.indexOf(feature);
  return i === -1 ? STEP_ORDER.length : i;
}

type Outcome = { glyph: string; word: string; cls: string };

/** Map a feature status to a glyph + word + colour class. Glyph AND word are always shown so the
 * outcome never relies on colour alone (accessibility). */
function featureOutcome(status: string): Outcome {
  switch (status) {
    case "done":
      return { glyph: "✓", word: "done", cls: "proc-ok" };
    case "failed":
      return { glyph: "✗", word: "failed", cls: "proc-fail" };
    case "running":
      return { glyph: "…", word: "running", cls: "proc-run" };
    default:
      return { glyph: "•", word: status || "pending", cls: "proc-pending" };
  }
}

/** OCR outcome is driven by the telemetry field, never inferred. "not_needed" is neutral (skipping
 * OCR on a born-digital file is correct, not a success), so it is grey rather than green. */
function ocrOutcome(outcome: ProcessingTelemetry["ocr_outcome"]): Outcome {
  switch (outcome) {
    case "done":
      return { glyph: "✓", word: "done", cls: "proc-ok" };
    case "failed":
      return { glyph: "✗", word: "failed", cls: "proc-fail" };
    default:
      return { glyph: "—", word: "not needed", cls: "proc-neutral" };
  }
}

/** One processing-step row: label, outcome (glyph+word+colour), duration, tokens for LLM steps, and
 * (for real feature steps that have not completed) a subtle Retry control. Deep/rare fields (model,
 * attempts, error, timestamps) live behind a native <details>. */
function ProcStepRow({ step, onRetry }: { step: ProcessingStep; onRetry?: (feature: string) => void }) {
  const outcome = featureOutcome(step.status);
  const duration = formatDuration(step.duration_ms);
  const tokens = formatTokens(step.total_tokens);
  // Retry is offered only for real feature steps that have not completed (failed/pending/running),
  // matching the legacy `status !== "done"` rule. The synthetic Normalization/OCR rows pass no
  // onRetry, so they never show it.
  const canRetry = !!onRetry && step.status !== "done";
  // Expand whenever there is ANY extra detail to show, so each step can surface everything it knows.
  const hasDeep =
    !!step.model ||
    step.attempts > 0 ||
    !!step.last_error ||
    !!step.started_at ||
    !!step.completed_at ||
    step.duration_ms != null ||
    step.prompt_tokens != null ||
    step.answer_tokens != null ||
    step.total_tokens != null;
  const retryButton = canRetry ? (
    <button type="button" className="link-button proc-retry" onClick={() => onRetry?.(step.feature)}>
      Retry
    </button>
  ) : null;
  const row = (
    <span className="proc-row">
      <span className="proc-label">{step.label || step.feature}</span>
      <span className={`proc-outcome ${outcome.cls}`}>
        <span aria-hidden="true">{outcome.glyph}</span> {outcome.word}
      </span>
      {duration && <span className="proc-metric">{duration}</span>}
      {tokens && (
        <span className="proc-metric">
          {tokens}
          {step.estimated ? "*" : ""}
        </span>
      )}
      {/* Without a <details>, Retry lives in the flex row, right-aligned after the metrics. */}
      {!hasDeep && retryButton}
    </span>
  );
  if (!hasDeep) {
    return <li>{row}</li>;
  }
  // With a <details>, Retry sits as a sibling of the disclosure (not inside <summary>, so it cannot
  // toggle it) on the same baseline as the row.
  return (
    <li className={retryButton ? "proc-step-retryable" : undefined}>
      <details className="proc-details">
        <summary>{row}</summary>
        <dl className="proc-deep">
          <dt>Step</dt>
          <dd>{step.feature}</dd>
          <dt>Status</dt>
          <dd>{step.status}</dd>
          {step.duration_ms != null && (
            <>
              <dt>Duration</dt>
              <dd>
                {step.duration_ms.toLocaleString()} ms{step.estimated ? " (estimated)" : ""}
              </dd>
            </>
          )}
          {step.attempts > 0 && (
            <>
              <dt>Attempts</dt>
              <dd>{step.attempts}</dd>
            </>
          )}
          {step.model && (
            <>
              <dt>Model</dt>
              <dd>{step.model}</dd>
            </>
          )}
          {step.prompt_tokens != null && (
            <>
              <dt>Prompt tokens</dt>
              <dd>{step.prompt_tokens.toLocaleString()}</dd>
            </>
          )}
          {step.answer_tokens != null && (
            <>
              <dt>Answer tokens</dt>
              <dd>{step.answer_tokens.toLocaleString()}</dd>
            </>
          )}
          {step.total_tokens != null && (
            <>
              <dt>Total tokens</dt>
              <dd>
                {step.total_tokens.toLocaleString()}
                {step.estimated ? " (estimated)" : ""}
              </dd>
            </>
          )}
          {step.started_at && (
            <>
              <dt>Started</dt>
              <dd>
                <time dateTime={step.started_at}>{new Date(step.started_at).toLocaleString()}</time>
              </dd>
            </>
          )}
          {step.completed_at && (
            <>
              <dt>Completed</dt>
              <dd>
                <time dateTime={step.completed_at}>
                  {new Date(step.completed_at).toLocaleString()}
                </time>
              </dd>
            </>
          )}
          {step.last_error && (
            <>
              <dt>Error</dt>
              <dd className="proc-fail">{step.last_error}</dd>
            </>
          )}
        </dl>
      </details>
      {retryButton}
    </li>
  );
}

/** Card "Processing" telemetry: a summary strip (Ingested / Total time / Total tokens) plus a
 * Normalization (office only) -> OCR -> per-feature step breakdown. Degrades gracefully: any absent
 * field renders nothing, and a document with no telemetry shows nothing here. */
function ProcessingTelemetrySection({
  telemetry,
  onRetry,
  chunkCount,
  extractionMethod,
}: {
  telemetry: ProcessingTelemetry;
  onRetry?: (feature: string) => void;
  // Index + extraction facts (#732), from the detail payload (not the telemetry).
  chunkCount?: number;
  extractionMethod?: string;
}) {
  const ingested = telemetry.activated_at ?? telemetry.received_at;
  const totalTime = formatDuration(telemetry.total_duration_ms);
  const totalTokens = formatTokens(telemetry.total_tokens);
  const hasSummary =
    !!ingested ||
    !!totalTime ||
    !!totalTokens ||
    (chunkCount ?? 0) > 0 ||
    !!extractionMethod;

  const steps = telemetry.steps.slice().sort((a, b) => {
    const r = stepRank(a.feature) - stepRank(b.feature);
    return r !== 0 ? r : a.feature.localeCompare(b.feature);
  });

  // Normalization row only when the source was converted from another format (presence-driven, no
  // MIME guessing in the UI).
  const showNormalization = !!telemetry.normalized_from_mime;
  // OCR row whenever we have an outcome; the backend always sets one (defaults "not_needed").
  const ocr = ocrOutcome(telemetry.ocr_outcome);
  const ocrConfidence =
    telemetry.ocr_outcome === "done" && telemetry.ocr_confidence != null
      ? `${Math.round(telemetry.ocr_confidence * 100)}%`
      : null;

  return (
    <>
      {hasSummary && (
        <dl className="drp-metrics proc-summary">
          {ingested && (
            <>
              <dt>Ingested</dt>
              <dd>
                <time dateTime={ingested}>{new Date(ingested).toLocaleDateString()}</time>
              </dd>
            </>
          )}
          {totalTime && (
            <>
              <dt>Total time</dt>
              <dd>{totalTime}</dd>
            </>
          )}
          {totalTokens && (
            <>
              <dt>Total tokens</dt>
              <dd>{totalTokens}</dd>
            </>
          )}
          {(chunkCount ?? 0) > 0 && (
            <>
              <dt>Indexed</dt>
              <dd>
                {chunkCount!.toLocaleString()} chunk{chunkCount === 1 ? "" : "s"}
              </dd>
            </>
          )}
          {extractionMethod && (
            <>
              <dt>Extraction</dt>
              <dd>{extractionMethod}</dd>
            </>
          )}
        </dl>
      )}

      <ul className="proc-list proc-steps">
        {showNormalization && (
          <li>
            <span className="proc-row">
              <span className="proc-label">Normalization</span>
              <span className="proc-outcome proc-ok">
                <span aria-hidden="true">✓</span> done
              </span>
            </span>
          </li>
        )}
        <li>
          <span className="proc-row">
            <span className="proc-label">OCR</span>
            <span className={`proc-outcome ${ocr.cls}`}>
              <span aria-hidden="true">{ocr.glyph}</span> {ocr.word}
            </span>
            {ocrConfidence && <span className="proc-metric">{ocrConfidence}</span>}
          </span>
        </li>
        {steps.map((s) => (
          <ProcStepRow key={s.feature} step={s} onRetry={onRetry} />
        ))}
      </ul>
    </>
  );
}

/** First-page preview; falls back to a file-type glyph until the thumbnail feature produces one. */
function DocumentThumbnail({ id, title }: { id: string; title: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) {
    return (
      <div className="doc-thumb doc-thumb-fallback" aria-hidden="true">
        PDF
      </div>
    );
  }
  return (
    <AuthImg
      className="doc-thumb"
      src={documentThumbnailUrl(id)}
      alt={`First-page preview of ${title}`}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}

/** Confidence is shown as a WORD, never the raw decimal as truth. An UNSCORED row (confidence null)
 * shows NO chip at all - that is the honest state for today's never-scored rows. The numeric score
 * appears only as a secondary `title` tooltip. Low leads a "needs review" treatment. */
function ConfidenceChip({ confidence }: { confidence: number | null }) {
  const level = confidenceLevel(confidence);
  if (level === null) return null; // unscored -> no chip (correct/honest)
  const score = confidence != null ? `${Math.round(confidence * 100)}%` : "";
  const title = score ? `Confidence score ${score}` : undefined;
  if (level === "high") {
    return (
      <span className="conf-chip conf-high" title={title}>
        High
      </span>
    );
  }
  if (level === "medium") {
    return (
      <span className="conf-chip conf-medium" title={title}>
        Medium
      </span>
    );
  }
  return (
    <span className="conf-chip conf-low" title={title}>
      Low · needs review
    </span>
  );
}

/** Amount cell: signed + coloured by direction, with the +/- sign AND a debit/credit word so colour
 * is never the only channel. A null-direction row shows the bare amount; a null amount shows nothing. */
function RecordAmount({ record }: { record: ExtractedRecord }) {
  if (record.amount_minor == null) {
    return <span className="muted">—</span>;
  }
  const { amount_minor, currency, direction } = record;
  if (direction === "credit") {
    return (
      <span className="rec-amount rec-credit">
        {formatSignedMoneyMinor(amount_minor, currency)} <span className="rec-dir">credit</span>
      </span>
    );
  }
  if (direction === "debit") {
    return (
      <span className="rec-amount rec-debit">
        {formatSignedMoneyMinor(-amount_minor, currency)} <span className="rec-dir">debit</span>
      </span>
    );
  }
  return <span className="rec-amount">{formatMoneyMinor(amount_minor, currency)}</span>;
}

/** Per-currency totals card: the friendly "Net {amount} across {count} transactions" framing plus a
 * Spend / Refunds breakdown. Always per-currency - money is never summed across currencies. */
function RecordTotals({ summary }: { summary: DocumentRecordSummary }) {
  if (summary.by_currency.length === 0) return null;
  return (
    <div className="rec-totals-card">
      <h4>Totals</h4>
      <ul className="rec-totals-list">
        {summary.by_currency.map((c) => {
          const net = c.credit_minor - c.debit_minor;
          return (
            <li key={c.currency ?? "—"}>
              <p className="rec-net">
                Net{" "}
                <strong className={net < 0 ? "rec-debit" : "rec-credit"}>
                  {formatSignedMoneyMinor(net, c.currency)}
                </strong>{" "}
                across {c.count.toLocaleString()} transaction{c.count === 1 ? "" : "s"}
                {c.currency ? ` (${c.currency})` : ""}
              </p>
              <p className="rec-breakdown muted">
                Spend {formatMoneyMinor(c.debit_minor, c.currency)} · Refunds / Payments{" "}
                {formatMoneyMinor(c.credit_minor, c.currency)}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** The lazy Records tab: a per-currency totals card, a low-confidence filter (only when some rows
 * need review), and an offset-paginated table (cards on mobile via CSS). Records are fetched on
 * demand; the eager `summary` (from the detail payload) drives the totals + the review count. */
function RecordsTab({ id, summary }: { id: string; summary: DocumentRecordSummary }) {
  const [rows, setRows] = useState<ExtractedRecord[]>([]);
  const [nextOffset, setNextOffset] = useState<number | null>(0);
  const [state, setState] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [error, setError] = useState<string | null>(null);
  const [lowOnly, setLowOnly] = useState(false);

  const loadPage = useCallback(
    (offset: number) => {
      setState("loading");
      fetchDocumentRecords(id, { limit: RECORDS_PAGE_SIZE, offset })
        .then((page) => {
          setRows((prev) => (offset === 0 ? page.items : [...prev, ...page.items]));
          setNextOffset(page.next_offset);
          setState("ok");
          setError(null);
        })
        .catch((err: unknown) => {
          setError(err instanceof Error ? err.message : "unknown error");
          setState("error");
        });
    },
    [id],
  );

  // Load the first page once, when the tab mounts.
  useEffect(() => {
    loadPage(0);
  }, [loadPage]);

  const hasReview = summary.low_confidence_count > 0;
  const visible = lowOnly
    ? rows.filter((r) => confidenceLevel(r.confidence) === "low")
    : rows;

  return (
    <div className="doc-section rec-section">
      <RecordTotals summary={summary} />

      {hasReview && (
        <div className="rec-controls">
          <button
            type="button"
            className={lowOnly ? "active" : ""}
            aria-pressed={lowOnly}
            onClick={() => setLowOnly((v) => !v)}
          >
            Show low-confidence only
          </button>
          <span className="rec-review-count muted">
            {summary.low_confidence_count.toLocaleString()} need review
          </span>
        </div>
      )}

      {state === "error" && (
        <p role="alert" className="status-error">
          Could not load transactions: {error}
        </p>
      )}
      {state === "loading" && rows.length === 0 && <p role="status">Loading transactions…</p>}
      {state === "ok" && visible.length === 0 && (
        <p className="empty">
          {lowOnly ? "No low-confidence transactions in the loaded rows." : "No transactions."}
        </p>
      )}

      {visible.length > 0 && (
        <table className="rec-table">
          <caption className="sr-only">
            Extracted transactions. Totals are summarised per currency in the table footer.
          </caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Merchant</th>
              <th scope="col">Description</th>
              <th scope="col" className="rec-num">
                Amount
              </th>
              <th scope="col">Confidence</th>
              <th scope="col" className="rec-num">
                Page
              </th>
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => {
              const low = confidenceLevel(r.confidence) === "low";
              const merchant = r.merchant_normalized ?? r.merchant_raw;
              return (
                <tr key={r.id} className={low ? "rec-row-low" : undefined}>
                  <td data-label="Date">
                    {r.occurred_on ? (
                      <time dateTime={r.occurred_on}>{r.occurred_on}</time>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td data-label="Merchant">{merchant ?? <span className="muted">—</span>}</td>
                  <td data-label="Description">
                    {r.description ?? <span className="muted">—</span>}
                  </td>
                  <td data-label="Amount" className="rec-num">
                    <RecordAmount record={r} />
                  </td>
                  <td data-label="Confidence">
                    <ConfidenceChip confidence={r.confidence} />
                  </td>
                  <td data-label="Page" className="rec-num">
                    {r.source_page != null ? r.source_page.toLocaleString() : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
          {summary.by_currency.length > 0 && (
            <tfoot>
              {summary.by_currency.map((c) => {
                const net = c.credit_minor - c.debit_minor;
                return (
                  <tr key={c.currency ?? "—"}>
                    <th scope="row" colSpan={3}>
                      Net · {c.currency ?? "Unknown"} ({c.count.toLocaleString()} txn
                      {c.count === 1 ? "" : "s"})
                    </th>
                    <td
                      className={`rec-num rec-amount ${net < 0 ? "rec-debit" : "rec-credit"}`}
                      colSpan={3}
                    >
                      {formatSignedMoneyMinor(net, c.currency)}
                    </td>
                  </tr>
                );
              })}
            </tfoot>
          )}
        </table>
      )}

      {!lowOnly && nextOffset != null && (
        <button type="button" onClick={() => loadPage(nextOffset)} disabled={state === "loading"}>
          {state === "loading" ? "Loading…" : "Load more transactions"}
        </button>
      )}
    </div>
  );
}

/** Split the entity area into per-type groups of Named entities (friendly labels, counts, and
 * frequency badges, #538) and a separate neutral Keywords (CUSTOM_TOKEN) tag set. A filter field
 * narrows all groups live; type labels are always text, so colour is never the only channel. */
function EntitiesSplit({
  byType,
  entities,
}: {
  byType: { entity_type: string; count: number }[];
  entities: DocEntity[];
}) {
  const [filter, setFilter] = useState("");
  const needle = filter.trim().toLowerCase();
  const typeCounts = new Map(byType.map((b) => [b.entity_type, b.count]));
  const keywords = entities.filter((e) => e.entity_type === KEYWORD_TYPE);

  // Per-type groups built from the entities themselves (robust if the rollup misses a type),
  // types ordered by their rollup count (or group size) desc, entities by frequency desc.
  const namedTypes = [
    ...new Set(entities.filter((e) => e.entity_type !== KEYWORD_TYPE).map((e) => e.entity_type)),
  ];
  const groups = namedTypes
    .map((type) => ({
      type,
      count: typeCounts.get(type) ?? 0,
      items: entities
        .filter((e) => e.entity_type === type)
        .filter((e) => !needle || (e.normalized_value ?? "").toLowerCase().includes(needle))
        .sort(
          (a, z) =>
            z.frequency - a.frequency ||
            (a.normalized_value ?? "").localeCompare(z.normalized_value ?? ""),
        ),
    }))
    .sort(
      (a, z) =>
        (z.count || z.items.length) - (a.count || a.items.length) || a.type.localeCompare(z.type),
    );
  const visibleGroups = groups.filter((g) => !needle || g.items.length > 0);
  const namedCount = entities.length - keywords.length;

  return (
    <>
      {namedCount > 0 && (
        <section className="entity-group">
          <div className="entity-group-head">
            <h4>Named entities</h4>
            {entities.length > 6 && (
              <input
                type="search"
                aria-label="Filter entities"
                placeholder="Filter entities…"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            )}
          </div>
          {needle && visibleGroups.length === 0 && (
            <p className="muted">No entities match “{filter.trim()}”.</p>
          )}
          {visibleGroups.map((g) => (
            <section key={g.type} className="entity-type-group">
              <h5 className="entity-type-head">
                <span
                  className="entity-type-badge"
                  style={{ backgroundColor: entityTypeMeta(g.type).color }}
                  aria-hidden="true"
                >
                  {entityTypeMeta(g.type).badge}
                </span>
                {entityTypeMeta(g.type).label}{" "}
                <span className="muted">
                  ({(g.count || g.items.length).toLocaleString()})
                </span>
              </h5>
              <ul className="entity-chips">
                {g.items.map((e, i) => (
                  <li key={`${g.type}:${e.normalized_value}:${i}`}>
                    {e.normalized_value}
                    {e.frequency > 1 && (
                      <span className="tag-count muted"> ×{e.frequency.toLocaleString()}</span>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </section>
      )}
      {keywords.length > 0 && (
        <section className="entity-group">
          <h4>Keywords</h4>
          <p className="muted help-text">Salient terms extracted from the text.</p>
          <ul className="keyword-tags">
            {keywords.map((e, i) => (
              <li key={`kw:${e.normalized_value}:${i}`}>
                <span className="tag">{e.normalized_value}</span>
                {e.frequency > 1 && (
                  <span className="tag-count muted"> ×{e.frequency.toLocaleString()}</span>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

/** The document's tag row (#548): chips with remove (editor/admin), an add type-ahead over
 * existing tags, and create-new-inline (the duplicate path assigns the existing tag). Updates
 * are optimistic with rollback on error. Keyed by doc id so a doc change remounts it. */
function DocumentTagsRow({
  docId,
  initialTags,
  canEdit,
  onMutated,
}: {
  docId: string;
  initialTags: { id: string; name: string; color: string }[];
  canEdit: boolean;
  onMutated?: () => void;
}) {
  const [tags, setTags] = useState(initialTags);
  const [allTags, setAllTags] = useState<TagOut[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);

  // The full tag catalog is fetched lazily the first time the picker opens.
  useEffect(() => {
    if (adding && allTags === null) {
      fetchTags()
        .then(setAllTags)
        .catch(() => setAllTags([]));
    }
  }, [adding, allTags]);

  const assigned = new Set(tags.map((t) => t.id));
  const needle = draft.trim().toLowerCase();
  const suggestions = (allTags ?? []).filter(
    (t) => !assigned.has(t.id) && (!needle || t.name.toLowerCase().includes(needle)),
  );
  const isNew =
    needle.length > 0 &&
    !tags.some((t) => t.name.toLowerCase() === needle) &&
    !(allTags ?? []).some((t) => t.name.toLowerCase() === needle);

  function removeTag(tag: { id: string; name: string }) {
    const prev = tags;
    setTags((cur) => cur.filter((t) => t.id !== tag.id));
    setError(null);
    unassignDocumentTag(docId, tag.id)
      .then(() => onMutated?.())
      .catch((e: unknown) => {
        setTags(prev);
        setError(e instanceof Error ? e.message : "could not remove the tag");
      });
  }

  async function addTag(tag: { id: string; name: string; color: string }) {
    const prev = tags;
    setTags((cur) => [...cur, { id: tag.id, name: tag.name, color: tag.color }]);
    setDraft("");
    setAdding(false);
    setError(null);
    try {
      await assignDocumentTag(docId, tag.id);
      onMutated?.();
    } catch (e) {
      setTags(prev);
      setError(e instanceof Error ? e.message : "could not add the tag");
    }
  }

  async function createAndAdd(name: string) {
    const result = await createTag({ name, color: "slate" });
    if (result.ok) {
      await addTag(result.tag);
    } else if (result.code === "duplicate" && result.existing) {
      // Already exists (normalization dedup): assign the existing tag instead.
      const existing = (allTags ?? []).find((t) => t.id === result.existing!.id);
      await addTag({
        id: result.existing.id,
        name: result.existing.name,
        color: existing?.color ?? "slate",
      });
    } else {
      setError(result.code === "error" ? result.message : "could not create the tag");
    }
  }

  return (
    <div className="doc-tags-row" aria-label="Document tags">
      <span className="muted">Tags</span>
      {tags.map((t) => (
        <span key={t.id} className="tag-chip" style={tagChipStyle(t.color)}>
          <span
            className="tag-dot"
            style={{ backgroundColor: tagColor(t.color).dot }}
            aria-hidden="true"
          />
          {t.name}
          {canEdit && (
            <button
              type="button"
              className="tag-remove"
              aria-label={`Remove tag ${t.name}`}
              onClick={() => removeTag(t)}
            >
              ×
            </button>
          )}
        </span>
      ))}
      {tags.length === 0 && <span className="muted">—</span>}
      {canEdit && !adding && (
        <button type="button" className="link-button" onClick={() => setAdding(true)}>
          + tag
        </button>
      )}
      {canEdit && adding && (
        <span className="doc-tags-add">
          <input
            aria-label="Add tag"
            placeholder="Add tag…"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
          {(suggestions.length > 0 || isNew) && (
            <ul className="doc-tags-suggestions" role="listbox" aria-label="Tag suggestions">
              {suggestions.map((t) => (
                <li key={t.id} role="option" aria-selected="false">
                  <button type="button" onClick={() => void addTag(t)}>
                    <span className="tag-chip" style={tagChipStyle(t.color)}>
                      <span
                        className="tag-dot"
                        style={{ backgroundColor: tagColor(t.color).dot }}
                        aria-hidden="true"
                      />
                      {t.name}
                    </span>
                  </button>
                </li>
              ))}
              {isNew && (
                <li>
                  <button type="button" onClick={() => void createAndAdd(draft.trim())}>
                    Create “{draft.trim()}”
                  </button>
                </li>
              )}
            </ul>
          )}
          <button
            type="button"
            onClick={() => {
              setAdding(false);
              setDraft("");
            }}
          >
            Cancel
          </button>
        </span>
      )}
      {error && (
        <p role="alert" className="status-error">
          {error}
        </p>
      )}
    </div>
  );
}

function PencilIcon() {
  return (
    <svg
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 20h9" />
      <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </svg>
  );
}

export function DocumentDetail({
  id,
  mode = "advanced",
  onClose,
  onOpenDocument,
}: {
  id: string;
  mode?: UiMode;
  onClose: () => void;
  onOpenDocument?: (id: string) => void;
}) {
  const isPhone = useMediaQuery("(max-width: 640px)");
  const defaultTab: Tab = isPhone ? "content" : "info";
  const [data, setData] = useState<DocumentDetailData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>(defaultTab);
  const [visitedTabs, setVisitedTabs] = useState<ReadonlySet<Tab>>(() => new Set<Tab>([defaultTab]));
  const [previewOpen, setPreviewOpen] = useState(false);
  // Back closes the full-screen preview modal before closing the document detail (#1120).
  const closePreviewLayer = useBackLayer(previewOpen, () => setPreviewOpen(false), "doc-preview");
  const [starred, setStarred] = useState<boolean>(false);
  const [favError, setFavError] = useState<string | null>(null);
  const favOpSeq = useRef(0);
  useEffect(() => {
    let alive = true;
    const seqAtFetch = favOpSeq.current;
    loadFavoriteDocIds(true)
      .then((ids) => {
        if (alive && favOpSeq.current === seqAtFetch) setStarred(ids.has(id));
      })
      .catch(() => undefined);
    const unsub = subscribeDocumentFavorites(() => {
      loadFavoriteDocIds(false)
        .then((ids) => {
          if (alive) setStarred(ids.has(id));
        })
        .catch(() => undefined);
    });
    return () => {
      alive = false;
      unsub();
    };
  }, [id]);
  async function toggleFavoriteStar() {
    const next = !starred;
    favOpSeq.current += 1;
    setFavError(null);
    setStarred(next);
    applyLocalFavoriteChange([id], next);
    try {
      await writeDocumentFavorites([id], next);
    } catch (err) {
      setStarred(!next);
      applyLocalFavoriteChange([id], !next);
      setFavError(err instanceof Error ? err.message : "Could not update favorite");
    }
  }
  const [fullContent, setFullContent] = useState<string | null>(null);
  const [fullEntities, setFullEntities] = useState<DocEntity[] | null>(null);
  // Semantic neighbors (#730): null = loading/not requested, [] = none (section stays hidden).
  const [similar, setSimilar] = useState<SimilarDocument[] | null>(null);
  // KG footprint (#731): the document's canonical entities + relation triples (hidden when empty).
  const [relations, setRelations] = useState<DocumentRelations | null>(null);
  // Notes (#736): null = loading; the composer is editor-only, delete is author-or-admin.
  const [notes, setNotes] = useState<DocumentNote[] | null>(null);
  const [noteDraft, setNoteDraft] = useState("");
  const [noteSaving, setNoteSaving] = useState(false);
  const [noteError, setNoteError] = useState<string | null>(null);
  // Inline title rename (#537): editing state + in-flight save + per-attempt error.
  const [renaming, setRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [renameSaving, setRenameSaving] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [layoutPages, setLayoutPages] = useState<LayoutPage[]>([]);
  const [inlinePage, setInlinePage] = useState(1);
  const [inlineBoxes, setInlineBoxes] = useState(false);
  const [inlineImgFailed, setInlineImgFailed] = useState(false);
  const [inspectorWidth, setInspectorWidth] = useState<number>(() => readInspectorWidth());
  const laptopPageEls = useRef<Map<number, HTMLDivElement>>(new Map());
  const updateInspectorWidth = useCallback((next: number) => {
    const clamped = clampInspectorWidth(next);
    setInspectorWidth(clamped);
    saveInspectorWidth(clamped);
  }, []);
  const [previewExpanded, setPreviewExpanded] = useState(false);
  const [infoAcc, setInfoAcc] = useState({ sim: false, pipeline: false });
  const [moreOpen, setMoreOpen] = useState(false);
  const moreWrapRef = useRef<HTMLDivElement>(null);
  const moreBtnRef = useRef<HTMLButtonElement>(null);
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  // Location & Document Date inline editing (#1095).
  const [metaEditing, setMetaEditing] = useState<"location" | "document_date" | null>(null);
  const [locDraft, setLocDraft] = useState("");
  const [dateDraft, setDateDraft] = useState("");
  const [metaSaving, setMetaSaving] = useState(false);
  const [metaError, setMetaError] = useState<string | null>(null);
  const [metaErrorField, setMetaErrorField] = useState<"location" | "document_date" | null>(null);
  const [activityRefreshNonce, setActivityRefreshNonce] = useState(0);

  const load = useCallback(
    (signal?: AbortSignal) => {
      fetchDocumentDetail(id, signal)
        .then((d) => {
          setData(d);
          setError(null);
        })
        .catch((err: unknown) => {
          if (signal?.aborted) return;
          setError(err instanceof Error ? err.message : "unknown error");
        });
    },
    [id],
  );

  useEffect(() => {
    const c = new AbortController();
    load(c.signal);
    return () => c.abort();
  }, [load]);

  // Reset per-document view state when navigating between documents in place.
  useEffect(() => {
    const initial: Tab = isPhone ? "content" : "info";
    setTab(initial);
    setVisitedTabs(new Set<Tab>([initial]));
    setInlinePage(1);
    setInlineBoxes(false);
    setInlineImgFailed(false);
    setPreviewExpanded(false);
    setInfoAcc({ sim: false, pipeline: false });
    setMoreOpen(false);
    setLayoutPages([]);
    setRenaming(false);
    setFullContent(null);
    setFullEntities(null);
    setMetaEditing(null);
    setMetaError(null);
    setMetaErrorField(null);
  }, [id]);

  // Close overflow menu if UI mode or layout changes underneath it.
  useEffect(() => {
    setMoreOpen(false);
  }, [mode, isPhone]);

  // OCR geometry for the page preview (best-effort; empty for non-OCR documents).
  useEffect(() => {
    const c = new AbortController();
    fetchDocumentLayout(id, c.signal)
      .then((l) => {
        if (!c.signal.aborted) setLayoutPages(Array.isArray(l.pages) ? l.pages : []);
      })
      .catch(() => undefined);
    return () => c.abort();
  }, [id]);

  // Semantic neighbors (#730): fetched once per document, best-effort.
  useEffect(() => {
    setSimilar(null);
    let cancelled = false;
    fetchSimilarDocuments(id)
      .then((s) => {
        if (!cancelled) setSimilar(s);
      })
      .catch(() => {
        if (!cancelled) setSimilar([]);
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  // KG footprint (#731): fetched once per document, best-effort.
  useEffect(() => {
    setRelations(null);
    let cancelled = false;
    fetchDocumentRelations(id)
      .then((r) => {
        if (!cancelled) setRelations(r);
      })
      .catch(() => {
        if (!cancelled) setRelations({ entities: [], relations: [] });
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  // Notes (#736): fetched once per document.
  useEffect(() => {
    setNotes(null);
    let cancelled = false;
    fetchDocumentNotes(id)
      .then((n) => {
        if (!cancelled) setNotes(n);
      })
      .catch(() => {
        if (!cancelled) setNotes([]);
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  function activateTab(next: Tab) {
    setTab(next);
    setVisitedTabs((prev) => (prev.has(next) ? prev : new Set(prev).add(next)));
  }

  // --- Notes (#736) ---------------------------------------------------------

  function addNote() {
    const body = noteDraft.trim();
    if (!body || noteSaving) return;
    setNoteSaving(true);
    setNoteError(null);
    addDocumentNote(id, body)
      .then((n) => {
        setNotes((cur) => [n, ...(cur ?? [])]);
        setNoteDraft("");
        setActivityRefreshNonce((n) => n + 1);
      })
      .catch((e: unknown) =>
        setNoteError(e instanceof Error ? e.message : "could not add the note"),
      )
      .finally(() => setNoteSaving(false));
  }

  function removeNote(noteId: string) {
    deleteDocumentNote(id, noteId)
      .then(() => {
        setNotes((cur) => (cur ?? []).filter((n) => n.id !== noteId));
        setActivityRefreshNonce((n) => n + 1);
      })
      .catch((e: unknown) =>
        setNoteError(e instanceof Error ? e.message : "could not delete the note"),
      );
  }

  // Overflow menu: close on outside mousedown and on Escape (returning focus to trigger).
  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (e: MouseEvent) => {
      if (
        moreWrapRef.current &&
        e.target instanceof Node &&
        !moreWrapRef.current.contains(e.target)
      ) {
        setMoreOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setMoreOpen(false);
        moreBtnRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [moreOpen]);

  function retry(feature: string) {
    setActionError(null);
    retryDocumentFeature(id, feature)
      .then(() => {
        setActionError(null);
        load();
      })
      .catch((err: unknown) =>
        setActionError(
          `Could not retry ${feature}: ${err instanceof Error ? err.message : "unknown error"}`,
        ),
      );
  }

  function reingest() {
    setActionError(null);
    reingestDocument(id)
      .then(onClose)
      .catch((err: unknown) =>
        setActionError(err instanceof Error ? err.message : "could not re-ingest"),
      );
  }

  function reocr(profile: "standard" | "enhanced") {
    const note =
      profile === "enhanced"
        ? "Re-OCR with the Enhanced profile (slower: higher DPI + heavier models + orientation/unwarp)?"
        : "Re-OCR this document? It is re-processed from the original.";
    if (!window.confirm(note)) return;
    setActionError(null);
    reingestDocument(id, profile)
      .then(onClose)
      .catch((err: unknown) =>
        setActionError(err instanceof Error ? err.message : "could not re-OCR"),
      );
  }

  function rotateRight() {
    if (!window.confirm("Rotate 90° clockwise and re-process this document?")) return;
    setActionError(null);
    rotateDocument(id, 90)
      .then(onClose)
      .catch((err: unknown) =>
        setActionError(err instanceof Error ? err.message : "could not rotate"),
      );
  }

  function showFullText() {
    fetchDocumentContent(id)
      .then(setFullContent)
      .catch(() => undefined);
  }

  function showAllEntities() {
    fetchDocumentEntities(id)
      .then(setFullEntities)
      .catch(() => undefined);
  }

  // --- Inline title rename (#537) --------------------------------------------

  function startRename() {
    setRenameValue(doc?.title ?? "");
    setRenameError(null);
    setRenaming(true);
  }

  function saveRename() {
    const value = renameValue.trim();
    if (!value || renameSaving) return;
    setRenameSaving(true);
    setRenameError(null);
    renameDocument(id, value)
      .then((updated) => {
        setData((d) => (d ? { ...d, document: { ...d.document, ...updated } } : d));
        setRenaming(false);
        setActivityRefreshNonce((n) => n + 1);
      })
      .catch((err: unknown) =>
        setRenameError(err instanceof Error ? err.message : "could not rename"),
      )
      .finally(() => setRenameSaving(false));
  }

  function resetTitle() {
    if (renameSaving) return;
    setRenameSaving(true);
    setRenameError(null);
    resetDocumentTitle(id)
      .then((updated) => setData((d) => (d ? { ...d, document: { ...d.document, ...updated } } : d)))
      .catch((err: unknown) =>
        setRenameError(err instanceof Error ? err.message : "could not reset the title"),
      )
      .finally(() => setRenameSaving(false));
  }

  // --- Location & Document Date inline edit (#1095) --------------------------

  function startMetaEdit(field: "location" | "document_date") {
    setMetaError(null);
    setMetaErrorField(null);
    if (field === "location") setLocDraft(doc?.location ?? "");
    else setDateDraft(doc?.document_date ?? "");
    setMetaEditing(field);
  }

  function saveMeta(
    field: "location" | "document_date",
    body: {
      location?: string | null;
      document_date?: string | null;
      reset_location?: boolean;
      reset_document_date?: boolean;
    },
  ) {
    if (metaSaving) return;
    setMetaSaving(true);
    setMetaError(null);
    setMetaErrorField(field);
    updateDocumentMetadata(id, body)
      .then((updated) => {
        setData((d) => (d ? { ...d, document: { ...d.document, ...updated } } : d));
        setMetaEditing(null);
        setMetaError(null);
        setMetaErrorField(null);
        setActivityRefreshNonce((n) => n + 1);
      })
      .catch((err: unknown) => {
        setMetaErrorField(field);
        setMetaError(err instanceof Error ? err.message : "could not update metadata");
      })
      .finally(() => setMetaSaving(false));
  }

  const doc = data?.document ?? null;
  const title = doc?.title ?? doc?.original_filename ?? id.slice(0, 8);
  const user = currentUser();
  const callerInfo = useCallerInfo(user === null);
  const effectiveRole = user?.role ?? callerInfo?.role;
  const effectiveActorId = user?.id ?? callerInfo?.actor_id;
  const canWrite = effectiveRole ? effectiveRole !== "viewer" : user?.role !== "viewer";

  const featureRows = Array.isArray(data?.features) ? data.features : [];
  const categoryRows = Array.isArray(data?.categories) ? data.categories : [];
  const relEntities = Array.isArray(relations?.entities) ? relations.entities : [];
  const relTriples = Array.isArray(relations?.relations) ? relations.relations : [];
  const records = data?.records;
  const hasRecords = (records?.total ?? 0) > 0;
  const lowConfidenceCount = records?.low_confidence_count ?? 0;
  const isOcrKind =
    doc?.detected_mime === "application/pdf" || doc?.detected_mime?.startsWith("image/") === true;

  const pageCount =
    data?.processing?.page_count ??
    (typeof doc?.metadata?.page_count === "number" ? doc.metadata.page_count : undefined);
  const inlinePageCount = Math.max(
    typeof pageCount === "number" ? pageCount : 0,
    layoutPages.reduce((m, p) => Math.max(m, p.page_number), 0),
    1,
  );
  const safeInlinePage = Math.min(Math.max(1, inlinePage), inlinePageCount);

  useEffect(() => {
    if (inlinePage > inlinePageCount) setInlinePage(inlinePageCount);
  }, [inlinePage, inlinePageCount]);

  const visibleTabs: { key: Tab; label: string }[] = isPhone
    ? [
        { key: "content", label: "Content" },
        { key: "entities", label: `Entities (${data?.entities.total ?? 0})` },
        ...(hasRecords && records
          ? [{ key: "records" as Tab, label: `Records (${records.total.toLocaleString()})` }]
          : []),
        { key: "notes", label: `Notes (${notes?.length ?? 0})` },
        { key: "activity", label: "Activity" },
        ...(mode !== "simple" ? [{ key: "more" as Tab, label: "More" }] : []),
      ]
    : [
        { key: "info", label: "Info" },
        { key: "text", label: "Text" },
        { key: "entities", label: `Entities (${data?.entities.total ?? 0})` },
        ...(hasRecords && records
          ? [{ key: "records" as Tab, label: `Records (${records.total.toLocaleString()})` }]
          : []),
        { key: "activity", label: "Activity" },
        { key: "notes", label: `Notes (${notes?.length ?? 0})` },
      ];

  const visibleTabKeys = visibleTabs.map((t) => t.key).join(",");
  useEffect(() => {
    const valid = visibleTabKeys.split(",").filter(Boolean) as Tab[];
    if (valid.length === 0 || valid.includes(tab)) return;
    const fallback = (isPhone ? "content" : "info") as Tab;
    const next = valid.includes(fallback) ? fallback : valid[0];
    setTab(next);
    setVisitedTabs((prev) => (prev.has(next) ? prev : new Set(prev).add(next)));
  }, [visibleTabKeys, tab, isPhone]);

  function onTabKeyDown(e: React.KeyboardEvent, key: Tab) {
    const idx = visibleTabs.findIndex((t) => t.key === key);
    if (idx < 0) return;
    let nextIdx: number | null = null;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % visibleTabs.length;
    else if (e.key === "ArrowLeft")
      nextIdx = (idx - 1 + visibleTabs.length) % visibleTabs.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = visibleTabs.length - 1;
    if (nextIdx != null) {
      e.preventDefault();
      const nextKey = visibleTabs[nextIdx].key;
      activateTab(nextKey);
      tabRefs.current[nextKey]?.focus();
    }
  }

  const rawSizeBytes = doc?.metadata?.size_bytes;
  const sizeLabel =
    typeof rawSizeBytes === "number" && Number.isFinite(rawSizeBytes) && rawSizeBytes >= 0
      ? formatBytes(rawSizeBytes)
      : "";

  const subLine = doc
    ? [
        doc.original_filename,
        doc.detected_mime === "application/pdf"
          ? "PDF"
          : doc.detected_mime || null,
        typeof pageCount === "number" && pageCount > 0
          ? `${pageCount.toLocaleString()} page${pageCount === 1 ? "" : "s"}`
          : null,
        sizeLabel || null,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

  function runMenuAction(action: () => void) {
    setMoreOpen(false);
    action();
  }

  const fileVariantOpts = doc && hasNormalizedPdf(doc) && doc.detected_mime === "application/pdf"
    ? { variant: "normalized" as const }
    : {};
  const openUrl = documentFileUrl(id, fileVariantOpts);
  const downloadUrl = documentFileUrl(id, { ...fileVariantOpts, disposition: "attachment" });

  function handleOpenClick(e: React.MouseEvent<HTMLAnchorElement>) {
    e.preventDefault();
    openInNewTab(openUrl);
  }

  function handleDownloadClick(e: React.MouseEvent<HTMLAnchorElement>) {
    e.preventDefault();
    downloadFile(downloadUrl, doc?.original_filename ?? "document");
  }

  const factChips: { key: string; label: string; primary?: boolean }[] = [];
  for (const [idx, c] of (data?.categories ?? []).entries()) {
    factChips.push({ key: `cat:${c.id}`, label: c.name, primary: idx === 0 });
  }
  if (doc?.document_date) factChips.push({ key: "date", label: `Dated ${doc.document_date}` });
  if (doc?.location) factChips.push({ key: "loc", label: doc.location });
  if (data && data.entities.total > 0) {
    factChips.push({
      key: "entities",
      label: `${data.entities.total.toLocaleString()} entit${data.entities.total === 1 ? "y" : "ies"}`,
    });
  }
  for (const cur of records?.by_currency ?? []) {
    const net = cur.credit_minor - cur.debit_minor;
    factChips.push({
      key: `cur:${cur.currency ?? "—"}`,
      label: `Net ${formatSignedMoneyMinor(net, cur.currency)} · ${cur.count.toLocaleString()} txn${cur.count === 1 ? "" : "s"}`,
    });
  }
  if (typeof pageCount === "number" && pageCount > 0) {
    factChips.push({
      key: "pages",
      label: `${pageCount.toLocaleString()} page${pageCount === 1 ? "" : "s"}`,
    });
  }

  const lowTrustMessages: string[] = [];
  if (lowConfidenceCount > 0) {
    lowTrustMessages.push(
      lowConfidenceCount === 1
        ? "1 transaction is low-confidence — review before trusting these totals."
        : `${lowConfidenceCount.toLocaleString()} transactions are low-confidence — review before trusting these totals.`,
    );
  }

  function toggleAcc(key: "sim" | "pipeline") {
    setInfoAcc((cur) => ({ ...cur, [key]: !cur[key] }));
  }

  function renderMetaRow(field: "location" | "document_date") {
    if (!doc) return null;
    const isDate = field === "document_date";
    const label = isDate ? "Document date" : "Location";
    const value = isDate ? doc.document_date : doc.location;
    const manual = (isDate ? doc.document_date_source : doc.location_source) === "manual";
    const editing = metaEditing === field;
    const draft = isDate ? dateDraft : locDraft;
    const inputLabel = label;
    const draftBody = isDate
      ? { document_date: draft.trim() || null }
      : { location: draft.trim() || null };

    return (
      <div className="dv-l-row" data-field={field}>
        <dt className="dv-l-key">{label}</dt>
        <dd className="dv-l-val">
          {editing ? (
            <div className="dv-inline-edit">
              <input
                type={isDate ? "date" : "text"}
                className="dv-edit-input"
                aria-label={inputLabel}
                value={draft}
                disabled={metaSaving}
                placeholder={isDate ? "YYYY-MM-DD" : "Add location…"}
                onChange={(e) =>
                  isDate ? setDateDraft(e.target.value) : setLocDraft(e.target.value)
                }
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    saveMeta(field, draftBody);
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    setMetaEditing(null);
                    setMetaError(null);
                    setMetaErrorField(null);
                  }
                }}
              />
              <div className="dv-inline-edit-btns">
                <button
                  type="button"
                  className="dv-btn dv-btn-primary dv-btn-sm"
                  disabled={metaSaving}
                  onClick={() => saveMeta(field, draftBody)}
                >
                  {metaSaving ? "Saving…" : "Save"}
                </button>
                <button
                  type="button"
                  className="dv-btn dv-btn-sm"
                  disabled={metaSaving}
                  onClick={() => {
                    setMetaEditing(null);
                    setMetaError(null);
                    setMetaErrorField(null);
                  }}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="dv-btn dv-btn-ghost dv-btn-sm"
                  disabled={metaSaving}
                  onClick={() =>
                    saveMeta(field, isDate ? { document_date: null } : { location: null })
                  }
                >
                  Clear
                </button>
              </div>
            </div>
          ) : (
            <>
              <span
                className="dv-field-val"
                title={manual ? "Manually set — reprocessing keeps this value" : undefined}
              >
                {value ? value : <span className="muted dv-not-set">Not set</span>}
              </span>
              {canWrite && (
                <button
                  type="button"
                  className="dv-edit-btn"
                  aria-label={`Edit ${isDate ? "document date" : "location"}`}
                  title={`Edit ${isDate ? "document date" : "location"}`}
                  onClick={() => startMetaEdit(field)}
                >
                  <PencilIcon />
                </button>
              )}
              {manual && (
                <span
                  className="dv-manual-tag"
                  title="Manually set — reprocessing keeps this value"
                >
                  manual
                </span>
              )}
              {manual && canWrite && (
                <button
                  type="button"
                  className="link-button dv-meta-reset"
                  disabled={metaSaving}
                  onClick={() =>
                    saveMeta(
                      field,
                      isDate ? { reset_document_date: true } : { reset_location: true },
                    )
                  }
                >
                  reset to auto
                </button>
              )}
            </>
          )}
          {metaError && metaErrorField === field && (
            <p role="alert" className="status-error dv-meta-error">
              {metaError}
            </p>
          )}
        </dd>
      </div>
    );
  }

  function renderTitleBlock() {
    return (
      <div className="dv-title-block">
        {renaming ? (
          <span className="doc-rename dv-rename-form">
            <input
              aria-label="Document title"
              value={renameValue}
              disabled={renameSaving}
              onChange={(e) => setRenameValue(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") saveRename();
                if (e.key === "Escape") setRenaming(false);
              }}
            />
            <button
              type="button"
              className="dv-btn dv-btn-primary dv-btn-sm"
              disabled={renameSaving || !renameValue.trim()}
              onClick={saveRename}
            >
              {renameSaving ? "Saving…" : "Save"}
            </button>
            <button
              type="button"
              className="dv-btn dv-btn-sm"
              disabled={renameSaving}
              onClick={() => setRenaming(false)}
            >
              Cancel
            </button>
          </span>
        ) : (
          <div className="dv-title-line">
            <h2 className="dv-title-h" title={title}>
              {title}
            </h2>
            {doc && canWrite && (
              <button
                type="button"
                className="dv-edit-btn"
                aria-label="Rename document"
                title="Rename document"
                onClick={startRename}
              >
                <PencilIcon />
              </button>
            )}
          </div>
        )}
        {doc?.title_source === "manual" && !renaming && (
          <span className="doc-renamed dv-manual-wrap" title="Manually set — reprocessing keeps this value">
            renamed
            {canWrite && (
              <button
                type="button"
                className="link-button dv-meta-reset"
                disabled={renameSaving}
                onClick={resetTitle}
              >
                reset to auto
              </button>
            )}
          </span>
        )}
        {renameError && (
          <p role="alert" className="status-error">
            {renameError}
          </p>
        )}
      </div>
    );
  }

  function renderStatusPill() {
    if (!doc) return null;
    return (
      <span className={`badge status-pill status-${doc.status} dv-status-pill`}>
        <i aria-hidden="true" />
        {doc.status}
      </span>
    );
  }

  function renderFavoriteBtn() {
    if (!doc) return null;
    return (
      <>
        <button
          type="button"
          className={`dv-icon-btn dv-fav-btn${starred ? " is-starred" : ""}`}
          aria-pressed={starred}
          aria-label={starred ? "Remove from Favorites" : "Add to Favorites"}
          title={starred ? "Remove from Favorites" : "Add to Favorites"}
          onClick={() => void toggleFavoriteStar()}
        >
          {starred ? "★" : "☆"}
        </button>
        {favError && (
          <ActionToast
            open
            message={`Favorite update failed: ${favError}`}
            onClose={() => setFavError(null)}
            durationMs={5000}
            variant="danger"
          />
        )}
      </>
    );
  }

  function renderBanners() {
    if (!doc) return null;
    return (
      <div className="dv-banners">
        {doc.status === "duplicate" && doc.duplicate_of && (
          <div className="dv-banner dv-banner-purple" role="status">
            <span className="dv-banner-txt">
              This document is a duplicate of an already-ingested document.
            </span>
            <div className="dv-banner-act">
              <button
                type="button"
                className="dv-btn dv-btn-sm"
                onClick={() => onOpenDocument?.(doc.duplicate_of as string)}
              >
                Open original →
              </button>
            </div>
          </div>
        )}
        {doc.status === "failed" && (
          <div className="dv-banner dv-banner-danger doc-failed-banner" role="status">
            <span className="dv-banner-txt">
              <strong className="dv-fail-strong">Ingestion failed for this document.</strong>{" "}
              {sizeLabel && (
                <span className="muted doc-failed-size">{sizeLabel} file size · </span>
              )}
              <span className="muted">partial OCR / metadata preserved</span>
            </span>
            {canWrite && (
              <div className="dv-banner-act">
                <button
                  type="button"
                  className="dv-btn dv-btn-primary dv-btn-sm"
                  onClick={reingest}
                >
                  Re-ingest
                </button>
              </div>
            )}
          </div>
        )}
        {doc.unidentifiable === true && (
          <div className="dv-banner dv-banner-warn" role="status">
            <span className="dv-banner-txt trust-strip trust-strip-warning">
              Needs attention — DokTok could not confidently identify this document.
            </span>
            {canWrite && (
              <div className="dv-banner-act">
                <button
                  type="button"
                  className="dv-btn dv-btn-sm"
                  onClick={() => reocr("enhanced")}
                >
                  Re-OCR enhanced
                </button>
                <button type="button" className="dv-btn dv-btn-sm" onClick={reingest}>
                  Reprocess
                </button>
              </div>
            )}
          </div>
        )}
        {doc.status === "processing" && (
          <div className="dv-banner dv-banner-info" role="status">
            <span className="dv-banner-txt">
              Processing document — OCR &amp; feature enrichment running…
            </span>
          </div>
        )}
        {doc.status === "quarantined" && (
          <div className="dv-banner dv-banner-warn" role="status">
            <span className="dv-banner-txt">Quarantined — held for review.</span>
          </div>
        )}
      </div>
    );
  }

  function renderMoreMenu(up: boolean, scope: "phone" | "laptop") {
    if (!moreOpen || !doc) return null;
    return (
      <div
        role="group"
        id="doc-more-actions-group"
        aria-label="More actions"
        className={`doc-more-menu dv-more-menu${up ? " dv-up" : ""}`}
      >
        <a
          className="dv-menu-item"
          href={downloadUrl}
          download={doc.original_filename}
          onClick={(e) => {
            setMoreOpen(false);
            handleDownloadClick(e);
          }}
        >
          Download
        </a>
        {scope === "laptop" && (
          <a
            className="dv-menu-item"
            href={openUrl}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => {
              e.preventDefault();
              runMenuAction(() => openInNewTab(openUrl));
            }}
          >
            Open in new tab ↗
          </a>
        )}
        {canWrite && isOcrKind && (scope === "phone" || mode === "simple") && (
          <>
            <div className="dv-menu-sep" role="separator" />
            <button
              type="button"
              className="dv-menu-item"
              onClick={() => runMenuAction(rotateRight)}
            >
              Rotate right ↻
            </button>
            <button
              type="button"
              className="dv-menu-item"
              onClick={() => runMenuAction(() => reocr("standard"))}
            >
              Re-OCR
            </button>
            <button
              type="button"
              className="dv-menu-item"
              onClick={() => runMenuAction(() => reocr("enhanced"))}
            >
              Re-OCR enhanced
            </button>
          </>
        )}
        {canWrite && (
          <>
            <div className="dv-menu-sep" role="separator" />
            <button
              type="button"
              className="dv-menu-item"
              onClick={() => runMenuAction(reingest)}
            >
              Re-ingest
            </button>
          </>
        )}
      </div>
    );
  }

  function renderMoreWrap(scope: "phone" | "laptop", up: boolean) {
    return (
      <div className="doc-more-wrap dv-more-wrap" ref={moreWrapRef}>
        <button
          ref={moreBtnRef}
          type="button"
          className={scope === "phone" ? "dv-btn dv-more-btn" : "dv-icon-btn dv-more-btn"}
          aria-label="More actions"
          aria-expanded={moreOpen}
          aria-controls="doc-more-actions-group"
          onClick={() => setMoreOpen((v) => !v)}
        >
          ⋯
        </button>
        {renderMoreMenu(up, scope)}
      </div>
    );
  }

  function renderFactChips() {
    if (factChips.length === 0) return null;
    return (
      <ul className="fact-ribbon dv-chips" aria-label="Key facts">
        {factChips.map((f) => (
          <li key={f.key} className={f.primary ? "chip chip-primary" : "chip"}>
            {f.label}
            {f.primary && <span className="chip-primary-mark"> · primary</span>}
          </li>
        ))}
      </ul>
    );
  }

  function renderTagsAndFacts() {
    if (!doc || !data) return null;
    return (
      <div className="dv-tags-facts">
        {renderFactChips()}
        <DocumentTagsRow
          key={doc.id}
          docId={doc.id}
          initialTags={data.tags ?? []}
          canEdit={canWrite}
          onMutated={() => setActivityRefreshNonce((n) => n + 1)}
        />
        {lowTrustMessages.length > 0 && (
          <p role="status" aria-live="polite" className="trust-strip dv-trust-strip">
            {lowTrustMessages.join(" · ")}
          </p>
        )}
      </div>
    );
  }

  function renderPagerButtons() {
    return (
      <>
        <button
          type="button"
          className="dv-btn dv-btn-sm dv-pg-btn"
          aria-label="Previous page"
          disabled={safeInlinePage <= 1}
          onClick={() => setInlinePage((n) => Math.max(1, n - 1))}
        >
          ‹
        </button>
        <span className="dv-page-label">{safeInlinePage} / {inlinePageCount}</span>
        <button
          type="button"
          className="dv-btn dv-btn-sm dv-pg-btn"
          aria-label="Next page"
          disabled={safeInlinePage >= inlinePageCount}
          onClick={() => setInlinePage((n) => Math.min(inlinePageCount, n + 1))}
        >
          ›
        </button>
      </>
    );
  }

  function renderPreviewControls() {
    return (
      <>
        {layoutPages.length > 0 && (
          <button
            type="button"
            className="dv-btn dv-btn-sm"
            aria-pressed={inlineBoxes}
            onClick={() => setInlineBoxes((v) => !v)}
          >
            Text regions
          </button>
        )}
        <button
          type="button"
          className="dv-btn dv-btn-sm dv-btn-primary"
          onClick={() => setPreviewOpen(true)}
        >
          Expand ⤢
        </button>
      </>
    );
  }

  function renderPageImage() {
    return inlineImgFailed ? (
      <DocumentThumbnail id={id} title={title} />
    ) : (
      <div className="dv-paper">
        <OcrBoxOverlay
          embedded
          docId={id}
          pages={layoutPages}
          pageNumber={safeInlinePage}
          showBoxes={inlineBoxes}
          onImageError={() => setInlineImgFailed(true)}
        />
      </div>
    );
  }

  function goToLaptopPage(page: number) {
    const clamped = Math.min(inlinePageCount, Math.max(1, page));
    setInlinePage(clamped);
    const el = laptopPageEls.current.get(clamped);
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function renderPhonePreviewStrip() {
    return (
      <div className="dv-prev-strip">
        <button
          type="button"
          className="dv-prev-strip-head"
          aria-expanded={previewExpanded}
          onClick={() => setPreviewExpanded((v) => !v)}
        >
          <span className="dv-prev-strip-title">
            <span
              className="dv-chev"
              data-open={previewExpanded}
              aria-hidden="true"
            >
              ›
            </span>
            Page preview
          </span>
          <span className="muted dv-prev-strip-meta">
            Page {safeInlinePage} / {inlinePageCount}
          </span>
        </button>
        {previewExpanded && (
          <div className="dv-prev-strip-body">
            <div className="dv-prev-bar">
              <div className="dv-pager">{renderPagerButtons()}</div>
              <div className="dv-pv-ctrls">{renderPreviewControls()}</div>
            </div>
            <div className="dv-prev-stage">{renderPageImage()}</div>
          </div>
        )}
      </div>
    );
  }

  function renderTextBlock() {
    return (
      <div className="dv-text-block">
        {data && data.content.length === 0 ? (
          <p className="empty">No extracted text.</p>
        ) : data ? (
          <>
            <pre className="content dv-ocr-text" aria-label="Document content">
              {fullContent ?? data.content.excerpt}
            </pre>
            {fullContent === null &&
              data.content.length > data.content.excerpt.length && (
                <button type="button" className="dv-btn dv-btn-sm" onClick={showFullText}>
                  Show full text ({data.content.length.toLocaleString()} chars)
                </button>
              )}
          </>
        ) : null}
      </div>
    );
  }

  function renderSimilarList() {
    return (
      <ul className="doc-similar-list dv-sim-list">
        {(similar ?? []).map((s) => (
          <li key={s.document_id} className="dv-sim-row">
            {onOpenDocument ? (
              <button
                type="button"
                className="link-button dv-sim-link"
                onClick={() => onOpenDocument(s.document_id)}
              >
                {s.title ?? s.original_filename}
              </button>
            ) : (
              <span>{s.title ?? s.original_filename}</span>
            )}
            <span className="doc-similar-score muted" title="embedding similarity">
              {Math.round(s.score * 100)}%
            </span>
          </li>
        ))}
      </ul>
    );
  }

  function renderEntitiesPanel() {
    if (!data || !doc) return null;
    return (
      <div className="doc-section dv-section dv-entities-panel">
        {doc.status === "failed" && (
          <p className="muted dv-partial-note">
            Partial entities extracted before failure — still searchable.
          </p>
        )}
        {doc.status === "processing" && (
          <p className="muted dv-partial-note">
            Partial entities so far — processing still running…
          </p>
        )}
        {data.entities.total === 0 ? (
          <p className="empty">No entities extracted.</p>
        ) : (
          <>
            <EntitiesSplit
              byType={data.entities.by_type}
              entities={fullEntities ?? data.entities.top}
            />
            {fullEntities === null &&
              data.entities.total > data.entities.top.length && (
                <button type="button" className="dv-btn dv-btn-sm" onClick={showAllEntities}>
                  Show all {data.entities.total} entities
                </button>
              )}
          </>
        )}
        {(relEntities.length > 0 || relTriples.length > 0) && (
            <section className="entity-group doc-relations">
              <h4>Relations</h4>
              {relEntities.some(
                (e) => e.mention_value !== e.node_label,
              ) && (
                <p className="muted doc-relations-canonical">
                  Canonical names:{" "}
                  {relEntities
                    .filter((e) => e.mention_value !== e.node_label)
                    .map((e) => `${e.mention_value} → ${e.node_label}`)
                    .join(" · ")}
                </p>
              )}
              {relTriples.length > 0 && (
                <ul className="doc-relations-list">
                  {relTriples.map((r, i) => (
                    <li
                      key={`${r.subject}:${r.predicate}:${r.object}:${i}`}
                    >
                      <strong>{r.subject}</strong>{" "}
                      <span className="doc-relation-predicate">
                        {r.predicate.toLowerCase().replace(/_/g, " ")}
                      </span>{" "}
                      <strong>{r.object}</strong>
                      {r.evidence_count > 1 && (
                        <span className="tag-count muted">
                          {" "}
                          ×{r.evidence_count.toLocaleString()}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
      </div>
    );
  }

  function renderNotesPanel() {
    return (
      <div className="doc-section doc-notes dv-section">
        {canWrite && (
          <div className="doc-note-composer">
            <textarea
              aria-label="New note"
              placeholder="Add a note about this document…"
              rows={3}
              value={noteDraft}
              onChange={(e) => setNoteDraft(e.target.value)}
            />
            <button
              type="button"
              className="dv-btn dv-btn-primary"
              disabled={noteSaving || !noteDraft.trim()}
              onClick={addNote}
            >
              {noteSaving ? "Adding…" : "Add note"}
            </button>
            <p className="muted help-text">
              Notes are indexed — add plate numbers, correct spellings or keywords to make this document easier to find in Search and Chat.
            </p>
          </div>
        )}
        {noteError && (
          <p role="alert" className="status-error">
            {noteError}
          </p>
        )}
        {notes === null ? (
          <p role="status">Loading notes…</p>
        ) : notes.length === 0 ? (
          <p className="empty">No notes yet.</p>
        ) : (
          <ul className="doc-notes-list">
            {notes.map((n) => (
              <li key={n.id} className="doc-note">
                <p className="doc-note-head muted">
                  <strong>{n.author_email}</strong> ·{" "}
                  <time dateTime={n.created_at} title={n.created_at}>
                    {new Date(n.created_at).toLocaleString()}
                  </time>
                  {canWrite && (n.author_id === effectiveActorId || effectiveRole === "admin") && (
                    <button
                      type="button"
                      className="link-button doc-note-delete"
                      aria-label={`Delete note by ${n.author_email}`}
                      onClick={() => removeNote(n.id)}
                    >
                      Delete
                    </button>
                  )}
                </p>
                <p className="doc-note-body">{n.body}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  function renderPipeline() {
    if (!data) return null;
    return (
      <section className="dv-pipeline doc-processing-section" aria-label="Pipeline diagnostics">
        <h3 className="dv-pipe-heading">Processing</h3>
        {data.processing ? (
          <ProcessingTelemetrySection
            telemetry={data.processing}
            onRetry={canWrite ? retry : undefined}
            chunkCount={data.chunk_count}
            extractionMethod={data.extraction?.method || undefined}
          />
        ) : (
          <ul className="proc-list">
            {featureRows.map((f) => (
              <li key={f.feature}>
                <span className="proc-label">
                  {FEATURE_LABELS[f.feature] ?? f.feature}
                </span>
                <span
                  className={`badge status-${f.status}`}
                  title={f.last_error ?? undefined}
                >
                  {f.status}
                </span>
                {canWrite && f.status !== "done" && (
                  <button
                    type="button"
                    className="link-button proc-retry"
                    onClick={() => retry(f.feature)}
                  >
                    Retry
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    );
  }

  function renderInfoPanel() {
    if (!data || !doc) return null;
    const catLabel =
      categoryRows.length > 0
        ? categoryRows.map((c, i) => (i === 0 ? `${c.name} (primary)` : c.name)).join(", ")
        : "—";
    const pagesDd = String(doc.metadata?.page_count ?? pageCount ?? "-");
    const chunkCount = data.chunk_count ?? 0;
    const chunkFeatureDone = featureRows.some(
      (f) => f.feature === "chunk_embed" && f.status === "done",
    );
    const indexedLabel =
      chunkCount > 0 || chunkFeatureDone
        ? "indexed"
        : doc.status === "processing"
          ? "indexing…"
          : "—";
    return (
      <div className="dv-info-panel">
        {doc.summary ? (
          <p className="dv-summary">{doc.summary}</p>
        ) : (
          <p className="dv-summary muted">No summary yet.</p>
        )}

        <div className="dv-info-actions">
          <button
            type="button"
            className="dv-btn dv-btn-primary"
            onClick={() => setPreviewOpen(true)}
          >
            Preview
          </button>
          <a
            className="dv-btn"
            href={openUrl}
            target="_blank"
            rel="noopener noreferrer"
            onClick={handleOpenClick}
          >
            Open ↗
          </a>
          <a
            className="dv-btn"
            href={downloadUrl}
            download={doc.original_filename}
            onClick={handleDownloadClick}
          >
            Download
          </a>
        </div>

        {mode === "advanced" && canWrite && isOcrKind && (
          <div className="dv-adv-direct">
            <button
              type="button"
              className="dv-btn dv-btn-ghost"
              onClick={rotateRight}
              title="Rotate 90° clockwise + re-OCR"
            >
              Rotate right ↻
            </button>
            <button
              type="button"
              className="dv-btn dv-btn-ghost"
              onClick={() => reocr("standard")}
              title="Re-run OCR from the original"
            >
              Re-OCR
            </button>
            <button
              type="button"
              className="dv-btn dv-btn-ghost"
              onClick={() => reocr("enhanced")}
              title="Slower, higher-quality OCR: higher DPI + heavier models + orientation/unwarp"
            >
              Re-OCR enhanced
            </button>
          </div>
        )}

        {renderTagsAndFacts()}

        <dl className="dv-ledger">
          {renderMetaRow("document_date")}
          {renderMetaRow("location")}
          <div className="dv-l-row">
            <dt className="dv-l-key">Category</dt>
            <dd className="dv-l-val">{catLabel}</dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Size</dt>
            <dd className="dv-l-val">{sizeLabel || "—"}</dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Pages</dt>
            <dd className="dv-l-val">{pagesDd}</dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Source file</dt>
            <dd className="dv-l-val" title={doc.original_filename}>
              {doc.original_filename}
            </dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Type</dt>
            <dd className="dv-l-val">{doc.detected_mime ?? "-"}</dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Ingested</dt>
            <dd className="dv-l-val">{doc.ingested_at ? doc.ingested_at.slice(0, 10) : "-"}</dd>
          </div>
          <div className="dv-l-row">
            <dt className="dv-l-key">Indexed</dt>
            <dd className="dv-l-val">
              <span className={indexedLabel === "indexed" ? "dv-ok" : indexedLabel === "indexing…" ? "dv-warn" : "muted"}>
                {indexedLabel}
              </span>
            </dd>
          </div>
        </dl>

        <div className="dv-acc-list">
          {similar !== null && similar.length > 0 && (
            <div className="dv-acc-item">
              <button
                type="button"
                className="dv-acc-head"
                aria-expanded={infoAcc.sim}
                onClick={() => toggleAcc("sim")}
              >
                <span>Similar documents</span>
                <span className="dv-acc-meta muted">
                  {similar.length}
                  <span className="dv-acc-chev" aria-hidden="true">
                    {infoAcc.sim ? "▾" : "›"}
                  </span>
                </span>
              </button>
              {infoAcc.sim && <div className="dv-acc-body">{renderSimilarList()}</div>}
            </div>
          )}

          {mode === "advanced" && (
            <div className="dv-acc-item">
              <button
                type="button"
                className="dv-acc-head"
                aria-expanded={infoAcc.pipeline}
                onClick={() => toggleAcc("pipeline")}
              >
                <span>Pipeline stages</span>
                <span className="dv-acc-meta muted">
                  {data.processing?.steps?.length ?? featureRows.length}
                  <span className="dv-acc-chev" aria-hidden="true">
                    {infoAcc.pipeline ? "▾" : "›"}
                  </span>
                </span>
              </button>
              {infoAcc.pipeline && <div className="dv-acc-body">{renderPipeline()}</div>}
            </div>
          )}
        </div>

        {mode === "simple" && (
          <p className="muted dv-simple-hint">
            Switch to Advanced in the header for pipeline diagnostics and OCR tools.
          </p>
        )}
      </div>
    );
  }

  function renderPanel(key: Tab) {
    switch (key) {
      case "content":
        return (
          <div className="dv-content-panel">
            {renderTextBlock()}
            {similar !== null && similar.length > 0 && (
              <section className="dv-sim-section" aria-label="Similar documents">
                <h3 className="dv-sect-h">Similar documents</h3>
                {renderSimilarList()}
              </section>
            )}
          </div>
        );
      case "text":
        return <div className="dv-section">{renderTextBlock()}</div>;
      case "info":
        return renderInfoPanel();
      case "entities":
        return renderEntitiesPanel();
      case "records":
        return records ? <RecordsTab id={id} summary={records} /> : null;
      case "activity":
        return (
          <div className="dv-section">
            <DocumentActivityTimeline
              documentId={id}
              mode={mode}
              variant={isPhone ? "spine" : "dayGroups"}
              active={tab === "activity"}
              refreshNonce={activityRefreshNonce}
            />
          </div>
        );
      case "notes":
        return renderNotesPanel();
      case "more":
        return (
          <div className="dv-section dv-more-panel">
            {canWrite && (
              <div className="dv-adv-direct">
                {isOcrKind && (
                  <>
                    <button type="button" className="dv-btn" onClick={rotateRight}>
                      Rotate right ↻
                    </button>
                    <button type="button" className="dv-btn" onClick={() => reocr("standard")}>
                      Re-OCR
                    </button>
                    <button type="button" className="dv-btn" onClick={() => reocr("enhanced")}>
                      Re-OCR enhanced
                    </button>
                  </>
                )}
                <button type="button" className="dv-btn" onClick={reingest}>
                  Reprocess
                </button>
              </div>
            )}
            {renderPipeline()}
          </div>
        );
      default:
        return null;
    }
  }

  const tabsBar = (
    <div className="dv-tabs" role="tablist" aria-label="Document sections">
      {visibleTabs.map((t) => (
        <button
          key={t.key}
          ref={(el) => {
            tabRefs.current[t.key] = el;
          }}
          type="button"
          role="tab"
          id={`doc-tab-${t.key}`}
          aria-selected={tab === t.key}
          aria-controls={`doc-panel-${t.key}`}
          tabIndex={tab === t.key ? 0 : -1}
          className={`dv-tab${tab === t.key ? " active" : ""}`}
          onClick={() => activateTab(t.key)}
          onKeyDown={(e) => onTabKeyDown(e, t.key)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );

  const panels = (
    <div className="dv-panels">
      {visibleTabs.map((t) => (
        <div
          key={t.key}
          role="tabpanel"
          id={`doc-panel-${t.key}`}
          aria-labelledby={`doc-tab-${t.key}`}
          hidden={tab !== t.key}
          className="dv-tabpanel"
        >
          {(visitedTabs.has(t.key) ||
            (t.key !== "records" && t.key !== "activity")) &&
            renderPanel(t.key)}
        </div>
      ))}
    </div>
  );

  return (
    <section
      aria-label="Document detail"
      className="panel doc-card doc-detail dv-root"
      data-layout={isPhone ? "phone-a" : "laptop-c"}
      data-mode={mode}
      data-status={doc?.status ?? undefined}
    >
      {(!data || !doc) && (
        <div className="dv-back-row dv-back-row-solo">
          <button type="button" className="dv-back link-button" onClick={onClose}>
            ← Back to documents
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className="status-error dv-load-error">
          Could not load document: {error}
        </p>
      )}
      {actionError && (
        <p role="alert" className="status-error dv-action-error">
          {actionError}
        </p>
      )}
      {!data && !error && <p role="status" className="dv-loading">Loading document…</p>}

      {data && doc && isPhone && (
        <div className="dv-phone">
          <div className="dv-phone-scroll">
            <div className="dv-back-row">
              <button type="button" className="dv-back link-button" onClick={onClose}>
                ← Back to documents
              </button>
              <div className="dv-back-right">
                {renderStatusPill()}
                {renderFavoriteBtn()}
              </div>
            </div>
            {renderTitleBlock()}
            <p className="doc-detail-sub dv-subline">
              {subLine}
              {!canWrite && <span className="doc-readonly-hint"> · viewer (read-only)</span>}
            </p>
            {renderBanners()}
            {renderPhonePreviewStrip()}
            {doc.summary ? (
              <p className="dv-summary">{doc.summary}</p>
            ) : (
              <p className="dv-summary muted">No summary yet.</p>
            )}
            <dl className="dv-ledger">
              {renderMetaRow("document_date")}
              {renderMetaRow("location")}
            </dl>
            {renderTagsAndFacts()}
            <div className="dv-tabs-sticky">{tabsBar}</div>
            {panels}
          </div>
          <div className="dv-phone-bottom" role="region" aria-label="Document actions">
            <button
              type="button"
              className="dv-btn dv-btn-primary dv-bottom-btn"
              onClick={() => setPreviewOpen(true)}
            >
              Preview
            </button>
            <a
              className="dv-btn dv-bottom-btn"
              href={openUrl}
              target="_blank"
              rel="noopener noreferrer"
              onClick={handleOpenClick}
            >
              Open ↗
            </a>
            {renderMoreWrap("phone", true)}
          </div>
        </div>
      )}

      {data && doc && !isPhone && (
        <div
          className="dv-c-laptop"
          style={{ "--dv-insp-w": `${inspectorWidth}px` } as React.CSSProperties}
        >
          <section className="dv-c-stage" aria-label="Page canvas">
            <div className="dv-c-canvas-bar">
              <div className="dv-pager">
                <button
                  type="button"
                  className="dv-btn dv-btn-sm dv-pg-btn"
                  aria-label="Previous page"
                  disabled={safeInlinePage <= 1}
                  onClick={() => goToLaptopPage(safeInlinePage - 1)}
                >
                  ‹
                </button>
                <span className="dv-page-label">{safeInlinePage} / {inlinePageCount}</span>
                <button
                  type="button"
                  className="dv-btn dv-btn-sm dv-pg-btn"
                  aria-label="Next page"
                  disabled={safeInlinePage >= inlinePageCount}
                  onClick={() => goToLaptopPage(safeInlinePage + 1)}
                >
                  ›
                </button>
                {inlinePageCount > 1 && (
                  <select
                    className="dv-jump-select"
                    aria-label="Jump to page"
                    value={safeInlinePage}
                    onChange={(e) => goToLaptopPage(Number(e.target.value))}
                  >
                    {Array.from({ length: inlinePageCount }, (_, i) => i + 1).map((p) => (
                      <option key={p} value={p}>Page {p}</option>
                    ))}
                  </select>
                )}
              </div>
              <div className="dv-pv-ctrls">{renderPreviewControls()}</div>
            </div>
            <LaptopContinuousPages
              docId={id}
              title={title}
              pageCount={inlinePageCount}
              layoutPages={layoutPages}
              showBoxes={inlineBoxes}
              activePage={safeInlinePage}
              onActivePageChange={setInlinePage}
              registerRef={(p, el) => {
                if (el) laptopPageEls.current.set(p, el);
                else laptopPageEls.current.delete(p);
              }}
            />
          </section>

          <InspectorResizeHandle width={inspectorWidth} onChange={updateInspectorWidth} />

          <aside className="dv-c-insp" aria-label="Inspector">
            <div className="dv-c-insp-top">
              <div className="dv-back-row">
                <button type="button" className="dv-back link-button" onClick={onClose}>
                  ← Back to documents
                </button>
                <div className="dv-back-right">
                  {renderStatusPill()}
                  {renderFavoriteBtn()}
                  {renderMoreWrap("laptop", false)}
                </div>
              </div>
              {renderTitleBlock()}
              <p className="doc-detail-sub dv-subline">
                {subLine}
                {!canWrite && <span className="doc-readonly-hint"> · viewer (read-only)</span>}
              </p>
              {renderBanners()}
            </div>
            <div className="dv-c-insp-tabs">{tabsBar}</div>
            <div className="dv-c-insp-body">{panels}</div>
          </aside>
        </div>
      )}

      {previewOpen && doc && (
        <DocumentPreviewModal doc={doc} onClose={closePreviewLayer} />
      )}
    </section>
  );
}
