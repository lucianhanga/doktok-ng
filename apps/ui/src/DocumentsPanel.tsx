import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";

import { type ColumnDef, type SortingState } from "@tanstack/react-table";

import { applyLocalFavoriteChange, subscribeDocumentFavorites } from "./documentFavorites";
import {
  bulkUpdateDocumentTags,
  bulkUpdateDocumentFavorites,
  documentFileUrl,
  deleteDocument,
  uploadDocuments,
  documentThumbnailUrl,
  fetchCategories,
  fetchDocumentIds,
  fetchDocuments,
  fetchFeatureCatalog,
  fetchFeatureGroups,
  fetchFeatures,
  fetchTags,
  processingRollup,
  reingestDocument,
  reprocessAllFeature,
  reprocessFeatureGroup,
  retryDocumentFeature,
  type CategorySummary,
  type DocumentFeature,
  type DocumentFilters,
  type DocumentPage,
  type DocumentSort,
  type DokDocument,
  type FeatureCatalogEntry,
  type FeatureGroup,
  type ProcessingSummary,
  type SortDir,
  type TagOut,
} from "./api";
import { AuthImg } from "./AuthImg";
import { useBackLayer } from "./backLayers";
import { DataTable, type PersistedTableState } from "./DataTable";
import { DocumentPreviewModal } from "./DocumentPreviewModal";
import { DocumentsFilterControls, useMobileFilters } from "./DocumentsFilterControls";
import { documentHealth } from "./documentsHealth";
import {
  applyDocumentsPreset,
  migrateDocumentsUiPrefs,
  orderToSort,
  parseDocumentsHash,
  serializeDocumentsHash,
  type DocumentOrder,
  type DocumentsFilterPreset,
  type DocumentsUiPrefs,
} from "./documentsState";
import { useInterval, useMediaQuery } from "./hooks";
import { currentUser } from "./session";
import type { UiMode } from "./mode";
import { loadJSON, saveJSON } from "./persist";
import { TagChip } from "./TagsPanel";
import { RowHoverActions, TileHoverActions } from "./TileHoverActions";
import { DocTagsEditor, type DocTagRef } from "./DocTagsEditor";
import { downloadFile } from "./authMedia";
import { ActionToast } from "./ActionToast";
import "./documentsSimple.css";
import "./documentsAdvMobile.css";
import "./documentsTileControls.css";
import { StatusMicroBadge } from "./StatusMicroBadge";
import { ThumbTagStack } from "./ThumbTagStack";
import { tagChipStyle, tagColor } from "./tagPalette";

type DocsState =
  | { kind: "loading" }
  | {
      kind: "ok";
      docs: DokDocument[];
      features: Map<string, DocumentFeature[]>;
      // Per-document processing rollups for the chip tooltip (sidecar map; may be absent per doc).
      processing: Record<string, ProcessingSummary>;
      stats: NonNullable<DocumentPage["stats"]>;
      // Per-document tags for the chips (#549; sidecar map from the list response).
      tags: Record<string, { id: string; name: string; color: string }[]>;
      favorites: Set<string>;
      total: number;
      hasMore: boolean;
    }
  | { kind: "error"; message: string };

type View = "list" | "thumbnails";
type ThumbSize = "s" | "m" | "l";

type TileFields = {
  summary: boolean;
  authored: boolean;
  acquired: boolean;
  filename: boolean;
};

const TILE_FIELDS_DEFAULT: TileFields = {
  summary: true,
  authored: true,
  acquired: false,
  filename: false,
};

const PAGE_SIZE = 50;
const THUMB_SIZE_KEY = "doktok.docs.thumbSize";
const TILE_FIELDS_KEY = "doktok.docs.tileFields";
const DOCUMENT_DATE_EXPLANATION = "Document date is extracted from the document's content and may be inaccurate — it is not the system ingest time.";
const UNIDENTIFIABLE_EXPLANATION = "Extraction succeeded but the content is not meaningful";
// Synced per-user UI prefs for the documents list (#522): explicit URLs are deterministic, while
// App deep-link props override restored defaults only until an explicit hash is adopted.
const DOCS_UI_KEY = "doktok.docs.ui";

function withDocumentsDeepLinks(
  prefs: DocumentsUiPrefs,
  initialCategory: string,
  initialNeedsAttention: boolean,
): DocumentsUiPrefs {
  return {
    ...prefs,
    categories: initialCategory ? [initialCategory] : prefs.categories,
    needsAttention: initialNeedsAttention || prefs.needsAttention,
  };
}

/** Tag chips for a document (#549): up to `cap` chips + a "+N" overflow marker, each clickable to
 * filter the list to that tag. Shared by the list column and the thumbnail cards. */
function TagChipList({
  tags,
  onClickTag,
  cap = 3,
}: {
  tags: { id: string; name: string; color: string }[];
  onClickTag?: (tagId: string) => void;
  cap?: number;
}) {
  const shown = tags.slice(0, cap);
  const hidden = tags.length - shown.length;
  return (
    <span className="doc-tag-chips">
      {shown.map((t) => (
        <button
          key={t.id}
          type="button"
          className="tag-chip tag-chip-btn"
          style={tagChipStyle(t.color)}
          title={`Filter by tag ${t.name}`}
          onClick={(e) => {
            e.stopPropagation();
            onClickTag?.(t.id);
          }}
        >
          <span
            className="tag-dot"
            style={{ backgroundColor: tagColor(t.color).dot }}
            aria-hidden="true"
          />
          {t.name}
        </button>
      ))}
      {hidden > 0 && (
        <span className="tag-more muted" title={tags.slice(cap).map((t) => t.name).join(", ")}>
          +{hidden}
        </span>
      )}
    </span>
  );
}

// Server-side cap on "select all matching" (mirrors the backend); above it we select the first N and
// tell the user the selection is partial - we never claim "all" when truncated.
const SELECT_ALL_CAP = 10000;

// Bulk actions fan out one request per id. At thousands of ids an unthrottled fan-out is a thundering
// herd, so we cap how many are in flight at once. A server-side bulk endpoint is a backend follow-up.
export const BULK_CONCURRENCY = 6;

// Whether the bulk selection currently spans pages (a snapshot of all matching ids) or is just the
// manually ticked rows. Cross-page selections must survive the 4s poll's prune.
type SelectionMode = "manual" | "all-matching";

function readThumbSize(): ThumbSize {
  // Via the synced preference store (#522): hydrates from the server per user. A legacy raw
  // (unquoted) value fails JSON.parse and falls back to the default once - acceptable.
  const v = loadJSON<string>(THUMB_SIZE_KEY, "m");
  return v === "s" || v === "m" || v === "l" ? v : "m";
}

function persistThumbSize(size: ThumbSize): void {
  saveJSON(THUMB_SIZE_KEY, size);
}

function readTileFields(): TileFields {
  // Via the synced preference store (#522).
  const parsed = loadJSON<Record<string, unknown>>(TILE_FIELDS_KEY, {});
  return {
    summary: typeof parsed.summary === "boolean" ? parsed.summary : TILE_FIELDS_DEFAULT.summary,
    authored: typeof parsed.authored === "boolean" ? parsed.authored : TILE_FIELDS_DEFAULT.authored,
    acquired: typeof parsed.acquired === "boolean" ? parsed.acquired : TILE_FIELDS_DEFAULT.acquired,
    filename: typeof parsed.filename === "boolean" ? parsed.filename : TILE_FIELDS_DEFAULT.filename,
  };
}

function persistTileFields(fields: TileFields): void {
  saveJSON(TILE_FIELDS_KEY, fields);
}

const ORDER_OPTIONS: { value: DocumentOrder; label: string }[] = [
  { value: "newest", label: "Newest imported" },
  { value: "oldest", label: "Oldest imported" },
  { value: "title-asc", label: "Title A–Z" },
  { value: "title-desc", label: "Title Z–A" },
  { value: "document-date-desc", label: "Document date, newest" },
  { value: "document-date-asc", label: "Document date, oldest" },
  { value: "category-asc", label: "Category A–Z" },
  { value: "category-desc", label: "Category Z–A" },
];

function orderFor(sort: DocumentSort, dir: SortDir): DocumentOrder {
  return ORDER_OPTIONS.find(({ value }) => {
    const candidate = orderToSort(value);
    return candidate.sort === sort && candidate.dir === dir;
  })?.value ?? "newest";
}

// Maps parent DocumentSort keys <-> TanStack column ids for controlled sort.
const SORT_TO_COLUMN: Partial<Record<DocumentSort, string>> = {
  title: "name",
  created: "authored",
  acquired: "ingested",
  category: "category",
};
const COLUMN_TO_SORT: Partial<Record<string, DocumentSort>> = {
  name: "title",
  authored: "created",
  ingested: "acquired",
  category: "category",
};

const DOCS_INITIAL_VISIBILITY: Record<string, boolean> = {
  file: false,
  type: false,
  authored: false,
  tags: false,
  processing: false,
};
const DOCS_INITIAL_COLUMN_ORDER = [
  "select",
  "name",
  "category",
  "entities",
  "ingested",
  "status",
  "file",
  "type",
  "authored",
  "tags",
  "processing",
];

function upgradeDocsTableLayout(saved: PersistedTableState): Partial<PersistedTableState> {
  const sizing = { ...(saved.columnSizing ?? {}) };
  delete sizing.select;
  return {
    columnVisibility: { ...(saved.columnVisibility ?? {}), select: true },
    columnOrder: ["select", ...(saved.columnOrder ?? DOCS_INITIAL_COLUMN_ORDER).filter((id) => id !== "select")],
    columnSizing: sizing,
  };
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString();
}

/** Small warning marker with a tooltip explaining that the authored date was extracted from document
 * content and may be inaccurate, plus the trustworthy ingested timestamp for cross-reference. */
function groupByDocument(features: DocumentFeature[]): Map<string, DocumentFeature[]> {
  const map = new Map<string, DocumentFeature[]>();
  for (const f of features) {
    const list = map.get(f.document_id) ?? [];
    list.push(f);
    map.set(f.document_id, list);
  }
  return map;
}

// Cap on how many feature chips show in the thumbnail tile per size; extras collapse to "+N".
const THUMB_CHIP_CAP: Record<ThumbSize, number> = { s: 3, m: 4, l: 5 };

// Short labels for the compact list chips; the full explanation + status go in the tooltip.
const FEATURE_LABELS: Record<string, string> = {
  extract: "text",
  chunk_embed: "rag",
  doc_metadata: "meta",
  doc_classify: "tags",
  entities: "ents",
  ner: "names",
  structured_records: "recs",
  entity_graph: "graph",
  relations: "rel",
  thumbnail: "thumb",
};

const FEATURE_DESCRIPTIONS: Record<string, string> = {
  extract: "Text extraction from the document",
  chunk_embed: "RAG indexing — splits the text into chunks and embeds them for semantic search",
  doc_metadata: "Metadata — generates the title, document date, location and summary",
  doc_classify: "Categories — assigns multi-label categories",
  entities: "Entities & keywords extracted from the text",
  ner: "People & orgs — named people, organisations and places (LLM-assisted NER)",
  structured_records: "Structured records — extracts transactions/line items for aggregation",
  entity_graph: "Knowledge graph — resolves entities into canonical cross-document nodes (KAG)",
  relations:
    "Relation graph — extracts how entities are connected (e.g. banks-with, insured-by), evidence-cited (KAG)",
  thumbnail: "Thumbnail — first-page preview image for the document card and grid/list views",
};

// Status severity ranking for worst-of-members calculation. Lower index = worse status.
const STATUS_RANK: Record<string, number> = { failed: 0, processing: 1, pending: 2, done: 3 };

function worstMemberStatus(members: DocumentFeature[]): string {
  let rank = 3; // default to "done"
  for (const f of members) {
    const r = STATUS_RANK[f.status] ?? 3;
    if (r < rank) rank = r;
  }
  return (["failed", "processing", "pending", "done"] as const)[rank] ?? "done";
}

/** One collapsed group chip derived from a document's features.
 * `members` contains only the features actually present on that document (not all badge_members). */
interface GroupChip {
  id: string;
  label: string;
  members: DocumentFeature[];
  worstStatus: string;
  membersTooltip: string;
}

/** Partition a document's features into group chips and individual (non-grouped) features.
 * Groups with no present members produce no chip. When `groups` is empty all features are
 * returned as individuals so the pre-groups render is identical to before. */
function buildChipSections(
  features: DocumentFeature[],
  groups: FeatureGroup[],
): { groupChips: GroupChip[]; individualFeatures: DocumentFeature[] } {
  if (groups.length === 0) {
    return { groupChips: [], individualFeatures: features };
  }

  const memberToGroupId = new Map<string, string>();
  for (const g of groups) {
    for (const m of g.badge_members) {
      memberToGroupId.set(m, g.id);
    }
  }

  const groupFeatureMap = new Map<string, DocumentFeature[]>();
  const individualFeatures: DocumentFeature[] = [];

  for (const f of features) {
    const gid = memberToGroupId.get(f.feature);
    if (gid) {
      const list = groupFeatureMap.get(gid) ?? [];
      list.push(f);
      groupFeatureMap.set(gid, list);
    } else {
      individualFeatures.push(f);
    }
  }

  const chipGlyph = (status: string) =>
    status === "done" ? "✓" : status === "failed" ? "✗" : "…";

  const groupChips: GroupChip[] = [];
  for (const g of groups) {
    const members = groupFeatureMap.get(g.id);
    if (!members || members.length === 0) continue;
    const ws = worstMemberStatus(members);
    const membersTooltip = members
      .map((m) => {
        const label = FEATURE_LABELS[m.feature] ?? m.feature;
        const glyph = chipGlyph(m.status);
        return m.last_error
          ? `${label} ${glyph}: ${m.status} — ${m.last_error}`
          : `${label} ${glyph}: ${m.status}`;
      })
      .join("\n");
    groupChips.push({ id: g.id, label: g.label, members, worstStatus: ws, membersTooltip });
  }

  return { groupChips, individualFeatures };
}

/** Per-feature tooltip body. When a document-level processing rollup is known it is prepended as a
 * concise first line so the whole-document outcome is visible without opening the card. */
function featureTooltip(f: DocumentFeature, rollup?: string | null): string {
  const desc = FEATURE_DESCRIPTIONS[f.feature] ?? f.feature;
  const line = f.last_error ? `${desc}\nfailed: ${f.last_error}` : `${desc}\nstatus: ${f.status}`;
  return rollup ? `${rollup}\n\n${line}` : line;
}

function FeatureChips({
  features,
  rollup,
  onReprocess,
  groups,
  onReprocessGroup,
  disabled = false,
}: {
  features: DocumentFeature[];
  rollup?: string | null;
  onReprocess?: (feature: string) => void;
  groups?: FeatureGroup[];
  onReprocessGroup?: (members: string[], groupLabel: string) => void;
  disabled?: boolean;
}) {
  if (features.length === 0) return <span className="muted">-</span>;

  const chipGlyph = (status: string) =>
    status === "done" ? "✓" : status === "failed" ? "✗" : "…";

  const { groupChips, individualFeatures } = buildChipSections(features, groups ?? []);
  const sortedIndividual = individualFeatures.slice().sort((a, b) => a.feature.localeCompare(b.feature));

  return (
    <span className="feature-chips">
      {groupChips.map((gc) => {
        const tip = onReprocessGroup
          ? `${gc.membersTooltip}\n(click to reprocess)`
          : gc.membersTooltip;
        const memberNames = gc.members.map((m) => m.feature);
        if (!onReprocessGroup) {
          return (
            <span key={gc.id} className={`chip feat-${gc.worstStatus}`} title={tip}>
              {gc.label} {chipGlyph(gc.worstStatus)}
            </span>
          );
        }
        return (
          <button
            key={gc.id}
            type="button"
            disabled={disabled}
            className={`chip chip-button feat-${gc.worstStatus}`}
            title={tip}
            onClick={(e) => {
              e.stopPropagation();
              onReprocessGroup(memberNames, gc.label);
            }}
          >
            {gc.label} {chipGlyph(gc.worstStatus)}
          </button>
        );
      })}
      {sortedIndividual.map((f) => {
        const label = FEATURE_LABELS[f.feature] ?? f.feature;
        const glyph = chipGlyph(f.status);
        if (!onReprocess) {
          return (
            <span key={f.feature} className={`chip feat-${f.status}`} title={featureTooltip(f, rollup)}>
              {label} {glyph}
            </span>
          );
        }
        return (
          <button
            key={f.feature}
            type="button"
            disabled={disabled}
            className={`chip chip-button feat-${f.status}`}
            title={`${featureTooltip(f, rollup)}\n(click to reprocess)`}
            onClick={(e) => {
              e.stopPropagation(); // don't open the document; just reprocess this feature
              onReprocess(f.feature);
            }}
          >
            {label} {glyph}
          </button>
        );
      })}
    </span>
  );
}

