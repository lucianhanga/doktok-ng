import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  bulkUpdateDocumentTags,
  createTag,
  deleteTag,
  documentThumbnailUrl,
  fetchDocumentIds,
  fetchDocuments,
  fetchTags,
  mergeTag,
  patchTag,
  unassignDocumentTag,
  type DokDocument,
  type TagOut,
  type TokenMatch,
} from "./api";
import { ActionToast } from "./ActionToast";
import { useMediaQuery } from "./hooks";
import { documentHealth } from "./documentsHealth";
import { StatusMicroBadge } from "./StatusMicroBadge";
import { type DocumentsFilterPreset } from "./documentsState";
import { ThumbTagStack } from "./ThumbTagStack";
import { type UiMode } from "./mode";
import { TAG_PALETTE_TOKENS, tagChipStyle, tagColor } from "./tagPalette";

/** Token-set Jaccard over normalized tag names (#550): pins near-duplicates in the merge dialog. */
function tokenJaccard(a: string, b: string): number {
  const ta = new Set(a.split(" "));
  const tb = new Set(b.split(" "));
  if (ta.size === 0 || tb.size === 0) return 0;
  let inter = 0;
  for (const t of ta) if (tb.has(t)) inter += 1;
  return inter / (ta.size + tb.size - inter);
}

/** Unified tag badge (#1290): soft-square neutral chip + colored dot. */
export function TagChip({ name, color }: { name: string; color: string }) {
  return (
    <span className="tag-chip" style={tagChipStyle(color)}>
      <span
        className="tag-dot"
        style={{ backgroundColor: tagColor(color).dot }}
        aria-hidden="true"
      />
      {name}
    </span>
  );
}

