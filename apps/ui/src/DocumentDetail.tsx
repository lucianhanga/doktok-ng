import { useCallback, useEffect, useRef, useState, Fragment } from "react";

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
  type AuditEvent,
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
import { isDocumentStarred, subscribeBucketPrefs, toggleDocumentFavorite } from "./chatBucketPrefs";
import { DocumentKgLinksPanel } from "./DocumentKgLinksPanel";
import { DocumentPreviewModal } from "./DocumentPreviewModal";
import { DocumentPreviewModal, hasNormalizedPdf } from "./DocumentPreviewModal";
import { useBackLayer } from "./backLayers";
import { OcrBoxOverlay } from "./OcrBoxOverlay";
import type { UiMode } from "./mode";
import { entityTypeMeta } from "./entityTypes";
import { currentUser } from "./session";
import { tagChipStyle, tagColor } from "./tagPalette";

type Tab = "content" | "entities" | "records" | "activity" | "notes" | "details";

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

/** The Activity subtab (#539): a real table (time / type / actor / severity / description) with
 * expandable rows exposing everything the audit event carries - phase, job + record ids, the full
 * timestamp, and the pretty-printed metadata (attempts, duration, error code/message, evidence).
 * Severity tints the row like the Activity tab / overview rows; expanders are real buttons with
 * aria-expanded for keyboard + screen-reader access. */
