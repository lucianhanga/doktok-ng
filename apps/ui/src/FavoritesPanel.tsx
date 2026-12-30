import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ActionToast } from "./ActionToast";
import { documentThumbnailUrl, fetchDocument, fetchFavoriteDocuments, type DokDocument } from "./api";
import { subscribeDocumentFavorites, writeDocumentFavorites } from "./documentFavorites";
import "./favoritesDocs.css";
import {
  addDocsToFavoriteBucket,
  getFavoriteBuckets,
  refreshFavoritesFromServer,
  removeFavoriteBucket,
  renameFavoriteBucket,
  restoreFavoriteBucket,
  subscribeBucketPrefs,
  toggleBucketGood,
  updateFavoriteBucketDescription,
  updateFavoriteBucketDocs,
  type FavoriteBucket,
} from "./chatBucketPrefs";
import { FavoritesAddDocsModal } from "./FavoritesAddDocsModal";
import { AuthImg } from "./AuthImg";
import type { UiMode } from "./mode";

type FavSort = "newest" | "name" | "count";

interface DocSummary {
  title: string;
  filename: string;
  ingestedAt: string | null;
  activatedAt: string | null;
  status: string | null;
}

const docSummaryCache = new Map<string, DocSummary>();
const inFlightPromises = new Map<string, Promise<DocSummary>>();

function ensureDocSummary(id: string): Promise<DocSummary> {
  const inFlight = inFlightPromises.get(id);
  if (inFlight) return inFlight;
  const p = fetchDocument(id)
    .then((d: DokDocument) => {
      const s: DocSummary = {
        title: d.title || d.original_filename || id,
        filename: d.original_filename || id,
        ingestedAt: d.ingested_at ?? null,
        activatedAt: (d as { activated_at?: string | null }).activated_at ?? null,
        status: d.status ?? null,
      };
      docSummaryCache.set(id, s);
      return s;
    })
    .finally(() => {
      inFlightPromises.delete(id);
    });
  inFlightPromises.set(id, p);
  return p;
}

function useDocSummaries(ids: string[]): Record<string, DocSummary> {
  const [rev, setRev] = useState(0);
  const key = ids.join("|");
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  useEffect(() => {
    for (const id of new Set(ids)) {
      if (docSummaryCache.has(id)) continue;
      void ensureDocSummary(id).then(
        () => {
          if (mountedRef.current) setRev((r) => r + 1);
        },
        () => undefined,
      );
    }
  }, [key]);
  void rev;
  const out: Record<string, DocSummary> = {};
  for (const id of ids) {
    const s = docSummaryCache.get(id);
    if (s) out[id] = s;
  }
  return out;
}

function docWord(n: number): string {
  return `${n} ${n === 1 ? "document" : "documents"}`;
}
function shortDocWord(n: number): string {
  return `${n} ${n === 1 ? "doc" : "docs"}`;
}
function relTime(ts: number): string {
  const h = Math.floor(Math.max(0, Date.now() - ts) / 3600e3);
  if (h < 1) return "just now";
  if (h < 24) return `${h}h ago`;
  const d = Math.floor(h / 24);
  return d === 1 ? "yesterday" : `${d}d ago`;
}
function groupLabel(ts: number): string {
  const age = Math.max(0, Date.now() - ts);
  if (age < 20 * 3600e3) return "Today";
  if (age < 48 * 3600e3) return "Yesterday";
  if (age < 7 * 86400e3) return "This week";
  return "Earlier";
}

const STAR_OUTLINE = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
  </svg>
);
const STAR_FILLED = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" stroke="none" aria-hidden="true">
    <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
  </svg>
);
const PENCIL_ICON = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
    <path d="M12 20h9" />
    <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" />
  </svg>
);