function TagEditor({
  initial,
  onDone,
  onCancel,
}: {
  initial: TagOut | null;
  onDone: (tag: TagOut, created: boolean) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [color, setColor] = useState(initial?.color ?? "slate");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warning, setWarning] = useState<{ message: string; retryable: boolean } | null>(null);

  async function save(allowSimilar: boolean) {
    setSaving(true);
    setError(null);
    setWarning(null);
    if (initial) {
      try {
        const updated = await patchTag(initial.id, {
          name: name.trim(),
          description: description.trim(),
          color,
        });
        onDone(updated, false);
      } catch (e: unknown) {
        setError(e instanceof Error ? e.message : "could not save");
      } finally {
        setSaving(false);
      }
      return;
    }
    const result = await createTag({
      name: name.trim(),
      color,
      description: description.trim(),
      allow_similar: allowSimilar,
    });
    setSaving(false);
    if (result.ok) {
      onDone(result.tag, true);
    } else if (result.code === "duplicate") {
      setWarning({
        message: `A tag named "${result.existing?.name ?? name.trim()}" already exists.`,
        retryable: false,
      });
    } else if (result.code === "similar") {
      setWarning({
        message: `Similar tags exist: ${result.similar.map((s) => s.name).join(", ")}. Create anyway?`,
        retryable: true,
      });
    } else {
      setError(result.message);
    }
  }

  return (
    <form
      className="tag-editor tsp-editor"
      aria-label={initial ? `Edit tag ${initial.name}` : "New tag"}
      onSubmit={(e) => {
        e.preventDefault();
        void save(false);
      }}
    >
      <label>
        Name{" "}
        <input
          aria-label="Tag name"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      <label>
        Description{" "}
        <input
          aria-label="Tag description"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </label>
      <fieldset className="tag-swatches">
        <legend>Color</legend>
        <div role="radiogroup" aria-label="Tag color">
          {TAG_PALETTE_TOKENS.map((tok) => (
            <button
              key={tok}
              type="button"
              role="radio"
              aria-checked={color === tok}
              aria-label={`color ${tok}`}
              title={tok}
              className={`tag-swatch${color === tok ? " selected" : ""}`}
              style={{ backgroundColor: tagColor(tok).dot }}
              onClick={() => setColor(tok)}
            />
          ))}
        </div>
      </fieldset>
      {warning && (
        <p role="alert" className="status-error">
          {warning.message}{" "}
          {warning.retryable && (
            <button type="button" onClick={() => void save(true)}>
              Create anyway
            </button>
          )}
        </p>
      )}
      {error && (
        <p role="alert" className="status-error">
          {error}
        </p>
      )}
      <div className="tag-editor-actions">
        <button type="submit" disabled={saving || !name.trim()}>
          {saving ? "Saving…" : "Save"}
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

type DeletedSnapshot = { tag: TagOut; docIds: string[]; truncated: boolean };

type UndoState =
  | { kind: "deleted"; message: string; items: DeletedSnapshot[] }
  | { kind: "unassigned"; message: string; tagId: string; docIds: string[] };

function DeleteConfirm({
  targetTags,
  onDeleted,
  onCancel,
}: {
  targetTags: TagOut[];
  onDeleted: (state: UndoState | null, deletedIds: string[]) => void;
  onCancel: () => void;
}) {
  const single = targetTags.length === 1 ? targetTags[0] : null;
  const [inUse, setInUse] = useState<number | null>(single ? null : targetTags.reduce((s, t) => s + t.document_count, 0));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function del(force: boolean) {
    setBusy(true);
    setError(null);
    const snapshots: DeletedSnapshot[] = [];
    try {
      for (const tag of targetTags) {
        const snap = await fetchDocumentIds({ tags: [tag.id] });
        const result = await deleteTag(tag.id, targetTags.length > 1 ? true : force);
        if (!result.ok) {
          if (result.code === "in_use") {
            setInUse(result.document_count);
            setBusy(false);
            return;
          }
          setError(result.message);
          setBusy(false);
          return;
        }
        snapshots.push({ tag, docIds: snap.ids, truncated: snap.truncated });
      }
      setBusy(false);
      onDeleted(
        { kind: "deleted", message: `Deleted tag “${targetTags.map((t) => t.name).join(", ")}”`, items: snapshots },
        targetTags.map((t) => t.id),
      );
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not delete");
      setBusy(false);
    }
  }

  return (
    <div className="tag-delete-confirm" role="alertdialog" aria-label={single ? `Delete tag ${single.name}` : "Delete selected tags"}>
      {single ? (
        <>
          <p>Delete tag <strong>{single.name}</strong>?</p>
          {inUse !== null && (
            <p role="alert" className="status-error">
              Used on {inUse} document{inUse === 1 ? "" : "s"} — they lose the tag.
            </p>
          )}
        </>
      ) : (
        <p>
          Delete <strong>{targetTags.length}</strong> selected tags
          {inUse ? ` (used on ${inUse} document-tag links) — links are removed?` : "?"}
        </p>
      )}
      {error && <p role="alert" className="status-error">{error}</p>}
      <div className="tag-editor-actions">
        {inUse === null ? (
          <button type="button" disabled={busy} onClick={() => void del(false)}>
            {busy ? "Deleting…" : "Delete"}
          </button>
        ) : (
          <button type="button" disabled={busy} onClick={() => void del(true)}>
            {busy ? "Deleting…" : "Delete anyway"}
          </button>
        )}
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function MergeDialog({
  losers,
  others,
  onDone,
  onCancel,
}: {
  losers: TagOut[];
  others: TagOut[];
  onDone: () => void;
  onCancel: () => void;
}) {
  const [survivorId, setSurvivorId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const multi = losers.length > 1;
  const anchor = losers[0];
  const candidates = others
    .map((t) => ({ t, sim: tokenJaccard(anchor.normalized, t.normalized) }))
    .sort((a, b) => b.sim - a.sim || a.t.name.localeCompare(b.t.name));

  async function confirm() {
    if (!survivorId || busy) return;
    setBusy(true);
    setError(null);
    try {
      for (const loser of losers) {
        if (loser.id !== survivorId) await mergeTag(loser.id, survivorId);
      }
      onDone();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not merge");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="tag-delete-confirm tsp-dialog-card" role="dialog" aria-label={multi ? "Merge selected tags" : `Merge tag ${anchor.name}`}>
      <p>
        {multi ? (
          <>Merge <strong>{losers.length} selected tags</strong> into the surviving tag:</>
        ) : (
          <>Merge <strong>{anchor.name}</strong> ({anchor.document_count} doc{anchor.document_count === 1 ? "" : "s"}) into:</>
        )}
      </p>
      <label>
        Surviving tag{" "}
        <select aria-label="Surviving tag" value={survivorId} onChange={(e) => setSurvivorId(e.target.value)}>
          <option value="">Pick the surviving tag…</option>
          {candidates.map(({ t, sim }) => (
            <option key={t.id} value={t.id}>
              {t.name}{sim >= 0.6 && t.id !== anchor.id ? " (similar)" : ""}
            </option>
          ))}
        </select>
      </label>
      {error && <p role="alert" className="status-error">{error}</p>}
      <div className="tag-editor-actions">
        <button type="button" disabled={!survivorId || busy} onClick={() => void confirm()}>
          {busy ? "Merging…" : "Merge"}
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function AssignDialog({
  targetTags,
  onDone,
  onCancel,
}: {
  targetTags: TagOut[];
  onDone: (count: number, docIds: string[]) => void;
  onCancel: () => void;
}) {
  const [query, setQuery] = useState("");
  const [candidates, setCandidates] = useState<DokDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setLoading(true);
      fetchDocuments({ query: query || undefined, limit: 40, sort: "title", dir: "asc" }, controller.signal)
        .then((page) => {
          setCandidates(page.items);
          setLoading(false);
        })
        .catch((e: unknown) => {
          if (!controller.signal.aborted) {
            setError(e instanceof Error ? e.message : "could not load documents");
            setLoading(false);
          }
        });
    }, 200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  async function apply() {
    const ids = Object.keys(checked).filter((k) => checked[k]);
    if (!ids.length || busy) return;
    setBusy(true);
    setError(null);
    try {
      const add = targetTags.map((t) => t.id);
      for (let i = 0; i < ids.length; i += 500) {
        await bulkUpdateDocumentTags(ids.slice(i, i + 500), add, []);
      }
      onDone(ids.length, ids);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not assign tags");
      setBusy(false);
    }
  }

  return (
    <div className="tsp-dialog-card" role="dialog" aria-label="Assign documents">
      <div className="tsp-row-between">
        <strong>Assign documents</strong>
        <button type="button" className="tsp-ghost" onClick={onCancel} aria-label="Close assign dialog">✕</button>
      </div>
      <p className="muted small">
        Add {targetTags.map((t) => t.name).join(", ")} to selected documents.
      </p>
      <input
        className="tsp-input"
        aria-label="Search documents to assign"
        placeholder="Search by title or filename…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {error && <p role="alert" className="status-error">{error}</p>}
      {loading ? (
        <p role="status" className="muted small">Loading documents…</p>
      ) : candidates.length === 0 ? (
        <p className="muted small">No documents found.</p>
      ) : (
        <ul className="tsp-assign-list">
          {candidates.map((d) => (
            <li key={d.id}>
              <label>
                <input
                  type="checkbox"
                  checked={!!checked[d.id]}
                  onChange={(e) => setChecked((prev) => ({ ...prev, [d.id]: e.target.checked }))}
                  aria-label={`Select ${d.title || d.original_filename}`}
                />
                <span className="tsp-ellipsis">{d.title || d.original_filename}</span>
                <span className="muted tiny">{d.original_filename}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <div className="tsp-row-between">
        <span className="muted tiny">{Object.values(checked).filter(Boolean).length} selected</span>
        <div className="tag-editor-actions">
          <button type="button" className="tsp-btn tsp-primary" disabled={busy || !Object.values(checked).some(Boolean)} onClick={() => void apply()}>
            {busy ? "Assigning…" : "Assign"}
          </button>
          <button type="button" className="tsp-btn" onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </div>
  );
}

function TagBadges({
  tags,
  cap = 3,
}: {
  tags: { id: string; name: string; color: string }[];
  cap?: number;
}) {
  if (!tags.length) return null;
  const shown = tags.slice(0, cap);
  const hidden = tags.slice(cap);
  return (
    <span className="tsp-tag-badges">
      {shown.map((t) => (
        <TagChip key={t.id} name={t.name} color={t.color} />
      ))}
      {hidden.length > 0 && (
        <span className="tsp-tag-more" title={hidden.map((t) => t.name).join(", ")}>
          +{hidden.length}
        </span>
      )}
    </span>
  );
}

function DocThumb({ id, alt }: { id: string; alt: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <span className="tsp-thumb-fallback" aria-hidden="true">▤</span>;
  return (
    <img
      src={documentThumbnailUrl(id)}
      alt={alt}
      loading="lazy"
      className="tsp-thumb"
      onError={() => setFailed(true)}
    />
  );
}

export function TagsPanel({
  mode = "advanced",
  onOpenDocument,
  onOpenDocumentsFilter,
}: {
  mode?: UiMode;
  onOpenDocument?: (id: string) => void;
  onOpenDocumentsFilter?: (preset: DocumentsFilterPreset) => void;
}) {
  const isPhone = useMediaQuery("(max-width: 640px)");
  const simple = mode === "simple";
  const phoneSimple = isPhone && simple;

  const [tags, setTags] = useState<TagOut[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [railQuery, setRailQuery] = useState("");
  const [sortBy, setSortBy] = useState<"count" | "name" | "recent">("count");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [tagMatch, setTagMatch] = useState<TokenMatch>("any");
  const [view, setView] = useState<"list" | "thumbnails">("list");
  const [thumbGridSize, setThumbGridSize] = useState<"s" | "m" | "l">("m");
  const [drillId, setDrillId] = useState<string | null>(null);

  const [editor, setEditor] = useState<"create" | TagOut | null>(null);
  const [deleting, setDeleting] = useState<TagOut[] | null>(null);
  const [merging, setMerging] = useState<TagOut[] | null>(null);
  const [assigning, setAssigning] = useState<TagOut[] | null>(null);

  const [docs, setDocs] = useState<DokDocument[]>([]);
  const [docTags, setDocTags] = useState<Record<string, { id: string; name: string; color: string }[]>>({});
  const [docsTotal, setDocsTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [checkedDocIds, setCheckedDocIds] = useState<Record<string, boolean>>({});
  const [refreshNonce, setRefreshNonce] = useState(0);

  const [undo, setUndo] = useState<UndoState | null>(null);
  const [undoBusy, setUndoBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  function renderToast() {
    if (undo) {
      const truncated = undo.kind === "deleted" && undo.items.some((i) => i.truncated);
      return (
        <ActionToast
          open
          message={truncated ? `${undo.message} (Undo unavailable: >10k docs)` : undo.message}
          actionLabel={truncated ? null : "Undo"}
          onAction={truncated ? null : () => void handleUndo()}
          actionBusy={undoBusy}
          busyLabel="Restoring…"
          onClose={() => setUndo(null)}
          durationMs={5000}
          pauseOnHover
        />
      );
    }
    if (notice) {
      return (
        <ActionToast open message={notice} actionLabel={null} onAction={null} onClose={() => setNotice(null)} durationMs={5000} />
      );
    }
    return null;
  }

  const isDrill = phoneSimple && drillId !== null;
  const contextTagIds = isDrill && drillId ? [drillId] : selectedIds;
  const contextKey = contextTagIds.join("|");
  const filterKeyRef = useRef("");
  filterKeyRef.current = `${contextKey}|${tagMatch}|${view}|${refreshNonce}`;

  const loadTags = useCallback(() => {
    fetchTags()
      .then(setTags)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "failed to load tags"));
  }, []);

  useEffect(() => {
    loadTags();
  }, [loadTags]);

  useEffect(() => {
    setCheckedDocIds({});
    const ids = contextKey ? contextKey.split("|").filter(Boolean) : [];
    if (ids.length === 0) {
      setDocs([]);
      setDocTags({});
      setDocsTotal(0);
      setNextCursor(null);
      setDocsLoading(false);
      return;
    }
    const controller = new AbortController();
    setDocsLoading(true);
    setDocsError(null);
    fetchDocuments(
      {
        tags: ids,
        tagMatch: ids.length > 1 ? tagMatch : undefined,
        limit: view === "thumbnails" ? 24 : 30,
        sort: "acquired",
        dir: "desc",
      },
      controller.signal,
    )
      .then((page) => {
        setDocs(page.items);
        setDocTags(page.tags ?? {});
        setDocsTotal(page.total);
        setNextCursor(page.next_cursor);
        setDocsLoading(false);
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) {
          setDocsError(e instanceof Error ? e.message : "failed to load documents");
          setDocsLoading(false);
        }
      });
    return () => controller.abort();
  }, [contextKey, tagMatch, view, refreshNonce]);

  async function loadMore() {
    if (!nextCursor || contextTagIds.length === 0) return;
    const fk = filterKeyRef.current;
    try {
      const page = await fetchDocuments({
        tags: contextTagIds,
        tagMatch: contextTagIds.length > 1 ? tagMatch : undefined,
        limit: view === "thumbnails" ? 24 : 30,
        sort: "acquired",
        dir: "desc",
        cursor: nextCursor,
      });
      if (filterKeyRef.current !== fk) return;
      setDocs((prev) => [...prev, ...page.items.filter((d) => !prev.some((p) => p.id === d.id))]);
      setDocTags((prev) => ({ ...prev, ...(page.tags ?? {}) }));
      setDocsTotal(page.total);
      setNextCursor(page.next_cursor);
    } catch (e: unknown) {
      setDocsError(e instanceof Error ? e.message : "could not load more");
    }
  }

  const visibleTags = useMemo(() => {
    const needle = railQuery.trim().toLowerCase();
    const list = (tags ?? []).filter((t) => !needle || t.name.toLowerCase().includes(needle));
    return [...list].sort((a, b) => {
      if (sortBy === "name") return a.name.localeCompare(b.name);
      if (sortBy === "recent") return (b.updated_at ?? b.created_at).localeCompare(a.updated_at ?? a.created_at);
      return b.document_count - a.document_count || a.name.localeCompare(b.name);
    });
  }, [tags, railQuery, sortBy]);

  const selectedTags = useMemo(
    () => (tags ?? []).filter((t) => selectedIds.includes(t.id)),
    [tags, selectedIds],
  );
  const contextTags = useMemo(() => {
    if (isDrill && drillId) return (tags ?? []).filter((t) => t.id === drillId);
    return selectedTags;
  }, [isDrill, drillId, tags, selectedTags]);

  const singleContextTag = contextTagIds.length === 1 ? tagByIdFromList(tags, contextTagIds[0]) : null;

  function tagByIdFromList(list: TagOut[] | null, id: string): TagOut | null {
    return (list ?? []).find((t) => t.id === id) ?? null;
  }

  function toggleTagSelected(id: string) {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  async function handleUndo() {
    if (!undo || undoBusy) return;
    setUndoBusy(true);
    try {
      if (undo.kind === "deleted") {
        const restoredIds: string[] = [];
        for (const item of undo.items) {
          if (item.truncated) continue;
          const res = await createTag({
            name: item.tag.name,
            color: item.tag.color,
            description: item.tag.description,
            allow_similar: true,
          });
          if (!res.ok) throw new Error(res.code === "error" ? res.message : "could not recreate deleted tag");
          const newId = res.tag.id;
          for (let i = 0; i < item.docIds.length; i += 500) {
            await bulkUpdateDocumentTags(item.docIds.slice(i, i + 500), [newId], []);
          }
          restoredIds.push(newId);
        }
        setSelectedIds(restoredIds);
      } else {
        for (let i = 0; i < undo.docIds.length; i += 500) {
          await bulkUpdateDocumentTags(undo.docIds.slice(i, i + 500), [undo.tagId], []);
        }
      }
      setUndo(null);
      setRefreshNonce((n) => n + 1);
      loadTags();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not undo");
    } finally {
      setUndoBusy(false);
    }
  }

  async function removeDocTag(docId: string, tagId: string) {
    setError(null);
    try {
      await unassignDocumentTag(docId, tagId);
      setDocs((prev) => prev.filter((d) => d.id !== docId));
      setDocsTotal((n) => Math.max(0, n - 1));
      setTags((prev) => (prev ? prev.map((t) => (t.id === tagId ? { ...t, document_count: Math.max(0, t.document_count - 1) } : t)) : prev));
      setUndo({
        kind: "unassigned",
        tagId,
        docIds: [docId],
        message: "Removed tag from document",
      });
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not remove tag");
    }
  }

  async function bulkRemoveChecked(tagId: string) {
    const ids = Object.keys(checkedDocIds).filter((k) => checkedDocIds[k]);
    if (!ids.length) return;
    setError(null);
    try {
      for (let i = 0; i < ids.length; i += 500) {
        await bulkUpdateDocumentTags(ids.slice(i, i + 500), [], [tagId]);
      }
      const idSet = new Set(ids);
      setDocs((prev) => prev.filter((d) => !idSet.has(d.id)));
      setDocsTotal((n) => Math.max(0, n - ids.length));
      setCheckedDocIds({});
      setRefreshNonce((n) => n + 1);
      setUndo({
        kind: "unassigned",
        tagId,
        docIds: ids,
        message: `Removed tag from ${ids.length} documents`,
      });
      loadTags();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "could not remove tags");
    }
  }

  const tagCountsById = useMemo(
    () => Object.fromEntries((tags ?? []).map((t) => [t.id, t.document_count])),
    [tags],
  );

  function handleThumbTagFilter(tagId: string) {
    setEditor(null);
    setTagMatch("all");
    if (isDrill) setDrillId(tagId);
    setSelectedIds([tagId]);
  }

  function renderEditorInline() {
    if (editor === null) return null;
    return (
      <TagEditor
        initial={editor === "create" ? null : editor}
        onDone={(tag) => {
          setEditor(null);
          loadTags();
          setRefreshNonce((n) => n + 1);
          if (editor === "create") setNotice(`Created tag “${tag.name}”`);
          else setNotice(`Saved tag “${tag.name}”`);
        }}
        onCancel={() => setEditor(null)}
      />
    );
  }

  function renderDocsArea() {
    if (contextTagIds.length === 0) {
      return (
        <p className="muted small tsp-placeholder">
          Select one or more tags to browse their documents. Multi-select combines with <strong>Any (OR)</strong> or <strong>All (AND)</strong>.
        </p>
      );
    }
    if (docsLoading) return <p role="status" className="muted small">Loading documents…</p>;
    if (docsError) return <p role="alert" className="status-error">{docsError}</p>;
    if (docs.length === 0) {
      return <p className="muted small">No documents under this tag combination yet.</p>;
    }
    return (
      <>
        {view === "list" ? (
          <ul className="tsp-doc-list">
            {docs.map((d) => (
              <li key={d.id} className="tsp-doc-row">
                {!simple && singleContextTag && (
                  <input
                    type="checkbox"
                    checked={!!checkedDocIds[d.id]}
                    onChange={(e) => setCheckedDocIds((prev) => ({ ...prev, [d.id]: e.target.checked }))}
                    aria-label={`Select document ${d.title || d.original_filename}`}
                  />
                )}
                <button
                  type="button"
                  className="tsp-thumb-btn"
                  onClick={() => onOpenDocument?.(d.id)}
                  aria-label={`Open ${d.title || d.original_filename}`}
                >
                  <DocThumb id={d.id} alt={d.title || d.original_filename} />
                </button>
                <div className="tsp-doc-meta">
                  <button type="button" className="tsp-link-title" onClick={() => onOpenDocument?.(d.id)}>
                    {d.title || d.original_filename}
                  </button>
                  <div className="muted tiny">
                    {d.original_filename}
                    {d.document_date ? ` · ${d.document_date}` : ""}
                  </div>
                  <TagBadges tags={docTags[d.id] ?? []} cap={3} />
                </div>
                {singleContextTag && (
                  <button
                    type="button"
                    className="tsp-btn tsp-small"
                    title={`Unassign “${singleContextTag.name}” from this document`}
                    onClick={() => void removeDocTag(d.id, singleContextTag.id)}
                  >
                    Remove tag
                  </button>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <div className={`tsp-thumb-grid tsp-grid-${thumbGridSize}`}>
            {docs.map((d) => (
              <div key={d.id} className="tsp-tile">
                <div className="tsp-tile-img">
                  <button
                    type="button"
                    className="tsp-tile-open-btn"
                    onClick={() => onOpenDocument?.(d.id)}
                    aria-label={`Open ${d.title || d.original_filename}`}
                  >
                    <DocThumb id={d.id} alt={d.title || d.original_filename} />
                  </button>
                  <ThumbTagStack
                    tags={docTags[d.id] ?? []}
                    docCounts={tagCountsById}
                    maxOnSmall={3}
                    forceAll={thumbGridSize === "l"}
                    onTagClick={handleThumbTagFilter}
                  />
                  <StatusMicroBadge label={documentHealth(d).label} tone={documentHealth(d).tone} />
                </div>
                <button
                  type="button"
                  className="tsp-link-title tiny"
                  onClick={() => onOpenDocument?.(d.id)}
                  title={d.title || d.original_filename}
                >
                  {d.title || d.original_filename}
                </button>
              </div>
            ))}
          </div>
        )}
        {nextCursor && (
          <div className="tsp-load-more">
            <button type="button" className="tsp-btn" onClick={() => void loadMore()}>
              Load more ({docs.length} of {docsTotal})
            </button>
          </div>
        )}
      </>
    );
  }

  function renderDocsToolbar() {
    if (!contextTags.length) return null;
    return (
      <div className="tsp-doc-toolbar">
        {contextTagIds.length >= 2 && (
          <div className="tsp-seg" role="group" aria-label="Combine tags">
            <button type="button" aria-pressed={tagMatch === "any"} className={tagMatch === "any" ? "active" : ""} onClick={() => setTagMatch("any")}>
              Any (OR)
            </button>
            <button type="button" aria-pressed={tagMatch === "all"} className={tagMatch === "all" ? "active" : ""} onClick={() => setTagMatch("all")}>
              All (AND)
            </button>
          </div>
        )}
        <div className="tsp-seg" role="group" aria-label="Document view">
          <button type="button" aria-pressed={view === "list"} className={view === "list" ? "active" : ""} onClick={() => setView("list")}>List</button>
          <button type="button" aria-pressed={view === "thumbnails"} className={view === "thumbnails" ? "active" : ""} onClick={() => setView("thumbnails")}>Thumbnails</button>
        </div>
        {view === "thumbnails" && (
          <div className="tsp-seg" role="group" aria-label="Thumbnail size">
            <button type="button" aria-label="Small thumbnails" aria-pressed={thumbGridSize === "s"} className={thumbGridSize === "s" ? "active" : ""} onClick={() => setThumbGridSize("s")}>S</button>
            <button type="button" aria-label="Medium thumbnails" aria-pressed={thumbGridSize === "m"} className={thumbGridSize === "m" ? "active" : ""} onClick={() => setThumbGridSize("m")}>M</button>
            <button type="button" aria-label="Large thumbnails" aria-pressed={thumbGridSize === "l"} className={thumbGridSize === "l" ? "active" : ""} onClick={() => setThumbGridSize("l")}>L</button>
          </div>
        )}
        <button
          type="button"
          className="tsp-btn tsp-small"
          onClick={() =>
            onOpenDocumentsFilter
              ? onOpenDocumentsFilter({ tags: contextTagIds, tagMatch: contextTagIds.length > 1 ? tagMatch : "any" })
              : (window.location.hash = `#/documents`)
          }
        >
          Open in Documents
        </button>
        {singleContextTag ? (
          <button
            type="button"
            className="tsp-btn tsp-primary tsp-small"
            onClick={() => setAssigning([singleContextTag])}
          >
            + Assign docs
          </button>
        ) : contextTags.length > 0 ? (
          <button type="button" className="tsp-btn tsp-small" onClick={() => setAssigning(contextTags)}>
            + Assign docs
          </button>
        ) : null}
      </div>
    );
  }

  if (tags === null) {
    return (
      <div className="tags-panel" aria-busy="true">
        <h3>Tags</h3>
        {error ? <p role="alert" className="status-error">{error}</p> : <p role="status">Loading tags…</p>}
      </div>
    );
  }

  if (tags.length === 0) {
    return (
      <div className="tags-panel">
        <div className="tags-head">
          <h3>Tags</h3>
          {editor === null && (
            <button type="button" className="tsp-btn tsp-primary" aria-label="New tag" onClick={() => setEditor("create")}>+ New tag</button>
          )}
        </div>
        <p className="muted">Manual labels to group documents. Tags are shared across the tenant.</p>
        {editor === null && <p className="empty">No tags yet — create the first one.</p>}
        {renderEditorInline()}
        {renderToast()}
      </div>
    );
  }

  // Phone Simple drill workbench (chosen Option A: drill-in on Simple phone)
  if (isDrill) {
    const tag = tagByIdFromList(tags, drillId);
    return (
      <div className="tags-panel tsp-panel" data-mode={mode}>
        <div className="tsp-workbench-head">
          <button type="button" className="tsp-btn" onClick={() => { setDrillId(null); setSelectedIds([]); setEditor(null); }}>
            ‹ Tags
          </button>
          {tag && <TagChip name={tag.name} color={tag.color} />}
          <span className="muted small">{tag ? `${tag.document_count} docs` : ""}</span>
        </div>
        <div className="tsp-actions-row">
          <button type="button" className="tsp-btn tsp-small" onClick={() => tag && setEditor(tag)}>Edit</button>
        </div>
        {tag?.description ? <p className="muted small">{tag.description}</p> : null}
        {error && <p role="alert" className="status-error">{error}</p>}
        {deleting && (
          <DeleteConfirm
            targetTags={deleting}
            onDeleted={(state, ids) => {
              setDeleting(null);
              setUndo(state);
              setSelectedIds([]);
              if (ids.includes(drillId ?? "")) setDrillId(null);
              setRefreshNonce((n) => n + 1);
              loadTags();
            }}
            onCancel={() => setDeleting(null)}
          />
        )}
        {renderEditorInline()}
        {renderDocsToolbar()}
        {singleContextTag && !simple && Object.values(checkedDocIds).some(Boolean) && (
          <div className="tsp-bulk-bar">
            <span>{Object.values(checkedDocIds).filter(Boolean).length} selected</span>
            <button type="button" className="tsp-btn tsp-small" onClick={() => singleContextTag && void bulkRemoveChecked(singleContextTag.id)}>Remove from tag</button>
          </div>
        )}
        {renderDocsArea()}
        {renderToast()}
      </div>
    );
  }

  const canBulkManage = !simple && selectedTags.length >= 2;

  return (
    <div className="tags-panel tsp-panel" data-mode={mode}>
      <div className="tags-head">
        <div>
          <h3>Tags</h3>
          <span className="muted tiny">{tags.length} tags · manual, tenant-shared</span>
        </div>
        {phoneSimple && (
          <button type="button" className="tsp-btn tsp-primary tsp-small" aria-label="New tag" onClick={() => setEditor("create")}>+ New tag</button>
        )}
      </div>
      {error && <p role="alert" className="status-error">{error}</p>}
      {phoneSimple && railQuery === "" && tags.length === 0 && <p className="empty">No tags yet — create the first one.</p>}

      <div className={phoneSimple ? "" : "tsp-split"}>
        <aside className="tsp-rail" aria-label="Tags list">
          {phoneSimple ? (
            <div className="tsp-rail-controls">
              <input className="tsp-input" aria-label="Search tags" placeholder="Filter tags…" value={railQuery} onChange={(e) => setRailQuery(e.target.value)} />
            </div>
          ) : (
            <div className="tsp-rail-controls">
              <div className="tsp-rail-top">
                <input className="tsp-input" aria-label="Search tags" placeholder="Search tags…" value={railQuery} onChange={(e) => setRailQuery(e.target.value)} />
                <button type="button" className="tsp-btn tsp-primary tsp-small" aria-label="New tag" onClick={() => setEditor("create")}>+ New tag</button>
              </div>
              {!simple && (
                <select className="tsp-select" aria-label="Sort tags" value={sortBy} onChange={(e) => setSortBy(e.target.value as "count" | "name" | "recent")}>
                  <option value="count">Most documents</option>
                  <option value="name">Name A–Z</option>
                  <option value="recent">Recently updated</option>
                </select>
              )}
            </div>
          )}
          {editor !== null && renderEditorInline()}
          {visibleTags.length === 0 ? (
            <p className="muted small">No matching tags.</p>
          ) : phoneSimple ? (
            <ul className="tsp-drill-list">
              {visibleTags.map((t) => (
                <li key={t.id}>
                  <button
                    type="button"
                    className="tsp-drill-row"
                    aria-label={t.name}
                    onClick={() => { setDrillId(t.id); setSelectedIds([t.id]); }}
                  >
                    <span className="tag-dot" style={{ backgroundColor: tagColor(t.color).dot }} aria-hidden="true" />
                    <span className="tsp-ellipsis grow">{t.name}</span>
                    <span className="tsp-count">{t.document_count} docs</span>
                    <span className="muted" aria-hidden="true">›</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <ul className="tsp-tag-rows">
              {visibleTags.map((t) => {
                const sel = selectedIds.includes(t.id);
                return (
                  <li key={t.id}>
                    <button
                      type="button"
                      className={`tsp-tag-btn${sel ? " selected" : ""}`}
                      aria-pressed={sel}
                      aria-label={t.name}
                      title={t.description || t.name}
                      onClick={() => toggleTagSelected(t.id)}
                    >
                      <span className="tag-dot" style={{ backgroundColor: tagColor(t.color).dot }} aria-hidden="true" />
                      <span className="tsp-ellipsis grow">{t.name}</span>
                      <span className="tsp-count">{t.document_count} docs</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          {canBulkManage && (
            <div className="tsp-rail-bulk">
              {tags.length > 1 && (
                <button
                  type="button"
                  className="tsp-btn tsp-small"
                  onClick={() => setMerging(selectedTags)}
                >
                  Merge
                </button>
              )}
              <button type="button" className="tsp-btn tsp-small" onClick={() => setDeleting(selectedTags)}>Delete</button>
              <button type="button" className="tsp-ghost" onClick={() => setSelectedIds([])}>Clear</button>
            </div>
          )}
        </aside>

        {!phoneSimple && (
          <section className="tsp-pane" aria-label="Tag documents">
            {selectedTags.length > 0 ? (
              <div className="tsp-sel-chips">
                {selectedTags.map((t) => (
                  <span key={t.id} className="tsp-chip-remove">
                    <TagChip name={t.name} color={t.color} />
                    <button type="button" className="tsp-x" aria-label={`Remove ${t.name} from filter`} onClick={() => toggleTagSelected(t.id)}>×</button>
                  </span>
                ))}
                {contextTagIds.length === 1 && (
                  <span className="tsp-actions-inline">
                    <button type="button" className="tsp-btn tsp-small" onClick={() => singleContextTag && setEditor(singleContextTag)}>Edit</button>
                    {!simple && tags.length > 1 && singleContextTag && (
                      <button type="button" className="tsp-btn tsp-small" onClick={() => setMerging([singleContextTag])}>Merge</button>
                    )}
                    {!simple && singleContextTag && (
                      <button type="button" className="tsp-btn tsp-small" onClick={() => setDeleting([singleContextTag])}>Delete</button>
                    )}
                  </span>
                )}
              </div>
            ) : (
              <p className="muted small">Select a tag (or several) on the left to see matching documents.</p>
            )}
            {merging && (
              <MergeDialog
                losers={merging}
                others={(tags ?? []).filter((t) => t.id !== merging[0].id)}
                onDone={() => {
                  setMerging(null);
                  setSelectedIds([]);
                  setRefreshNonce((n) => n + 1);
                  loadTags();
                  setNotice("Tags merged");
                }}
                onCancel={() => setMerging(null)}
              />
            )}
            {deleting && (
              <DeleteConfirm
                targetTags={deleting}
                onDeleted={(state, ids) => {
                  setDeleting(null);
                  setUndo(state);
                  setSelectedIds((prev) => prev.filter((id) => !ids.includes(id)));
                  setRefreshNonce((n) => n + 1);
                  loadTags();
                }}
                onCancel={() => setDeleting(null)}
              />
            )}
            {assigning && (
              <AssignDialog
                targetTags={assigning}
                onDone={(count) => {
                  setAssigning(null);
                  setRefreshNonce((n) => n + 1);
                  loadTags();
                  setNotice(`Assigned tag(s) to ${count} document(s)`);
                }}
                onCancel={() => setAssigning(null)}
              />
            )}
            {singleContextTag?.description ? (
              <p className="muted small">{singleContextTag.description}</p>
            ) : null}
            {renderDocsToolbar()}
            {singleContextTag && Object.values(checkedDocIds).some(Boolean) && (
              <div className="tsp-bulk-bar">
                <span>{Object.values(checkedDocIds).filter(Boolean).length} docs checked</span>
                <button type="button" className="tsp-btn tsp-small" onClick={() => void bulkRemoveChecked(singleContextTag.id)}>Remove from tag</button>
                <button type="button" className="tsp-ghost" onClick={() => setCheckedDocIds({})}>Clear</button>
              </div>
            )}
            {renderDocsArea()}
          </section>
        )}
      </div>

      {renderToast()}
    </div>
  );
}
