import { useEffect, useRef, useState } from "react";

import { AuthImg } from "./AuthImg";
import { documentThumbnailUrl, fetchDocuments, type DokDocument } from "./api";
import type { FavoriteBucket } from "./chatBucketPrefs";

export function FavoritesAddDocsModal({
  bucket,
  onClose,
  onAdd,
}: {
  bucket: FavoriteBucket;
  onClose: () => void;
  onAdd: (docIds: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [items, setItems] = useState<DokDocument[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const seqRef = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query.trim()), 250);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    const ctrl = new AbortController();
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    fetchDocuments(
      { query: debounced || undefined, limit: 24, sort: "created", dir: "desc", statuses: ["active"] },
      ctrl.signal,
    )
      .then((page) => {
        if (seq !== seqRef.current) return;
        setItems(page.items);
        setCursor(page.next_cursor);
      })
      .catch((err: unknown) => {
        if (seq !== seqRef.current || ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Could not load documents");
      })
      .finally(() => {
        if (seq === seqRef.current) setLoading(false);
      });
    return () => ctrl.abort();
  }, [debounced]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function loadMore() {
    if (!cursor || loading) return;
    setLoading(true);
    try {
      const page = await fetchDocuments({
        query: debounced || undefined,
        limit: 24,
        sort: "created",
        dir: "desc",
        statuses: ["active"],
        cursor,
      });
      setItems((prev) => [...prev, ...page.items]);
      setCursor(page.next_cursor);
    } catch {
      // keep current results
    } finally {
      setLoading(false);
    }
  }

  const already = new Set(bucket.docIds);

  function toggle(id: string) {
    if (already.has(id)) return;
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <div
      className="fav-add-back"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="fav-add-modal"
        role="dialog"
        aria-modal="true"
        aria-label="Add documents to bucket"
      >
        <div className="fav-add-head">
          <h3 className="fav-add-title">Add documents to “{bucket.title}”</h3>
          <button type="button" className="link-button" aria-label="Close add documents" onClick={onClose}>
            ✕
          </button>
        </div>
        <input
          type="search"
          className="fav-search"
          placeholder="Search documents by title or filename…"
          aria-label="Search documents to add"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          autoFocus
        />
        {error && <p role="alert" className="status-error">{error}</p>}
        {loading && items.length === 0 ? (
          <p className="muted">Loading documents…</p>
        ) : items.length === 0 ? (
          <p className="muted">No documents found.</p>
        ) : (
          <div className="fav-pick-grid">
            {items.map((d) => {
              const inBucket = already.has(d.id);
              const isSel = selected.has(d.id);
              return (
                <button
                  key={d.id}
                  type="button"
                  className={`fav-pick-card${isSel ? " is-sel" : ""}${inBucket ? " is-in" : ""}`}
                  aria-pressed={isSel}
                  disabled={inBucket}
                  onClick={() => toggle(d.id)}
                  title={d.title || d.original_filename}
                >
                  <AuthImg
                    cached
                    cacheKey={`${d.ingested_at ?? ""}:${d.status}`}
                    src={documentThumbnailUrl(d.id)}
                    className="fav-pick-img"
                    alt={d.title || d.original_filename}
                  />
                  <span className="fav-pick-meta">
                    <span className="fav-pick-fn">{d.original_filename}</span>
                    <span className="fav-pick-state">
                      {inBucket ? "In bucket" : isSel ? "✓ Selected" : "Select"}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        )}
        <div className="fav-add-foot">
          {cursor && (
            <button type="button" className="link-button" disabled={loading} onClick={() => void loadMore()}>
              {loading ? "Loading…" : "Load more"}
            </button>
          )}
          <span style={{ flex: 1 }} />
          <button type="button" className="btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary-btn"
            disabled={selected.size === 0}
            onClick={() => {
              onAdd(Array.from(selected));
              onClose();
            }}
          >
            Add selected ({selected.size})
          </button>
        </div>
      </div>
    </div>
  );
}
