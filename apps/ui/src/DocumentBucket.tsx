import { useEffect, useRef, useState } from "react";
import { ActionToast } from "./ActionToast";
import { AuthImg } from "./AuthImg";
import {
  createMemory,
  deleteMemory,
  documentThumbnailUrl,
  fetchTurnMemorySaves,
  forgetTurnMemories,
  unsuppressTurnMemories,
  type Citation,
  type Memory,
  type MemorySource,
} from "./api";
import { aggregateCitations } from "./DocumentsUsedBar";
import {
  cleanBucketTitle,
  defaultKeepDocIds,
  plainAnswerForDescription,
  aggregateSourceRows,
} from "./favoriteCreation";
import {
  bucketKeyForDocs,
  getBucketViewMode,
  getFavoriteBucketByKey,
  isBucketGood,
  isBucketNotGood,
  removeFavoriteBucket,
  saveFavoriteFromChat,
  setBucketRating,
  setBucketViewMode,
  subscribeBucketPrefs,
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
const IC_THUMB_DOWN = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M17 14V2" />
    <path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
  </svg>
);
const IC_DOC = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" /><path d="M14 3v6h6" />
  </svg>
);

/**
 * R2 document bucket (#1118):
 * - Tabs: Relevant (default, cited sources) | All sources (all retrieved with tick boxes).
 * - ONE favorite save/update button with an always-visible editable favorite name input.
 * - List | Thumbnails toggle, thumbnail lightbox, Good toggle, Unstar and 5s Undo preserved.
 */
