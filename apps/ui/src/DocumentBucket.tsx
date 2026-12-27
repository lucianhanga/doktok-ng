import { useEffect, useState } from "react";
import { ActionToast } from "./ActionToast";
import { AuthImg } from "./AuthImg";
import { documentThumbnailUrl, type Citation } from "./api";
import { FavoriteInlineSelector } from "./FavoriteInlineSelector";
import { aggregateCitations } from "./DocumentsUsedBar";
import {
  aggregateSourceRows,
  cleanBucketTitle,
  defaultKeepDocIds,
  plainAnswerForDescription,
} from "./favoriteCreation";
import {
  bucketKeyForDocs,
  getBucketViewMode,
  getFavoriteBucketByKey,
  isBucketGood,
  removeFavoriteBucket,
  saveFavoriteFromChat,
  setBucketViewMode,
  subscribeBucketPrefs,
  toggleBucketGood,
} from "./chatBucketPrefs";

const IC_LIST = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
    <line x1="8" y1="6" x2="21" y2="6" /><line x1="8" y1="12" x2="21" y2="12" /><line x1="8" y1="18" x2="21" y2="18" />
    <circle cx="3.5" cy="6" r="1" /><circle cx="3.5" cy="12" r="1" /><circle cx="3.5" cy="18" r="1" />
  </svg>
);
const IC_GRID = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
    <rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" />
    <rect x="3" y="14" width="7" height="7" /><rect x="14" y="14" width="7" height="7" />
  </svg>
);
const IC_THUMB = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M7 10v11H3V10h4zm0 0l4-7a2.4 2.4 0 0 1 2.3 2.4V9h4.7a2 2 0 0 1 1.9 2.6l-1.8 7A2 2 0 0 1 16.4 21H7" />
  </svg>
);
const IC_STAR = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
  </svg>
);
const IC_DOC = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" /><path d="M14 3v6h6" />
  </svg>
);

/**
 * T1 bucket with inline selective favorite creation (#1109):
 * - Clean bucket by default; clicking ☆ Favorite reveals inline ticks (no modal).
 * - Pre-selects cited sources (`cited` flag / [n] markers), editable Name + full-answer description.
 * - After save (kept-only), chat bucket shows ONLY kept sources with Show all / Answer / Edit links.
 */