function FavoriteDescriptionBlock({
  text,
  clampLines,
  onSave,
}: {
  text: string;
  clampLines: 2 | 3;
  onSave: (next: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(text);
  useEffect(() => {
    if (!editing) setDraft(text);
  }, [text, editing]);

  const needsClamp = text.length > (clampLines === 2 ? 140 : 200);

  if (editing) {
    return (
      <form
        className="fav-desc-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSave(draft);
          setEditing(false);
        }}
      >
        <textarea
          className="fav-desc-textarea"
          aria-label="Favorite description"
          rows={4}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
        />
        <div className="fav-desc-links">
          <button type="submit" className="fav-mini-btn primary">Save</button>
          <button type="button" className="fav-mini-btn" onClick={() => { setDraft(text); setEditing(false); }}>
            Cancel
          </button>
        </div>
      </form>
    );
  }

  if (!text) {
    return (
      <div className="fav-desc-empty-row">
        <button type="button" className="link-button fav-desc-add muted" onClick={() => { setDraft(text); setEditing(true); }}>
          + Add description
        </button>
      </div>
    );
  }

  return (
    <div className="fav-desc-block">
      <div className={expanded || !needsClamp ? "" : `fav-clamp-${clampLines}`}>{text}</div>
      <div className="fav-desc-links">
        {needsClamp && (
          <button type="button" className="link-button" onClick={() => setExpanded((v) => !v)}>
            {expanded ? "Show less" : "Show full answer"}
          </button>
        )}
        <button
          type="button"
          className="link-button fav-desc-edit"
          onClick={() => { setDraft(text); setEditing(true); }}
        >
          Edit description
        </button>
      </div>
    </div>
  );
}

function ThumbItem({
  docId,
  label,
  filename,
  cacheKey,
  showRemove,
  onOpen,
  onRemove,
}: {
  docId: string;
  label: string;
  filename: string;
  cacheKey?: string;
  showRemove: boolean;
  onOpen: (id: string) => void;
  onRemove?: () => void;
}) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="fav-thumb-cell">
      <div className="fav-thumb-box">
        <button
          type="button"
          className="fav-thumb-open"
          onClick={() => onOpen(docId)}
          aria-label={`Open ${label}`}
          title={label}
        >
          {failed ? (
            <span className="fav-thumb-missing muted">{filename}</span>
          ) : cacheKey === undefined ? (
            <span className="auth-img-placeholder" aria-hidden="true" />
          ) : (
            <AuthImg
              cached
              cacheKey={cacheKey}
              src={documentThumbnailUrl(docId)}
              className="fav-thumb-img"
              alt={label}
              onError={() => setFailed(true)}
            />
          )}
        </button>
        {showRemove && onRemove && (
          <button
            type="button"
            className="fav-thumb-remove"
            onClick={onRemove}
            aria-label={`Remove ${filename} from bucket`}
            title="Remove from bucket"
          >
            ×
          </button>
        )}
      </div>
      <div className="fav-thumb-cap muted" title={filename}>{filename}</div>
    </div>
  );
}