export function DocumentBucket({
  citations,
  title,
  question,
  answer,
  savedMemories = [],
  onOpenDocument,
}: {
  citations: Citation[];
  title: string;
  question?: string;
  answer?: string;
  savedMemories?: MemorySource[];
  onOpenDocument?: (id: string) => void;
}) {
  const rows = aggregateCitations(citations);
  const allDocIds = rows.map((r) => r.document_id);
  const key = bucketKeyForDocs(allDocIds);
  const srcRows = aggregateSourceRows(citations, answer || "");
  const citedSet = new Set(srcRows.filter((r) => r.cited).map((r) => r.document_id));
  const relevantIds = srcRows.filter((r) => r.cited).map((r) => r.document_id);
  const cleanName = cleanBucketTitle(question || title);
  const defaultDesc = () =>
    plainAnswerForDescription(answer || "") || bestSnippet(rows[0]?.document_id ?? "") || "";

  const [mode, setMode] = useState<"big" | "list">(() => getBucketViewMode());
  const [, setPrefsTick] = useState(0);
  const [zoomId, setZoomId] = useState<string | null>(null);
  const [failedIds, setFailedIds] = useState<Set<string>>(new Set());

  const [tab, setTab] = useState<"relevant" | "all">(() =>
    srcRows.some((r) => r.cited) ? "relevant" : "all",
  );
  const [selected, setSelected] = useState<Set<string>>(() => {
    const fav = getFavoriteBucketByKey(key);
    return new Set(fav ? fav.docIds : defaultKeepDocIds(srcRows));
  });
  const [nameDraft, setNameDraft] = useState(() => {
    const fav = getFavoriteBucketByKey(key);
    return fav ? fav.title : cleanName;
  });
  const [descDraft, setDescDraft] = useState(defaultDesc);
  const [descOpen, setDescOpen] = useState(false);
  const [toast, setToast] = useState<{ id: number; message: string; detail?: string | null; actionLabel?: string; undo?: () => void } | null>(null);
  const [learnedAuto, setLearnedAuto] = useState<MemorySource[]>([]);
  const [removedExplicitIds, setRemovedExplicitIds] = useState<Set<string>>(new Set());
  const [memListOpen, setMemListOpen] = useState(false);
  const notifiedIdsRef = useRef<Set<string>>(new Set());
  const initialPollDoneRef = useRef(false);
  const lastRemovedTextsRef = useRef<string[]>([]);
  const qText = (question || title || "").trim();
  const aText = (answer || "").trim();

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

  useEffect(() => {
    if (!qText || !aText) return;
    const body = { question: qText, answer: aText };
    if (isBucketNotGood(key)) {
      // Clean any late background auto-learn that may have completed after Not good.
      void forgetTurnMemories(body).catch(() => undefined);
      setLearnedAuto([]);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let nonEmptyStreak = 0;
    const poll = async () => {
      try {
        const rawItems = await fetchTurnMemorySaves(body);
        if (cancelled) return;
        const items = Array.isArray(rawItems) ? rawItems : [];
        if (items.length > 0) nonEmptyStreak += 1;
        else nonEmptyStreak = 0;
        setLearnedAuto((prev) => {
          const map = new Map(prev.map((m) => [m.id, m]));
          for (const it of items) map.set(it.id, it);
          return Array.from(map.values());
        });
        if (initialPollDoneRef.current) {
          const fresh = items.filter((it) => !notifiedIdsRef.current.has(it.id));
          if (fresh.length > 0) {
            for (const f of fresh) notifiedIdsRef.current.add(f.id);
            setToast({
              id: Date.now(),
              message: `Saved to memory (${fresh.length} ${fresh.length === 1 ? "item" : "items"})`,
              detail: fresh[0].text.slice(0, 140),
              actionLabel: "Undo",
              undo: () => runNotGood(),
            });
          }
        } else {
          initialPollDoneRef.current = true;
          for (const it of items) notifiedIdsRef.current.add(it.id);
        }
      } catch {
        // Polling is best-effort; ignore transient network errors until retry budget ends.
      }
      if (cancelled || nonEmptyStreak >= 2) return;
      timer = setTimeout(() => void poll(), 3500);
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [key, qText, aText, isBucketNotGood(key)]);

  if (rows.length === 0) return null;

  const savedFav = getFavoriteBucketByKey(key);
  const good = isBucketGood(key);
  const notGood = isBucketNotGood(key);
  const goodAction = () => setBucketRating(key, good ? null : "good");
  const visibleExplicit = savedMemories.filter((m) => !removedExplicitIds.has(m.id));
  const allSaved: MemorySource[] = (() => {
    const map = new Map<string, MemorySource>();
    for (const m of visibleExplicit) map.set(m.id, m);
    for (const m of learnedAuto) if (!map.has(m.id)) map.set(m.id, m);
    return Array.from(map.values());
  })();

  function runNotGood() {
    if (notGood) {
      setBucketRating(key, null);
      return;
    }
    const prevRating: "good" | null = good ? "good" : null;
    const explicitItems = visibleExplicit;
    const prevAuto = learnedAuto;
    setBucketRating(key, "bad");
    setRemovedExplicitIds(new Set(savedMemories.map((m) => m.id)));
    setLearnedAuto([]);
    setMemListOpen(false);
    const body = { question: qText || "Question", answer: aText || plainAnswerForDescription(answer || "") || qText || "Answer" };
    const baseTexts = Array.from(new Set([
      ...prevAuto.map((m) => m.text),
      ...explicitItems.map((m) => m.text),
    ]));
    lastRemovedTextsRef.current = baseTexts;
    const restore = () => {
      const texts = lastRemovedTextsRef.current.length ? lastRemovedTextsRef.current : baseTexts;
      setBucketRating(key, prevRating);
      setRemovedExplicitIds(new Set());
      setLearnedAuto(prevAuto);
      void unsuppressTurnMemories(body).catch(() => undefined);
      void Promise.all(texts.map((t) => createMemory(t).catch(() => null)));
    };
    setToast({
      id: Date.now(),
      message: baseTexts.length > 0
        ? `Not good — removing ${baseTexts.length} memory item${baseTexts.length === 1 ? "" : "s"}`
        : "Not good — memory from this answer won't be kept",
      actionLabel: "Undo",
      undo: restore,
    });
    void Promise.all([
      forgetTurnMemories(body).catch(() => [] as Memory[]),
      ...explicitItems.map((m) => deleteMemory(m.id).catch(() => undefined)),
    ]).then(([del]) => {
      const backendDeleted = Array.isArray(del) ? del.map((d) => d.text) : [];
      lastRemovedTextsRef.current = Array.from(new Set([...baseTexts, ...backendDeleted]));
    });
  }

  function toggleSelect(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function saveFavorite() {
    if (selected.size === 0) return;
    const orderedIds = allDocIds.filter((id) => selected.has(id));
    const finalTitle = nameDraft.trim() || cleanName;
    const finalDesc = descDraft.trim() || defaultDesc();
    const prev = savedFav
      ? { title: savedFav.title, description: savedFav.description || "", docIds: savedFav.docIds.slice() }
      : null;
    saveFavoriteFromChat({
      key,
      title: finalTitle,
      docIds: orderedIds,
      description: finalDesc,
    });
    setNameDraft(finalTitle);
    setToast({
      id: Date.now(),
      message: prev
        ? `Updated “${finalTitle}” (${orderedIds.length} sources)`
        : `Saved to Favorites (${orderedIds.length} of ${allDocIds.length} sources)`,
      undo: () => {
        if (prev) {
          saveFavoriteFromChat({ key, ...prev });
          setNameDraft(prev.title);
        } else {
          removeFavoriteBucket(key);
        }
      },
    });
  }

  const markFailed = (id: string) => setFailedIds((prev) => new Set(prev).add(id));

  const zoomRow = zoomId ? rows.find((r) => r.document_id === zoomId) ?? null : null;
  const headerTitle = savedFav ? savedFav.title : (cleanName || title);
  const headerSub = savedFav
    ? `Saved favorite · ${savedFav.docIds.length} of ${allDocIds.length} sources`
    : `Document bucket · ${rows.length} ${rows.length === 1 ? "document" : "documents"}`;

  const relevantIdSet = new Set(relevantIds);
  const relevantRows = rows.filter((r) => relevantIdSet.has(r.document_id));
  const idxBadgeFor = (docId: string) => {
    const inds = Array.from(
      new Set(
        citations
          .filter((c) => c.document_id === docId && typeof c.index === "number" && c.index > 0)
          .map((c) => c.index),
      ),
    ).sort((a, b) => a - b);
    if (inds.length === 0) return null;
    const label = `[${inds.slice(0, 2).join(", ")}]`;
    return (
      <span className="src-idx-badge" title={`Citation marker ${inds.map((n) => `[${n}]`).join(" ")}`}>
        {label}
      </span>
    );
  };

  function renderRelevantCards(subset: typeof rows) {
    return subset.map((r) => {
      const pct = r.bestRelevance != null ? Math.round(r.bestRelevance * 100) : null;
      const failed = failedIds.has(r.document_id);
      const inFav = savedFav?.docIds.includes(r.document_id);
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
          <div className="cdb-name" title={r.displayTitle}>
            {inFav && <span className="cdb-in-fav-star" title="In favorite">★ </span>}
            {r.displayTitle}
          </div>
          <div className="cdb-meta muted">
            {idxBadgeFor(r.document_id)}
            {r.pageStart != null ? `p.${r.pageStart}` : "doc"}
            {pct != null ? ` · ${pct}% match` : ""}
          </div>
          <div className="cdb-card-foot">
            <span className="cdb-relevant-tag">Relevant</span>
          </div>
        </div>
      );
    });
  }

  function renderRelevantList(subset: typeof rows) {
    return subset.map((r) => (
      <button
        key={r.document_id}
        type="button"
        className="cdb-row"
        onClick={() => onOpenDocument?.(r.document_id)}
      >
        <span className="cdb-row-name">
          {IC_DOC}
          <span>{r.displayTitle}</span>
        </span>
        <span className="cdb-meta muted">
          {idxBadgeFor(r.document_id)}
          {savedFav?.docIds.includes(r.document_id) ? "★ " : ""}
          {r.pageStart != null ? `p.${r.pageStart}` : ""}
          {r.bestRelevance != null ? ` ${Math.round(r.bestRelevance * 100)}%` : ""}
        </span>
      </button>
    ));
  }

  function renderPickGrid() {
    return (
      <div className="cdb-grid">
        {rows.map((r) => {
          const failed = failedIds.has(r.document_id);
          const isSel = selected.has(r.document_id);
          return (
            <label
              key={r.document_id}
              className={`cdb-card cdb-pick-label${isSel ? "" : " cdb-card-dim"}`}
              title={isSel ? "Selected — click to drop" : "Click to include in favorite"}
            >
              <span className="cdb-thumb-btn cdb-picking cdb-pick-media">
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
                <span className={`cdb-pick-dot${isSel ? " on" : ""}`} aria-hidden="true">{isSel ? "✓" : ""}</span>
              </span>
              <span className="cdb-name" title={r.displayTitle}>{r.displayTitle}</span>
              <span className="cdb-meta muted">
                {idxBadgeFor(r.document_id)}
                {citedSet.has(r.document_id) ? (
                  <span className="cdb-relevant-tag">Relevant</span>
                ) : (
                  <span className="cdb-retrieved-tag">Retrieved</span>
                )}
              </span>
              <input
                type="checkbox"
                className="cdb-sr-chk"
                aria-label={`Include ${r.displayTitle}`}
                checked={isSel}
                onChange={() => toggleSelect(r.document_id)}
              />
            </label>
          );
        })}
      </div>
    );
  }

  function renderPickList() {
    return (
      <div className="cdb-pick-list">
        {rows.map((r) => {
          const isSel = selected.has(r.document_id);
          return (
            <label key={r.document_id} className={`cdb-check-row${isSel ? " checked" : ""}`}>
              <input
                type="checkbox"
                className="cdb-check-input"
                aria-label={`Include ${r.displayTitle}`}
                checked={isSel}
                onChange={() => toggleSelect(r.document_id)}
              />
              <span className="cdb-check-name" title={r.displayTitle}>{r.displayTitle}</span>
              {idxBadgeFor(r.document_id)}
              {citedSet.has(r.document_id) ? (
                <span className="cdb-relevant-tag">Relevant</span>
              ) : (
                <span className="cdb-retrieved-tag muted">Retrieved</span>
              )}
            </label>
          );
        })}
      </div>
    );
  }

  const relevantPanelId = `cdb-rel-${key.slice(0, 12)}`;
  const allPanelId = `cdb-all-${key.slice(0, 12)}`;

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
            className={`cdb-abtn cdb-notgood-btn${notGood ? " is-on-notgood" : ""}`}
            aria-pressed={notGood}
            title={notGood ? "Marked as not good — click to undo rating" : "Not good — don't keep this answer's info in memory"}
            onClick={runNotGood}
          >
            {IC_THUMB_DOWN} <span>Not good</span>
          </button>
        </div>
      </div>

      {!notGood && allSaved.length > 0 && (
        <div className="cdb-mem-wrap">
          <button
            type="button"
            className="cdb-mem-chip"
            aria-expanded={memListOpen}
            title="Memory items saved from this answer — click to view"
            onClick={() => setMemListOpen((v) => !v)}
          >
            <span className="cdb-mem-dot" aria-hidden="true" />
            Saved to memory ({allSaved.length})
          </button>
          {memListOpen && (
            <ul className="cdb-mem-list">
              {allSaved.map((m) => (
                <li key={m.id}>{m.text}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="cdb-tabs" role="tablist" aria-label="Bucket sources">
        <button
          type="button"
          role="tab"
          id={`${relevantPanelId}-tab`}
          aria-selected={tab === "relevant"}
          aria-controls={relevantPanelId}
          className={`cdb-tab${tab === "relevant" ? " active" : ""}`}
          onClick={() => setTab("relevant")}
        >
          Relevant ({relevantRows.length})
        </button>
        <button
          type="button"
          role="tab"
          id={`${allPanelId}-tab`}
          aria-selected={tab === "all"}
          aria-controls={allPanelId}
          className={`cdb-tab${tab === "all" ? " active" : ""}`}
          onClick={() => setTab("all")}
        >
          All sources ({rows.length})
        </button>
      </div>

      {tab === "relevant" ? (
        <div role="tabpanel" id={relevantPanelId} aria-labelledby={`${relevantPanelId}-tab`}>
          {relevantRows.length === 0 ? (
            <p className="cdb-empty-relevant muted">
              No explicitly cited documents in this answer — see All sources
            </p>
          ) : mode === "big" ? (
            <div className="cdb-grid">{renderRelevantCards(relevantRows)}</div>
          ) : (
            <div className="cdb-list" role="list" aria-label="Relevant documents">
              {renderRelevantList(relevantRows)}
            </div>
          )}
        </div>
      ) : (
        <div role="tabpanel" id={allPanelId} aria-labelledby={`${allPanelId}-tab`}>
          <div className="cdb-fav-meta" style={{ marginTop: 6 }}>
            <span className="cdb-saved-status">Tick sources to include ({selected.size} selected)</span>
            <button
              type="button"
              className="link-button"
              onClick={() => setSelected(new Set(relevantIds))}
            >
              Reset to relevant
            </button>
          </div>
          {mode === "big" ? renderPickGrid() : renderPickList()}
        </div>
      )}

      <div className="cdb-fav-bar">
        <div className="cdb-fav-row">
          <input
            type="text"
            className="cdb-fav-input"
            aria-label="Favorite name"
            placeholder="Favorite name"
            value={nameDraft}
            onChange={(e) => setNameDraft(e.target.value)}
          />
          <button
            type="button"
            className="cdb-fav-save"
            disabled={selected.size === 0}
            onClick={saveFavorite}
          >
            {savedFav ? `Update favorite (${selected.size})` : `Save favorite (${selected.size})`}
          </button>
        </div>
        <div className="cdb-fav-meta">
          <span className="cdb-saved-status">
            {savedFav
              ? `★ In Favorites (${savedFav.docIds.length} of ${allDocIds.length})`
              : `${selected.size} of ${allDocIds.length} sources selected`}
          </span>
          <span>
            <button type="button" className="link-button" onClick={() => setDescOpen((v) => !v)}>
              {descOpen ? "Hide description" : "Description"}
            </button>
            {savedFav && (
              <button
                type="button"
                className="link-button cdb-unstar-link"
                onClick={() => {
                  const snap = removeFavoriteBucket(key);
                  if (snap) {
                    setSelected(new Set(defaultKeepDocIds(srcRows)));
                    setToast({
                      id: Date.now(),
                      message: `Removed “${snap.bucket.title}” from Favorites`,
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
            )}
          </span>
        </div>
        {descOpen && (
          <textarea
            className="fav-desc-textarea"
            rows={3}
            aria-label="Favorite description (answer)"
            value={descDraft}
            onChange={(e) => setDescDraft(e.target.value)}
          />
        )}
      </div>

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
        detail={toast?.detail ?? null}
        actionLabel={toast?.actionLabel ?? (toast?.undo ? "Undo" : null)}
        onAction={toast?.undo ?? null}
        onClose={() => setToast(null)}
        durationMs={5000}
      />
    </section>
  );
}
