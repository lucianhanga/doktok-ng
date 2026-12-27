import { useEffect, useState, type ReactNode } from "react";

import { ActionToast } from "./ActionToast";
import { documentThumbnailUrl, type Citation } from "./api";
import { AuthImg } from "./AuthImg";
import {
  aggregateSourceRows,
  cleanBucketTitle,
  defaultKeepDocIds,
  plainAnswerForDescription,
  type SourceRow,
} from "./favoriteCreation";
import {
  bucketKeyForDocs,
  getFavoriteBucketByKey,
  removeFavoriteBucket,
  saveFavoriteFromChat,
  subscribeBucketPrefs,
} from "./chatBucketPrefs";

export function FavoriteInlineSelector({
  rows,
  selected,
  onToggle,
  onSelectIds,
  nameValue,
  onNameChange,
  descValue,
  onDescChange,
  descPreviewOpen,
  onToggleDescPreview,
  onCancel,
  onSave,
  layout,
  children,
}: {
  rows: SourceRow[];
  selected: Set<string>;
  onToggle: (docId: string) => void;
  onSelectIds: (ids: string[]) => void;
  nameValue: string;
  onNameChange: (v: string) => void;
  descValue: string;
  onDescChange: (v: string) => void;
  descPreviewOpen: boolean;
  onToggleDescPreview: () => void;
  onCancel: () => void;
  onSave: () => void;
  layout: "rows" | "custom";
  children?: ReactNode;
}) {
  const citedCount = rows.filter((r) => r.cited).length;
  const defaultIds = defaultKeepDocIds(rows);
  return (
    <div className="fis-panel">
      <div className="fis-bar">
        <span className="fis-count">
          <strong>{selected.size}</strong> of {rows.length} kept for Favorite
        </span>
        <span className="fis-quick">
          <span className="muted">Select:</span>
          {citedCount > 0 && (
            <button type="button" className="link-button" onClick={() => onSelectIds(rows.filter((r) => r.cited).map((r) => r.document_id))}>
              Cited ({citedCount})
            </button>
          )}
          {citedCount > 0 && (
            <button type="button" className="link-button" onClick={() => onSelectIds(defaultIds)}>
              Default
            </button>
          )}
          <button type="button" className="link-button" onClick={() => onSelectIds(rows.map((r) => r.document_id))}>
            All
          </button>
          <button type="button" className="link-button" onClick={() => onSelectIds([])}>
            None
          </button>
        </span>
      </div>

      <div className="fis-name-row">
        <label htmlFor="fis-name-input" className="fis-lbl">Name</label>
        <input
          id="fis-name-input"
          className="fis-name-in"
          aria-label="Favorite bucket name"
          value={nameValue}
          onChange={(e) => onNameChange(e.target.value)}
        />
      </div>

      <div className="fis-desc-line">
        <span className="muted">Description = full answer saved automatically</span>
        <button
          type="button"
          className="link-button"
          aria-expanded={descPreviewOpen}
          onClick={onToggleDescPreview}
        >
          {descPreviewOpen ? "Hide preview" : "Preview / edit"}
        </button>
      </div>
      {descPreviewOpen && (
        <textarea
          className="fis-desc-ta"
          aria-label="Favorite description (answer)"
          rows={4}
          value={descValue}
          onChange={(e) => onDescChange(e.target.value)}
        />
      )}

      <div className="fis-actions">
        <button type="button" className="fis-btn" onClick={onCancel}>
          Cancel
        </button>
        <button
          type="button"
          className="fis-btn primary"
          disabled={selected.size === 0}
          onClick={onSave}
        >
          ★ Save favorite ({selected.size})
        </button>
      </div>

      {layout === "rows" ? (
        <div className="fis-rows">
          {rows.map((r) => {
            const on = selected.has(r.document_id);
            return (
              <label key={r.document_id} className={`fis-row${on ? "" : " dim"}`}>
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => onToggle(r.document_id)}
                  aria-label={`Keep ${r.displayTitle} in favorite`}
                />
                <AuthImg
                  cached
                  src={documentThumbnailUrl(r.document_id)}
                  className="fis-row-thumb"
                  alt=""
                />
                <span className="fis-row-text">
                  <span className="fis-row-title">{r.displayTitle}</span>
                  <span className="fis-row-meta muted">
                    {r.bestRelevance != null ? `${Math.round(r.bestRelevance * 100)}% match` : "Document"}
                  </span>
                </span>
                <span className={`fis-chip${r.cited ? " cited" : ""}`}>{r.cited ? "cited" : "context"}</span>
              </label>
            );
          })}
        </div>
      ) : (
        children
      )}
    </div>
  );
}