export function FavoritesPanel({
  mode = "simple",
  onOpenDocument,
}: {
  mode?: UiMode;
  onOpenDocument?: (id: string) => void;
}) {
  const isSimple = mode === "simple";
  const [favs, setFavs] = useState<FavoriteBucket[]>(() => getFavoriteBuckets());
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<FavSort>("newest");
  const [bucketView, setBucketView] = useState<"grid" | "list">("grid");
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [openPageKey, setOpenPageKey] = useState<string | null>(null);
  const [renamingKey, setRenamingKey] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [pickerKey, setPickerKey] = useState<string | null>(null);
  const [toast, setToast] = useState<{ id: number; message: string; undo?: () => void } | null>(null);
  const [docFavs, setDocFavs] = useState<DokDocument[]>([]);
  const [docFavsLoading, setDocFavsLoading] = useState(true);
  const [docFavsError, setDocFavsError] = useState<string | null>(null);
  const [docFavsRetry, setDocFavsRetry] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    setDocFavsLoading(true);
    fetchFavoriteDocuments({ limit: 500 }, ctrl.signal)
      .then((res) => {
        setDocFavs(Array.isArray(res?.items) ? res.items : []);
        setDocFavsError(null);
      })
      .catch((err: unknown) => {
        if (!ctrl.signal.aborted) {
          setDocFavsError(err instanceof Error ? err.message : "Could not load favorite documents");
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setDocFavsLoading(false);
      });
    return () => ctrl.abort();
  }, [docFavsRetry]);

  useEffect(() => subscribeDocumentFavorites(() => setDocFavsRetry((n) => n + 1)), []);

  useEffect(() => {
    const unsub = subscribeBucketPrefs(() => setFavs(getFavoriteBuckets()));
    void refreshFavoritesFromServer().then(() => setFavs(getFavoriteBuckets()));
    return unsub;
  }, []);

  const allDocIds = useMemo(() => {
    const s = new Set<string>();
    for (const f of favs) for (const id of f.docIds) s.add(id);
    return Array.from(s);
  }, [favs]);
  const summaries = useDocSummaries(allDocIds);
  const titleOf = useCallback(
    (id: string) => summaries[id]?.title || summaries[id]?.filename || id,
    [summaries],
  );
  const filenameOf = useCallback(
    (id: string) => summaries[id]?.filename || id,
    [summaries],
  );
  const thumbCacheKeyOf = useCallback(
    (id: string): string | undefined => {
      const s = summaries[id];
      if (!s) return undefined;
      return `${s.ingestedAt ?? ""}:${s.activatedAt ?? ""}:${s.status ?? ""}`;
    },
    [summaries],
  );

  const list = useMemo(() => {
    const q = search.trim().toLowerCase();
    let out = favs.slice();
    if (q) {
      out = out.filter(
        (f) =>
          f.title.toLowerCase().includes(q) ||
          f.docIds.some((id) => titleOf(id).toLowerCase().includes(q)),
      );
    }
    if (sort === "name") out.sort((a, b) => a.title.localeCompare(b.title));
    else if (sort === "count") out.sort((a, b) => b.docIds.length - a.docIds.length);
    else out.sort((a, b) => b.createdAt - a.createdAt);
    return out;
  }, [favs, search, sort, titleOf]);

  const docFavsFiltered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return docFavs;
    return docFavs.filter((d) => {
      const title = (d.title || d.original_filename || "").toLowerCase();
      const file = (d.original_filename || "").toLowerCase();
      return title.includes(q) || file.includes(q);
    });
  }, [docFavs, search]);

  function handleUnstarDoc(d: DokDocument) {
    const title = d.title || d.original_filename || d.id;
    const prev = docFavs;
    setDocFavs((cur) => cur.filter((x) => x.id !== d.id));
    writeDocumentFavorites([d.id], false)
      .then(() => {
        showUndoToast(`Removed ${title} from favorites`, () => {
          void writeDocumentFavorites([d.id], true).catch(() => undefined);
        });
      })
      .catch((err: unknown) => {
        setDocFavs(prev);
        setDocFavsRetry((n) => n + 1);
        setToast({
          id: Date.now(),
          message: `Could not remove favorite: ${err instanceof Error ? err.message : "unknown error"}`,
        });
      });
  }

  const selected = list.find((f) => f.key === selectedKey) ?? list[0] ?? null;
  const openPageFav = openPageKey ? favs.find((f) => f.key === openPageKey) ?? null : null;
  const pickerBucket = pickerKey ? favs.find((f) => f.key === pickerKey) ?? null : null;

  function showUndoToast(message: string, undo?: () => void) {
    setToast({ id: Date.now() + Math.random(), message, undo });
  }

  function handleUnstar(key: string, closePage = false) {
    const snap = removeFavoriteBucket(key);
    if (!snap) return;
    if (closePage) setOpenPageKey(null);
    showUndoToast(`Removed “${snap.bucket.title}” from Favorites`, () => {
      restoreFavoriteBucket(snap);
    });
  }

  function handleRemoveDoc(favKey: string, docId: string) {
    const f = favs.find((x) => x.key === favKey);
    if (!f) return;
    const prev = f.docIds.slice();
    const next = f.docIds.filter((d) => d !== docId);
    updateFavoriteBucketDocs(favKey, next);
    showUndoToast(`Removed document from “${f.title}”`, () => {
      updateFavoriteBucketDocs(favKey, prev);
    });
  }

  function startRename(f: FavoriteBucket) {
    setRenamingKey(f.key);
    setRenameValue(f.title);
  }

  function commitRename(key: string) {
    renameFavoriteBucket(key, renameValue);
    setRenamingKey(null);
  }

  function renameForm(f: FavoriteBucket, compact = false) {
    return (
      <form
        className={`fav-rename-form${compact ? " compact" : ""}`}
        onSubmit={(e) => {
          e.preventDefault();
          commitRename(f.key);
        }}
      >
        <input
          className="fav-name-input"
          aria-label="Favorite name"
          value={renameValue}
          onChange={(e) => setRenameValue(e.target.value)}
          autoFocus
        />
        <button type="submit" className="fav-mini-btn primary">Save</button>
        <button type="button" className="fav-mini-btn" onClick={() => setRenamingKey(null)}>Cancel</button>
      </form>
    );
  }

  function renderViewSwitch() {
    return (
      <div className="fav-view-seg" role="group" aria-label="Bucket view">
        <button type="button" className={bucketView === "grid" ? "on" : ""} onClick={() => setBucketView("grid")}>
          Thumbnails
        </button>
        <button type="button" className={bucketView === "list" ? "on" : ""} onClick={() => setBucketView("list")}>
          List
        </button>
      </div>
    );
  }

  function renderDocBody(f: FavoriteBucket, showRemove: boolean) {
    if (f.docIds.length === 0) {
      return <p className="muted fav-empty-note">No documents in this bucket yet.</p>;
    }
    if (bucketView === "grid") {
      return (
        <div className="fav-doc-grid">
          {f.docIds.map((id) => (
            <ThumbItem
              key={id}
              docId={id}
              label={titleOf(id)}
              filename={filenameOf(id)}
              cacheKey={thumbCacheKeyOf(id)}
              showRemove={showRemove}
              onOpen={(docId) => onOpenDocument?.(docId)}
              onRemove={() => handleRemoveDoc(f.key, id)}
            />
          ))}
        </div>
      );
    }
    return (
      <div className="fav-doc-list">
        {f.docIds.map((id) => (
          <div key={id} className="fav-doc-row">
            <span className="fav-doc-row-title">
              {titleOf(id)} <span className="muted">· {filenameOf(id)}</span>
            </span>
            <button type="button" className="link-button" onClick={() => onOpenDocument?.(id)}>
              Open
            </button>
            {showRemove && (
              <button
                type="button"
                className="fav-icon-btn"
                onClick={() => handleRemoveDoc(f.key, id)}
                aria-label={`Remove ${filenameOf(id)} from bucket`}
              >
                ×
              </button>
            )}
          </div>
        ))}
      </div>
    );
  }

  const overlays = (
    <>
      {pickerBucket && (
        <FavoritesAddDocsModal
          bucket={pickerBucket}
          onClose={() => setPickerKey(null)}
          onAdd={(ids) => {
            const added = addDocsToFavoriteBucket(pickerBucket.key, ids);
            if (added.length) {
              showUndoToast(`Added ${docWord(added.length)} to “${pickerBucket.title}”`, () => {
                const cur = getFavoriteBuckets().find((x) => x.key === pickerBucket.key);
                if (cur) updateFavoriteBucketDocs(cur.key, cur.docIds.filter((d) => !added.includes(d)));
              });
            }
          }}
        />
      )}
      <ActionToast
        key={toast?.id ?? 0}
        open={toast !== null}
        message={toast?.message ?? ""}
        onAction={toast?.undo ?? null}
        onClose={() => setToast(null)}
        durationMs={5000}
      />
    </>
  );

  if (openPageFav) {
    const f = openPageFav;
    return (
      <section className="fav-page fav-phone-page" aria-label="Favorites bucket">
        <button type="button" className="fav-back-btn" onClick={() => setOpenPageKey(null)}>
          ‹ Favorites
        </button>
        <div className="fav-detail-head">
          <div className="fav-detail-title-box">
            {renamingKey === f.key ? renameForm(f) : <h2 className="fav-d-title">{f.title}</h2>}
            <div className="muted fav-meta">{docWord(f.docIds.length)} · {relTime(f.createdAt)}</div>
          </div>
          <button
            type="button"
            className="fav-icon-btn is-star"
            onClick={() => handleUnstar(f.key, true)}
            aria-label={`Remove ${f.title} from Favorites`}
          >
            {STAR_FILLED}
          </button>
        </div>
        <FavoriteDescriptionBlock
          key={f.key}
          text={f.description || ""}
          clampLines={3}
          onSave={(next) => updateFavoriteBucketDescription(f.key, next)}
        />
        {renderDocBody(f, !isSimple)}
        <div className="fav-bottom-actions">
          {renamingKey !== f.key && (
            <button type="button" className="link-button" onClick={() => startRename(f)}>Rename</button>
          )}
          <span style={{ flex: 1 }} />
          <button type="button" className="link-button fav-danger" onClick={() => handleUnstar(f.key, true)}>
            Remove from Favorites
          </button>
        </div>
        {overlays}
      </section>
    );
  }

  return (
    <section className="fav-page" aria-label="Favorites">
      <div className="fav-view-head">
        <h1 className="fav-h1">
          Favorites <span className="fav-count">{list.length + docFavs.length} {list.length + docFavs.length === 1 ? "favorite" : "favorites"}</span>
        </h1>
      </div>

      <div className="fav-toolbar">
        <input
          className="fav-search"
          placeholder="Filter favorites…"
          aria-label="Filter favorites"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <select
          className="fav-sort"
          aria-label="Sort favorites"
          value={sort}
          onChange={(e) => setSort(e.target.value as FavSort)}
        >
          <option value="newest">Newest first</option>
          <option value="name">Name A–Z</option>
          <option value="count">Most documents</option>
        </select>
        <div className="fav-phone-expand-link">
          {!isSimple && favs.length > 0 && (
            <button
              type="button"
              className="link-button"
              onClick={() => {
                if (expanded.size) setExpanded(new Set());
                else setExpanded(new Set(favs.map((f) => f.key)));
              }}
            >
              {expanded.size ? "Collapse all" : "Expand all"}
            </button>
          )}
        </div>
      </div>

      {docFavsFiltered.length > 0 && (
        <section className="fav-docs-section" aria-label="Favorite documents">
          <div className="fav-docs-head">
            <h2 className="fav-docs-title">Documents</h2>
            <span className="muted fav-docs-count">{docFavsFiltered.length}</span>
          </div>
          <div className="fav-docs-grid">
            {docFavsFiltered.map((d) => {
              const title = d.title || d.original_filename || d.id;
              const fname = d.original_filename || title;
              const ck = `${d.ingested_at ?? ""}:${(d as { activated_at?: string | null }).activated_at ?? ""}:${d.status ?? ""}`;
              return (
                <div key={d.id} className="fav-doc-card" data-doc-id={d.id}>
                  <div className="fav-doc-card-thumb">
                    <button
                      type="button"
                      className="fav-doc-card-open"
                      onClick={() => onOpenDocument?.(d.id)}
                      aria-label={`Open ${title}`}
                      title={title}
                    >
                      <AuthImg
                        cached
                        cacheKey={ck}
                        src={documentThumbnailUrl(d.id)}
                        className="fav-doc-card-img"
                        alt={title}
                      />
                    </button>
                    <button
                      type="button"
                      className="fav-doc-card-star"
                      onClick={() => handleUnstarDoc(d)}
                      aria-label={`Remove ${title} from favorites`}
                      title="Remove from favorites"
                      aria-pressed="true"
                    >
                      {STAR_FILLED}
                    </button>
                  </div>
                  <button
                    type="button"
                    className="fav-doc-card-caption"
                    onClick={() => onOpenDocument?.(d.id)}
                    title={title}
                  >
                    <span className="fav-doc-card-title">{title}</span>
                    {fname !== title && <span className="muted fav-doc-card-file">{fname}</span>}
                  </button>
                </div>
              );
            })}
          </div>
        </section>
      )}
      {docFavsError && docFavs.length === 0 && (
        <div className="fav-docs-error" role="alert">
          <span className="muted">Could not load favorite documents: {docFavsError}</span>
          <button type="button" className="link-button" onClick={() => setDocFavsRetry((n) => n + 1)}>Retry</button>
        </div>
      )}

      {list.length === 0 && docFavsFiltered.length === 0 && !docFavsLoading && !docFavsError ? (
        <div className="fav-empty">
          <p className="fav-empty-star" aria-hidden="true">☆</p>
          <p className="fav-empty-title">No favorites to show</p>
          <p className="muted fav-empty-hint">
            Star a document with the ☆ button in Documents or Document view, or in Simple chat tap <strong>Favorite</strong> on a document bucket to save it here.
          </p>
        </div>
      ) : list.length === 0 ? null : (
        <>
          {/* Laptop B1 Balanced split */}
          <div className="fav-desktop-split">
            <div className="fav-master">
              <div className="muted fav-master-cap">Favorites ({list.length})</div>
              {list.map((f) => {
                const isSel = selected?.key === f.key;
                return (
                  <button
                    key={f.key}
                    type="button"
                    className={`fav-master-item${isSel ? " sel" : ""}`}
                    aria-current={isSel ? "true" : undefined}
                    onClick={() => {
                      setSelectedKey(f.key);
                      setRenamingKey(null);
                    }}
                  >
                    <span className="fav-master-star">{STAR_OUTLINE}</span>
                    <span className="fav-master-text">
                      <span className="fav-master-name">{f.title}</span>
                      {!isSimple && (
                        <span className="muted fav-master-sub">
                          {shortDocWord(f.docIds.length)}{f.good ? " · Good" : ""}
                        </span>
                      )}
                    </span>
                    {isSimple && <span className="muted fav-master-count">{f.docIds.length}</span>}
                  </button>
                );
              })}
            </div>
            <div className="fav-detail">
              {selected && (
                <>
                  <div className="fav-detail-head">
                    <div className="fav-detail-title-box">
                      {renamingKey === selected.key
                        ? renameForm(selected)
                        : <h2 className="fav-d-title">{selected.title}</h2>}
                      <div className="muted fav-meta">
                        {docWord(selected.docIds.length)} · {relTime(selected.createdAt)}
                      </div>
                    </div>
                    <div className="fav-detail-tools">
                      {renderViewSwitch()}
                      <button
                        type="button"
                        className="fav-icon-btn"
                        aria-label="Rename favorite"
                        title="Rename"
                        onClick={() => startRename(selected)}
                      >
                        {PENCIL_ICON}
                      </button>
                    </div>
                  </div>
                  {isSimple ? (
                    <div className="fav-simple-actions">
                      <span style={{ flex: 1 }} />
                      <button
                        type="button"
                        className="link-button fav-danger"
                        onClick={() => handleUnstar(selected.key)}
                      >
                        Remove favorite
                      </button>
                    </div>
                  ) : (
                    <div className="fav-detail-actions">
                      <button
                        type="button"
                        className={`fav-good-btn${selected.good ? " on" : ""}`}
                        aria-pressed={selected.good}
                        onClick={() => toggleBucketGood(selected.key)}
                      >
                        {selected.good ? "Good ✓" : "Mark Good"}
                      </button>
                      <span style={{ flex: 1 }} />
                      <button type="button" className="fav-mini-btn" onClick={() => setPickerKey(selected.key)}>
                        + Add docs
                      </button>
                      <button
                        type="button"
                        className="link-button fav-danger"
                        onClick={() => handleUnstar(selected.key)}
                      >
                        Remove favorite
                      </button>
                    </div>
                  )}
                  <FavoriteDescriptionBlock
                    key={selected.key}
                    text={selected.description || ""}
                    clampLines={2}
                    onSave={(next) => updateFavoriteBucketDescription(selected.key, next)}
                  />
                  {renderDocBody(selected, !isSimple)}
                </>
              )}
            </div>
          </div>

          {/* Phone E5 Collapsible Rows feed */}
          <div className="fav-mobile-feed">
            {(["Today", "Yesterday", "This week", "Earlier"] as const).map((g) => {
              const items = list.filter((f) => groupLabel(f.createdAt) === g);
              if (!items.length) return null;
              return (
                <div key={g} className="fav-group">
                  <div className="fav-g-label muted">
                    <span>{g}</span>
                    <span>{items.length}</span>
                  </div>
                  {items.map((f) => {
                    const open = expanded.has(f.key);
                    return (
                      <div key={f.key} className="fav-c-item">
                        <div className="fav-c-row">
                          <button
                            type="button"
                            className="fav-c-chev"
                            aria-label={`${open ? "Collapse" : "Expand"} ${f.title}`}
                            aria-expanded={open}
                            onClick={() => {
                              const next = new Set(expanded);
                              if (next.has(f.key)) next.delete(f.key);
                              else next.add(f.key);
                              setExpanded(next);
                            }}
                          >
                            {open ? "⌃" : "⌄"}
                          </button>
                          <button
                            type="button"
                            className="fav-c-title"
                            aria-expanded={open}
                            onClick={() => {
                              const next = new Set(expanded);
                              if (next.has(f.key)) next.delete(f.key);
                              else next.add(f.key);
                              setExpanded(next);
                            }}
                          >
                            {f.title}
                          </button>
                          <span className="muted fav-c-count">{f.docIds.length}</span>
                          <button
                            type="button"
                            className="fav-icon-btn is-star fav-star-touch"
                            onClick={() => handleUnstar(f.key)}
                            aria-label={`Remove ${f.title} from Favorites`}
                          >
                            {STAR_FILLED}
                          </button>
                        </div>
                        {open && (
                          <div className="fav-c-body">
                            {renamingKey === f.key && renameForm(f, true)}
                            <FavoriteDescriptionBlock
                              key={f.key}
                              text={f.description || ""}
                              clampLines={3}
                              onSave={(next) => updateFavoriteBucketDescription(f.key, next)}
                            />
                            <div className="fav-doc-grid two">
                              {f.docIds.map((id) => (
                                <ThumbItem
                                  key={id}
                                  docId={id}
                                  label={titleOf(id)}
                                  filename={filenameOf(id)}
                                  cacheKey={thumbCacheKeyOf(id)}
                                  showRemove={false}
                                  onOpen={(docId) => onOpenDocument?.(docId)}
                                />
                              ))}
                            </div>
                            <div className="fav-c-actions">
                              <button type="button" className="link-button" onClick={() => setOpenPageKey(f.key)}>
                                Open full view
                              </button>
                              {renamingKey !== f.key && (
                                <button type="button" className="link-button" onClick={() => startRename(f)}>
                                  Rename
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </>
      )}
      {overlays}
    </section>
  );
}