function DocumentInlineDetails({
  doc,
  features,
  rollup,
  tags,
  onOpen,
}: {
  doc: DokDocument;
  features: DocumentFeature[];
  rollup?: string | null;
  tags: { id: string; name: string; color: string }[];
  onOpen?: (id: string) => void;
}) {
  return (
    <div className="doc-inline-details">
      <section className="doc-inline-summary">
        <h3>Brief summary</h3>
        <p>{doc.summary || "No summary available."}</p>
      </section>
      <dl className="doc-inline-metadata">
        <div>
          <dt>Filename</dt>
          <dd>{doc.original_filename}</dd>
        </div>
        <div>
          <dt>Size</dt>
          <dd>{docSizeBytes(doc) !== null ? formatByteSize(docSizeBytes(doc) as number) : "size unknown"}</dd>
        </div>
        <div>
          <dt>Tags</dt>
          <dd>{tags.length > 0 ? <TagChipList tags={tags} cap={4} /> : "-"}</dd>
        </div>
        <div>
          <dt>Document date</dt>
          <dd>{doc.document_date ? formatDate(doc.document_date) : "-"}</dd>
        </div>
      </dl>
      {doc.status === "failed" && (
        <p className="doc-card-fail-reason" title={failureFullMessage(doc) ?? undefined}>
          {failureCodeLabel(doc)}
          {failureFullMessage(doc) ? ` — ${failureFullMessage(doc)}` : ""}
        </p>
      )}
      <section className="doc-inline-processing">
        <h3>Processing</h3>
        <FeatureChips features={features} rollup={rollup} />
        <button type="button" onClick={() => onOpen?.(doc.id)}>Open details</button>
      </section>
    </div>
  );
}

/** Thumbnail-only variant of FeatureChips: caps chips by size and exposes hidden badges in an
 * accessible +N popover button (Escape, outside click, and focus-outside dismissal, focus return).
 * Group chips come first, then individual chips alphabetically. */
function ThumbnailFeatureChips({
  features,
  rollup,
  onReprocess,
  thumbSize,
  groups,
  onReprocessGroup,
  disabled = false,
}: {
  features: DocumentFeature[];
  rollup?: string | null;
  onReprocess?: (feature: string) => void;
  thumbSize: ThumbSize;
  groups?: FeatureGroup[];
  onReprocessGroup?: (members: string[], groupLabel: string) => void;
  disabled?: boolean;
}) {
  const popId = useId();
  const nativePopover = useMemo(
    () =>
      typeof HTMLElement !== "undefined" &&
      "popover" in HTMLElement.prototype &&
      typeof HTMLElement.prototype.showPopover === "function" &&
      typeof HTMLElement.prototype.hidePopover === "function",
    [],
  );
  const [overflowOpen, setOverflowOpen] = useState(false);
  const [popPos, setPopPos] = useState<{ top: number; left: number } | null>(null);
  const overflowTriggerRef = useRef<HTMLButtonElement>(null);
  const overflowPopRef = useRef<HTMLDivElement>(null);
  const wasOpenOnPointerDown = useRef(false);

  const closeOverflow = useCallback((returnFocus: boolean) => {
    const pop = overflowPopRef.current;
    if (nativePopover && pop) {
      try { pop.hidePopover(); } catch { /* already hidden */ }
    }
    setOverflowOpen(false);
    if (returnFocus) overflowTriggerRef.current?.focus({ preventScroll: true });
  }, [nativePopover]);

  function openOverflow() {
    const pop = overflowPopRef.current;
    setOverflowOpen(true);
    if (nativePopover && pop) {
      try { pop.showPopover(); } catch { /* already open */ }
    }
  }

  useEffect(() => {
    if (!overflowOpen) setPopPos(null);
  }, [overflowOpen]);

  const popListenerCleanup = useRef<(() => void) | null>(null);
  const popRefCallback = useCallback((node: HTMLDivElement | null) => {
    popListenerCleanup.current?.();
    popListenerCleanup.current = null;
    overflowPopRef.current = node;
    if (!nativePopover || !node) return;
    function onToggle(event: Event) {
      const target = event.currentTarget as HTMLElement;
      let isOpen: boolean;
      try { isOpen = target.matches(":popover-open"); } catch { return; }
      setOverflowOpen(isOpen);
      if (!isOpen && target.contains(document.activeElement)) {
        overflowTriggerRef.current?.focus({ preventScroll: true });
      }
    }
    node.addEventListener("toggle", onToggle);
    popListenerCleanup.current = () => node.removeEventListener("toggle", onToggle);
  }, [nativePopover]);

  useEffect(() => () => popListenerCleanup.current?.(), []);

  useLayoutEffect(() => {
    if (!overflowOpen) return;
    const trigger = overflowTriggerRef.current;
    const pop = overflowPopRef.current;
    if (!trigger || !pop) return;
    const rect = trigger.getBoundingClientRect();
    const popW = pop.offsetWidth || 288;
    const popH = pop.offsetHeight || 200;
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - popW - 8));
    let top = rect.bottom + 6;
    if (top + popH > window.innerHeight - 8) top = Math.max(8, rect.top - popH - 6);
    setPopPos({ top, left });
  }, [overflowOpen]);

  useEffect(() => {
    if (!overflowOpen) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      closeOverflow(true);
    }
    function onMouseDown(event: MouseEvent) {
      const target = event.target as Node;
      if (overflowPopRef.current?.contains(target) || overflowTriggerRef.current?.contains(target)) return;
      closeOverflow(false);
    }
    function onFocusIn(event: FocusEvent) {
      const target = event.target as Node | null;
      if (!target) return;
      if (overflowPopRef.current?.contains(target) || overflowTriggerRef.current?.contains(target)) return;
      closeOverflow(false);
    }
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("focusin", onFocusIn);
    };
  }, [overflowOpen, closeOverflow]);

  const chipGlyph = (status: string) =>
    status === "done" ? "✓" : status === "failed" ? "✗" : "…";

  if (features.length === 0) return null;

  const { groupChips, individualFeatures } = buildChipSections(features, groups ?? []);
  const sortedIndividual = individualFeatures.slice().sort((a, b) => a.feature.localeCompare(b.feature));

  type ChipItem = { kind: "group"; gc: GroupChip } | { kind: "feature"; f: DocumentFeature };
  const allChips: ChipItem[] = [
    ...groupChips.map((gc) => ({ kind: "group" as const, gc })),
    ...sortedIndividual.map((f) => ({ kind: "feature" as const, f })),
  ];

  const cap = THUMB_CHIP_CAP[thumbSize];
  const visible = allChips.slice(0, cap);
  const hidden = allChips.slice(cap);
  const hiddenCountLabel = `${hidden.length} more feature${hidden.length === 1 ? "" : "s"}`;

  return (
    <>
      <span className="feature-chips tile-feature-chips">
        {visible.map((item) => {
          if (item.kind === "group") {
            const { gc } = item;
            const tip = onReprocessGroup
              ? `${gc.membersTooltip}\n(click to reprocess)`
              : gc.membersTooltip;
            const memberNames = gc.members.map((m) => m.feature);
            if (!onReprocessGroup) {
              return (
                <span key={gc.id} className={`chip feat-${gc.worstStatus}`} title={tip}>
                  {gc.label} {chipGlyph(gc.worstStatus)}
                </span>
              );
            }
            return (
              <button
                key={gc.id}
                type="button"
                disabled={disabled}
                className={`chip chip-button feat-${gc.worstStatus}`}
                title={tip}
                onClick={(e) => {
                  e.stopPropagation();
                  onReprocessGroup(memberNames, gc.label);
                }}
              >
                {gc.label} {chipGlyph(gc.worstStatus)}
              </button>
            );
          }

          const { f } = item;
          const label = FEATURE_LABELS[f.feature] ?? f.feature;
          const glyph = chipGlyph(f.status);
          if (!onReprocess) {
            return (
              <span key={f.feature} className={`chip feat-${f.status}`} title={featureTooltip(f, rollup)}>
                {label} {glyph}
              </span>
            );
          }
          return (
            <button
              key={f.feature}
              type="button"
              disabled={disabled}
              className={`chip chip-button feat-${f.status}`}
              title={`${featureTooltip(f, rollup)}\n(click to reprocess)`}
              onClick={(e) => {
                e.stopPropagation();
                onReprocess(f.feature);
              }}
            >
              {label} {glyph}
            </button>
          );
        })}
        {hidden.length > 0 && (
          <button
            ref={overflowTriggerRef}
            type="button"
            className="chip chip-button chip-overflow chip-overflow-btn"
            aria-expanded={overflowOpen}
            aria-controls={popId}
            aria-label={`Show ${hiddenCountLabel}`}
            onPointerDown={() => {
              const pop = overflowPopRef.current;
              let openNow = overflowOpen;
              if (nativePopover && pop) {
                try { openNow = pop.matches(":popover-open"); } catch { /* use state */ }
              }
              wasOpenOnPointerDown.current = openNow;
            }}
            onClick={(e) => {
              e.stopPropagation();
              const shouldOpen = e.detail === 0 ? !overflowOpen : !wasOpenOnPointerDown.current;
              if (shouldOpen) openOverflow();
              else closeOverflow(true);
            }}
          >
            +{hidden.length}
          </button>
        )}
      </span>
      {hidden.length > 0 && (
        <div
          id={popId}
          ref={popRefCallback}
          popover="auto"
          role="dialog"
          aria-label={`${hiddenCountLabel} details`}
          className="tile-overflow-popover"
          data-open={overflowOpen}
          data-fallback={!nativePopover}
          style={popPos ? { position: "fixed", inset: "auto", top: popPos.top, left: popPos.left } : undefined}
          onClick={(e) => e.stopPropagation()}
        >
          {overflowOpen && (
            <>
              <div className="tile-overflow-head">
                <span>Hidden features ({hidden.length})</span>
                <button
                  type="button"
                  className="tile-overflow-close"
                  aria-label="Close hidden features"
                  onClick={() => closeOverflow(true)}
                >
                  ×
                </button>
              </div>
              <ul className="tile-overflow-list" aria-label="Hidden features">
                {hidden.map((item) =>
                  item.kind === "group" ? (
                    <li key={`g-${item.gc.id}`} className="tile-overflow-item">
                      <span className={`chip feat-${item.gc.worstStatus}`}>
                        {item.gc.label} {chipGlyph(item.gc.worstStatus)}
                      </span>
                      <span className="tile-overflow-status">{item.gc.worstStatus}</span>
                    </li>
                  ) : (
                    <li key={`f-${item.f.feature}`} className="tile-overflow-item">
                      <span className={`chip feat-${item.f.status}`}>
                        {FEATURE_LABELS[item.f.feature] ?? item.f.feature} {chipGlyph(item.f.status)}
                      </span>
                      <span className="tile-overflow-status">
                        {item.f.status}
                        {item.f.last_error ? ` — ${item.f.last_error}` : ""}
                      </span>
                    </li>
                  ),
                )}
              </ul>
            </>
          )}
        </div>
      )}
    </>
  );
}

function mimeGlyph(mime: string | null): string {
  if (!mime) return "DOC";
  if (mime.includes("pdf")) return "PDF";
  if (mime.startsWith("image/")) return "IMG";
  if (mime.startsWith("text/")) return "TXT";
  return "DOC";
}

const FAILURE_CODE_LABELS: Record<string, string> = {
  source_missing: "Source file missing",
  extract_interrupted: "Extraction interrupted",
  intake_interrupted: "Intake interrupted",
  too_large: "File too large",
  unsupported_type: "Unsupported file type",
  too_many_pages: "Too many pages",
  render_limit_exceeded: "Render limit exceeded",
  needs_ocr: "Needs OCR",
  indexing_error: "Indexing failed",
  internal_error: "Processing error",
};

function docSizeBytes(doc: DokDocument): number | null {
  const raw = doc.metadata?.size_bytes;
  return typeof raw === "number" && Number.isFinite(raw) && raw >= 0 ? raw : null;
}

function formatByteSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round((bytes / 1024) * 10) / 10} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${Math.round((bytes / (1024 * 1024)) * 10) / 10} MB`;
  return `${Math.round((bytes / (1024 * 1024 * 1024)) * 10) / 10} GB`;
}

function failureCodeLabel(doc: DokDocument): string {
  const code = typeof doc.metadata?.error_code === "string" ? doc.metadata.error_code : "";
  if (!code) return "Processing failed";
  return FAILURE_CODE_LABELS[code] ?? code.replace(/_/g, " ");
}

function failureFullMessage(doc: DokDocument): string | null {
  const msg = doc.metadata?.error_message;
  return typeof msg === "string" && msg.trim() ? msg : null;
}

function FailedDocInfo({ doc, category }: { doc: DokDocument; category?: string | null }) {
  if (doc.status !== "failed") return null;
  const size = docSizeBytes(doc);
  const pages = typeof doc.metadata?.page_count === "number" && doc.metadata.page_count > 0
    ? doc.metadata.page_count
    : null;
  const facts: string[] = [size !== null ? formatByteSize(size) : "size unknown"];
  if (pages !== null) facts.push(`${pages} page${pages === 1 ? "" : "s"}`);
  if (category) facts.push(category);
  const fullMsg = failureFullMessage(doc);
  return (
    <div className="failed-doc-info">
      <span className="failed-doc-facts">{facts.join(" · ")}</span>
      <span className="failed-doc-reason" title={fullMsg ?? undefined}>{failureCodeLabel(doc)}</span>
      {doc.summary ? (
        <span className="failed-doc-summary" title={doc.summary}>{doc.summary}</span>
      ) : null}
    </div>
  );
}

function StageMeter({ features }: { features: DocumentFeature[] }) {
  if (features.length === 0) {
    return (
      <div className="doc-card-meter">
        <span className="doc-card-meter-text muted">Not processed yet</span>
      </div>
    );
  }
  const statuses = features.map((f) => (f.status === "done" ? "ok" : f.status === "failed" ? "fail" : "run"));
  const ok = statuses.filter((s) => s === "ok").length;
  const fail = statuses.filter((s) => s === "fail").length;
  const run = statuses.filter((s) => s === "run").length;
  const text = fail > 0 ? `${fail} failed` : run > 0 ? `${run} running` : `${ok} stages ready`;
  return (
    <div className="doc-card-meter" aria-label={`${ok} of ${features.length} stages ready: ${text}`}>
      <span className="doc-card-meter-bars" aria-hidden="true">
        {statuses.slice(0, 12).map((cls, i) => (
          <i key={i} className={cls} />
        ))}
      </span>
      <span className="doc-card-meter-text">{text}</span>
    </div>
  );
}

/** A semantic thumbnail card with essential Simple fields and the full Advanced operations. */
function DocumentCard({
  doc,
  features,
  rollup,
  processing,
  category,
  mode,
  selected,
  selectionEnabled,
  onToggle,
  onOpen,
  onExpand,
  isPhone = false,
  onReprocessFailed,
  onReprocessFeature,
  onReprocessFeatureGroup,
  reprocessDisabled = false,
  featureGroups,
  thumbSize,
  tileFields,
  anySelected,
  tags,
  onClickTag,
  tagCounts,
  favorite = false,
  onEditTags,
  onToggleFavorite,
}: {
  doc: DokDocument;
  features: DocumentFeature[];
  rollup?: string | null;
  processing?: ProcessingSummary;
  category?: string | null;
  mode: UiMode;
  selected: boolean;
  selectionEnabled: boolean;
  onToggle: (id: string, shiftKey: boolean) => void;
  onOpen?: (id: string) => void;
  onExpand?: (doc: DokDocument) => void;
  isPhone?: boolean;
  onReprocessFailed?: (documentId: string, filename: string, sourceMissing?: boolean) => void;
  reprocessDisabled?: boolean;
  onReprocessFeature?: (documentId: string, feature: string, filename: string) => void;
  onReprocessFeatureGroup?: (documentId: string, members: string[], groupLabel: string, filename: string) => void;
  featureGroups?: FeatureGroup[];
  thumbSize: ThumbSize;
  tileFields: TileFields;
  anySelected: boolean;
  tags: { id: string; name: string; color: string }[];
  onClickTag?: (tagId: string) => void;
  tagCounts?: Record<string, number>;
  favorite?: boolean;
  onEditTags?: (id: string) => void;
  onToggleFavorite?: (id: string) => void;
}) {
  const thumbFeatureStatus = features.find((f) => f.feature === "thumbnail")?.status ?? "";
  const thumbCacheKey = `${doc.ingested_at ?? doc.created_at}:${doc.status}${thumbFeatureStatus ? `:${thumbFeatureStatus}` : ""}`;
  const thumbIdentity = `${doc.id}|${thumbCacheKey}`;
  const [failedThumbIdentity, setFailedThumbIdentity] = useState<string | null>(null);
  const imgFailed = failedThumbIdentity !== null && failedThumbIdentity === thumbIdentity;
  const title = doc.title ?? doc.original_filename;
  const titleId = `doc-card-title-${doc.id}`;
  const unidentifiableDescriptionId = `doc-card-unidentifiable-${doc.id}`;
  const health = documentHealth(doc, processing);
  const isAdvanced = mode === "advanced";
  const cardClass = [
    "doc-card-grid",
    isPhone ? "doc-card-phone" : "",
    `doc-card-size-${thumbSize}`,
    selectionEnabled && selected ? "selected" : "",
    selectionEnabled && anySelected ? "bulk-active" : "",
  ]
    .filter(Boolean)
    .join(" ");

  const healthBadge = (
    <StatusMicroBadge
      label={health.label}
      tone={health.tone}
      describedBy={health.label === "Unidentifiable" ? unidentifiableDescriptionId : undefined}
    />
  );
  const secondaryUnidentifiable = isAdvanced && doc.unidentifiable && health.label !== "Unidentifiable" ? (
    <span className="badge badge-unidentifiable doc-card-unidentifiable" title={`Unidentifiable: ${UNIDENTIFIABLE_EXPLANATION}`}>
      unidentifiable
    </span>
  ) : null;
  const lostSource = doc.metadata?.error_code === "source_missing";
  const failedReprocess = isAdvanced && doc.status === "failed" && onReprocessFailed ? (
    <button
      type="button"
      className="doc-card-reprocess"
      disabled={reprocessDisabled}
      title={lostSource ? "Original file is no longer on the server — choose the original file to upload again" : undefined}
      onClick={(e) => {
        e.stopPropagation();
        onReprocessFailed(doc.id, title, lostSource);
      }}
    >
      {lostSource ? "Re-upload" : "Reprocess"}
    </button>
  ) : null;

  return (
    <article className={cardClass} aria-labelledby={titleId} data-size={thumbSize}>
      <div className="doc-card-thumb-wrap">
        <button
          type="button"
          className="doc-card-preview"
          tabIndex={-1}
          aria-label={`Open ${title} preview`}
          onClick={() => onOpen?.(doc.id)}
        >
          {imgFailed ? (
            <span className="doc-card-thumb doc-thumb-fallback">
              {mimeGlyph(doc.detected_mime)}
            </span>
          ) : (
            <AuthImg
              lazy
              cacheKey={thumbCacheKey}
              className="doc-card-thumb"
              src={documentThumbnailUrl(doc.id)}
              alt={`Preview of ${title}`}
              loading="lazy"
              onError={() => setFailedThumbIdentity(thumbIdentity)}
            />
          )}
        </button>
        {selectionEnabled && (
          <label
            className="doc-card-check"
            data-selection-state={selected ? "selected" : anySelected ? "bulk" : "idle"}
          >
            <input
              type="checkbox"
              aria-label={`Select ${doc.original_filename}`}
              checked={selected}
              onChange={() => undefined}
              onClick={(e) => onToggle(doc.id, e.shiftKey)}
            />
          </label>
        )}
        {!isPhone && healthBadge}
        <ThumbTagStack
          tags={tags}
          docCounts={tagCounts}
          maxOnSmall={3}
          forceAll={thumbSize === "l"}
          onTagClick={onClickTag}
          docsTopOffset
        />
        {!isPhone && onToggleFavorite && (
          <button
            type="button"
            className={`doc-tile-fav-laptop${favorite ? " fav-on" : ""}`}
            aria-label={favorite ? `Remove ${title} from favorites` : `Add ${title} to favorites`}
            aria-pressed={favorite}
            title={favorite ? "Remove from favorites" : "Add to favorites"}
            onClick={(e) => {
              e.stopPropagation();
              onToggleFavorite(doc.id);
            }}
          >
            <svg viewBox="0 0 16 16" width="15" height="15" fill={favorite ? "currentColor" : "none"} stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" aria-hidden="true">
              <path d="M8 1.8l1.9 3.9 4.3.6-3.1 3 .7 4.2L8 11.4l-3.8 2.1.7-4.2-3.1-3 4.3-.6z" />
            </svg>
          </button>
        )}
        {isPhone && (
          <>
            <div className="doc-tile-acts doc-tile-acts-bl">
              {onToggleFavorite && (
                <button
                  type="button"
                  className={`doc-tile-act-sq doc-tile-fav-btn${favorite ? " fav-on" : ""}`}
                  aria-label={favorite ? `Remove ${title} from favorites` : `Add ${title} to favorites`}
                  aria-pressed={favorite}
                  title="Favorite"
                  onClick={(e) => {
                    e.stopPropagation();
                    onToggleFavorite(doc.id);
                  }}
                >
                  <svg viewBox="0 0 16 16" width="14" height="14" fill={favorite ? "currentColor" : "none"} stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" aria-hidden="true">
                    <path d="M8 1.8l1.9 3.9 4.3.6-3.1 3 .7 4.2L8 11.4l-3.8 2.1.7-4.2-3.1-3 4.3-.6z" />
                  </svg>
                </button>
              )}
              {healthBadge}
            </div>
            <div className="doc-tile-acts doc-tile-acts-br">
              {onEditTags && (
                <button
                  type="button"
                  className="doc-tile-act-sq doc-tile-tags-btn"
                  aria-label={`Edit tags for ${title}`}
                  title="Edit tags"
                  onClick={(e) => {
                    e.stopPropagation();
                    onEditTags(doc.id);
                  }}
                >
                  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M2.3 7.6V2.5h5.1l6.1 6.1-4.9 4.9-6.1-6.1z" />
                    <circle cx="5.2" cy="5.2" r="0.9" fill="currentColor" stroke="none" />
                  </svg>
                </button>
              )}
              <button
                type="button"
                className="doc-tile-act-sq doc-tile-open-new-btn"
                aria-label={`Open ${title} in new tab`}
                title="Open in new tab"
                onClick={(e) => {
                  e.stopPropagation();
                  window.open(
                    `${window.location.pathname}${window.location.search}#/documents?doc=${encodeURIComponent(doc.id)}`,
                    "_blank",
                    "noopener,noreferrer",
                  );
                }}
              >
                <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M9.5 2.5H13.5V6.5M13.5 2.5L7.5 8.5M6.5 3.5H3.5C2.7 3.5 2.5 3.8 2.5 4.5V12.5C2.5 13.2 2.7 13.5 3.5 13.5H11.5C12.2 13.5 12.5 13.2 12.5 12.5V9.5" />
                </svg>
              </button>
            </div>
          </>
        )}
        {onExpand && !isPhone && (
          <TileHoverActions
            title={title}
            onExpand={() => onExpand(doc)}
            onOpen={() => onOpen?.(doc.id)}
          />
        )}
      </div>
      {health.label === "Unidentifiable" && (
        <span id={unidentifiableDescriptionId} className="visually-hidden">
          {UNIDENTIFIABLE_EXPLANATION}
        </span>
      )}
      <div className="doc-card-body">
        {favorite && !isPhone && (
          <span className="doc-fav-star" title="Favorite" aria-label="Favorite">★</span>
        )}
        <h3 className="doc-card-heading" id={titleId}>
          <button
            type="button"
            className="link-button doc-card-title"
            aria-label={`Open ${title}`}
            title={title}
            onClick={() => onOpen?.(doc.id)}
          >
            {title}
          </button>
        </h3>
        {doc.status === "failed" && (
          <div className="failed-card-block">
            <p className="doc-card-meta-line failed-card-meta">
              {[
                docSizeBytes(doc) !== null ? formatByteSize(docSizeBytes(doc) as number) : "size unknown",
                ...(typeof doc.metadata?.page_count === "number" && doc.metadata.page_count > 0 ? [`${doc.metadata.page_count} page${doc.metadata.page_count === 1 ? "" : "s"}`] : []),
              ].join(" · ")}
            </p>
            <p className="doc-card-fail-reason" title={failureFullMessage(doc) ?? undefined}>{failureCodeLabel(doc)}</p>
          </div>
        )}
        {isPhone && !isAdvanced ? (
          <p className="doc-card-meta-line doc-card-phone-sub">
            <span>{category || <span className="muted">-</span>}</span>
            <span className="dotsep" aria-hidden="true">·</span>
            {doc.document_date ? (
              <time dateTime={doc.document_date}>{formatDate(doc.document_date)}</time>
            ) : (
              <span className="muted">-</span>
            )}
          </p>
        ) : thumbSize === "s" ? (
          <>
            {secondaryUnidentifiable && (
              <div className="doc-card-status-row">{secondaryUnidentifiable}</div>
            )}
            {isAdvanced ? (
              <StageMeter features={features} />
            ) : (
              <p className="doc-card-meta-line">
                <span>{category || <span className="muted">-</span>}</span>
              </p>
            )}
          </>
        ) : isAdvanced ? (
          <>
            <p className="doc-card-meta-line">
              <span>{category || <span className="muted">-</span>}</span>
              {tileFields.authored && doc.document_date ? (
                <span title="Authored date extracted from content">
                  Authored <time dateTime={doc.document_date}>{formatDate(doc.document_date)}</time>
                </span>
              ) : null}
              {tileFields.acquired ? (
                <span title="Ingested (system) date">
                  Ingested <time dateTime={doc.created_at}>{formatDate(doc.created_at)}</time>
                </span>
              ) : null}
              {secondaryUnidentifiable}
            </p>
            {tileFields.filename && (
              <p className="doc-card-meta doc-card-meta-filename" title={doc.original_filename}>
                {doc.original_filename}
              </p>
            )}
            {tileFields.summary && (thumbSize === "l" || (doc.status === "failed" && thumbSize === "m")) && doc.summary && (
              <p className="doc-card-summary">{doc.summary}</p>
            )}
            {features.length > 0 && (
              <div className="doc-card-badges">
                <ThumbnailFeatureChips
                  features={features}
                  rollup={rollup}
                  disabled={reprocessDisabled}
                  thumbSize={thumbSize}
                  groups={featureGroups}
                  onReprocess={
                    onReprocessFeature
                      ? (feat) => onReprocessFeature(doc.id, feat, doc.original_filename)
                      : undefined
                  }
                  onReprocessGroup={
                    onReprocessFeatureGroup
                      ? (members, groupLabel) =>
                          onReprocessFeatureGroup(doc.id, members, groupLabel, doc.original_filename)
                      : undefined
                  }
                />
              </div>
            )}
            {failedReprocess}
          </>
        ) : (
          <dl className="doc-card-simple-fields">
            <div>
              <dt>Category</dt>
              <dd>{category || <span className="muted">-</span>}</dd>
            </div>
            <div>
              <dt>
                Document date
                <span className="visually-hidden"> {DOCUMENT_DATE_EXPLANATION}</span>
              </dt>
              <dd>
                {doc.document_date ? (
                  <time
                    dateTime={doc.document_date}
                    title={`Ingested (system): ${formatDate(doc.created_at)}`}
                  >
                    {formatDate(doc.document_date)}
                  </time>
                ) : (
                  <span className="muted">-</span>
                )}
              </dd>
            </div>
          </dl>
        )}
      </div>
    </article>
  );
}

// Mirrors .docs-grid --thumb-min values so the first render already uses the expected column count
// (avoids re-chunking row wrappers right after mount, which would remount card subtrees needlessly).
const GRID_MIN_TRACK_PX: Record<ThumbSize, number> = { s: 128, m: 180, l: 250 };

function estimateInitialCols(thumbSize: ThumbSize): number {
  if (typeof window === "undefined") return 1;
  const minPx = GRID_MIN_TRACK_PX[thumbSize] ?? 180;
  const approxWidth = Math.max(0, Math.round(window.innerWidth * 0.9) - 40);
  return approxWidth > 0 ? Math.max(1, Math.floor((approxWidth + 12) / (minPx + 12))) : 1;
}

