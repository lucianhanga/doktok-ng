import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  createMemory,
  deleteMemory,
  fetchMemories,
  fetchMemoryHistory,
  fetchMemoryStatus,
  forgetAllMemories,
  updateMemory,
  type Memory,
  type MemoryRevision,
  type MemoryStatusInfo,
} from "./api";
import {
  MEMORY_CATEGORY_LABELS,
  categoryLabel,
  loadMemoryRead,
  loadMemoryWrite,
  saveMemoryRead,
  saveMemoryWrite,
  subscribeMemoryPrefs,
} from "./memoryPrefs";
import type { UiMode } from "./mode";
import { loadJSON, saveJSON } from "./persist";

const FILTER_CATEGORIES = ["all", "preference", "profile", "instruction", "explicit", "general"];
const PINNED_IDS_KEY = "memory-pinned-ids";
const PAGE_SIZE = 100;

function fmtDate(raw: string | null | undefined): string {
  if (!raw) return "";
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString();
}

export function MemoryPanel({ mode = "advanced" }: { mode?: UiMode } = {}) {
  const [memories, setMemories] = useState<Memory[] | null>(null);
  const [total, setTotal] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [status, setStatus] = useState<MemoryStatusInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pinnedIds, setPinnedIds] = useState<string[]>(() => {
    const saved = loadJSON<string[]>(PINNED_IDS_KEY, []);
    return Array.isArray(saved) ? saved : [];
  });
  const pinnedSet = useMemo(() => new Set(pinnedIds), [pinnedIds]);

  function togglePin(id: string) {
    setPinnedIds((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [id, ...prev];
      saveJSON(PINNED_IDS_KEY, next);
      return next;
    });
  }

  const [readEnabled, setReadEnabled] = useState(loadMemoryRead);
  const [writeEnabled, setWriteEnabled] = useState(loadMemoryWrite);

  useEffect(
    () =>
      subscribeMemoryPrefs(() => {
        setReadEnabled(loadMemoryRead());
        setWriteEnabled(loadMemoryWrite());
      }),
    [],
  );

  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [catFilter, setCatFilter] = useState("all");

  const [showAdd, setShowAdd] = useState(false);
  const [newText, setNewText] = useState("");
  const [newCat, setNewCat] = useState("preference");

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [openHistoryId, setOpenHistoryId] = useState<string | null>(null);
  const [historyById, setHistoryById] = useState<Record<string, MemoryRevision[]>>({});

  const [reloadNonce, setReloadNonce] = useState(0);
  const listSeqRef = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search), 250);
    return () => clearTimeout(t);
  }, [search]);

  const load = useCallback(() => {
    setReloadNonce((n) => n + 1);
    fetchMemoryStatus()
      .then(setStatus)
      .catch(() => undefined); // status chip is optional
  }, []);

  useEffect(() => {
    fetchMemoryStatus()
      .then(setStatus)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const seq = ++listSeqRef.current;
    const ctrl = new AbortController();
    setLoadingMore(false);
    setError(null);
    fetchMemories({
      q: debouncedSearch.trim() || undefined,
      category: catFilter !== "all" ? catFilter : undefined,
      limit: PAGE_SIZE,
      offset: 0,
      signal: ctrl.signal,
    })
      .then((res) => {
        if (ctrl.signal.aborted || seq !== listSeqRef.current) return;
        const items = Array.isArray(res.items) ? res.items : [];
        setMemories(items);
        setTotal(typeof res.total === "number" ? res.total : items.length);
      })
      .catch((e) => {
        if (ctrl.signal.aborted || seq !== listSeqRef.current) return;
        setError(e instanceof Error ? e.message : "Could not load memories");
      });
    return () => ctrl.abort();
  }, [debouncedSearch, catFilter, reloadNonce]);

  async function loadMore() {
    if (loadingMore || !memories || memories.length >= total) return;
    const seq = listSeqRef.current;
    setLoadingMore(true);
    try {
      const res = await fetchMemories({
        q: debouncedSearch.trim() || undefined,
        category: catFilter !== "all" ? catFilter : undefined,
        limit: PAGE_SIZE,
        offset: memories.length,
      });
      if (seq !== listSeqRef.current) return;
      const items = Array.isArray(res.items) ? res.items : [];
      setTotal(typeof res.total === "number" ? res.total : items.length);
      setMemories((prev) => {
        const base = prev ?? [];
        const seen = new Set(base.map((m) => m.id));
        return [...base, ...items.filter((m) => !seen.has(m.id))];
      });
    } catch (e) {
      if (seq === listSeqRef.current) {
        setError(e instanceof Error ? e.message : "Could not load memories");
      }
    } finally {
      if (seq === listSeqRef.current) setLoadingMore(false);
    }
  }

  const filtered = useMemo(() => {
    const list = memories ?? [];
    return list
      .map((m, idx) => ({ m, idx }))
      .sort((a, b) => {
        const pa = pinnedSet.has(a.m.id) ? 1 : 0;
        const pb = pinnedSet.has(b.m.id) ? 1 : 0;
        return pb !== pa ? pb - pa : a.idx - b.idx;
      })
      .map((x) => x.m);
  }, [memories, pinnedSet]);

  // Category-grouped sections when browsing everything without search; flat list when filtered.
  const groups = useMemo(() => {
    if (catFilter !== "all" || search.trim()) {
      return filtered.length > 0 ? [{ key: "all", title: null as string | null, items: filtered }] : [];
    }
    const byCat = new Map<string, Memory[]>();
    const pinnedItems = filtered.filter((m) => pinnedSet.has(m.id));
    const unpinned = filtered.filter((m) => !pinnedSet.has(m.id));
    for (const m of unpinned) {
      const c = m.category || "general";
      if (!byCat.has(c)) byCat.set(c, []);
      byCat.get(c)!.push(m);
    }
    const order = ["preference", "profile", "instruction", "explicit", "general"];
    const orderedCats = [
      ...order.filter((c) => byCat.has(c)),
      ...[...byCat.keys()].filter((c) => !order.includes(c)).sort(),
    ];
    const out: { key: string; title: string | null; items: Memory[] }[] = [];
    if (pinnedItems.length > 0) {
      out.push({ key: "pinned", title: `Pinned (${pinnedItems.length})`, items: pinnedItems });
    }
    for (const c of orderedCats) {
      const items = byCat.get(c)!;
      out.push({ key: c, title: `${MEMORY_CATEGORY_LABELS[c] ?? c} (${items.length})`, items });
    }
    return out;
  }, [filtered, catFilter, search, pinnedSet]);

  async function handleAdd() {
    const text = newText.trim();
    if (!text) return;
    setBusy(true);
    setError(null);
    try {
      const created = await createMemory(text, newCat);
      setMemories((prev) => [created, ...(prev ?? [])]);
      setTotal((t) => t + 1);
      setNewText("");
      setShowAdd(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save memory");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveEdit(id: string) {
    const text = editText.trim();
    if (!text) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await updateMemory(id, text);
      setMemories((prev) => (prev ?? []).map((m) => (m.id === id ? updated : m)));
      setEditingId(null);
      setOpenHistoryId(null);
      setHistoryById((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not update memory");
    } finally {
      setBusy(false);
    }
  }

  async function toggleHistory(id: string) {
    if (openHistoryId === id) {
      setOpenHistoryId(null);
      return;
    }
    setOpenHistoryId(id);
    if (!historyById[id]) {
      try {
        const revs = await fetchMemoryHistory(id);
        setHistoryById((prev) => ({ ...prev, [id]: revs }));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Could not load history");
      }
    }
  }

  async function remove(id: string) {
    setBusy(true);
    setError(null);
    try {
      await deleteMemory(id);
      setMemories((prev) => (prev ?? []).filter((m) => m.id !== id));
      setTotal((t) => Math.max(0, t - 1));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete memory");
    } finally {
      setBusy(false);
    }
  }

  async function forgetAll() {
    if (
      !window.confirm(
        "Forget all of your saved memories? Version history for them is deleted too. Your chat threads and documents are not deleted. This cannot be undone.",
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await forgetAllMemories();
      setMemories([]);
      setTotal(0);
      setHistoryById({});
      setOpenHistoryId(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not forget memories");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="settings-section memory-panel memory-manager" aria-label="Long-term memory">
      {mode === "simple" ? (
        <>
          <div className="memory-head memory-head-simple">
            <div>
              <h3>What DokTok remembers</h3>
              <p className="muted memory-lead">
                Durable facts &amp; preferences · <span style={{ whiteSpace: "nowrap" }}>{memories ? `${total} saved` : "…"}</span>
              </p>
            </div>
            <button type="button" className="kg-ctrl-btn" onClick={load} disabled={busy}>
              Refresh
            </button>
          </div>
          <details className="memory-prefs-details">
            <summary>Memory controls (reference, auto-save, forget all)</summary>
            <div className="memory-global-controls" role="group" aria-label="Memory behavior">
              <label className="memory-toggle-card">
                <input
                  type="checkbox"
                  aria-label="Reference saved memories"
                  checked={readEnabled}
                  onChange={(e) => {
                    saveMemoryRead(e.target.checked);
                    setReadEnabled(e.target.checked);
                  }}
                />
                <span>
                  <strong>Reference saved memories</strong>
                  <small className="muted">Use relevant saved memories to personalize answers.</small>
                </span>
              </label>
              <label className="memory-toggle-card">
                <input
                  type="checkbox"
                  aria-label="Save new memories"
                  checked={writeEnabled}
                  onChange={(e) => {
                    saveMemoryWrite(e.target.checked);
                    setWriteEnabled(e.target.checked);
                  }}
                />
                <span>
                  <strong>Save new memories</strong>
                  <small className="muted">
                    Automatically learn lasting preferences in the background. Saying{" "}
                    <em>&quot;Remember this: …&quot;</em> always saves immediately outside Incognito.
                  </small>
                </span>
              </label>
            </div>
            {memories && memories.length > 0 && (
              <button
                type="button"
                className="kg-ctrl-btn memory-danger-btn memory-forget-all-simple"
                onClick={forgetAll}
                disabled={busy}
              >
                Forget everything
              </button>
            )}
          </details>
        </>
      ) : (
        <>
          <div className="memory-head">
            <div>
              <h3>What DokTok remembers</h3>
              <p className="muted memory-lead">
                Durable preferences and facts about you — extracted with Mem0 and recalled across chats.
                {memories ? ` · ${total} saved` : ""}
                {status?.principal_scope === "tenant_token"
                  ? " Stored under your API token's scope."
                  : " Scoped to your user account — other users in this workspace have their own memory."}
              </p>
            </div>
            <div className="memory-actions">
              <button type="button" className="kg-ctrl-btn" onClick={load} disabled={busy}>
                Refresh
              </button>
              {memories && memories.length > 0 && (
                <button
                  type="button"
                  className="kg-ctrl-btn memory-danger-btn"
                  onClick={forgetAll}
                  disabled={busy}
                >
                  Forget everything
                </button>
              )}
            </div>
          </div>
          <div className="memory-global-controls" role="group" aria-label="Memory behavior">
              <label className="memory-toggle-card">
                <input
                  type="checkbox"
                  aria-label="Reference saved memories"
                  checked={readEnabled}
                  onChange={(e) => {
                    saveMemoryRead(e.target.checked);
                    setReadEnabled(e.target.checked);
                  }}
                />
                <span>
                  <strong>Reference saved memories</strong>
                  <small className="muted">Use relevant saved memories to personalize answers.</small>
                </span>
              </label>
              <label className="memory-toggle-card">
                <input
                  type="checkbox"
                  aria-label="Save new memories"
                  checked={writeEnabled}
                  onChange={(e) => {
                    saveMemoryWrite(e.target.checked);
                    setWriteEnabled(e.target.checked);
                  }}
                />
                <span>
                  <strong>Save new memories</strong>
                  <small className="muted">
                    Automatically learn lasting preferences in the background. Saying{" "}
                    <em>&quot;Remember this: …&quot;</em> always saves immediately outside Incognito.
                  </small>
                </span>
              </label>
            </div>
        </>
      )}

      {status?.last_error && (
        <p role="status" className="banner-warning">
          Recent memory background issue: {status.last_error}
        </p>
      )}

      <div className="memory-toolbar">
        <button
          type="button"
          className="kg-ctrl-btn kg-popout-btn"
          onClick={() => setShowAdd((v) => !v)}
          aria-expanded={showAdd}
        >
          {showAdd ? "Cancel new memory" : "+ Add memory"}
        </button>
        <input
          type="search"
          className="memory-search-input"
          placeholder="Search memories..."
          aria-label="Search memories"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {showAdd && (
        <div className="memory-add-form">
          <textarea
            rows={2}
            maxLength={2000}
            placeholder="e.g. Always answer in German, with short bullet points."
            aria-label="New memory text"
            value={newText}
            onChange={(e) => setNewText(e.target.value)}
          />
          <div className="memory-add-actions">
            <select
              aria-label="New memory category"
              value={newCat}
              onChange={(e) => setNewCat(e.target.value)}
            >
              <option value="preference">Preference</option>
              <option value="profile">Profile</option>
              <option value="instruction">Instruction</option>
              <option value="explicit">Explicit note</option>
            </select>
            <button
              type="button"
              className="kg-ctrl-btn kg-popout-btn"
              disabled={busy || !newText.trim()}
              onClick={() => void handleAdd()}
            >
              Save memory
            </button>
          </div>
        </div>
      )}

      <div className="memory-cat-chips" role="group" aria-label="Filter memories by category">
        {FILTER_CATEGORIES.map((c) => (
          <button
            key={c}
            type="button"
            className={`kg-mode-btn${catFilter === c ? " active" : ""}`}
            aria-pressed={catFilter === c}
            onClick={() => setCatFilter(c)}
          >
            {MEMORY_CATEGORY_LABELS[c] ?? c}
          </button>
        ))}
      </div>

      {error && <p role="alert" className="status-error">Memory: {error}</p>}
      {memories === null && !error && <p className="muted">Loading…</p>}
      {memories !== null && filtered.length === 0 && (
        <p className="muted">
          {total === 0 && !debouncedSearch.trim() && catFilter === "all"
            ? 'Nothing remembered yet. Chat with "Save new memories" on, or say "Remember this: …" in Chat.'
            : "No memories match this search or category filter."}
        </p>
      )}

      <div className="memory-groups">
        {groups.map((group) => (
          <section key={group.key} className="memory-group" aria-label={group.title ?? "Memories"}>
            {group.title && <h4 className="memory-group-title muted">{group.title}</h4>}
            <div className="memory-card-grid">
              {group.items.map((m) => {
                const isEditing = editingId === m.id;
                const historyOpen = openHistoryId === m.id;
                const isPinned = pinnedSet.has(m.id);
                const useCount = typeof m.metadata?.use_count === "number" ? m.metadata.use_count : 0;
                const threadId = typeof m.source?.thread_id === "string" ? m.source.thread_id : null;
                return (
                  <article key={m.id} className={`memory-card${isPinned ? " is-pinned" : ""}`} data-memory-id={m.id}>
                    <div className="memory-card-top">
                      {(mode === "advanced" || catFilter !== "all" || Boolean(search.trim()) || group.key === "pinned") && (
                        <span className={`memory-cat-pill memory-cat-${m.category || "general"}`}>
                          {categoryLabel(m.category)}
                        </span>
                      )}
                      {mode === "advanced" && Number.isFinite(m.confidence) && (
                        <span className="muted memory-confidence" title="Extraction confidence">
                          {Math.round(m.confidence * 100)}% conf.
                        </span>
                      )}
                      <span className="muted memory-card-dates">
                        {fmtDate(m.created_at)}
                        {m.updated_at && m.created_at && m.updated_at !== m.created_at
                          ? ` · edited ${fmtDate(m.updated_at)}`
                          : ""}
                      </span>
                    </div>

                    {isEditing ? (
                      <div className="memory-edit-box">
                        <textarea
                          rows={3}
                          aria-label="Edit memory text"
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                        />
                        <div className="memory-edit-actions">
                          <button
                            type="button"
                            className="kg-ctrl-btn kg-popout-btn"
                            disabled={busy || !editText.trim()}
                            onClick={() => void handleSaveEdit(m.id)}
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            className="kg-ctrl-btn"
                            onClick={() => setEditingId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <p className="memory-card-text">{m.text}</p>
                    )}

                    {(useCount > 0 || threadId || isPinned) && (
                      <div className="memory-card-meta">
                        {isPinned && <span className="memory-pinned-tag">Pinned</span>}
                        {useCount > 0 && <span className="muted">Used in {useCount} answers</span>}
                        {threadId && (
                          <a className="memory-thread-link" href={`#/chat?thread=${encodeURIComponent(threadId)}`}>
                            Source chat ↗
                          </a>
                        )}
                      </div>
                    )}

                    <div className="memory-card-actions">
                      <button
                        type="button"
                        className={`kg-ctrl-btn${isPinned ? " active" : ""}`}
                        aria-pressed={isPinned}
                        aria-label={`${isPinned ? "Unpin" : "Pin"} memory: ${m.text.slice(0, 30)}`}
                        onClick={() => togglePin(m.id)}
                      >
                        {isPinned ? "Pinned" : "Pin"}
                      </button>
                      <button
                        type="button"
                        className="kg-ctrl-btn"
                        aria-label={`Edit memory: ${m.text.slice(0, 30)}`}
                        onClick={() => {
                          setEditingId(m.id);
                          setEditText(m.text);
                        }}
                      >
                        Edit
                      </button>
                      {mode === "advanced" && (
                        <button
                          type="button"
                          className="kg-ctrl-btn"
                          aria-expanded={historyOpen}
                          aria-label={`History for memory: ${m.text.slice(0, 30)}`}
                          onClick={() => void toggleHistory(m.id)}
                        >
                          History
                        </button>
                      )}
                      <button
                        type="button"
                        className="kg-ctrl-btn memory-danger-btn"
                        aria-label={`Forget memory: ${m.text.slice(0, 30)}`}
                        disabled={busy}
                        onClick={() => void remove(m.id)}
                      >
                        Forget
                      </button>
                    </div>

                    {mode === "advanced" && historyOpen && (
                      <div className="memory-history-box" role="region" aria-label="Memory version history">
                        {historyById[m.id] ? (
                          historyById[m.id].length === 0 ? (
                            <p className="muted">No recorded revisions.</p>
                          ) : (
                            <ul>
                              {historyById[m.id].map((r) => (
                                <li key={r.id}>
                                  <strong>{r.event}</strong>{" "}
                                  <span className="muted">{fmtDate(r.updated_at || r.created_at)}</span>
                                  {r.event === "UPDATE" && (
                                    <div className="memory-rev-diff">
                                      <span className="memory-rev-old">{r.old_text}</span>
                                      {" → "}
                                      <span>{r.new_text}</span>
                                    </div>
                                  )}
                                  {r.event === "ADD" && r.new_text && <div>{r.new_text}</div>}
                                  {r.event === "DELETE" && (
                                    <div className="muted">Deleted — content removed from history.</div>
                                  )}
                                </li>
                              ))}
                            </ul>
                          )
                        ) : (
                          <p className="muted">Loading history…</p>
                        )}
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          </section>
        ))}
      </div>
      {memories !== null && memories.length < total && (
        <div className="memory-load-more">
          <button
            type="button"
            className="kg-ctrl-btn"
            onClick={() => void loadMore()}
            disabled={loadingMore}
          >
            {loadingMore ? "Loading…" : "Load more"}
          </button>
          <span className="muted">Showing {memories.length} of {total}</span>
        </div>
      )}
    </section>
  );
}
