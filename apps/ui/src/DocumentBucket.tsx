import { useEffect, useState } from "react";
import { AuthImg } from "./AuthImg";
import { documentThumbnailUrl, type Citation } from "./api";
import { aggregateCitations } from "./DocumentsUsedBar";
import {
  bucketKeyForDocs,
  getBucketViewMode,
  isBucketFavorite,
  isBucketGood,
  setBucketViewMode,
  subscribeBucketPrefs,
  toggleBucketFavorite,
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

function BucketActions({
  good,
  fav,
  onGood,
  onFav,
}: {
  good: boolean;
  fav: boolean;
  onGood: () => void;
  onFav: () => void;
}) {
  return (
    <div className="cdb-actions">
      <button
        type="button"
        className={`cdb-abtn${good ? " is-on-good" : ""}`}
        aria-pressed={good}
        title={good ? "Marked as good" : "Mark bucket as good"}
        onClick={onGood}
      >
        {IC_THUMB} <span>Good</span>
      </button>
      <button
        type="button"
        className={`cdb-abtn${fav ? " is-on-fav" : ""}`}
        aria-pressed={fav}
        title={fav ? "In Favorites — click to remove" : "Add bucket to Favorites"}
        onClick={onFav}
      >
        {IC_STAR} <span>Favorite</span>
      </button>
    </div>
  );
}

/**
 * T1 Document Bucket (#1081): auto-titled bucket of most relevant documents with List | Thumbnails
 * toggle (default big thumbnails in a 2-column grid using real document thumbnails), click to
 * enlarge full-size, Good toggle and Favorite toggle adding to the Favorites list.
 */
export function DocumentBucket({
  citations,
  title,
  onOpenDocument,
}: {
  citations: Citation[];
  title: string;
  onOpenDocument?: (id: string) => void;
}) {
  const rows = aggregateCitations(citations);
  const docIds = rows.map((r) => r.document_id);
  const key = bucketKeyForDocs(docIds);
  const [mode, setMode] = useState<"big" | "list">(() => getBucketViewMode());
  const [, setPrefsTick] = useState(0);
  const [zoomId, setZoomId] = useState<string | null>(null);
  const [failedIds, setFailedIds] = useState<Set<string>>(new Set());

  useEffect(() => subscribeBucketPrefs(() => setPrefsTick((n) => n + 1)), []);

  useEffect(() => {
    if (!zoomId) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setZoomId(null);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoomId]);

  if (rows.length === 0) return null;

  const good = isBucketGood(key);
  const fav = isBucketFavorite(key);

  const goodAction = () => toggleBucketGood(key);
  const favAction = () => toggleBucketFavorite({ key, title, docIds });

  const markFailed = (id: string) =>
    setFailedIds((prev) => new Set(prev).add(id));

  const zoomRow = zoomId ? rows.find((r) => r.document_id === zoomId) ?? null : null;
  const bestSnippet = (docId: string): string => {
    const cs = citations.filter((c) => c.document_id === docId);
    cs.sort((a, b) => (b.relevance ?? 0) - (a.relevance ?? 0));
    return cs[0]?.snippet ?? "";
  };

  return (
    <section className="cdb-bucket" role="group" aria-label={`Document bucket: ${title}`}>
      <div className="cdb-head">
        <div className="cdb-title-wrap">
          <span className="cdb-title">{title}</span>
          <span className="cdb-sub">Document bucket · {rows.length} {rows.length === 1 ? "document" : "documents"}</span>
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

      <div className="cdb-subrow">
        <span className="cdb-hint muted">
          {mode === "big" ? "Click a page to inspect full-size" : `${rows.length} source documents`}
        </span>
        <BucketActions good={good} fav={fav} onGood={goodAction} onFav={favAction} />
      </div>

      {mode === "big" ? (
        <div className="cdb-grid">
          {rows.map((r) => {
            const pct = r.bestRelevance != null ? Math.round(r.bestRelevance * 100) : null;
            const failed = failedIds.has(r.document_id);
            return (
              <div key={r.document_id} className="cdb-card">
                <button
                  type="button"
                  className="cdb-thumb-btn"
                  aria-label={`Inspect ${r.displayTitle}`}
                  title={`Inspect ${r.displayTitle}`}
                  onClick={() => setZoomId(r.document_id)}
                >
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
          })}
        </div>
      ) : (
        <div className="cdb-list" role="list" aria-label="Bucket documents">
          {rows.map((r) => (
            <button
              key={r.document_id}
              type="button"
              className="cdb-row"
              onClick={() => onOpenDocument?.(r.document_id)}
            >
              <span className="cdb-row-name">{IC_DOC} <span>{r.displayTitle}</span></span>
              <span className="cdb-meta muted">
                {r.pageStart != null ? `p.${r.pageStart}` : ""}
                {r.bestRelevance != null ? ` ${Math.round(r.bestRelevance * 100)}%` : ""}
              </span>
            </button>
          ))}
        </div>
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
              <BucketActions good={good} fav={fav} onGood={goodAction} onFav={favAction} />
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
    </section>
  );
}