function useGridColumnCount(gridEl: HTMLDivElement | null, thumbSize: ThumbSize): number {
  const [cols, setCols] = useState(() => estimateInitialCols(thumbSize));
  useLayoutEffect(() => {
    if (!gridEl) return;
    function measure() {
      const width = gridEl!.clientWidth;
      if (width <= 0) return;
      const style = getComputedStyle(gridEl!);
      const minPx = parseFloat(style.getPropertyValue("--thumb-min")) || 180;
      const gap = parseFloat(style.columnGap || style.rowGap) || 12;
      const next = Math.max(1, Math.floor((width + gap) / (minPx + gap)));
      setCols((prev) => (prev === next ? prev : next));
    }
    measure();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(measure);
      observer.observe(gridEl);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [gridEl, thumbSize]);
  return cols;
}

function findSpatialTarget(current: HTMLElement, candidates: HTMLElement[], key: string): HTMLElement | null {
  const cur = current.getBoundingClientRect();
  const tol = 3;
  if (key === "Home" || key === "End") {
    const rowMates = candidates
      .map((el) => ({ el, r: el.getBoundingClientRect() }))
      .filter(({ r }) => r.top < cur.bottom - tol && r.bottom > cur.top + tol)
      .sort((a, b) => a.r.left - b.r.left);
    if (rowMates.length === 0) return null;
    return key === "Home" ? rowMates[0].el : rowMates[rowMates.length - 1].el;
  }
  const dirFilter = (r: DOMRect): boolean => {
    if (key === "ArrowRight") return r.left >= cur.right - tol;
    if (key === "ArrowLeft") return r.right <= cur.left + tol;
    if (key === "ArrowDown") return r.top >= cur.bottom - tol;
    return r.bottom <= cur.top + tol;
  };
  const scored = candidates
    .map((el) => ({ el, r: el.getBoundingClientRect() }))
    .filter(({ r }) => r.width > 0 && r.height > 0 && dirFilter(r))
    .map(({ el, r }) => {
      const overlap = key === "ArrowLeft" || key === "ArrowRight"
        ? r.top < cur.bottom - tol && r.bottom > cur.top + tol
        : r.left < cur.right - tol && r.right > cur.left + tol;
      const gap = key === "ArrowRight" ? Math.max(0, r.left - cur.right)
        : key === "ArrowLeft" ? Math.max(0, cur.left - r.right)
        : key === "ArrowDown" ? Math.max(0, r.top - cur.bottom)
        : Math.max(0, cur.top - r.bottom);
      const perpOffset = key === "ArrowLeft" || key === "ArrowRight"
        ? Math.abs((r.top + r.height / 2) - (cur.top + cur.height / 2))
        : Math.abs((r.left + r.width / 2) - (cur.left + cur.width / 2));
      return { el, overlap, score: gap + 2 * perpOffset, gap, perpOffset };
    });
  const aligned = scored.filter((c) => c.overlap).sort((a, b) => a.gap - b.gap || a.perpOffset - b.perpOffset);
  if (aligned.length > 0) return aligned[0].el;
  const fallback = scored.sort((a, b) => a.score - b.score);
  return fallback.length > 0 ? fallback[0].el : null;
}

/** Field-chooser popover for Advanced thumbnails, rendered next to the S/M/L size control.
 * Persisted to localStorage by the parent (mirrors the thumbSize pattern). */
function FieldsControl({
  fields,
  onChange,
}: {
  fields: TileFields;
  onChange: (f: TileFields) => void;
}) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLSpanElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    function onOutside(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onFocusOutside(e: FocusEvent) {
      if (containerRef.current && e.target instanceof Node && !containerRef.current.contains(e.target)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", onOutside);
    document.addEventListener("focusin", onFocusOutside);
    return () => {
      document.removeEventListener("mousedown", onOutside);
      document.removeEventListener("focusin", onFocusOutside);
    };
  }, [open]);

  function toggle(key: keyof TileFields) {
    onChange({ ...fields, [key]: !fields[key] });
  }

  const FIELD_LABELS: [keyof TileFields, string][] = [
    ["summary", "Summary"],
    ["authored", "Authored date"],
    ["acquired", "Acquired date"],
    ["filename", "Filename"],
  ];

  return (
    <span
      className="tile-fields-control"
      ref={containerRef}
      onKeyDown={(event) => {
        if (!open || event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus({ preventScroll: true });
      }}
    >
      <button
        ref={triggerRef}
        type="button"
        className="tile-fields-btn"
        aria-label="Choose tile fields"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
      >
        Fields
      </button>
      {open && (
        <div
          className="tile-fields-popover"
          role="dialog"
          aria-label="Tile fields"
        >
          {FIELD_LABELS.map(([key, label]) => (
            <label key={key} className="tile-fields-item">
              <input
                type="checkbox"
                checked={fields[key]}
                onChange={() => toggle(key)}
              />{" "}
              {label}
            </label>
          ))}
        </div>
      )}
    </span>
  );
}

function SortControl({
  order,
  onChange,
}: {
  order: DocumentOrder;
  onChange: (order: DocumentOrder) => void;
}) {
  return (
    <span className="sort-control">
      <label>
        <span className="docs-action-label">Sort</span>{" "}
        <select
          aria-label="Sort by"
          value={order}
          onChange={(e) => onChange(e.target.value as DocumentOrder)}
        >
          {ORDER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
    </span>
  );
}

function ThumbSizeControl({
  size,
  onChange,
}: {
  size: ThumbSize;
  onChange: (s: ThumbSize) => void;
}) {
  return (
    <span
      className="thumb-size"
      role="radiogroup"
      aria-label="Thumbnail size"
      onKeyDown={(event) => {
        if (!["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp"].includes(event.key)) return;
        event.preventDefault();
        const order: ThumbSize[] = ["s", "m", "l"];
        const dir = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : -1;
        const next = order[(order.indexOf(size) + dir + order.length) % order.length];
        onChange(next);
        const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
        buttons[order.indexOf(next)]?.focus();
      }}
    >
      {(["s", "m", "l"] as ThumbSize[]).map((s) => (
        <button
          key={s}
          type="button"
          role="radio"
          tabIndex={size === s ? 0 : -1}
          aria-checked={size === s}
          aria-label={`${s === "s" ? "Small" : s === "m" ? "Medium" : "Large"} thumbnails`}
          onClick={() => onChange(s)}
        >
          {s.toUpperCase()}
        </button>
      ))}
    </span>
  );
}

/** Bulk tag update dialog (#548): add or remove a picked set of tags across the selected
 * documents (radio mode + tag checkboxes, then POST /documents/tags:bulk). */
function BulkTagDialog({
  count,
  applying,
  onApply,
  onClose,
}: {
  count: number;
  applying: boolean;
  onApply: (add: string[], remove: string[]) => void;
  onClose: () => void;
}) {
  const [tags, setTags] = useState<TagOut[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [mode, setMode] = useState<"add" | "remove">("add");

  useEffect(() => {
    fetchTags()
      .then(setTags)
      .catch(() => setTags([]));
  }, []);

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <div className="bulk-tag-dialog" role="dialog" aria-label="Bulk tag update">
      <p>
        {count.toLocaleString()} document{count === 1 ? "" : "s"} selected
      </p>
      <div role="radiogroup" aria-label="Tag action">
        <label>
          <input
            type="radio"
            name="bulk-tag-mode"
            checked={mode === "add"}
            onChange={() => setMode("add")}
          />{" "}
          Add tags
        </label>
        <label>
          <input
            type="radio"
            name="bulk-tag-mode"
            checked={mode === "remove"}
            onChange={() => setMode("remove")}
          />{" "}
          Remove tags
        </label>
      </div>
      {tags === null ? (
        <p role="status">Loading tags…</p>
      ) : tags.length === 0 ? (
        <p className="muted">No tags yet — create them under Tags in the main menu.</p>
      ) : (
        <ul className="bulk-tag-list">
          {tags.map((t) => (
            <li key={t.id}>
              <label>
                <input
                  type="checkbox"
                  checked={selected.has(t.id)}
                  onChange={() => toggle(t.id)}
                />{" "}
                <TagChip name={t.name} color={t.color} />
              </label>
            </li>
          ))}
        </ul>
      )}
      <div className="tag-editor-actions">
        <button
          type="button"
          disabled={applying || selected.size === 0}
          onClick={() =>
            onApply(mode === "add" ? [...selected] : [], mode === "remove" ? [...selected] : [])
          }
        >
          {applying ? "Applying…" : "Apply"}
        </button>
        <button type="button" disabled={applying} onClick={onClose}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function filtersForPrefs(prefs: DocumentsUiPrefs): DocumentFilters {
  return {
    query: prefs.query || undefined,
    statuses: prefs.statuses,
    categories: prefs.categories,
    needsAttention: prefs.needsAttention || undefined,
    unidentifiable: prefs.unidentifiable || undefined,
    tokens: prefs.tokens,
    tokenMatch: prefs.tokens?.length ? (prefs.tokenMatch ?? "all") : undefined,
    tags: prefs.tags.length ? prefs.tags : undefined,
    tagMatch: prefs.tags.length ? prefs.tagMatch : undefined,
  };
}

export function DocumentsPanel({
  onOpenDocument,
  mode = "advanced",
  initialNeedsAttention = false,
  initialCategory = "",
  initialFilterPreset,
}: {
  onOpenDocument?: (id: string) => void;
  mode?: UiMode;
  initialNeedsAttention?: boolean;
  initialCategory?: string;
  initialFilterPreset?: DocumentsFilterPreset;
}) {
  const [state, setState] = useState<DocsState>({ kind: "loading" });
  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [initialUi] = useState<DocumentsUiPrefs>(() => {
    const stored = migrateDocumentsUiPrefs(loadJSON<unknown>(DOCS_UI_KEY, {}));
    const parsed = parseDocumentsHash(window.location.hash, stored);
    return applyDocumentsPreset(
      withDocumentsDeepLinks(parsed.prefs, initialCategory, initialNeedsAttention),
      initialFilterPreset,
    );
  });
  const [uiPrefs, setUiPrefs] = useState<DocumentsUiPrefs>(initialUi);
  const view = uiPrefs.view;
  const isPhone = useMediaQuery("(max-width: 640px)");
  const mobileViewport = useMobileFilters();
  const advMobileBar = mode === "advanced" && mobileViewport;
  const [phonePerRow, setPhonePerRow] = useState<1 | 2>(() => {
    try {
      return localStorage.getItem("doktok.docs.phonePerRow") === "1" ? 1 : 2;
    } catch {
      return 2;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem("doktok.docs.phonePerRow", String(phonePerRow));
    } catch {
      // storage unavailable (private mode quota) - non-fatal
    }
  }, [phonePerRow]);
  const sort = uiPrefs.sort;
  const dir = uiPrefs.dir;
  const setView = useCallback((next: View) => setUiPrefs((current) => ({ ...current, view: next })), []);
  const setOrder = useCallback((next: DocumentOrder) => {
    setUiPrefs((current) => ({ ...current, ...orderToSort(next) }));
  }, []);
  const commitFilters = useCallback((next: DocumentsUiPrefs) => {
    setUiPrefs(migrateDocumentsUiPrefs(next));
  }, []);
  const [tagCatalog, setTagCatalog] = useState<TagOut[]>([]);
  const [thumbSize, setThumbSize] = useState<ThumbSize>(() => readThumbSize());
  const [tileFields, setTileFields] = useState<TileFields>(() => readTileFields());
  const [windowSize, setWindowSize] = useState(PAGE_SIZE);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [expandedDocumentId, setExpandedDocumentId] = useState<string | null>(null);
  const [hoverPreviewDoc, setHoverPreviewDoc] = useState<DokDocument | null>(null);
  const closeHoverPreviewLayer = useBackLayer(
    hoverPreviewDoc !== null,
    () => setHoverPreviewDoc(null),
    "doc-grid-preview",
  );
  const expandDocument = useCallback((doc: DokDocument) => setHoverPreviewDoc(doc), []);
  const [activeCellDocId, setActiveCellDocId] = useState<string | null>(null);
  const [thumbsGridEl, setThumbsGridEl] = useState<HTMLDivElement | null>(null);
  const gridColumnCount = useGridColumnCount(thumbsGridEl, thumbSize);
  const tagCountsById = useMemo(() => Object.fromEntries((Array.isArray(tagCatalog) ? tagCatalog : []).map((t) => [t.id, t.document_count])), [tagCatalog]);
  const effectiveGridCols = isPhone || mode === "simple" ? phonePerRow : gridColumnCount;
  const [selectionMode, setSelectionMode] = useState<SelectionMode>("manual");
  const [loading, setLoading] = useState(true);
  // When the snapshot was truncated at the cap, the banner must say "first N of total", not "all".
  const [selectAllTruncated, setSelectAllTruncated] = useState(false);
  const [selectAllTotal, setSelectAllTotal] = useState(0);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  function beginBusy(): boolean {
    if (busyRef.current) return false;
    busyRef.current = true;
    setBusy(true);
    return true;
  }
  function endBusy(): void {
    busyRef.current = false;
    setBusy(false);
  }
  // Live progress for a running bulk action (bounded-concurrency fan-out); null when idle.
  const [bulkProgress, setBulkProgress] = useState<{ label: string; done: number; total: number } | null>(null);
  const [bulkRetry, setBulkRetry] = useState<{
    label: string;
    action: (id: string) => Promise<void>;
    ids: string[];
  } | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<FeatureCatalogEntry[]>([]);
  const [featureGroups, setFeatureGroups] = useState<FeatureGroup[]>([]);
  const [reprocessFeature, setReprocessFeature] = useState("");
  const [reprocessAllFeatureValue, setReprocessAllFeatureValue] = useState("");
  const [notice, setNotice] = useState("");
  const reuploadInputRef = useRef<HTMLInputElement>(null);
  const lostSourceTargetRef = useRef<{ id: string; filename: string } | null>(null);
  const [resultAnnouncement, setResultAnnouncement] = useState("");
  const loadAbort = useRef<AbortController | null>(null);
  const pollAbort = useRef<AbortController | null>(null);
  const activeLoadsRef = useRef(0);
  const requestSeqRef = useRef(0);
  const selectAllAbort = useRef<AbortController | null>(null);
  const lastToggled = useRef<string | null>(null);
  const bulkTagTriggerRef = useRef<HTMLButtonElement>(null);
  // The header "select all" checkbox needs an indeterminate (some-but-not-all) visual; React has no
  // prop for it, so we drive the DOM property from an effect.
  const selectAllRef = useRef<HTMLInputElement>(null);

  // The filter snapshot shared by the list load and the "select all matching" id fetch, so the
  // cross-page selection is taken against the exact same query the list is showing.
  const filters = useMemo<DocumentFilters>(
    () => filtersForPrefs(uiPrefs),
    [
      uiPrefs.query,
      uiPrefs.statuses,
      uiPrefs.categories,
      uiPrefs.needsAttention,
      uiPrefs.unidentifiable,
      uiPrefs.tokens,
      uiPrefs.tokenMatch,
      uiPrefs.tags,
      uiPrefs.tagMatch,
    ],
  );
  const lastSavedUi = useRef<string | null>(null);
  const lastUrlUi = useRef<string | null>(null);
  const adoptedHashUi = useRef<string | null>(null);
  const lastAdoptedUrl = useRef<string | null>(null);

  useEffect(() => {
    function adoptHash() {
      const route = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0];
      if (route !== "documents") return;
      // Same-hash pushState/back entries (in-app layers #1120) emit popstate without a URL change.
      if (lastAdoptedUrl.current === window.location.hash) return;
      lastAdoptedUrl.current = window.location.hash;
      const stored = migrateDocumentsUiPrefs(loadJSON<unknown>(DOCS_UI_KEY, {}));
      const parsed = parseDocumentsHash(window.location.hash, stored);
      const next = parsed.explicit
        ? parsed.prefs
        : applyDocumentsPreset(
            withDocumentsDeepLinks(parsed.prefs, initialCategory, initialNeedsAttention),
            initialFilterPreset,
          );
      const serialized = JSON.stringify(next);
      adoptedHashUi.current = serialized;
      setUiPrefs(next);
    }
    window.addEventListener("hashchange", adoptHash);
    window.addEventListener("popstate", adoptHash);
    return () => {
      window.removeEventListener("hashchange", adoptHash);
      window.removeEventListener("popstate", adoptHash);
    };
  }, [initialCategory, initialNeedsAttention, initialFilterPreset]);

  // The tag catalog for the filter popover (fetched once on mount).
  useEffect(() => {
    fetchTags()
      .then(setTagCatalog)
      .catch(() => undefined);
  }, []);

  // Click a tag chip anywhere (list cell or card): filter the list to that tag (#549).
  function filterByTag(tagId: string) {
    setUiPrefs((current) => ({ ...current, tags: [tagId], tagMatch: "all" }));
    setWindowSize(PAGE_SIZE);
  }

  const countDocuments = useCallback(async (draft: DocumentsUiPrefs, signal: AbortSignal) => {
    const page = await fetchDocuments(
      { ...filtersForPrefs(draft), sort: draft.sort, dir: draft.dir, limit: 1 },
      signal,
    );
    return page.total;
  }, []);

  const load = useCallback((background = false) => {
    const query = { ...filters, sort, dir };
    if (background) {
      // Never let a 4s background poll abort or overlap an in-flight foreground query load.
      if (activeLoadsRef.current > 0) return;
      pollAbort.current?.abort();
    } else {
      loadAbort.current?.abort();
      pollAbort.current?.abort();
    }
    const ctrl = new AbortController();
    if (background) pollAbort.current = ctrl;
    else loadAbort.current = ctrl;
    const seq = ++requestSeqRef.current;
    activeLoadsRef.current += 1;
    setLoading(true);
    void (async () => {
      // Rebuild the current window (newest `windowSize`) from the top via keyset pages, so the poll
      // refreshes the whole loaded window in place - never resetting to one page, never blanking.
      let items: DokDocument[] = [];
      let total = 0;
      let cursor: string | undefined;
      let next: string | null = null;
      const processing: Record<string, ProcessingSummary> = {};
      const stats: NonNullable<DocumentPage["stats"]> = {};
      const tagsMap: Record<string, { id: string; name: string; color: string }[]> = {};
      const favSet = new Set<string>();
      do {
        const page = await fetchDocuments({ ...query, cursor, limit: PAGE_SIZE }, ctrl.signal);
        items = items.concat(page.items);
        total = page.total;
        next = page.next_cursor;
        cursor = next ?? undefined;
        Object.assign(processing, page.processing ?? {});
        Object.assign(stats, page.stats ?? {});
        Object.assign(tagsMap, page.tags ?? {});
        for (const fid of page.favorites ?? []) favSet.add(fid);
      } while (next && items.length < windowSize);
      // Scope badges to the loaded documents, not the whole tenant (whose ledger is row-capped and
      // would silently drop the newest documents' badges once a tenant has many documents).
      const features = await fetchFeatures(
        items.map((d) => d.id),
        ctrl.signal,
      );
      if (ctrl.signal.aborted || seq !== requestSeqRef.current) return;
      setRefreshError(null);
      setState({
        kind: "ok",
        docs: items,
        total,
        hasMore: next !== null,
        features: groupByDocument(features),
        processing,
        stats,
        tags: tagsMap,
        favorites: favSet,
      });
    })()
      .catch((err: unknown) => {
        if (ctrl.signal.aborted || seq !== requestSeqRef.current) return; // superseded; ignore
        const message = err instanceof Error ? err.message : "unknown error";
        setRefreshError(message);
        setState((prev) => (prev.kind === "ok" ? prev : { kind: "error", message }));
      })
      .finally(() => {
        activeLoadsRef.current = Math.max(0, activeLoadsRef.current - 1);
        if (activeLoadsRef.current === 0) setLoading(false);
      });
  }, [filters, sort, dir, windowSize]);

  // Reset the window synchronously during render when the query/sort changes so the load effect
  // never fires once for the old window and again for PAGE_SIZE after a filter change.
  const loadQueryKey = JSON.stringify([filters, sort, dir]);
  const [windowQueryKey, setWindowQueryKey] = useState(loadQueryKey);
  if (windowQueryKey !== loadQueryKey) {
    setWindowQueryKey(loadQueryKey);
    setWindowSize(PAGE_SIZE);
  }

  useEffect(() => {
    load(false);
  }, [load]);
  useInterval(() => load(true), 4000);

  // Drop cross-page selection whenever a filter/sort changes (a new query is a fresh browse), and
  // invalidate any in-flight select-all-matching snapshot.
  useEffect(() => {
    selectAllAbort.current?.abort();
    lastToggled.current = null;
    setSelected(new Set());
    setSelectionMode("manual");
    setSelectAllTruncated(false);
  }, [
    uiPrefs.query,
    uiPrefs.statuses,
    uiPrefs.categories,
    uiPrefs.needsAttention,
    uiPrefs.unidentifiable,
    sort,
    dir,
    uiPrefs.tokens,
    uiPrefs.tokenMatch,
    uiPrefs.tags,
    uiPrefs.tagMatch,
  ]);

  // Thumbnail size + tile fields persist per user; the mount run adopts the restored value
  // without writing it back (anti-clobber guard, #522).
  const lastSavedThumb = useRef<string | null>(null);
  useEffect(() => {
    if (lastSavedThumb.current === null) {
      lastSavedThumb.current = thumbSize;
      return;
    }
    if (lastSavedThumb.current === thumbSize) return;
    lastSavedThumb.current = thumbSize;
    persistThumbSize(thumbSize);
  }, [thumbSize]);
  const lastSavedTile = useRef<string | null>(null);
  useEffect(() => {
    const serialized = JSON.stringify(tileFields);
    if (lastSavedTile.current === null) {
      lastSavedTile.current = serialized;
      return;
    }
    if (lastSavedTile.current === serialized) return;
    lastSavedTile.current = serialized;
    persistTileFields(tileFields);
  }, [tileFields]);
  // Persist committed library state per user without writing back the restored mount baseline.
  useEffect(() => {
    const serialized = JSON.stringify(uiPrefs);
    if (lastSavedUi.current === null) {
      lastSavedUi.current = serialized;
      return;
    }
    if (lastSavedUi.current === serialized) return;
    lastSavedUi.current = serialized;
    saveJSON(DOCS_UI_KEY, uiPrefs);
  }, [uiPrefs]);

  // Desktop search is debounced, desktop filters commit immediately, and mobile drafts commit on Apply.
  useEffect(() => {
    const route = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0];
    if (route !== "documents") return;
    lastAdoptedUrl.current = window.location.hash;
    const serialized = JSON.stringify(uiPrefs);
    if (lastUrlUi.current === serialized) {
      adoptedHashUi.current = null;
      return;
    }
    const first = lastUrlUi.current === null;
    lastUrlUi.current = serialized;
    if (adoptedHashUi.current === serialized) {
      adoptedHashUi.current = null;
      return;
    }
    adoptedHashUi.current = null;
    if (first && !initialCategory && !initialNeedsAttention) return;
    const nextHash = serializeDocumentsHash(uiPrefs);
    if (window.location.hash === nextHash) return;
    window.history.replaceState(window.history.state, "", nextHash);
    lastAdoptedUrl.current = window.location.hash;
  }, [uiPrefs, initialCategory, initialNeedsAttention]);

  // Keep the bulk selection in sync with what's actually shown (filter/poll can drop documents),
  // so an action never targets a hidden/gone document and select-all stays correct. CRITICAL: in
  // all-matching mode the selection is a cross-page snapshot taken at activation - pruning it to the
  // loaded window here would silently discard every off-screen id on the next 4s poll, so skip it.
  useEffect(() => {
    if (selectionMode === "all-matching") return;
    if (state.kind !== "ok") return;
    const ids = new Set(state.docs.map((d) => d.id));
    setSelected((prev) => {
      const next = new Set([...prev].filter((id) => ids.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [state, selectionMode]);

  // Drive the header checkbox's indeterminate (some-but-not-all selected) DOM property.
  useEffect(() => {
    if (!selectAllRef.current) return;
    const loaded = state.kind === "ok" ? state.docs : [];
    const loadedSelected = loaded.filter((d) => selected.has(d.id)).length;
    selectAllRef.current.indeterminate = loadedSelected > 0 && loadedSelected < loaded.length;
    // Recompute whenever either the selection or the loaded page changes.
  }, [selected, state]);
  useEffect(() => {
    fetchCategories()
      .then(setCategories)
      .catch(() => setCategories([]));
    fetchFeatureCatalog()
      .then(setCatalog)
      .catch(() => setCatalog([]));
    fetchFeatureGroups()
      .then(setFeatureGroups)
      .catch(() => setFeatureGroups([]));
  }, []);

  const docs = state.kind === "ok" ? state.docs : [];
  useEffect(() => {
    if (expandedDocumentId && !docs.some((doc) => doc.id === expandedDocumentId)) {
      setExpandedDocumentId(null);
    }
  }, [docs, expandedDocumentId]);
  const expandedDocuments = useMemo(
    () => expandedDocumentId ? { [expandedDocumentId]: true } : {},
    [expandedDocumentId],
  );
  const changeExpandedDocuments = useCallback((next: Record<string, boolean>) => {
    setExpandedDocumentId(Object.keys(next).find((id) => next[id]) ?? null);
  }, []);
  const total = state.kind === "ok" ? state.total : 0;
  const [corpusTotal, setCorpusTotal] = useState<number | null>(null);
  const hasActiveDocFilters = Boolean(
    uiPrefs.query ||
      uiPrefs.tokens?.length ||
      uiPrefs.statuses.length ||
      uiPrefs.categories.length ||
      uiPrefs.tags.length ||
      uiPrefs.needsAttention ||
      uiPrefs.unidentifiable,
  );
  useEffect(() => {
    if (!hasActiveDocFilters && state.kind === "ok") setCorpusTotal(state.total);
  }, [hasActiveDocFilters, state]);
  const hasMore = state.kind === "ok" && state.hasMore;
  const hasSearch = Boolean(uiPrefs.query);
  const hasFilters = Boolean(
    uiPrefs.statuses.length ||
      uiPrefs.categories.length ||
      uiPrefs.tags.length ||
      uiPrefs.tokens?.length ||
      uiPrefs.needsAttention ||
      uiPrefs.unidentifiable,
  );
  const isFiltered = hasSearch || hasFilters;
  const resultQualifier = hasSearch && hasFilters
    ? " (search + filtered)"
    : hasSearch
      ? " (search)"
      : hasFilters
        ? " (filtered)"
        : "";
  const resultText = state.kind === "ok"
    ? `Showing ${docs.length} of ${total} document${total === 1 ? "" : "s"}${resultQualifier}`
    : "";
  useEffect(() => {
    const timer = setTimeout(() => setResultAnnouncement(resultText ? `Results updated: ${resultText}` : ""), 300);
    return () => clearTimeout(timer);
  }, [resultText]);
  const [sortAnnouncement, setSortAnnouncement] = useState("");
  const prevSortKey = useRef(`${sort}|${dir}`);
  useEffect(() => {
    const key = `${sort}|${dir}`;
    if (prevSortKey.current === key) return;
    prevSortKey.current = key;
    const label = ORDER_OPTIONS.find((option) => option.value === orderFor(sort, dir))?.label ?? `${sort} ${dir}`;
    setSortAnnouncement(`Sort updated: ${label}`);
  }, [sort, dir]);
  // How the loaded page sits inside the selection: drives the header checkbox (checked/indeterminate)
  // and the "select all matching" reveal rule.
  const loadedSelectedCount = docs.filter((d) => selected.has(d.id)).length;
  const allLoadedSelected = docs.length > 0 && loadedSelectedCount === docs.length;
  // State A: every loaded row is ticked AND there are more matching off-page -> offer the cross-page
  // selection. Gate on total (not hasMore) so it shows even when the whole window is loaded.
  const offerSelectAll =
    selectionMode === "manual" && allLoadedSelected && total > docs.length;
  const showSelectAllBanner = offerSelectAll || (selectionMode === "all-matching" && selected.size > 0);

  // Drop the selection entirely and return to manual mode (banner "Clear selection" + bulk-bar Clear).
  function clearSelection() {
    setSelected(new Set());
    setSelectionMode("manual");
    setSelectAllTruncated(false);
  }

  function clearAllFilters() {
    commitFilters({
      ...uiPrefs,
      query: "",
      statuses: [],
      categories: [],
      needsAttention: false,
      unidentifiable: false,
      tags: [],
      tagMatch: "all",
      tokens: [],
      tokenMatch: "all",
    });
    setWindowSize(PAGE_SIZE);
    lastToggled.current = null;
    clearSelection();
  }

  function toggle(id: string, shiftKey: boolean) {
    // A manual row change while in all-matching mode collapses the cross-page snapshot back to the
    // loaded page (the row being clicked is currently ticked, so this deselects it).
    if (selectionMode === "all-matching") {
      setSelectionMode("manual");
      setSelectAllTruncated(false);
      const loaded = new Set(docs.map((d) => d.id));
      setSelected((prev) => {
        const next = new Set([...prev].filter((x) => loaded.has(x)));
        next.delete(id);
        return next;
      });
      lastToggled.current = id;
      return;
    }
    const anchor = lastToggled.current;
    setSelected((prev) => {
      const next = new Set(prev);
      const order = docs.map((d) => d.id);
      if (shiftKey && anchor && order.includes(anchor) && order.includes(id)) {
        const a = order.indexOf(anchor);
        const b = order.indexOf(id);
        for (let i = Math.min(a, b); i <= Math.max(a, b); i++) next.add(order[i]);
      } else if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
    lastToggled.current = id;
  }

  function toggleAll() {
    if (selectionMode === "all-matching" || allLoadedSelected) {
      clearSelection();
    } else {
      setSelected(new Set(docs.map((d) => d.id)));
    }
  }

  // Take a cross-page snapshot of every id matching the current filter (capped server-side). The set
  // becomes the source of truth for bulk actions and survives the poll's prune until the mode exits.
  async function selectAllMatching() {
    selectAllAbort.current?.abort();
    const ctrl = new AbortController();
    selectAllAbort.current = ctrl;
    try {
      const selection = await fetchDocumentIds(filters, ctrl.signal);
      if (ctrl.signal.aborted || selectAllAbort.current !== ctrl) return;
      setSelected(new Set(selection.ids));
      setSelectionMode("all-matching");
      setSelectAllTruncated(selection.truncated);
      setSelectAllTotal(selection.total);
      lastToggled.current = null;
    } catch (err: unknown) {
      if (ctrl.signal.aborted) return;
      setNotice(
        `Could not select all matching: ${err instanceof Error ? err.message : "error"}`,
      );
    }
  }

  async function runBulk(
    action: (id: string) => Promise<void>,
    label: string,
    onlyIds?: string[],
  ) {
    if (!beginBusy()) return;
    setNotice("");
    setBulkRetry(null);
    const ids = onlyIds ?? [...selected];
    setBulkProgress({ label, done: 0, total: ids.length });
    // Bounded-concurrency fan-out: at most BULK_CONCURRENCY requests in flight so a many-thousand-id
    // selection doesn't stampede the backend. Report per-item outcomes; surface live progress.
    const failedIds: string[] = [];
    let done = 0;
    let cursor = 0;
    async function worker() {
      for (;;) {
        const index = cursor++;
        if (index >= ids.length) return;
        try {
          await action(ids[index]);
        } catch {
          failedIds.push(ids[index]);
        }
        done += 1;
        setBulkProgress({ label, done, total: ids.length });
      }
    }
    const lanes = Math.min(BULK_CONCURRENCY, ids.length);
    await Promise.all(Array.from({ length: lanes }, () => worker()));
    clearSelection();
    setBulkProgress(null);
    endBusy();
    setNotice(
      failedIds.length === 0
        ? `${label}: ${ids.length} document(s) succeeded.`
        : `${label}: ${ids.length - failedIds.length} succeeded, ${failedIds.length} failed.`,
    );
    setBulkRetry(failedIds.length > 0 ? { label, action, ids: failedIds } : null);
    load(false);
  }

  function reprocessSelected() {
    if (!canReprocess || busyRef.current) return;
    const value = reprocessFeature;
    if (value.startsWith("group:")) {
      const g = featureGroups.find((x) => x.id === value.slice("group:".length));
      if (!g) return;
      if (
        !window.confirm(
          `Reprocess "${g.label}" for ${selected.size} document(s)? This queues the full group (${g.badge_members.join(", ")}) plus downstream dependents.`,
        )
      )
        return;
      // Re-queue the group's full reprocess set (auto-chain) for each selected document.
      void runBulk(
        (id) => Promise.all(g.reprocess_set.map((m) => retryDocumentFeature(id, m))).then(() => {}),
        `Reprocess ${g.label}`,
      );
      setReprocessFeature("");
      reprocessAutoPicked.current = false;
      return;
    }
    const spec = catalog.find((c) => c.name === value);
    if (!spec) return;
    if (!window.confirm(`Reprocess "${spec.label}" for ${selected.size} document(s)?`)) return;
    // Resetting the feature re-queues it; the worker's reconciler re-derives it from stored content.
    void runBulk((id) => retryDocumentFeature(id, value), `Reprocess ${spec.label}`);
    setReprocessFeature("");
    reprocessAutoPicked.current = false;
  }

  // Bulk tag update (#548): add/remove the picked tag set across the selection in ONE request
  // (not the per-document fan-out), then refresh and clear.
  const [bulkTagOpen, setBulkTagOpen] = useState(false);
  const [favToast, setFavToast] = useState<{ message: string; undo: () => Promise<void> } | null>(null);
  const [favUndoBusy, setFavUndoBusy] = useState(false);
  const [tagEditDocId, setTagEditDocId] = useState<string | null>(null);
  const [bulkTagApplying, setBulkTagApplying] = useState(false);

  function closeBulkTags() {
    setBulkTagOpen(false);
    bulkTagTriggerRef.current?.focus({ preventScroll: true });
  }

  async function applyBulkTags(add: string[], remove: string[]) {
    setBulkTagApplying(true);
    setNotice("");
    try {
      const result = await bulkUpdateDocumentTags([...selected], add, remove);
      const what = [
        add.length > 0 ? `+${add.length} tag(s)` : "",
        remove.length > 0 ? `-${remove.length} tag(s)` : "",
      ]
        .filter(Boolean)
        .join(", ");
      setNotice(`Tags (${what}): ${result.updated} document(s) updated.`);
      clearSelection();
      setBulkTagOpen(false);
      load();
    } catch (err: unknown) {
      setNotice(`Could not update tags: ${err instanceof Error ? err.message : "error"}`);
    } finally {
      setBulkTagApplying(false);
    }
  }

  // Toolbar "Reprocess all documents": the chosen value is either a group (group:<id>, which runs
  // the whole group in dependency order server-side) or a single non-grouped feature.
  async function reprocessAllSelection() {
    if (!canReprocess || busyRef.current) return;
    const value = reprocessAllFeatureValue;
    if (value === "") return;
    const isGroup = value.startsWith("group:");
    const group = isGroup ? featureGroups.find((g) => g.id === value.slice("group:".length)) : null;
    const spec = isGroup ? null : catalog.find((c) => c.name === value);
    const label = group?.label ?? spec?.label;
    if (!label) return;
    const detail = group
      ? `This re-runs ${group.badge_members.join(", ")} (and its dependents) on every document`
      : "This re-queues the model for ALL documents";
    let tenantTotal: number;
    try {
      const page = await fetchDocuments({ limit: 1 });
      tenantTotal = page.total;
    } catch (err: unknown) {
      setNotice(`Could not load tenant document count: ${err instanceof Error ? err.message : "error"}`);
      return;
    }
    if (busyRef.current) return;
    if (
      !window.confirm(
        `Re-run ${label} on every document in this tenant (${tenantTotal.toLocaleString()} documents total, ignoring active filters)?\n\n${detail} (cost + time). Continue?`,
      )
    )
      return;
    if (!beginBusy()) return;
    const run = group ? reprocessFeatureGroup(group.id) : reprocessAllFeature(value);
    void run
      .then(({ count }) => {
        setNotice(
          `Re-queued ${label} for ${count.toLocaleString()} document${count === 1 ? "" : "s"}.`,
        );
        setReprocessAllFeatureValue("");
      })
      .catch((err: unknown) => {
        setNotice(`Reprocess all failed: ${err instanceof Error ? err.message : "error"}`);
      })
      .finally(() => endBusy());
  }

  // Click a single document's badge to re-queue just that feature for that document.
  function reprocessOne(documentId: string, feature: string, filename: string) {
    if (!canReprocess || busyRef.current) return;
    const label = catalog.find((c) => c.name === feature)?.label ?? feature;
    if (!window.confirm(`Reprocess "${label}" for 1 document (${filename})?`)) return;
    if (!beginBusy()) return;
    setNotice("");
    void retryDocumentFeature(documentId, feature)
      .then(() => setNotice(`Reprocess ${label}: scheduled for ${filename}.`))
      .catch((err: unknown) =>
        setNotice(`Reprocess ${label} failed: ${err instanceof Error ? err.message : "error"}`),
      )
      .finally(() => {
        endBusy();
        load(false);
      });
  }

  // Re-ingest a FAILED document straight from the list (audit F6): the whole document goes back
  // through the pipeline from its preserved original. Failed documents keep their source in
  // docs.failed/, so this always works without a re-upload.
  function reprocessFailedDocument(documentId: string, filename: string, sourceMissing = false) {
    if (!canReprocess || busyRef.current) return;
    if (sourceMissing) {
      lostSourceTargetRef.current = { id: documentId, filename };
      const input = reuploadInputRef.current;
      if (input) {
        input.value = "";
        input.click();
      }
      return;
    }
    if (
      !window.confirm(
        `Re-ingest 1 document (${filename})? This clears its current data and reprocesses the original.`,
      )
    )
      return;
    if (!beginBusy()) return;
    setNotice("");
    void reingestDocument(documentId)
      .then(() => setNotice(`${filename}: queued for reingestion.`))
      .catch((err: unknown) =>
        setNotice(`Reprocess failed: ${err instanceof Error ? err.message : "error"}`),
      )
      .finally(() => {
        endBusy();
        load(false);
      });
  }

  async function handleLostSourceFileChosen(file: File | undefined) {
    const target = lostSourceTargetRef.current;
    lostSourceTargetRef.current = null;
    if (!file || !target || !canReprocess || busyRef.current) return;
    if (!beginBusy()) return;
    setNotice("");
    try {
      const result = await uploadDocuments([file]);
      if (result.accepted.length > 0) {
        try {
          await deleteDocument(target.id);
        } catch {
          // Replacement uploaded; leave the old failed row rather than losing the success notice.
        }
        setNotice(`${file.name}: re-uploaded for processing (removed the old lost-source failed entry).`);
      } else {
        setNotice(`Re-upload rejected: ${result.rejected.join("; ") || "server did not accept the file"}`);
      }
    } catch (err) {
      setNotice(`Re-upload failed: ${err instanceof Error ? err.message : "error"}`);
    } finally {
      endBusy();
      load(false);
    }
  }

  // Click a group chip to re-queue the group's full reprocess set for that document.
  function reprocessOneGroup(
    documentId: string,
    members: string[],
    groupLabel: string,
    filename: string,
  ) {
    if (!canReprocess || busyRef.current) return;
    // Reset the group's FULL reprocess set (auto-chain: Entities also rebuilds entity_graph +
    // relations), not just the clicked badge members. Fall back to the members if group is unknown.
    const group = featureGroups.find((g) => g.label === groupLabel);
    const toReset = group ? group.reprocess_set : members;
    if (
      !window.confirm(
        `Reprocess "${groupLabel}" group for 1 document (${filename})? This queues ${toReset.length} feature(s) (${toReset.join(", ")}).`,
      )
    )
      return;
    if (!beginBusy()) return;
    setNotice("");
    void Promise.allSettled(toReset.map((m) => retryDocumentFeature(documentId, m)))
      .then((results) => {
        const okCount = results.filter((r) => r.status === "fulfilled").length;
        if (okCount === 0) {
          setNotice(`Reprocess ${groupLabel} failed on ${filename} (features missing or already running).`);
        } else if (okCount < results.length) {
          setNotice(
            `Reprocess ${groupLabel}: queued ${okCount} of ${results.length} features for ${filename} (some features missing or already running).`,
          );
        } else {
          setNotice(`Reprocess ${groupLabel}: scheduled for ${filename}.`);
        }
      })
      .finally(() => {
        endBusy();
        load(false);
      });
  }

  // How many of the selected documents have each feature in a failed (red badge) state. Drives the
  // reprocess dropdown: failing features sort to the top, get a count, and the single common case
  // (one red badge across the selection) is pre-picked so reprocessing is one click.
  const featuresNeedingAttention = useMemo(() => {
    const counts = new Map<string, number>();
    if (state.kind !== "ok") return counts;
    for (const id of selected) {
      for (const f of state.features.get(id) ?? []) {
        if (f.status === "failed") counts.set(f.feature, (counts.get(f.feature) ?? 0) + 1);
      }
    }
    return counts;
  }, [selected, state]);

  // Features that belong to a group (entities/ner/entity_graph/relations) are offered via the group
  // options, never as standalone individuals - so both reprocess dropdowns stay grouped.
  const groupedMemberNames = useMemo(
    () => new Set(featureGroups.flatMap((g) => g.badge_members)),
    [featureGroups],
  );
  const groupIdByMember = useMemo(() => {
    const m = new Map<string, string>();
    for (const g of featureGroups) for (const name of g.badge_members) m.set(name, g.id);
    return m;
  }, [featureGroups]);
  const nonGroupedCatalog = useMemo(
    () => catalog.filter((c) => !groupedMemberNames.has(c.name)),
    [catalog, groupedMemberNames],
  );

  // Selected-doc reprocess dropdown: only the NON-grouped features as individuals (grouped ones are
  // offered as groups); failing features sort to the top.
  const reprocessOptions = useMemo(
    () =>
      [...nonGroupedCatalog].sort(
        (a, b) =>
          (featuresNeedingAttention.has(a.name) ? 0 : 1) -
          (featuresNeedingAttention.has(b.name) ? 0 : 1),
      ),
    [nonGroupedCatalog, featuresNeedingAttention],
  );

  // "Needs attention" mapped onto dropdown VALUES: a grouped member's failures roll up to its group
  // value (group:<id>); a non-grouped feature keeps its own name. Drives the count + auto-pick.
  const attentionByValue = useMemo(() => {
    const m = new Map<string, number>();
    for (const [feat, n] of featuresNeedingAttention) {
      const val = groupIdByMember.has(feat) ? `group:${groupIdByMember.get(feat)}` : feat;
      m.set(val, (m.get(val) ?? 0) + n);
    }
    return m;
  }, [featuresNeedingAttention, groupIdByMember]);

  // Pre-select the failing feature when exactly one needs attention. Tracked so we only auto-fill
  // (or clear our own pick) and never override a manual choice.
  const reprocessAutoPicked = useRef(false);
  useEffect(() => {
    const failing = [...attentionByValue.keys()];
    if (failing.length === 1 && (reprocessFeature === "" || reprocessAutoPicked.current)) {
      setReprocessFeature(failing[0]);
      reprocessAutoPicked.current = true;
    } else if (failing.length !== 1 && reprocessAutoPicked.current) {
      setReprocessFeature("");
      reprocessAutoPicked.current = false;
    }
    // Reacts to the selection's failing features, not to our own setReprocessFeature.
  }, [attentionByValue]);

  // --- DataTable controlled sort wiring ---------------------------------------------------------
  // Derive a TanStack SortingState from the parent's sort/dir (which also drives the fetch).
  const tableSorting = useMemo((): SortingState => {
    const colId = SORT_TO_COLUMN[sort];
    if (!colId) return [];
    return [{ id: colId, desc: dir === "desc" }];
  }, [sort, dir]);

  // Clicking a sortable column header updates the same named ordering used by the select.
  const handleTableSortingChange = useCallback((next: SortingState) => {
    if (next.length === 0) {
      setOrder(orderFor(sort, "asc"));
      return;
    }
    const [first] = next;
    const docSort = COLUMN_TO_SORT[first.id];
    if (docSort) setOrder(orderFor(docSort, first.desc ? "desc" : "asc"));
  }, [setOrder, sort]);

  const canReprocess = currentUser()?.role !== "viewer";

  // --- Column definitions -----------------------------------------------------------------------
  const columns = useMemo<ColumnDef<DokDocument, unknown>[]>(
    () => [
      // 1. Checkbox (select) column — hideable, not sortable
      {
        id: "select",
        enableSorting: false,
        enableHiding: true,
        size: 64,
        minSize: 56,
        maxSize: 72,
        header: () => (
          <label className="datatable-select-label" onClick={(e) => e.stopPropagation()}>
            <input
              ref={selectAllRef}
              type="checkbox"
              aria-label="Select all"
              checked={allLoadedSelected}
              onChange={toggleAll}
            />
          </label>
        ),
        cell: ({ row }) => {
          const d = row.original;
          return (
            <label className="datatable-select-label" onClick={(e) => e.stopPropagation()}>
              <input
                type="checkbox"
                aria-label={`Select ${d.original_filename}`}
                checked={selected.has(d.id)}
                onChange={() => undefined}
                onClick={(e) => toggle(d.id, (e as React.MouseEvent).shiftKey)}
              />
            </label>
          );
        },
      },
      // 2. Name — not hideable, sortable -> title
      {
        id: "name",
        header: "Document",
        enableHiding: false,
        enableSorting: true,
        size: 240,
        minSize: 120,
        accessorFn: (d) => d.title ?? d.original_filename,
        cell: ({ row }) => {
          const d = row.original;
          return (
            <div className="doc-name-cell">
            <div>
              {d.unidentifiable && (
                <span
                  className="badge badge-unidentifiable"
                  title="Unidentifiable: extraction succeeded but the content is not meaningful"
                >
                  unidentifiable
                </span>
              )}{" "}
              <button
                type="button"
                className="link-button"
                title="Open document"
                onClick={() => onOpenDocument?.(d.id)}
              >
                {d.title ?? d.original_filename}
              </button>
              <RowHoverActions
                title={d.title ?? d.original_filename}
                onExpand={() => expandDocument(d)}
                onOpen={() => onOpenDocument?.(d.id)}
              />
            </div>
            <FailedDocInfo doc={d} category={state.kind === "ok" ? state.stats[d.id]?.category : null} />
          </div>
          );
        },
      },
      // 3. Status — not sortable
      {
        id: "status",
        header: "Status",
        enableSorting: false,
        size: 130,
        minSize: 100,
        accessorFn: (d) => d.status,
        cell: ({ row }) => {
          const d = row.original;
          const health = documentHealth(
            d,
            state.kind === "ok" ? state.processing[d.id] : undefined,
          );
          return (
            <span className="doc-status-cell">
              <span className={`doc-health ${health.tone}`}>{health.label}</span>
              {d.status === "failed" && (
                <button
                  type="button"
                  className="link-button doc-reprocess"
                  disabled={busy || !canReprocess}
                  title={d.metadata?.error_code === "source_missing" ? "Original file is no longer on the server — choose the original file to upload again" : undefined}
                  onClick={(e) => {
                    e.stopPropagation();
                    reprocessFailedDocument(d.id, d.title ?? d.original_filename, d.metadata?.error_code === "source_missing");
                  }}
                >
                  {d.metadata?.error_code === "source_missing" ? "Re-upload" : "Reprocess"}
                </button>
              )}
            </span>
          );
        },
      },
      // 4. File — hideable (hidden by default via initialVisibility)
      {
        id: "file",
        header: "File",
        enableHiding: true,
        enableSorting: false,
        size: 180,
        minSize: 80,
        accessorFn: (d) => d.original_filename,
        cell: ({ getValue }) => getValue<string>(),
      },
      // 5. Type — hideable; friendly label + raw mime as tooltip
      {
        id: "type",
        header: "Type",
        enableHiding: true,
        enableSorting: false,
        size: 80,
        minSize: 50,
        accessorFn: (d) => mimeGlyph(d.detected_mime),
        cell: ({ row, getValue }) => (
          <span title={row.original.detected_mime ?? undefined}>{getValue<string>()}</span>
        ),
      },
      // 6. Category — hideable, sortable -> category
      {
        id: "category",
        header: "Category",
        enableHiding: true,
        enableSorting: true,
        size: 140,
        minSize: 90,
        accessorFn: (d) => (state.kind === "ok" ? state.stats[d.id]?.category : null) ?? "",
        cell: ({ getValue }) => getValue<string>() || <span className="muted">-</span>,
      },
      // 7. Authored date — hideable, sortable -> created
      {
        id: "authored",
        header: () => (
          <>
            Authored date{" "}
            <span
              className="doc-date-warning"
              title="Authored date is extracted from the document's content and may be inaccurate — it is not the system ingest time."
              onClick={(e) => e.stopPropagation()}
            >
              ⚠
            </span>
          </>
        ),
        enableHiding: true,
        enableSorting: true,
        size: 140,
        minSize: 80,
        accessorFn: (d) => d.document_date ?? "",
        cell: ({ row }) => {
          const d = row.original;
          if (!d.document_date) return <span className="muted">-</span>;
          // Each row's date reveals that row's trustworthy system ingest time on hover.
          return (
            <span title={`Ingested (system): ${formatDate(d.created_at)}`}>
              {formatDate(d.document_date)}
            </span>
          );
        },
      },
      {
        id: "entities",
        header: "Entities",
        enableHiding: true,
        enableSorting: false,
        size: 100,
        minSize: 70,
        accessorFn: (d) => state.kind === "ok" ? state.stats[d.id]?.entity_count : null,
        cell: ({ getValue }) => {
          const count = getValue<number | null>();
          return count === null || count === undefined ? <span className="muted">-</span> : count;
        },
      },
      // 8. Ingested — hideable, sortable -> acquired
      {
        id: "ingested",
        header: "Imported",
        enableHiding: true,
        enableSorting: true,
        size: 130,
        minSize: 80,
        accessorFn: (d) => d.created_at,
        cell: ({ getValue }) => formatDate(getValue<string>()),
      },
      // 9. Tag chips (#549) — palette-colored, clickable to filter; not sortable
      {
        id: "tags",
        header: "Tags",
        enableSorting: false,
        size: 160,
        minSize: 90,
        accessorFn: (d) => d.id,
        cell: ({ row }) => {
          const docTags = state.kind === "ok" ? (state.tags[row.original.id] ?? []) : [];
          if (docTags.length === 0) return null;
          return <TagChipList tags={docTags} onClickTag={filterByTag} />;
        },
      },
      // 10. Processing chips — hideable, not sortable
      {
        id: "processing",
        header: "Processing",
        enableHiding: true,
        enableSorting: false,
        size: 280,
        minSize: 120,
        accessorFn: (d) => d.id,
        cell: ({ row }) => {
          const d = row.original;
          const features = state.kind === "ok" ? (state.features.get(d.id) ?? []) : [];
          const rollup = state.kind === "ok" ? processingRollup(state.processing[d.id]) : null;
          return (
            <FeatureChips
              features={features}
              rollup={rollup}
              disabled={busy || !canReprocess}
              groups={featureGroups}
              onReprocess={(feat) => reprocessOne(d.id, feat, d.original_filename)}
              onReprocessGroup={(members, groupLabel) =>
                reprocessOneGroup(d.id, members, groupLabel, d.original_filename)
              }
            />
          );
        },
      },
    ],
    [allLoadedSelected, toggleAll, selected, toggle, onOpenDocument, expandDocument, state, busy, canReprocess, reprocessOne, reprocessOneGroup, reprocessFailedDocument, featureGroups],
  );

  const simpleColumns = useMemo<ColumnDef<DokDocument, unknown>[]>(
    () => [
      {
        id: "name",
        header: "Document",
        enableHiding: false,
        enableSorting: false,
        size: 280,
        minSize: 160,
        accessorFn: (d) => d.title ?? d.original_filename,
        cell: ({ row }) => {
          const d = row.original;
          return (
            <div className="doc-name-cell">
              {state.kind === "ok" && state.favorites.has(d.id) && (
                <span className="doc-fav-star" title="Favorite" aria-label="Favorite">★</span>
              )}
              <button
                type="button"
                className="link-button"
                onClick={() => onOpenDocument?.(d.id)}
              >
                {d.title ?? d.original_filename}
              </button>
              <RowHoverActions
                title={d.title ?? d.original_filename}
                onExpand={() => expandDocument(d)}
                onOpen={() => onOpenDocument?.(d.id)}
              />
              <FailedDocInfo doc={d} category={state.kind === "ok" ? state.stats[d.id]?.category : null} />
            </div>
          );
        },
      },
      {
        id: "category",
        header: "Category",
        enableHiding: false,
        enableSorting: false,
        size: 160,
        minSize: 100,
        accessorFn: (d) => (state.kind === "ok" ? state.stats[d.id]?.category : null) ?? "",
        cell: ({ getValue }) => getValue<string>() || <span className="muted">-</span>,
      },
      {
        id: "authored",
        header: () => (
          <>
            Document date{" "}
            <span
              className="doc-date-warning"
              title={DOCUMENT_DATE_EXPLANATION}
              aria-hidden="true"
              onClick={(e) => e.stopPropagation()}
            >
              ⚠
            </span>
            <span className="visually-hidden">{DOCUMENT_DATE_EXPLANATION}</span>
          </>
        ),
        enableHiding: false,
        enableSorting: false,
        size: 140,
        minSize: 100,
        accessorFn: (d) => d.document_date ?? "",
        cell: ({ row }) => {
          const d = row.original;
          if (!d.document_date) return <span className="muted">-</span>;
          return (
            <span title={`Ingested (system): ${formatDate(d.created_at)}`}>
              {formatDate(d.document_date)}
            </span>
          );
        },
      },
      {
        id: "status",
        header: "Status",
        enableHiding: false,
        enableSorting: false,
        size: 150,
        minSize: 110,
        accessorFn: (d) => d.status,
        cell: ({ row }) => {
          const d = row.original;
          const health = documentHealth(
            d,
            state.kind === "ok" ? state.processing[d.id] : undefined,
          );
          return <span className={`doc-health ${health.tone}`}>{health.label}</span>;
        },
      },
    ],
    [onOpenDocument, expandDocument, state],
  );

  const simpleColumnsWithSelect = useMemo(
    () => (columns[0] ? [columns[0], ...simpleColumns] : simpleColumns),
    [columns, simpleColumns],
  );

  async function runFavoriteChunks(ids: string[], value: boolean) {
    for (let i = 0; i < ids.length; i += 500) {
      await bulkUpdateDocumentFavorites(ids.slice(i, i + 500), value);
      applyLocalFavoriteChange(ids.slice(i, i + 500), value);
    }
  }

  async function applyBulkFavoritesSimple() {
    if (busy || selected.size === 0 || state.kind !== "ok") return;
    if (!beginBusy()) return;
    const ids = [...selected];
    const prevTrue = ids.filter((id) => state.favorites.has(id));
    const prevFalse = ids.filter((id) => !state.favorites.has(id));
    const nextVal = !ids.every((id) => state.favorites.has(id));
    setBulkProgress({ label: nextVal ? "Adding favorites" : "Removing favorites", done: 0, total: ids.length });
    try {
      await runFavoriteChunks(ids, nextVal);
      setState((prev) => {
        if (prev.kind !== "ok") return prev;
        const next = new Set(prev.favorites);
        if (nextVal) for (const id of prevFalse) next.add(id);
        else for (const id of prevTrue) next.delete(id);
        return { ...prev, favorites: next };
      });
      setFavToast({
        message: `${nextVal ? "Favorited" : "Removed favorite from"} ${ids.length} document${ids.length === 1 ? "" : "s"}`,
        undo: async () => {
          await runFavoriteChunks(prevTrue, true);
          await runFavoriteChunks(prevFalse, false);
          setState((prev) => {
            if (prev.kind !== "ok") return prev;
            const next = new Set(prev.favorites);
            for (const id of prevTrue) next.add(id);
            for (const id of prevFalse) next.delete(id);
            return { ...prev, favorites: next };
          });
        },
      });
    } catch (err: unknown) {
      setNotice(`Favorite update failed: ${err instanceof Error ? err.message : "unknown error"}`);
    } finally {
      setBulkProgress(null);
      endBusy();
    }
  }

  useEffect(() => {
    return subscribeDocumentFavorites((detail) => {
      if (detail?.ids?.length) setFavoritesInState(detail.ids, Boolean(detail.favorite));
    });
  }, []);

  function setFavoritesInState(ids: string[], value: boolean) {
    setState((prev) => {
      if (prev.kind !== "ok") return prev;
      const next = new Set(prev.favorites);
      for (const id of ids) {
        if (value) next.add(id);
        else next.delete(id);
      }
      return { ...prev, favorites: next };
    });
  }

  async function toggleOneFavorite(docId: string) {
    if (state.kind !== "ok") return;
    const nextVal = !state.favorites.has(docId);
    try {
      await runFavoriteChunks([docId], nextVal);
      setFavoritesInState([docId], nextVal);
      setFavToast({
        message: nextVal ? "Added to favorites" : "Removed from favorites",
        undo: async () => {
          await runFavoriteChunks([docId], !nextVal);
          setFavoritesInState([docId], !nextVal);
        },
      });
    } catch (err: unknown) {
      setNotice(`Favorite update failed: ${err instanceof Error ? err.message : "unknown error"}`);
    }
  }

  const tagEditDoc =
    tagEditDocId && state.kind === "ok"
      ? state.docs.find((d) => d.id === tagEditDocId) ?? null
      : null;

  async function applyDocTags(docId: string, nextTags: DocTagRef[]) {
    if (state.kind !== "ok") return;
    setTagEditDocId(null);
    const prevTags = state.tags[docId] ?? [];
    const prevIds = new Set(prevTags.map((t) => t.id));
    const nextIds = new Set(nextTags.map((t) => t.id));
    const add = [...nextIds].filter((id) => !prevIds.has(id));
    const remove = [...prevIds].filter((id) => !nextIds.has(id));
    if (add.length === 0 && remove.length === 0) return;
    const setDocTags = (tags: { id: string; name: string; color: string }[]) => {
      setState((prev) =>
        prev.kind !== "ok" ? prev : { ...prev, tags: { ...prev.tags, [docId]: tags } },
      );
    };
    const nextResolved = nextTags.map((t) => {
      const known = tagCatalog.find((c) => c.id === t.id);
      return { id: t.id, name: known?.name ?? t.name, color: known?.color ?? t.color };
    });
    try {
      await bulkUpdateDocumentTags([docId], add, remove);
      setDocTags(nextResolved);
      setFavToast({
        message: "Tags updated",
        undo: async () => {
          await bulkUpdateDocumentTags([docId], remove, add);
          setDocTags(prevTags);
        },
      });
    } catch (err: unknown) {
      setDocTags(prevTags);
      setNotice(`Tag update failed: ${err instanceof Error ? err.message : "unknown error"}`);
    }
  }

  function deleteSelectedSimple() {
    if (busy || selected.size === 0) return;
    if (window.confirm(`Delete ${selected.size} document(s)? This cannot be undone.`)) {
      void runBulk(deleteDocument, "Delete");
    }
  }

  async function downloadSelectedSimple() {
    if (busy || selected.size === 0) return;
    const targets = docs.filter((d) => selected.has(d.id));
    if (targets.length === 0) {
      setNotice("No loaded documents in selection to download.");
      return;
    }
    setNotice(`Downloading ${targets.length} document${targets.length === 1 ? "" : "s"}…`);
    for (const d of targets) {
      downloadFile(
        documentFileUrl(d.id, { disposition: "attachment" }),
        d.original_filename || `${d.id}.pdf`,
      );
      await new Promise((resolve) => setTimeout(resolve, 350));
    }
  }

  function selectAllLoadedSimple() {
    setSelectionMode("manual");
    setSelectAllTruncated(false);
    setSelected(new Set(docs.map((d) => d.id)));
  }

  function simpleViewIcon(kind: "list" | "grid" | "rows") {
    if (kind === "list") {
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
          <line x1="8" y1="6" x2="21" y2="6" /><line x1="8" y1="12" x2="21" y2="12" /><line x1="8" y1="18" x2="21" y2="18" />
          <circle cx="3.5" cy="6" r="1" /><circle cx="3.5" cy="12" r="1" /><circle cx="3.5" cy="18" r="1" />
        </svg>
      );
    }
    if (kind === "grid") {
      return (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          <rect x="3" y="3" width="8" height="8" rx="1" /><rect x="13" y="3" width="8" height="8" rx="1" />
          <rect x="3" y="13" width="8" height="8" rx="1" /><rect x="13" y="13" width="8" height="8" rx="1" />
        </svg>
      );
    }
    return (
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
        <rect x="3" y="4" width="18" height="6" rx="1" /><rect x="3" y="14" width="18" height="6" rx="1" />
      </svg>
    );
  }

  function simpleActIcon(kind: "tag" | "star" | "trash" | "download") {
    if (kind === "star") {
      return (
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" aria-hidden="true">
          <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
        </svg>
      );
    }
    if (kind === "tag") {
      return (
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M20.6 13.4 12 22 2 12V2h10l8.6 8.6a2 2 0 0 1 0 2.8z" /><circle cx="7" cy="7" r="1.3" />
        </svg>
      );
    }
    if (kind === "trash") {
      return (
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
          <path d="M3 6h18M8 6V4h8v2M6 6l1 15h10l1-15" />
        </svg>
      );
    }
    return (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 4v12m0 0 5-5m-5 5-5-5M4 19h16" />
      </svg>
    );
  }

  const simpleSelectionBanner = (selected.size > 0 || bulkProgress) ? (
        <div className="docs-simple-sel-banner" role="toolbar" aria-label="Actions for selected documents">
          <div className="docs-simple-sel-top">
            <strong aria-live="polite">
              {bulkProgress
                ? `${bulkProgress.label}: ${bulkProgress.done.toLocaleString()}/${bulkProgress.total.toLocaleString()}…`
                : `${selected.size.toLocaleString()} selected`}
            </strong>
            <button type="button" className="link-button" onClick={clearSelection} disabled={busy}>
              Unselect
            </button>
          </div>
          <div className="docs-simple-sel-btns">
            <button
              type="button"
              className="docs-simple-act-btn"
              disabled={busy}
              ref={bulkTagTriggerRef}
              onClick={() => setBulkTagOpen(true)}
            >
              {simpleActIcon("tag")} Tag
            </button>
            <button
              type="button"
              className="docs-simple-act-btn"
              disabled={busy}
              onClick={() => void applyBulkFavoritesSimple()}
            >
              {simpleActIcon("star")} Favorite
            </button>
            <button
              type="button"
              className="docs-simple-act-btn danger"
              disabled={busy}
              onClick={deleteSelectedSimple}
            >
              {simpleActIcon("trash")} Delete
            </button>
            <button
              type="button"
              className="docs-simple-act-btn"
              disabled={busy}
              onClick={() => void downloadSelectedSimple()}
            >
              {simpleActIcon("download")} Download
            </button>
          </div>
          <div className="docs-simple-sel-links">
            <button type="button" className="link-button" onClick={selectAllLoadedSimple} disabled={busy}>
              Select all on this page
            </button>
            {selectionMode === "all-matching" ? (
              <span className="muted">
                {selectAllTruncated
                  ? `First ${selected.size.toLocaleString()} matching selected`
                  : `All ${selected.size.toLocaleString()} matching selected`}
              </span>
            ) : (
              <button
                type="button"
                className="link-button"
                onClick={() => void selectAllMatching()}
                disabled={busy || total === 0}
              >
                Select all {total.toLocaleString()} matching
              </button>
            )}
          </div>
        </div>

  ) : undefined;

  const simpleSortChipLabels: Record<string, string> = {
    "newest": "Newest",
    "oldest": "Oldest",
    "title-asc": "Title A–Z",
    "title-desc": "Title Z–A",
    "document-date-desc": "Date newest",
    "document-date-asc": "Date oldest",
    "category-asc": "Category A–Z",
    "category-desc": "Category Z–A",
  };

  function renderSimplePanel(panel: "sort" | "view", close: () => void) {
    if (panel === "sort") {
      return (
        <div className="docs-simple-inline-row">
          <span className="docs-simple-inline-lbl">Sort</span>
          <div className="docs-simple-chip-scroll" role="group" aria-label="Sort options">
            {ORDER_OPTIONS.map((option) => {
              const active = orderFor(sort, dir) === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  className={`docs-simple-sort-chip${active ? " active" : ""}`}
                  aria-pressed={active}
                  title={option.label}
                  onClick={() => {
                    setOrder(option.value);
                    close();
                  }}
                >
                  {simpleSortChipLabels[option.value] ?? option.label}
                </button>
              );
            })}
          </div>
        </div>
      );
    }
    return (
      <div className="docs-simple-inline-row">
        <span className="docs-simple-inline-lbl">View</span>
        <div className="docs-simple-view-seg" role="group" aria-label="View layout">
          <button
            type="button"
            className={view === "list" ? "active" : ""}
            aria-label="List view"
            aria-pressed={view === "list"}
            title="List view"
            onClick={() => {
              setView("list");
              close();
            }}
          >
            {simpleViewIcon("list")}
          </button>
          <button
            type="button"
            className={view !== "list" && phonePerRow === 2 ? "active" : ""}
            aria-label="2 per row"
            aria-pressed={view !== "list" && phonePerRow === 2}
            title="2 per row"
            onClick={() => {
              setView("thumbnails");
              setPhonePerRow(2);
              close();
            }}
          >
            {simpleViewIcon("grid")}
          </button>
          <button
            type="button"
            className={view !== "list" && phonePerRow === 1 ? "active" : ""}
            aria-label="1 per row"
            aria-pressed={view !== "list" && phonePerRow === 1}
            title="1 per row"
            onClick={() => {
              setView("thumbnails");
              setPhonePerRow(1);
              close();
            }}
          >
            {simpleViewIcon("rows")}
          </button>
        </div>
      </div>
    );
  }

  function renderAdvMobilePanel(panel: "sort" | "view" | "tools", close: () => void) {
    if (panel === "sort") {
      return (
        <div className="adv-m-sort-grid" role="group" aria-label="Sort options">
          {ORDER_OPTIONS.map((option) => {
            const active = orderFor(sort, dir) === option.value;
            return (
              <button
                key={option.value}
                type="button"
                className={`adv-m-sort-btn${active ? " active" : ""}`}
                aria-pressed={active}
                onClick={() => {
                  setOrder(option.value);
                  close();
                }}
              >
                <span>{option.label}</span>
                {active && <span aria-hidden="true">✓</span>}
              </button>
            );
          })}
        </div>
      );
    }
    if (panel === "view") {
      const fieldDefs: [keyof TileFields, string][] = [
        ["summary", "Summary"],
        ["authored", "Authored date"],
        ["acquired", "Acquired date"],
        ["filename", "Filename"],
      ];
      return (
        <div className="adv-m-view-band">
          <div className="docs-simple-inline-row">
            <span className="docs-simple-inline-lbl">View</span>
            <div className="docs-simple-view-seg" role="group" aria-label="View layout">
              <button
                type="button"
                className={view === "list" ? "active" : ""}
                aria-label="List view"
                aria-pressed={view === "list"}
                title="List view"
                onClick={() => {
                  setView("list");
                  close();
                }}
              >
                {simpleViewIcon("list")}
              </button>
              <button
                type="button"
                className={view === "thumbnails" && phonePerRow === 2 ? "active" : ""}
                aria-label="2 per row"
                aria-pressed={view === "thumbnails" && phonePerRow === 2}
                title="2 per row"
                onClick={() => {
                  setView("thumbnails");
                  setPhonePerRow(2);
                  close();
                }}
              >
                {simpleViewIcon("grid")}
              </button>
              <button
                type="button"
                className={view === "thumbnails" && phonePerRow === 1 ? "active" : ""}
                aria-label="1 per row"
                aria-pressed={view === "thumbnails" && phonePerRow === 1}
                title="1 per row"
                onClick={() => {
                  setView("thumbnails");
                  setPhonePerRow(1);
                  close();
                }}
              >
                {simpleViewIcon("rows")}
              </button>
            </div>
          </div>
          <div className="adv-m-fields" role="group" aria-label="Tile fields">
            <span className="docs-simple-inline-lbl">Fields</span>
            <div className="adv-m-fields-checks">
              {fieldDefs.map(([key, label]) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    checked={tileFields[key]}
                    onChange={() => setTileFields({ ...tileFields, [key]: !tileFields[key] })}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          </div>
        </div>
      );
    }
    return (
      <div className="adv-m-tools">
        {(featureGroups.length > 0 || catalog.length > 0) && (
          <div className="docs-reprocess-control" role="region" aria-label="Reprocess all documents">
            <div className="adv-m-reproc-row">
              <select
                aria-label="Group or feature to reprocess for all documents"
                value={reprocessAllFeatureValue}
                disabled={busy || !canReprocess}
                title={!canReprocess ? "Requires editor or admin role" : undefined}
                onChange={(e) => setReprocessAllFeatureValue(e.target.value)}
              >
                <option value="">Reprocess…</option>
                {featureGroups.map((g) => (
                  <option
                    key={g.id}
                    value={`group:${g.id}`}
                    title={`Re-runs ${g.badge_members.join(", ")} (and dependents)`}
                  >
                    {g.label}
                  </option>
                ))}
                {nonGroupedCatalog.map((c) => (
                  <option key={c.name} value={c.name} title={c.description}>
                    {c.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                aria-label="Reprocess all"
                disabled={busy || !canReprocess || reprocessAllFeatureValue === ""}
                onClick={reprocessAllSelection}
              >
                Reprocess all
              </button>
            </div>
          </div>
        )}
        <div className="adv-m-tools-row">
          <button type="button" className="adv-m-tool-btn" onClick={() => load(false)} aria-label="Refresh">
            Refresh
          </button>
          {state.kind === "ok" && view === "thumbnails" && (
            <label className="adv-m-select-all-lbl">
              <input
                type="checkbox"
                aria-label="Select all loaded documents"
                checked={allLoadedSelected}
                onChange={toggleAll}
              />
              <span>Select all loaded</span>
            </label>
          )}
        </div>
        {!canReprocess && <p className="muted adv-m-hint">Reprocessing requires editor or admin role.</p>}
        <p className="muted adv-m-hint">
          Stages: text extraction · rag semantic index · meta title/date/summary · tags categories · ents entities/keywords · recs structured records — ✓ done, … running, ✗ failed
        </p>
      </div>
    );
  }

  const advBulkDock = advMobileBar && selected.size > 0 ? (
    <div className="adv-m-bulk-dock" role="toolbar" aria-label="Actions for selected documents">
      <div className="adv-m-dock-top">
        <strong aria-live="polite">
          {bulkProgress
            ? `${bulkProgress.label}: ${bulkProgress.done.toLocaleString()}/${bulkProgress.total.toLocaleString()}…`
            : `${selected.size.toLocaleString()} selected`}
        </strong>
        <span className="adv-m-dock-links">
          {selectionMode === "all-matching" ? (
            <span className="muted">
              {selectAllTruncated
                ? `First ${selected.size.toLocaleString()} matching selected`
                : `All ${selected.size.toLocaleString()} matching selected`}
            </span>
          ) : (
            offerSelectAll && (
              <button type="button" className="link-button" disabled={busy} onClick={() => void selectAllMatching()}>
                Select all {total.toLocaleString()} matching
              </button>
            )
          )}
          <button type="button" className="link-button" disabled={busy} onClick={clearSelection}>
            Clear
          </button>
        </span>
      </div>
      <div className="adv-m-dock-actions">
        <button
          type="button"
          disabled={busy}
          ref={bulkTagTriggerRef}
          onClick={() => setBulkTagOpen(true)}
        >
          Tags…
        </button>
        <select
          aria-label="Group or feature to reprocess"
          value={reprocessFeature}
          disabled={busy || !canReprocess}
          title={!canReprocess ? "Requires editor or admin role" : undefined}
          onChange={(e) => {
            reprocessAutoPicked.current = false;
            setReprocessFeature(e.target.value);
          }}
        >
          <option value="">Reprocess feature...</option>
          {featureGroups.map((g) => {
            const failing = attentionByValue.get(`group:${g.id}`);
            return (
              <option key={g.id} value={`group:${g.id}`} title={`Re-runs ${g.badge_members.join(", ")}`}>
                {g.label}
                {failing ? ` - needs attention (${failing})` : ""}
              </option>
            );
          })}
          {reprocessOptions.map((c) => {
            const failing = featuresNeedingAttention.get(c.name);
            return (
              <option key={c.name} value={c.name} title={c.description}>
                {c.label}
                {failing ? ` - needs attention (${failing})` : ""}
              </option>
            );
          })}
        </select>
        <button
          type="button"
          disabled={busy || !canReprocess || reprocessFeature === ""}
          onClick={reprocessSelected}
        >
          Reprocess
        </button>
        <button
          type="button"
          disabled={busy || !canReprocess}
          onClick={() => {
            if (
              window.confirm(
                `Re-ingest ${selected.size} document(s)? This clears their current data and reprocesses the originals.`,
              )
            ) {
              void runBulk(reingestDocument, "Reingest");
            }
          }}
        >
          Reingest selected
        </button>
        <button
          type="button"
          className="danger"
          disabled={busy}
          onClick={() => {
            if (window.confirm(`Delete ${selected.size} document(s)? This cannot be undone.`)) {
              void runBulk(deleteDocument, "Delete");
            }
          }}
        >
          Delete selected
        </button>
      </div>
      {!canReprocess && (
        <span className="muted adv-m-hint">Reprocessing requires editor or admin role.</span>
      )}
    </div>
  ) : null;

  return (
    <section aria-label="Documents" className={mode === "simple" ? "panel docs-simple-panel" : "panel"} data-mode={mode}>
      <div className={mode === "simple" ? "docs-simple-sticky-top" : advMobileBar ? "docs-adv-mobile-sticky" : "docs-adv-top-wrap"}>
        {mode === "simple" || advMobileBar ? null : (
<div className="result-head">
        <h2>Documents</h2>
        <nav className="tabs docs-subtabs" aria-label="Document view">
          <button
            type="button"
            className={view === "list" ? "active" : ""}
            aria-pressed={view === "list"}
            onClick={() => setView("list")}
          >
            List
          </button>
          <button
            type="button"
            className={view === "thumbnails" ? "active" : ""}
            aria-pressed={view === "thumbnails"}
            onClick={() => setView("thumbnails")}
          >
            Thumbnails
          </button>
        </nav>
        <button type="button" onClick={() => load(false)}>
          Refresh
        </button>
      </div>
        )}
        <DocumentsFilterControls
      key="docs-filter-controls"
      inlineSearchOnMobile={mode === "simple"}
      simpleBar={mode === "simple"}
      advMobileBar={advMobileBar}
      renderAdvMobilePanel={advMobileBar ? renderAdvMobilePanel : undefined}
      simpleViewIcon={simpleViewIcon(view === "list" ? "list" : phonePerRow === 1 ? "rows" : "grid")}
      renderSimplePanel={mode === "simple" ? renderSimplePanel : undefined}
      belowControls={mode === "simple" ? simpleSelectionBanner : undefined}
        prefs={uiPrefs}
        categories={categories}
        tags={tagCatalog}
        loading={loading}
        onChange={commitFilters}
        onClearAll={clearAllFilters}
        count={countDocuments}
        actions={mode === "advanced" && !advMobileBar ? (
(
          <>
            <SortControl order={orderFor(sort, dir)} onChange={setOrder} />
            {view === "thumbnails" && (
              <>
                {isPhone ? (
                  <div className="docs-perrow-control" role="group" aria-label="Cards per row">
                    {([1, 2] as const).map((n) => (
                      <button
                        key={n}
                        type="button"
                        aria-label={`${n} per row`}
                        aria-pressed={phonePerRow === n}
                        className={phonePerRow === n ? "active" : ""}
                        onClick={() => setPhonePerRow(n)}
                      >
                        {n}
                      </button>
                    ))}
                  </div>
                ) : (
                  <ThumbSizeControl size={thumbSize} onChange={setThumbSize} />
                )}
                {mode === "advanced" && (
                  <FieldsControl fields={tileFields} onChange={setTileFields} />
                )}
              </>
            )}
            {mode === "advanced" && (featureGroups.length > 0 || catalog.length > 0) && (
              <div className="docs-reprocess-control" role="region" aria-label="Reprocess all documents">
                <span className="bulk-reprocess">
                  <select
                    aria-label="Group or feature to reprocess for all documents"
                    value={reprocessAllFeatureValue}
                    disabled={busy || !canReprocess}
                    title={!canReprocess ? "Requires editor or admin role" : undefined}
                    onChange={(e) => setReprocessAllFeatureValue(e.target.value)}
                  >
                    <option value="">Reprocess…</option>
                    {featureGroups.map((g) => (
                      <option
                        key={g.id}
                        value={`group:${g.id}`}
                        title={`Re-runs ${g.badge_members.join(", ")} (and dependents)`}
                      >
                        {g.label}
                      </option>
                    ))}
                    {nonGroupedCatalog.map((c) => (
                      <option key={c.name} value={c.name} title={c.description}>
                        {c.label}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    aria-label="Reprocess all"
                    disabled={busy || !canReprocess || reprocessAllFeatureValue === ""}
                    onClick={reprocessAllSelection}
                  >
                    <span aria-hidden="true">↻</span>
                    <span className="docs-action-label">Reprocess all</span>
                  </button>
                </span>
              </div>
            )}
          </>
        )
          ) : undefined}
      />
      </div>
      {mode === "simple" && (
        <div className="docs-simple-below-count">
          {total.toLocaleString()} of {(corpusTotal ?? total).toLocaleString()} documents
        </div>
      )}

      {mode === "advanced" && (
        <>
      {selected.size > 0 && !advMobileBar && (
        <div className="bulk-bar" role="toolbar" aria-label="Actions for selected documents">
          <span aria-live="polite">
            {bulkProgress
              ? `${bulkProgress.label}: ${bulkProgress.done.toLocaleString()}/${bulkProgress.total.toLocaleString()}…`
              : `${selected.size.toLocaleString()} selected`}
          </span>
          {!canReprocess && (
            <span className="muted bulk-permission-hint">Reprocessing requires editor or admin role.</span>
          )}
          {mode === "advanced" && (
            <button
              ref={bulkTagTriggerRef}
              type="button"
              disabled={busy}
              onClick={() => setBulkTagOpen(true)}
            >
              Tags…
            </button>
          )}
          <button
            type="button"
            disabled={busy || !canReprocess}
            title={!canReprocess ? "Requires editor or admin role" : undefined}
            onClick={() => {
              if (
                window.confirm(
                  `Re-ingest ${selected.size} document(s)? This clears their current data and ` +
                    `reprocesses the originals.`,
                )
              ) {
                void runBulk(reingestDocument, "Reingest");
              }
            }}
          >
            Reingest selected
          </button>
          {(featureGroups.length > 0 || catalog.length > 0) && (
            <span className="bulk-reprocess">
              <select
                aria-label="Group or feature to reprocess"
                className={attentionByValue.size > 0 ? "has-attention" : undefined}
                value={reprocessFeature}
                disabled={busy || !canReprocess}
                title={!canReprocess ? "Requires editor or admin role" : undefined}
                onChange={(e) => {
                  reprocessAutoPicked.current = false;
                  setReprocessFeature(e.target.value);
                }}
              >
                <option value="">Reprocess feature...</option>
                {featureGroups.map((g) => {
                  const failing = attentionByValue.get(`group:${g.id}`);
                  return (
                    <option
                      key={g.id}
                      value={`group:${g.id}`}
                      title={`Re-runs ${g.badge_members.join(", ")}`}
                    >
                      {g.label}
                      {failing ? ` - needs attention (${failing})` : ""}
                    </option>
                  );
                })}
                {reprocessOptions.map((c) => {
                  const failing = featuresNeedingAttention.get(c.name);
                  return (
                    <option key={c.name} value={c.name} title={c.description}>
                      {c.label}
                      {failing ? ` - needs attention (${failing})` : ""}
                    </option>
                  );
                })}
              </select>
              <button
                type="button"
                disabled={busy || !canReprocess || reprocessFeature === ""}
                onClick={reprocessSelected}
              >
                Reprocess
              </button>
              {attentionByValue.size > 0 && (
                <span className="muted bulk-attention-hint">
                  {attentionByValue.size} item
                  {attentionByValue.size === 1 ? "" : "s"} need attention in the selection
                </span>
              )}
            </span>
          )}
          <button
            type="button"
            className="danger"
            disabled={busy}
            onClick={() => {
              if (window.confirm(`Delete ${selected.size} document(s)? This cannot be undone.`)) {
                void runBulk(deleteDocument, "Delete");
              }
            }}
          >
            Delete selected
          </button>
          <button type="button" className="clear-selection" disabled={busy} onClick={clearSelection}>
            Clear
          </button>
        </div>
      )}

      {mode === "advanced" && !advMobileBar && showSelectAllBanner && (
        <div
          className="bulk-bar select-all-banner"
          role="region"
          aria-label="Select all matching"
          aria-live="polite"
        >
          {offerSelectAll ? (            <>
              <span>All {docs.length.toLocaleString()} on this page are selected.</span>
              <button type="button" disabled={busy} onClick={() => void selectAllMatching()}>
                Select all {total.toLocaleString()} matching
              </button>
            </>
          ) : (
            <>
              <span>
                {selectAllTruncated
                  ? `Selected the first ${SELECT_ALL_CAP.toLocaleString()} of ` +
                    `${selectAllTotal.toLocaleString()} — too many to select all.`
                  : `All ${selected.size.toLocaleString()} matching are selected.`}
              </span>
              <button type="button" disabled={busy} onClick={clearSelection}>
                Clear selection
              </button>
            </>
          )}
        </div>
      )}

      {refreshError && state.kind === "ok" && (
        <div className="docs-refresh-error">
          <span>Refresh failed: {refreshError}</span>
          <button type="button" onClick={() => load(false)}>Retry refresh</button>
        </div>
      )}

        </>
      )}
      {tagEditDoc && (
        <DocTagsEditor
          key={tagEditDoc.id}
          docTitle={tagEditDoc.title ?? tagEditDoc.original_filename}
          catalog={tagCatalog}
          currentTags={state.kind === "ok" ? (state.tags[tagEditDoc.id] ?? []) : []}
          onTagCreated={(tag) => setTagCatalog((prev) => (prev.some((t) => t.id === tag.id) ? prev : [...prev, tag]))}
          onTagsSynced={(tags) => setTagCatalog(tags)}
          onCommit={(nextTags) => void applyDocTags(tagEditDoc.id, nextTags)}
        />
      )}
      {bulkTagOpen && (
        <BulkTagDialog
          count={selected.size}
          applying={bulkTagApplying}
          onApply={(add, remove) => void applyBulkTags(add, remove)}
          onClose={closeBulkTags}
        />
      )}
      <ActionToast
        open={favToast !== null}
        message={favToast?.message ?? ""}
        actionLabel={favToast ? "Undo" : null}
        actionBusy={favUndoBusy}
        onAction={
          favToast
            ? async () => {
                setFavUndoBusy(true);
                try {
                  await favToast.undo();
                  setFavToast(null);
                } finally {
                  setFavUndoBusy(false);
                }
              }
            : null
        }
        onClose={() => setFavToast(null)}
      />
      <input
        ref={reuploadInputRef}
        type="file"
        accept="application/pdf,image/*"
        hidden
        aria-label="Choose original file to re-upload"
        onChange={(e) => void handleLostSourceFileChosen(e.target.files?.[0])}
      />
      {notice && (
        <p role="status" className="bulk-notice">
          {notice}
        </p>
      )}
      {bulkRetry && !bulkProgress && (
        <button
          type="button"
          className="bulk-retry-failed"
          disabled={busy}
          onClick={() => void runBulk(bulkRetry.action, bulkRetry.label, bulkRetry.ids)}
        >
          Retry failed ({bulkRetry.ids.length})
        </button>
      )}

      {state.kind === "ok" && (
        <p className="muted result-count" aria-hidden="true">
          {resultText}
        </p>
      )}
      <p
        role="log"
        aria-label="Document results"
        aria-live="polite"
        aria-atomic="true"
        className="visually-hidden"
      >
        {resultAnnouncement}
      </p>
      <span className="visually-hidden" aria-live="polite" data-sort-announcement>
        {sortAnnouncement}
      </span>

      {mode === "advanced" && !advMobileBar && state.kind === "ok" && docs.length > 0 && (
        <p className="chip-legend muted">
          Processing: <span className="chip">text</span> extraction
          {" · "}
          <span className="chip">rag</span> semantic index
          {" · "}
          <span className="chip">meta</span> title/date/summary
          {" · "}
          <span className="chip">tags</span> categories
          {" · "}
          <span className="chip">ents</span> entities/keywords
          {" · "}
          <span className="chip">recs</span> structured records
          {" — "}
          <span aria-hidden="true">✓</span> done, <span aria-hidden="true">…</span> running,{" "}
          <span aria-hidden="true">✗</span> failed
        </p>
      )}

      {state.kind === "loading" && <p role="status">Loading documents...</p>}
      {state.kind === "error" && (
        <p role="alert" className="status-error">
          Could not load documents: {state.message}
        </p>
      )}
      {state.kind === "ok" && docs.length === 0 && (
        <div className="empty docs-empty-recovery">
          <p>No documents match this filter.</p>
          {isFiltered && (
            <button type="button" onClick={clearAllFilters}>Clear filters</button>
          )}
        </div>
      )}

      {state.kind === "ok" && docs.length > 0 && view === "list" && (
        <DataTable<DokDocument>
          key={mode}
          data={docs}
          columns={mode === "simple" ? simpleColumnsWithSelect : columns}
          getRowId={(doc) => doc.id}
          label="Documents table"
          persistKey={mode === "simple" ? "documents-table-simple" : "documents-table-v2"}
          initialVisibility={mode === "simple" ? {} : DOCS_INITIAL_VISIBILITY}
          initialColumnOrder={mode === "advanced" ? DOCS_INITIAL_COLUMN_ORDER : undefined}
          layoutVersion={mode === "advanced" ? 2 : undefined}
          upgradeLayout={mode === "advanced" ? upgradeDocsTableLayout : undefined}
          columnLabels={mode === "advanced" ? { select: "Selection" } : undefined}
          sorting={mode === "simple" ? [] : tableSorting}
          onSortingChange={mode === "simple" ? undefined : handleTableSortingChange}
          manualSorting
          density={mode === "advanced" ? "compact" : "comfortable"}
          expanded={expandedDocuments}
          onExpandedChange={changeExpandedDocuments}
          singleExpansion
          detailIdPrefix="document-inline"
          renderDetail={(doc) => (
            <DocumentInlineDetails
              doc={doc}
              features={state.kind === "ok" ? (state.features.get(doc.id) ?? []) : []}
              rollup={state.kind === "ok" ? processingRollup(state.processing[doc.id]) : undefined}
              tags={state.kind === "ok" ? (state.tags[doc.id] ?? []) : []}
              onOpen={onOpenDocument}
            />
          )}
          showColumnControls={mode === "advanced"}
          rowClassName={(doc) =>
            selected.has(doc.id) ? "row-selected" : undefined
          }
        />
      )}

      {state.kind === "ok" && docs.length > 0 && view === "thumbnails" && (
        <>
          {mode === "advanced" && !advMobileBar && (
          <div className="docs-select-all">
            <label>
              <input
                type="checkbox"
                aria-label="Select all loaded documents"
                checked={allLoadedSelected}
                onChange={toggleAll}
              />{" "}
              Select all loaded
            </label>
          </div>
          )}
          <span id="docs-grid-keyboard-hint" className="visually-hidden">
            Use arrow keys between cards, Home and End for row edges, Ctrl plus Home or End for grid edges, Enter to open the focused card, and Tab to enter card controls. Press Escape inside card controls to return to card navigation.
          </span>
          <div
            ref={setThumbsGridEl}
            className="docs-grid"
            data-size={thumbSize}
            role="grid"
            aria-label="Documents thumbnail grid"
            aria-describedby="docs-grid-keyboard-hint"
            aria-colcount={effectiveGridCols}
            onKeyDown={(event) => {
              if (event.defaultPrevented || event.altKey || event.metaKey || event.shiftKey) return;
              const grid = event.currentTarget as HTMLElement;
              const cells = Array.from(grid.querySelectorAll<HTMLElement>('[role="gridcell"]')).filter(
                (c) => c.getBoundingClientRect().width > 0,
              );
              const active = document.activeElement as HTMLElement | null;
              if (!active || !grid.contains(active)) return;
              const ownerCell = active.closest<HTMLElement>('[role="gridcell"]');
              if (event.key === "Escape" && ownerCell && active !== ownerCell) {
                if (active.closest('input:not([type="checkbox"]):not([type="radio"]), select, textarea, [role="combobox"]')) return;
                if (grid.querySelector('[role="dialog"][data-open="true"]')) return;
                event.preventDefault();
                const ownerDocId = ownerCell.getAttribute("data-doc-id");
                if (ownerDocId) setActiveCellDocId(ownerDocId);
                ownerCell.focus({ preventScroll: true });
                return;
              }
              if (active.getAttribute("role") !== "gridcell") return;

              if (event.key === "Enter") {
                event.preventDefault();
                const activeDocId = active.getAttribute("data-doc-id");
                if (activeDocId) onOpenDocument?.(activeDocId);
                return;
              }
              if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
              let target: HTMLElement | null;
              if (event.ctrlKey && event.key === "Home") target = cells[0] ?? null;
              else if (event.ctrlKey && event.key === "End") target = cells[cells.length - 1] ?? null;
              else target = findSpatialTarget(active, cells, event.key);
              if (!target || target === active) return;
              event.preventDefault();
              const targetDocId = target.getAttribute("data-doc-id");
              if (targetDocId) setActiveCellDocId(targetDocId);
              target.focus({ preventScroll: true });
              target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
            }}
          >
            {Array.from({ length: Math.ceil(docs.length / effectiveGridCols) }, (_, rowIdx) => (
              <div
                role="row"
                className="docs-grid-row"
                key={docs[rowIdx * effectiveGridCols]?.id ?? rowIdx}
                style={{ gridTemplateColumns: `repeat(${effectiveGridCols}, minmax(0, 1fr))` }}
              >
                {docs.slice(rowIdx * effectiveGridCols, (rowIdx + 1) * effectiveGridCols).map((doc, colIdx) => {
                  const flatIndex = rowIdx * effectiveGridCols + colIdx;
                  const activeId = docs.some((d) => d.id === activeCellDocId) ? activeCellDocId : docs[0]?.id;
                  return (
                    <div
                      key={doc.id}
                      role="gridcell"
                      className="doc-card-gridcell"
                      tabIndex={doc.id === activeId ? 0 : -1}
                      data-cell-index={flatIndex}
                      data-doc-id={doc.id}
                      onFocus={(e) => {
                        if (e.target === e.currentTarget) setActiveCellDocId(doc.id);
                      }}
                    >
                      <DocumentCard
                        doc={doc}
                        features={state.features.get(doc.id) ?? []}
                        rollup={processingRollup(state.processing[doc.id])}
                        processing={state.processing[doc.id]}
                        category={state.stats[doc.id]?.category}
                        mode={mode}
                        favorite={state.kind === "ok" && state.favorites.has(doc.id)}
                        onEditTags={isPhone ? setTagEditDocId : undefined}
                        onToggleFavorite={(id) => void toggleOneFavorite(id)}
                        selected={selected.has(doc.id)}
                        selectionEnabled={true}
                        onToggle={toggle}
                        onOpen={onOpenDocument}
                        onExpand={expandDocument}
                        isPhone={isPhone}
                        onReprocessFailed={reprocessFailedDocument}
                        reprocessDisabled={busy || !canReprocess}
                        onReprocessFeature={reprocessOne}
                        onReprocessFeatureGroup={reprocessOneGroup}
                        featureGroups={featureGroups}
                        thumbSize={thumbSize}
                        tileFields={tileFields}
                        anySelected={selected.size > 0}
                        tags={state.tags[doc.id] ?? []}
                        onClickTag={filterByTag}
                        tagCounts={tagCountsById}
                      />
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </>
      )}

      {hasMore && (
        <div className="load-more">
          <button type="button" onClick={() => setWindowSize((w) => w + PAGE_SIZE)}>
            Load more
          </button>
        </div>
      )}

      {advBulkDock}
      {hoverPreviewDoc && (
        <DocumentPreviewModal doc={hoverPreviewDoc} onClose={closeHoverPreviewLayer} />
      )}
    </section>
  );
}