function ActivityTable({ events }: { events: AuditEvent[] }) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  return (
    <table className="jobs activity-table">
      <thead>
        <tr>
          <th aria-label="Expand" className="datatable-expander-col" />
          <th>Time</th>
          <th>Type</th>
          <th>Actor</th>
          <th>Severity</th>
          <th>Description</th>
        </tr>
      </thead>
      <tbody>
        {events.map((ev) => {
          const isOpen = !!expanded[ev.id];
          const severity = ev.severity ?? "info";
          const description =
            ev.description ||
            String(ev.metadata?.summary ?? ev.metadata?.error_message ?? "") ||
            "—";
          return (
            <Fragment key={ev.id}>
              <tr
                className={
                  severity === "error"
                    ? "timeline-entry--error"
                    : severity === "warning"
                      ? "timeline-entry--warning"
                      : undefined
                }
              >
                <td>
                  <button
                    type="button"
                    className="datatable-expander"
                    aria-expanded={isOpen}
                    aria-label={isOpen ? "Collapse activity details" : "Expand activity details"}
                    onClick={() => setExpanded((x) => ({ ...x, [ev.id]: !isOpen }))}
                  >
                    {isOpen ? "▾" : "▸"}
                  </button>
                </td>
                <td className="activity-time">
                  <time dateTime={ev.timestamp} title={ev.timestamp}>
                    {new Date(ev.timestamp).toLocaleString()}
                  </time>
                </td>
                <td>
                  <span className="badge">{ev.event_type}</span>
                </td>
                <td>
                  {ev.actor}
                  {ev.actor_kind ? <span className="muted"> · {ev.actor_kind}</span> : null}
                </td>
                <td className="activity-severity">{severity}</td>
                <td className="activity-desc">{description}</td>
              </tr>
              {isOpen && (
                <tr className="activity-detail-row">
                  <td colSpan={6}>
                    <dl className="activity-detail-fields">
                      {ev.phase && (
                        <>
                          <dt>Phase</dt>
                          <dd>{ev.phase}</dd>
                        </>
                      )}
                      {ev.job_id && (
                        <>
                          <dt>Job</dt>
                          <dd>{ev.job_id}</dd>
                        </>
                      )}
                      {ev.record_kind && (
                        <>
                          <dt>Record</dt>
                          <dd>
                            {ev.record_kind}
                            {ev.record_id ? ` · ${ev.record_id}` : ""}
                          </dd>
                        </>
                      )}
                      <dt>Timestamp</dt>
                      <dd>{ev.timestamp}</dd>
                    </dl>
                    <h5 className="activity-detail-head">Metadata</h5>
                    <pre className="activity-detail-json">
                      {JSON.stringify(ev.metadata ?? {}, null, 2)}
                    </pre>
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

/** The document's tag row (#548): chips with remove (editor/admin), an add type-ahead over
 * existing tags, and create-new-inline (the duplicate path assigns the existing tag). Updates
 * are optimistic with rollback on error. Keyed by doc id so a doc change remounts it. */
function DocumentTagsRow({
  docId,
  initialTags,
}: {
  docId: string;
  initialTags: { id: string; name: string; color: string }[];
}) {
  const user = currentUser();
  const canEdit = user?.role === "editor" || user?.role === "admin";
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
    unassignDocumentTag(docId, tag.id).catch((e: unknown) => {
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
  const [data, setData] = useState<DocumentDetailData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("content");
  const [visitedTabs, setVisitedTabs] = useState<ReadonlySet<Tab>>(
    () => new Set<Tab>(["content"]),
  );
  const [previewOpen, setPreviewOpen] = useState(false);
  // Back closes the full-screen preview modal before closing the document detail (#1120).
  const closePreviewLayer = useBackLayer(previewOpen, () => setPreviewOpen(false), "doc-preview");
  const [starred, setStarred] = useState<boolean>(() => isDocumentStarred(id));
  useEffect(() => {
    setStarred(isDocumentStarred(id));
    return subscribeBucketPrefs(() => setStarred(isDocumentStarred(id)));
  }, [id]);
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
  // Inline split-desk preview (#900) and grouped Simple overflow menu.
  const [layoutPages, setLayoutPages] = useState<LayoutPage[]>([]);
  const [inlinePage, setInlinePage] = useState(1);
  const [inlineBoxes, setInlineBoxes] = useState(false);
  const [inlineImgFailed, setInlineImgFailed] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const moreWrapRef = useRef<HTMLDivElement>(null);
  const moreBtnRef = useRef<HTMLButtonElement>(null);
  const headerRef = useRef<HTMLElement>(null);
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});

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
    setTab("content");
    setVisitedTabs(new Set<Tab>(["content"]));
    setInlinePage(1);
    setInlineBoxes(false);
    setInlineImgFailed(false);
    setMoreOpen(false);
    setLayoutPages([]);
    setRenaming(false);
    setFullContent(null);
    setFullEntities(null);
  }, [id]);

  // Close Simple overflow menu if UI mode changes underneath it.
  useEffect(() => {
    setMoreOpen(false);
  }, [mode]);

  // Keep the sticky preview pane clear of the sticky header at every width/wrap.
  useEffect(() => {
    const el = headerRef.current;
    const root = el?.closest(".doc-detail");
    if (!el || !(root instanceof HTMLElement)) return;
    const update = () => {
      const h = Math.max(64, Math.ceil(el.getBoundingClientRect().height));
      root.style.setProperty("--doc-detail-head-h", `${h}px`);
    };
    update();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(update);
      ro.observe(el);
      return () => ro.disconnect();
    }
  }, [data, mode, renaming]);

  // OCR geometry for the inline left preview (best-effort; empty for non-OCR documents).
  useEffect(() => {
    const c = new AbortController();
    fetchDocumentLayout(id, c.signal)
      .then((l) => {
        if (!c.signal.aborted) setLayoutPages(Array.isArray(l.pages) ? l.pages : []);
      })
      .catch(() => undefined);
    return () => c.abort();
  }, [id]);

  // Semantic neighbors (#730): fetched once per document, best-effort (a failure just hides the
  // section).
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

  // KG footprint (#731): fetched once per document, best-effort like the neighbors above.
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

  // Notes (#736): fetched once per document; the list is the source of truth for the tab.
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

  // --- Notes (#736) ---------------------------------------------------------------

  function addNote() {
    const body = noteDraft.trim();
    if (!body || noteSaving) return;
    setNoteSaving(true);
    setNoteError(null);
    addDocumentNote(id, body)
      .then((n) => {
        setNotes((cur) => [n, ...(cur ?? [])]);
        setNoteDraft("");
      })
      .catch((e: unknown) =>
        setNoteError(e instanceof Error ? e.message : "could not add the note"),
      )
      .finally(() => setNoteSaving(false));
  }

  function removeNote(noteId: string) {
    deleteDocumentNote(id, noteId)
      .then(() => setNotes((cur) => (cur ?? []).filter((n) => n.id !== noteId)))
      .catch((e: unknown) =>
        setNoteError(e instanceof Error ? e.message : "could not delete the note"),
      );
  }

  const recordsTotal = data?.records?.total ?? 0;
  useEffect(() => {
    if (tab === "records" && data && recordsTotal === 0) setTab("content");
  }, [tab, data, recordsTotal]);

  useEffect(() => {
    if (mode === "simple" && (tab === "activity" || tab === "details")) {
      setTab("content");
    }
  }, [mode, tab]);

  // Simple overflow menu: close on outside mousedown and on Escape (returning focus to trigger).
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
    retryDocumentFeature(id, feature)
      .then(() => load())
      .catch(() => undefined);
  }

  function reingest() {
    reingestDocument(id)
      .then(onClose)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "could not re-ingest"));
  }

  function reocr(profile: "standard" | "enhanced") {
    const note =
      profile === "enhanced"
        ? "Re-OCR with the Enhanced profile (slower: higher DPI + heavier models + orientation/unwarp)?"
        : "Re-OCR this document? It is re-processed from the original.";
    if (!window.confirm(note)) return;
    reingestDocument(id, profile)
      .then(onClose)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "could not re-OCR"));
  }

  function rotateRight() {
    if (!window.confirm("Rotate 90° clockwise and re-process this document?")) return;
    rotateDocument(id, 90)
      .then(onClose)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "could not rotate"));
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

  // --- Inline title rename (#537) -------------------------------------------------------------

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

  const doc = data?.document ?? null;
  const title = doc?.title ?? doc?.original_filename ?? id.slice(0, 8);
  const user = currentUser();
  const canWrite = user?.role !== "viewer";

  const records = data?.records;
  const hasRecords = (records?.total ?? 0) > 0;
  const lowConfidenceCount = records?.low_confidence_count ?? 0;
  const isOcrKind =
    doc?.detected_mime === "application/pdf" || doc?.detected_mime?.startsWith("image/") === true;

  const trustMessages: string[] = [];
  if (doc?.unidentifiable === true) {
    trustMessages.push("DokTok could not confidently identify this document.");
  }
  if (lowConfidenceCount > 0) {
    trustMessages.push(
      lowConfidenceCount === 1
        ? "1 transaction is low-confidence — review before trusting these totals."
        : `${lowConfidenceCount.toLocaleString()} transactions are low-confidence — review before trusting these totals.`,
    );
  }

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

  const visibleTabs: { key: Tab; label: string }[] = [
    { key: "content", label: "Content" },
    { key: "entities", label: `Entities (${data?.entities.total ?? 0})` },
  ];
  if (hasRecords && records) {
    visibleTabs.push({
      key: "records",
      label: `Records (${records.total.toLocaleString()})`,
    });
  }
  if (mode !== "simple") visibleTabs.push({ key: "activity", label: "Activity" });
  visibleTabs.push({ key: "notes", label: `Notes (${notes?.length ?? 0})` });
  if (mode !== "simple") {
    visibleTabs.push({ key: "details", label: "Details & pipeline" });
  }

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

  return (
    <section aria-label="Document detail" className="panel doc-card doc-detail" data-status={doc?.status ?? undefined}>
      <header ref={headerRef} className="doc-card-head doc-detail-head">
        <button type="button" className="link-button doc-back" onClick={onClose}>
          &larr; Back to documents
        </button>
        <div className="doc-detail-title-wrap">
          <div className="doc-detail-title-row">
            {renaming ? (
              <span className="doc-rename">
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
                  disabled={renameSaving || !renameValue.trim()}
                  onClick={saveRename}
                >
                  {renameSaving ? "Saving…" : "Save"}
                </button>
                <button
                  type="button"
                  disabled={renameSaving}
                  onClick={() => setRenaming(false)}
                >
                  Cancel
                </button>
              </span>
            ) : (
              <h2 title={title}>
                {title}
                {doc && canWrite && (
                  <button
                    type="button"
                    className="doc-rename-edit"
                    aria-label="Rename document"
                    title="Rename document"
                    onClick={startRename}
                  >
                    ✎
                  </button>
                )}
              </h2>
            )}
            {doc?.title_source === "manual" && !renaming && (
              <span className="doc-renamed muted">
                renamed
                {canWrite && (
                  <button
                    type="button"
                    className="link-button"
                    disabled={renameSaving}
                    onClick={resetTitle}
                  >
                    reset to auto
                  </button>
                )}
              </span>
            )}
            {doc && (
              <span className={`badge status-pill status-${doc.status}`}>{doc.status}</span>
            )}
            {renameError && (
              <p role="alert" className="status-error">
                {renameError}
              </p>
            )}
          </div>
          {doc && (
            <p className="doc-detail-sub">
              {subLine}
              {!canWrite && <span className="doc-readonly-hint"> · viewer (read-only)</span>}
            </p>
          )}
        </div>
        {doc && (
          <div className="doc-actions doc-detail-actions">
            <button
              type="button"
              className={`doc-fav-btn${starred ? " is-starred" : ""}`}
              aria-pressed={starred}
              aria-label={starred ? "Remove from Favorites" : "Add to Favorites"}
              title={starred ? "Remove from Favorites" : "Add to Favorites"}
              onClick={() => toggleDocumentFavorite(id, doc.title || doc.original_filename || id)}
            >
              {starred ? "★" : "☆"} {starred ? "Favorited" : "Favorite"}
            </button>
            <button
              type="button"
              className="primary-btn"
              onClick={() => setPreviewOpen(true)}
            >
              Preview
            </button>
            <a
              href={documentFileUrl(id, {
                ...(hasNormalizedPdf(doc) && doc.detected_mime === "application/pdf"
                  ? { variant: "normalized" as const }
                  : {}),
              })}
              target="_blank"
              rel="noopener noreferrer"
              onClick={(e) => {
                e.preventDefault();
                openInNewTab(
                  documentFileUrl(id, {
                    ...(hasNormalizedPdf(doc) && doc.detected_mime === "application/pdf"
                      ? { variant: "normalized" as const }
                      : {}),
                  }),
                );
              }}
            >
              Open ↗
            </a>
            <a
              href={documentFileUrl(id, {
                ...(hasNormalizedPdf(doc) && doc.detected_mime === "application/pdf"
                  ? { variant: "normalized" as const }
                  : {}),
                disposition: "attachment",
              })}
              download={doc.original_filename}
              onClick={(e) => {
                e.preventDefault();
                downloadFile(
                  documentFileUrl(id, {
                    ...(hasNormalizedPdf(doc) && doc.detected_mime === "application/pdf"
                      ? { variant: "normalized" as const }
                      : {}),
                    disposition: "attachment",
                  }),
                  doc.original_filename,
                );
              }}
            >
              Download
            </a>
            {mode !== "simple" && canWrite && isOcrKind && (
              <>
                <button
                  type="button"
                  onClick={rotateRight}
                  title="Rotate 90° clockwise + re-OCR"
                >
                  Rotate right ↻
                </button>
                <button
                  type="button"
                  onClick={() => reocr("standard")}
                  title="Re-run OCR from the original"
                >
                  Re-OCR
                </button>
                <button
                  type="button"
                  onClick={() => reocr("enhanced")}
                  title="Slower, higher-quality OCR: higher DPI + heavier models + orientation/unwarp"
                >
                  Re-OCR enhanced
                </button>
              </>
            )}
            {mode === "simple" && canWrite && isOcrKind && (
              <div className="doc-more-wrap" ref={moreWrapRef}>
                <button
                  ref={moreBtnRef}
                  type="button"
                  aria-label="More actions"
                  aria-expanded={moreOpen}
                  aria-controls="doc-more-actions-group"
                  onClick={() => setMoreOpen((v) => !v)}
                >
                  ⋯
                </button>
                {moreOpen && (
                  <div
                    role="group"
                    id="doc-more-actions-group"
                    aria-label="More actions"
                    className="doc-more-menu"
                  >
                    <button
                      type="button"
                      onClick={() => runMenuAction(rotateRight)}
                    >
                      Rotate right ↻
                    </button>
                    <button
                      type="button"
                      onClick={() => runMenuAction(() => reocr("standard"))}
                    >
                      Re-OCR
                    </button>
                    <button
                      type="button"
                      onClick={() => runMenuAction(() => reocr("enhanced"))}
                    >
                      Re-OCR enhanced
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </header>

      {doc?.status === "duplicate" && doc.duplicate_of && (
        <div className="banner-warning" role="status">
          <span>This document is a duplicate of an already-ingested document.</span>
          <button type="button" onClick={() => onOpenDocument?.(doc.duplicate_of as string)}>
            Open original →
          </button>
        </div>
      )}
      {doc?.status === "failed" && (
        <div className="banner-warning doc-failed-banner" role="status">
          <span>Ingestion failed for this document.</span>
          {sizeLabel && (
            <span className="muted doc-failed-size">
              {sizeLabel} file size · partial OCR / metadata preserved
            </span>
          )}
          {canWrite && (
            <button type="button" onClick={reingest}>
              Retry ingestion →
            </button>
          )}
        </div>
      )}
      {error && (
        <p role="alert" className="status-error">
          Could not load document: {error}
        </p>
      )}
      {!data && !error && <p role="status">Loading document…</p>}

      {data && doc && (
        <div className="doc-detail-body">
          <aside className="doc-detail-preview-pane" aria-label="Page preview">
            <div className="doc-detail-preview-bar">
              <span>
                {typeof pageCount === "number" && pageCount > 0 || layoutPages.length > 0
                  ? `Page ${safeInlinePage} / ${inlinePageCount}`
                  : "Preview"}
              </span>
              <div className="doc-detail-preview-controls">
                {(typeof pageCount === "number" && pageCount > 1) ||
                inlinePageCount > 1 ? (
                  <>
                    <button
                      type="button"
                      aria-label="Previous page"
                      disabled={safeInlinePage <= 1}
                      onClick={() => setInlinePage((n) => Math.max(1, n - 1))}
                    >
                      ‹
                    </button>
                    <button
                      type="button"
                      aria-label="Next page"
                      disabled={safeInlinePage >= inlinePageCount}
                      onClick={() =>
                        setInlinePage((n) => Math.min(inlinePageCount, n + 1))
                      }
                    >
                      ›
                    </button>
                  </>
                ) : null}
                {layoutPages.length > 0 && (
                  <button
                    type="button"
                    aria-pressed={inlineBoxes}
                    onClick={() => setInlineBoxes((v) => !v)}
                  >
                    Text regions
                  </button>
                )}
                <button
                  type="button"
                  className="primary-btn"
                  onClick={() => setPreviewOpen(true)}
                >
                  Expand
                </button>
              </div>
            </div>
            <div className="doc-detail-canvas">
              {inlineImgFailed ? (
                <DocumentThumbnail id={id} title={title} />
              ) : (
                <div className="doc-detail-canvas-paper">
                  <OcrBoxOverlay
                    embedded
                    docId={id}
                    pages={layoutPages}
                    pageNumber={safeInlinePage}
                    showBoxes={inlineBoxes}
                    onImageError={() => setInlineImgFailed(true)}
                  />
                </div>
              )}
            </div>
          </aside>

          <div className="doc-detail-main">
            <section
              className="doc-overview doc-hero doc-detail-hero"
              aria-label="Document understanding"
            >
              <div className="doc-overview-text">
                {doc.summary ? (
                  <p className="doc-hero-summary">{doc.summary}</p>
                ) : (
                  <p className="muted">No summary yet.</p>
                )}
                {factChips.length > 0 && (
                  <ul className="fact-ribbon" aria-label="Key facts">
                    {factChips.map((f) => (
                      <li
                        key={f.key}
                        className={f.primary ? "chip chip-primary" : "chip"}
                      >
                        {f.label}
                        {f.primary && (
                          <span className="chip-primary-mark"> · primary</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                <DocumentTagsRow
                  key={doc.id}
                  docId={doc.id}
                  initialTags={data.tags ?? []}
                />
                {trustMessages.length > 0 && (
                  <p
                    role="status"
                    aria-live="polite"
                    className={`trust-strip${doc.unidentifiable === true ? " trust-strip-warning" : ""}`}
                  >
                    {trustMessages.join(" · ")}
                  </p>
                )}
              </div>
            </section>

            <div className="doc-detail-tabs" role="tablist" aria-label="Document sections">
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
                  className={tab === t.key ? "active" : ""}
                  onClick={() => activateTab(t.key)}
                  onKeyDown={(e) => onTabKeyDown(e, t.key)}
                >
                  {t.label}
                </button>
              ))}
            </div>

            {visibleTabs.map((t) => (
              <div
                key={t.key}
                role="tabpanel"
                id={`doc-panel-${t.key}`}
                aria-labelledby={`doc-tab-${t.key}`}
                hidden={tab !== t.key}
                className="doc-tabpanel"
              >
                {visitedTabs.has(t.key) && (
                  <>
                    {t.key === "content" && (
                      <div className="doc-section">
                        {data.content.length === 0 ? (
                          <p className="empty">No extracted text.</p>
                        ) : (
                          <>
                            <pre className="content" aria-label="Document content">
                              {fullContent ?? data.content.excerpt}
                            </pre>
                            {fullContent === null &&
                              data.content.length > data.content.excerpt.length && (
                                <button type="button" onClick={showFullText}>
                                  Show full text ({data.content.length.toLocaleString()} chars)
                                </button>
                              )}
                          </>
                        )}
                      </div>
                    )}

                    {t.key === "entities" && (
                      <div className="doc-section">
                        <DocumentKgLinksPanel documentId={id} canWrite={canWrite} />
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
                                <button type="button" onClick={showAllEntities}>
                                  Show all {data.entities.total} entities
                                </button>
                              )}
                          </>
                        )}
                        {relations !== null &&
                          (relations.entities.length > 0 ||
                            relations.relations.length > 0) && (
                            <section className="entity-group doc-relations">
                              <h4>Relations</h4>
                              {relations.entities.some(
                                (e) => e.mention_value !== e.node_label,
                              ) && (
                                <p className="muted doc-relations-canonical">
                                  Canonical names:{" "}
                                  {relations.entities
                                    .filter((e) => e.mention_value !== e.node_label)
                                    .map((e) => `${e.mention_value} → ${e.node_label}`)
                                    .join(" · ")}
                                </p>
                              )}
                              {relations.relations.length > 0 && (
                                <ul className="doc-relations-list">
                                  {relations.relations.map((r, i) => (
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
                    )}

                    {t.key === "records" && records && (
                      <RecordsTab id={id} summary={records} />
                    )}

                    {t.key === "activity" && (
                      <div className="doc-section">
                        {data.recent_activity.length === 0 ? (
                          <p className="empty">No activity recorded.</p>
                        ) : (
                          <ActivityTable events={data.recent_activity} />
                        )}
                      </div>
                    )}

                    {t.key === "notes" && (
                      <div className="doc-section doc-notes">
                        {(user?.role === "editor" || user?.role === "admin") && (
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
                                  <time
                                    dateTime={n.created_at}
                                    title={n.created_at}
                                  >
                                    {new Date(n.created_at).toLocaleString()}
                                  </time>
                                  {(user?.id === n.author_id ||
                                    user?.role === "admin") && (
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
                    )}

                    {t.key === "details" && (
                      <section className="doc-aside-section doc-processing-section">
                        <h3>Processing</h3>
                        {data.processing ? (
                          <ProcessingTelemetrySection
                            telemetry={data.processing}
                            onRetry={canWrite ? retry : undefined}
                            chunkCount={data.chunk_count}
                            extractionMethod={data.extraction?.method || undefined}
                          />
                        ) : (
                          <ul className="proc-list">
                            {data.features.map((f) => (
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
                    )}
                  </>
                )}
              </div>
            ))}

            <dl className="doc-meta doc-detail-meta">
              <div>
                <dt>File</dt>
                <dd title={doc.original_filename}>{doc.original_filename}</dd>
              </div>
              <div>
                <dt>Type</dt>
                <dd>{doc.detected_mime ?? "-"}</dd>
              </div>
              <div>
                <dt>Pages</dt>
                <dd>{String(doc.metadata?.page_count ?? pageCount ?? "-")}</dd>
              </div>
              <div>
                <dt>Document date</dt>
                <dd className={doc.document_date ? undefined : "muted"}>
                  {doc.document_date ?? "n/a"}
                </dd>
              </div>
              <div>
                <dt>Location</dt>
                <dd className={doc.location ? undefined : "muted"}>
                  {doc.location ?? "n/a"}
                </dd>
              </div>
              <div>
                <dt>Ingested</dt>
                <dd>{doc.ingested_at ? doc.ingested_at.slice(0, 10) : "-"}</dd>
              </div>
            </dl>

            {similar !== null && similar.length > 0 && (
              <section className="doc-aside-section doc-similar doc-detail-similar">
                <h3>Similar documents</h3>
                <ul className="doc-similar-list">
                  {similar.map((s) => (
                    <li key={s.document_id}>
                      {onOpenDocument ? (
                        <button
                          type="button"
                          className="link-button"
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
              </section>
            )}
          </div>
        </div>
      )}

      {previewOpen && doc && (
        <DocumentPreviewModal doc={doc} onClose={closePreviewLayer} />
      )}
    </section>
  );
}