export function AdvancedChatFavorite({
  citations,
  question,
  answer,
}: {
  citations: Citation[];
  question: string;
  answer: string;
}) {
  const rows = aggregateSourceRows(citations, answer);
  const allIds = rows.map((r) => r.document_id);
  const key = bucketKeyForDocs(allIds);
  const [, setTick] = useState(0);
  useEffect(() => subscribeBucketPrefs(() => setTick((n) => n + 1)), []);

  const fav = getFavoriteBucketByKey(key);
  const [editing, setEditing] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(() => new Set(defaultKeepDocIds(rows)));
  const [nameVal, setNameVal] = useState("");
  const [descVal, setDescVal] = useState("");
  const [descOpen, setDescOpen] = useState(false);
  const [savedAnswerOpen, setSavedAnswerOpen] = useState(false);
  const [toast, setToast] = useState<{ id: number; message: string; undo?: () => void } | null>(null);

  if (rows.length === 0) return null;

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function startEdit() {
    if (fav) {
      setNameVal(fav.title);
      setDescVal(fav.description || plainAnswerForDescription(answer));
      setSelected(new Set(fav.docIds));
    } else {
      setNameVal(cleanBucketTitle(question));
      setDescVal(plainAnswerForDescription(answer));
      setSelected(new Set(defaultKeepDocIds(rows)));
    }
    setDescOpen(false);
    setEditing(true);
  }

  function save() {
    if (selected.size === 0) return;
    const ordered = allIds.filter((id) => selected.has(id));
    const prev = fav
      ? { title: fav.title, description: fav.description || "", docIds: fav.docIds.slice() }
      : null;
    saveFavoriteFromChat({
      key,
      title: nameVal,
      docIds: ordered,
      description: descVal.trim() || plainAnswerForDescription(answer),
    });
    setEditing(false);
    setToast({
      id: Date.now(),
      message: prev
        ? `Updated “${nameVal.trim() || key}” (${ordered.length} sources)`
        : `Saved to Favorites (${ordered.length} of ${allIds.length} sources)`,
      undo: () => {
        if (prev) saveFavoriteFromChat({ key, ...prev });
        else removeFavoriteBucket(key);
      },
    });
  }

  return (
    <div className="fav-adv-wrap">
      {!editing && !fav && (
        <div className="fav-adv-bar">
          <button type="button" className="link-button fav-adv-star-btn" onClick={startEdit} aria-label="Favorite">
            ☆ Favorite
          </button>
          <span className="muted tiny">Pick sources, name & answer</span>
        </div>
      )}

      {!editing && fav && (
        <div className="fav-adv-saved">
          <div className="fav-adv-saved-line">
            <span>★ <strong>{fav.title}</strong> · {fav.docIds.length} of {allIds.length} sources</span>
            <span className="fis-quick">
              <button type="button" className="link-button" onClick={() => setSavedAnswerOpen((v) => !v)}>
                {savedAnswerOpen ? "Hide answer" : "Answer"}
              </button>
              <button type="button" className="link-button" onClick={startEdit}>Edit</button>
              <button
                type="button"
                className="link-button fav-danger"
                onClick={() => {
                  const snap = removeFavoriteBucket(key);
                  if (snap) setToast({
                    id: Date.now(),
                    message: `Removed “${fav.title}” from Favorites`,
                    undo: () =>
                      saveFavoriteFromChat({
                        key: snap.bucket.key,
                        title: snap.bucket.title,
                        docIds: snap.bucket.docIds,
                        description: snap.bucket.description,
                      }),
                  });
                }}
              >
                Unstar
              </button>
            </span>
          </div>
          {savedAnswerOpen && fav.description && <p className="fav-desc-inline">{fav.description}</p>}
        </div>
      )}

      {editing && (
        <FavoriteInlineSelector
          rows={rows}
          selected={selected}
          onToggle={toggle}
          onSelectIds={(ids) => setSelected(new Set(ids))}
          nameValue={nameVal}
          onNameChange={setNameVal}
          descValue={descVal}
          onDescChange={setDescVal}
          descPreviewOpen={descOpen}
          onToggleDescPreview={() => setDescOpen((v) => !v)}
          onCancel={() => setEditing(false)}
          onSave={save}
          layout="rows"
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
    </div>
  );
}
