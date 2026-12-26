import { useCallback, useEffect, useMemo, useState } from "react";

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

const FILTER_CATEGORIES = ["all", "preference", "profile", "instruction", "explicit", "general"];

function fmtDate(raw: string | null | undefined): string {
  if (!raw) return "";
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString();
}

export function MemoryPanel() {
  const [memories, setMemories] = useState<Memory[] | null>(null);
  const [status, setStatus] = useState<MemoryStatusInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
  const [catFilter, setCatFilter] = useState("all");

  const [showAdd, setShowAdd] = useState(false);
  const [newText, setNewText] = useState("");
  const [newCat, setNewCat] = useState("preference");

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [openHistoryId, setOpenHistoryId] = useState<string | null>(null);
  const [historyById, setHistoryById] = useState<Record<string, MemoryRevision[]>>({});

  const load = useCallback(() => {
    setError(null);
    fetchMemories()
      .then(setMemories)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load memories"));
    fetchMemoryStatus()
      .then(setStatus)
      .catch(() => undefined); // status chip is optional
  }, []);

  useEffect(load, [load]);

  const filtered = useMemo(() => {
    const list = memories ?? [];
    const q = search.trim().toLowerCase();
    return list.filter((m) => {
      const cat = m.category || "general";
      if (catFilter !== "all" && cat !== catFilter) return false;
      if (q && !m.text.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [memories, search, catFilter]);

  async function handleAdd() {
    const text = newText.trim();
    if (!text) return;
    setBusy(true);
    setError(null);
    try {
      const created = await createMemory(text, newCat);
      setMemories((prev) => [created, ...(prev ?? [])]);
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
      <div className="memory-head">
        <div>
          <h3>What DokTok remembers</h3>
          <p className="muted memory-lead">
            Durable preferences and facts about you — extracted with Mem0 and recalled across chats.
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
          {memories.length === 0
            ? 'Nothing remembered yet. Chat with "Save new memories" on, or say "Remember this: …" in Chat.'
            : "No memories match this search or category filter."}
        </p>
      )}

      <div className="memory-card-grid">
        {filtered.map((m) => {
          const isEditing = editingId === m.id;
          const historyOpen = openHistoryId === m.id;
          const useCount = typeof m.metadata?.use_count === "number" ? m.metadata.use_count : 0;
          const threadId = typeof m.source?.thread_id === "string" ? m.source.thread_id : null;
          return (
            <article key={m.id} className="memory-card" data-memory-id={m.id}>
              <div className="memory-card-top">
                <span className={`memory-cat-pill memory-cat-${m.category || "general"}`}>
                  {categoryLabel(m.category)}
                </span>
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

              {(useCount > 0 || threadId) && (
                <div className="memory-card-meta">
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
                  className="kg-ctrl-btn"
                  aria-label={`Edit memory: ${m.text.slice(0, 30)}`}
                  onClick={() => {
                    setEditingId(m.id);
                    setEditText(m.text);
                  }}
                >
                  Edit
                </button>
                <button
                  type="button"
                  className="kg-ctrl-btn"
                  aria-expanded={historyOpen}
                  aria-label={`History for memory: ${m.text.slice(0, 30)}`}
                  onClick={() => void toggleHistory(m.id)}
                >
                  History
                </button>
                <button
                  type="button"
                  className="kg-ctrl-btn memory-danger-btn"
                  aria-label={`Delete memory: ${m.text.slice(0, 30)}`}
                  disabled={busy}
                  onClick={() => void remove(m.id)}
                >
                  Delete
                </button>
              </div>

              {historyOpen && (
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
  );
}
