import { useEffect, useMemo, useRef, useState } from "react";

import { createTag, fetchTags, type TagOut } from "./api";
import { useBackLayer } from "./backLayers";
import { TAG_PALETTE_TOKENS, tagColor } from "./tagPalette";

export interface DocTagRef {
  id: string;
  name: string;
  color: string;
}

function foldText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();

}

export function DocTagsEditor({
  docTitle,
  catalog,
  currentTags,
  onTagCreated,
  onTagsSynced,
  onCommit,
}: {
  docTitle: string;
  catalog: TagOut[];
  currentTags: DocTagRef[];
  onTagCreated: (tag: TagOut) => void;
  onTagsSynced?: (tags: TagOut[]) => void;
  onCommit: (nextTags: DocTagRef[]) => void;
}) {
  const [selectedIds, setSelectedIds] = useState<string[]>(() => currentTags.map((t) => t.id));
  const [createdTags, setCreatedTags] = useState<TagOut[]>([]);
  const [query, setQuery] = useState("");
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const allTags = useMemo(() => {
    const map = new Map<string, TagOut>();
    for (const t of catalog) map.set(t.id, t);
    for (const t of createdTags) map.set(t.id, t);
    return [...map.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [catalog, createdTags]);

  const tagById = useMemo(() => {
    const map = new Map<string, DocTagRef>();
    for (const t of currentTags) map.set(t.id, t);
    for (const t of allTags) map.set(t.id, { id: t.id, name: t.name, color: t.color });
    return map;
  }, [allTags, currentTags]);

  // Tags on the doc that are missing from the catalog still show up so they can be removed.
  const poolTags = useMemo(() => {
    const known = new Set(allTags.map((t) => t.id));
    const missing = currentTags.filter((t) => !known.has(t.id));
    const combined: DocTagRef[] = [
      ...allTags.map((t) => ({ id: t.id, name: t.name, color: t.color })),
      ...missing,
    ];
    const q = foldText(query.trim());
    return q ? combined.filter((t) => foldText(t.name).includes(q)) : combined;
  }, [allTags, currentTags, query]);

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const selectedRef = useRef(selectedIds);
  selectedRef.current = selectedIds;
  const commitRef = useRef<() => void>(() => undefined);
  commitRef.current = () => {
    onCommit(
      selectedRef.current
        .map((id) => tagById.get(id))
        .filter((t): t is DocTagRef => t !== undefined),
    );
  };

  useBackLayer(true, () => commitRef.current(), "doc-tags-editor");
  const saveNow = () => commitRef.current();

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.stopPropagation();
        saveNow();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function toggle(id: string) {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  }

  async function addNewTag(e?: React.FormEvent) {
    e?.preventDefault();
    const name = newName.trim();
    if (!name || creating) return;
    setCreating(true);
    setError(null);
    try {
      const color = TAG_PALETTE_TOKENS[allTags.length % TAG_PALETTE_TOKENS.length] ?? "blue";
      let res = await createTag({ name, color });
      if (!res.ok && res.code === "similar") {
        res = await createTag({ name, color, allow_similar: true });
      }
      if (res.ok) {
        setCreatedTags((prev) => [...prev.filter((t) => t.id !== res.tag.id), res.tag]);
        setSelectedIds((prev) => (prev.includes(res.tag.id) ? prev : [...prev, res.tag.id]));
        onTagCreated(res.tag);
        setNewName("");
        return;
      }
      if (res.code === "duplicate" && res.existing) {
        const fresh = await fetchTags().catch(() => null);
        if (fresh) {
          setCreatedTags(fresh);
          onTagsSynced?.(fresh);
        }
        const searchPool = [...allTags, ...(fresh ?? [])];
        const existingId =
          searchPool.find((t) => t.id === res.existing?.id)?.id ??
          searchPool.find((t) => foldText(t.name) === foldText(name))?.id ??
          res.existing.id;
        setSelectedIds((prev) => (prev.includes(existingId) ? prev : [...prev, existingId]));
        setNewName("");
        setError(`Tag "${name}" already exists — selected it.`);
        return;
      }
      setError(res.code === "error" ? res.message : "Could not create tag");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create tag");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="doc-tags-backdrop" onClick={saveNow}>
      <div
        className="doc-tags-sheet"
        role="dialog"
        aria-modal="true"
        aria-label="Edit tags"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="doc-tags-h">
          <div className="doc-tags-h-top">
            <span className="doc-tags-title">Edit tags</span>
            <button type="button" className="doc-tags-link-btn" onClick={saveNow}>
              Done
            </button>
          </div>
          <div className="doc-tags-doc" title={docTitle}>{docTitle}</div>
        </div>
        <div className="doc-tags-b">
          <div className="doc-tags-count">
            {selectedIds.length} tag{selectedIds.length === 1 ? "" : "s"} on this document
          </div>
          <input
            className="doc-tags-inp"
            type="search"
            placeholder="Filter tags…"
            aria-label="Filter tags"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <div className="doc-tags-grid">
            {poolTags.map((t) => {
              const on = selectedSet.has(t.id);
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`doc-tags-chip${on ? " sel" : ""}`}
                  aria-pressed={on}
                  onClick={() => toggle(t.id)}
                >
                  <i style={{ backgroundColor: tagColor(t.color).dot }} aria-hidden="true" />
                  <span>{t.name}</span>
                  {on ? <span aria-hidden="true"> ✓</span> : null}
                </button>
              );
            })}
            {poolTags.length === 0 && (
              <span className="doc-tags-muted">No matching tags</span>
            )}
          </div>
          <div className="doc-tags-newlabel">Add a new tag:</div>
          <form className="doc-tags-newrow" onSubmit={(e) => void addNewTag(e)}>
            <input
              className="doc-tags-inp"
              type="text"
              placeholder="New tag name…"
              aria-label="New tag name"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
            />
            <button
              type="submit"
              className="doc-tags-done-btn"
              disabled={creating || !newName.trim()}
            >
              {creating ? "Adding…" : "Add"}
            </button>
          </form>
          {error && <p className="doc-tags-error" role="status">{error}</p>}
        </div>
        <div className="doc-tags-f">
          <button
            type="button"
            className="doc-tags-link-btn"
            onClick={() => setSelectedIds([])}
          >
            Clear all tags
          </button>
          <button type="button" className="doc-tags-done-btn" onClick={saveNow}>
            Done
          </button>
        </div>
      </div>
    </div>
  );
}