export function DocumentBucket({
  citations,
  title,
  question,
  answer,
  onOpenDocument,
}: {
  citations: Citation[];
  title: string;
  question?: string;
  answer?: string;
  onOpenDocument?: (id: string) => void;
}) {
  const rows = aggregateCitations(citations);
  const allDocIds = rows.map((r) => r.document_id);
  const key = bucketKeyForDocs(allDocIds);
  const srcRows = aggregateSourceRows(citations, answer || "");
  const cleanName = cleanBucketTitle(question || title);
  const defaultDesc = () => plainAnswerForDescription(answer || "") || bestSnippet(rows[0]?.document_id ?? "") || "";

  const [mode, setMode] = useState<"big" | "list">(() => getBucketViewMode());
  const [, setPrefsTick] = useState(0);
  const [zoomId, setZoomId] = useState<string | null>(null);
  const [failedIds, setFailedIds] = useState<Set<string>>(new Set());

  const [editing, setEditing] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(() => new Set(defaultKeepDocIds(srcRows)));
  const [nameDraft, setNameDraft] = useState(cleanName);
  const [descDraft, setDescDraft] = useState(defaultDesc);
  const [descOpen, setDescOpen] = useState(false);
  const [showAllAfterSave, setShowAllAfterSave] = useState(false);
  const [savedAnswerOpen, setSavedAnswerOpen] = useState(false);
  const [toast, setToast] = useState<{ id: number; message: string; undo?: () => void } | null>(null);

  useEffect(() => subscribeBucketPrefs(() => setPrefsTick((n) => n + 1)), []);

  useEffect(() => {
    if (!zoomId) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setZoomId(null);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoomId]);

  function bestSnippet(docId: string): string {
    const cs = citations.filter((c) => c.document_id === docId);
    cs.sort((a, b) => (b.relevance ?? 0) - (a.relevance ?? 0));
    return cs[0]?.snippet ?? "";
  }

  if (rows.length === 0) return null;

  const savedFav = getFavoriteBucketByKey(key);
  const good = isBucketGood(key);
  const goodAction = () => toggleBucketGood(key);

  function toggleSelect(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function startEdit(fromSaved = false) {
    if (fromSaved && savedFav) {
      setNameDraft(savedFav.title);
      setDescDraft(savedFav.description || defaultDesc());
      setSelected(new Set(savedFav.docIds));
    } else {
      setNameDraft(cleanName);
      setDescDraft(defaultDesc());
      setSelected(new Set(defaultKeepDocIds(srcRows)));
    }
    setDescOpen(false);
    setEditing(true);
    setZoomId(null);
  }

  function saveEditor() {
    if (selected.size === 0) return;
    const orderedIds = allDocIds.filter((id) => selected.has(id));
    const prev = savedFav
      ? { title: savedFav.title, description: savedFav.description || "", docIds: savedFav.docIds.slice() }
      : null;
    saveFavoriteFromChat({
      key,
      title: nameDraft,
      docIds: orderedIds,
      description: descDraft.trim() || defaultDesc(),
    });
    setEditing(false);
    setShowAllAfterSave(false);
    setToast({
      id: Date.now(),
      message: prev
        ? `Updated “${nameDraft.trim() || key}” (${orderedIds.length} sources)`
        : `Saved to Favorites (${orderedIds.length} of ${allDocIds.length} sources)`,
      undo: () => {
        if (prev) saveFavoriteFromChat({ key, ...prev });
        else removeFavoriteBucket(key);
        setEditing(false);
      },
    });
  }

  const markFailed = (id: string) =>
    setFailedIds((prev) => new Set(prev).add(id));

  const zoomRow = zoomId ? rows.find((r) => r.document_id === zoomId) ?? null : null;
  const headerTitle = editing ? "Choose sources for favorite" : savedFav ? savedFav.title : (cleanName || title);
  const headerSub = editing
    ? "Tick the documents relevant to the answer"
    : savedFav
      ? `Saved favorite · ${savedFav.docIds.length} of ${allDocIds.length} sources`
      : `Document bucket · ${rows.length} ${rows.length === 1 ? "document" : "documents"}`;

  function renderCards(subset: typeof rows, dimUnkept: boolean) {
    return subset.map((r) => {
      const pct = r.bestRelevance != null ? Math.round(r.bestRelevance * 100) : null;
      const failed = failedIds.has(r.document_id);
      const isSel = selected.has(r.document_id);
      const dim = editing ? !isSel : dimUnkept;
      return (
        <div key={r.document_id} className={`cdb-card${dim ? " cdb-card-dim" : ""}`}>
          <button
            type="button"
            className={`cdb-thumb-btn${editing ? " cdb-picking" : ""}`}
            aria-label={editing ? `Toggle ${r.displayTitle} for favorite` : `Inspect ${r.displayTitle}`}
            aria-pressed={editing ? isSel : undefined}
            title={editing ? `${isSel ? "Selected — click to drop" : "Click to keep in favorite"}` : `Inspect ${r.displayTitle}`}
            onClick={() => {
              if (editing) toggleSelect(r.document_id);
              else setZoomId(r.document_id);
            }}
          >
            {editing && (
              <span className={`cdb-pick-dot${isSel ? " on" : ""}`} aria-hidden="true">{isSel ? "✓" : ""}</span>
            )}
            {failed ? (
              <span className="cdb-thumb-fallback">{IC_DOC}<small>No preview</small></span>
            ) : (
              <AuthImg
                cached
                src={documentThumbnailUrl(r.document_id)}
                className="cdb-thumb-img"
                loading="lazy"
                alt=""
                onError={() => markFailed(r.document_id)}
              />
            )}
          </button>
          <div className="cdb-name" title={r.displayTitle}>{r.displayTitle}</div>
          <div className="cdb-meta muted">
            {r.pageStart != null ? `p.${r.pageStart}` : "doc"}
            {pct != null ? ` · ${pct}% match` : ""}
          </div>
        </div>
      );
    });
  }

  function renderListRows(subset: typeof rows, dimUnkept: boolean) {
    return subset.map((r) => {
      const isSel = selected.has(r.document_id);
      const dim = editing ? !isSel : dimUnkept;
      return (
        <button
          key={r.document_id}
          type="button"
          className={`cdb-row${dim ? " cdb-card-dim" : ""}`}
          aria-pressed={editing ? isSel : undefined}
          onClick={() => {
            if (editing) toggleSelect(r.document_id);
            else onOpenDocument?.(r.document_id);
          }}
        >
          <span className="cdb-row-name">
            {editing && <span className={`cdb-inline-check${isSel ? " on" : ""}`}>{isSel ? "✓" : ""}</span>}
            {!editing && IC_DOC}
            <span>{r.displayTitle}</span>
          </span>
          <span className="cdb-meta muted">
            {r.pageStart != null ? `p.${r.pageStart}` : ""}
            {r.bestRelevance != null ? ` ${Math.round(r.bestRelevance * 100)}%` : ""}
          </span>
        </button>
      );
    });
  }

  const keptSet = savedFav ? new Set(savedFav.docIds) : null;
  const keptRows = savedFav ? rows.filter((r) => keptSet?.has(r.document_id)) : rows;
  const nonKeptRows = savedFav ? rows.filter((r) => !keptSet?.has(r.document_id)) : [];

  return (
    <section className="cdb-bucket" role="group" aria-label={`Document bucket: ${headerTitle}`}>
      <div className="cdb-head">
        <div className="cdb-title-wrap">
          <span className="cdb-title">{headerTitle}</span>
          <span className="cdb-sub">{headerSub}</span>
        </div>
        <div className="cdb-seg" role="group" aria-label="Bucket view">
          <button
            type="button"
            className={mode === "list" ? "active" : ""}
            aria-pressed={mode === "list"}
            onClick={() => {
              setMode("list");
              setBucketViewMode("list");
            }}
          >
            {IC_LIST} List
          </button>
          <button
            type="button"
            className={mode === "big" ? "active" : ""}
            aria-pressed={mode === "big"}
            onClick={() => {
              setMode("big");
              setBucketViewMode("big");
            }}
          >
            {IC_GRID} Thumbnails
          </button>
        </div>
      </div>

      {!editing && !savedFav && (
        <div className="cdb-subrow">
          <span className="cdb-hint muted">
            {mode === "big" ? "Click a page to inspect full-size" : `${rows.length} source documents`}
          </span>
          <div className="cdb-actions">
            <button
              type="button"
              className={`cdb-abtn${good ? " is-on-good" : ""}`}
              aria-pressed={good}
              title={good ? "Marked as good" : "Mark bucket as good"}
              onClick={goodAction}
            >
              {IC_THUMB} <span>Good</span>
            </button>
            <button
              type="button"
              className="cdb-abtn"
              aria-pressed={false}
              title="Select sources and add to Favorites"
              onClick={() => startEdit(false)}
            >
              {IC_STAR} <span>Favorite</span>
            </button>
          </div>
        </div>
      )}

      {!editing && savedFav && (
        <div className="cdb-saved-bar">
          <span className="cdb-saved-info">★ Kept <strong>{savedFav.docIds.length}</strong> of {allDocIds.length} sources</span>
          <span className="cdb-saved-links">
            {nonKeptRows.length > 0 && (
              <button type="button" className="link-button" onClick={() => setShowAllAfterSave((v) => !v)}>
                {showAllAfterSave ? "Hide non-kept" : `Show all ${allDocIds.length}`}
              </button>
            )}
            <button type="button" className="link-button" onClick={() => setSavedAnswerOpen((v) => !v)}>
              {savedAnswerOpen ? "Hide answer" : "Answer"}
            </button>
            <button type="button" className="link-button" onClick={() => startEdit(true)}>Edit</button>
            <button
              type="button"
              className="link-button cdb-unstar-link"
              onClick={() => {
                const snap = removeFavoriteBucket(key);
                if (snap) {
                  setToast({
                    id: Date.now(),
                    message: `Removed “${savedFav.title}” from Favorites`,
                    undo: () =>
                      saveFavoriteFromChat({
                        key: snap.bucket.key,
                        title: snap.bucket.title,
                        docIds: snap.bucket.docIds,
                        description: snap.bucket.description,
                      }),
                  });
                }
              }}
            >
              Unstar
            </button>
          </span>
        </div>
      )}
      {!editing && savedFav && savedAnswerOpen && savedFav.description && (
        <p className="fav-desc-inline">{savedFav.description}</p>
      )}

      {editing && (
        <FavoriteInlineSelector
          rows={srcRows}
          selected={selected}
          onToggle={toggleSelect}
          onSelectIds={(ids) => setSelected(new Set(ids))}
          nameValue={nameDraft}
          onNameChange={setNameDraft}
          descValue={descDraft}
          onDescChange={setDescDraft}
          descPreviewOpen={descOpen}
          onToggleDescPreview={() => setDescOpen((v) => !v)}
          onCancel={() => setEditing(false)}
          onSave={saveEditor}
          layout="custom"
        >
          {mode === "big" ? (
            <div className="cdb-grid">{renderCards(rows, true)}</div>
          ) : (
            <div className="cdb-list" role="list" aria-label="Bucket documents">{renderListRows(rows, true)}</div>
          )}
        </FavoriteInlineSelector>
      )}

      {!editing && (
        mode === "big" ? (
          <div className="cdb-grid">{renderCards(savedFav ? keptRows : rows, false)}</div>
        ) : (
          <div className="cdb-list" role="list" aria-label="Bucket documents">
            {renderListRows(savedFav ? keptRows : rows, false)}
          </div>
        )
      )}

      {!editing && savedFav && showAllAfterSave && nonKeptRows.length > 0 && (
        <>
          <div className="cdb-not-kept-label muted tiny">
            Not in favorite — retrieved context only ({nonKeptRows.length})
          </div>
          {mode === "big" ? (
            <div className="cdb-grid">{renderCards(nonKeptRows, true)}</div>
          ) : (
            <div className="cdb-list" role="list" aria-label="Non-kept retrieved documents">
              {renderListRows(nonKeptRows, true)}
            </div>
          )}
        </>
      )}

      {zoomRow && (
        <div className="cdb-lightbox-back" onClick={(e) => { if (e.target === e.currentTarget) setZoomId(null); }}>
          <div className="cdb-lightbox" role="dialog" aria-modal="true" aria-label={`Preview ${zoomRow.displayTitle}`}>
            <div className="cdb-lightbox-head">
              <strong className="cdb-lightbox-title">{zoomRow.displayTitle}</strong>
              <button type="button" className="cdb-close" aria-label="Close preview" onClick={() => setZoomId(null)}>✕</button>
            </div>
            <div className="cdb-lightbox-page">
              {failedIds.has(zoomRow.document_id) ? (
                <div className="cdb-thumb-fallback big">{IC_DOC}<small>No thumbnail available</small></div>
              ) : (
                <AuthImg
                  cached
                  src={documentThumbnailUrl(zoomRow.document_id)}
                  alt={zoomRow.displayTitle}
                  className="cdb-lightbox-img"
                  onError={() => markFailed(zoomRow.document_id)}
                />
              )}
            </div>
            {bestSnippet(zoomRow.document_id) && (
              <p className="cdb-lightbox-snip">{bestSnippet(zoomRow.document_id)}</p>
            )}
            <div className="cdb-lightbox-foot">
              <button
                type="button"
                className={`cdb-abtn${good ? " is-on-good" : ""}`}
                aria-pressed={good}
                onClick={goodAction}
              >
                {IC_THUMB} <span>Good</span>
              </button>
              <button
                type="button"
                className={`cdb-abtn${savedFav ? " is-on-fav" : ""}`}
                aria-pressed={Boolean(savedFav)}
                onClick={() => startEdit(Boolean(savedFav))}
              >
                {IC_STAR} <span>{savedFav ? "Edit favorite" : "Favorite"}</span>
              </button>
              {onOpenDocument && (
                <button
                  type="button"
                  className="cdb-open-btn"
                  onClick={() => {
                    const id = zoomRow.document_id;
                    setZoomId(null);
                    onOpenDocument(id);
                  }}
                >
                  Open document
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      <ActionToast
        key={toast?.id ?? 0}
        open={toast !== null}
        message={toast?.message ?? ""}
        onAction={toast?.undo ?? null}
        onClose={() => setToast(null)}
        durationMs={5000}
      />
    </section>
  );
}
