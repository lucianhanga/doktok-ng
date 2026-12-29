import { useCallback, useEffect, useState } from "react";

import { ActionToast } from "./ActionToast";
import type { UiMode } from "./mode";
import "./history.css";
import {
  type RestoreSearchItem,
  type SearchHistoryItem,
  type UserHistoryResponse,
  clearMySearches,
  deleteMySearch,
  fetchMyHistory,
  formatRelativeTime,
  restoreMySearches,
} from "./historyApi";

type HistoryTab = "searches" | "chats" | "documents";

const TABS: Array<{ key: HistoryTab; label: string }> = [
  { key: "searches", label: "Searches" },
  { key: "chats", label: "Chats" },
  { key: "documents", label: "Viewed documents" },
];

export function parseHistoryHash(hash: string): { tab: HistoryTab; filter: string } {
  const raw = hash.replace(/^#\/?/, "");
  const [pathPart = "", queryPart = ""] = raw.split("?");
  const defaultValue = { tab: "searches" as HistoryTab, filter: "" };
  if (pathPart.split("/")[0] !== "history") return defaultValue;
  const params = new URLSearchParams(queryPart);
  const rawTab = params.get("tab");
  const tab: HistoryTab =
    rawTab === "chats"
      ? "chats"
      : rawTab === "documents" || rawTab === "viewed" || rawTab === "docs"
        ? "documents"
        : "searches";
  return { tab, filter: params.get("q") ?? "" };
}

const EMPTY_HISTORY: UserHistoryResponse = {
  searches: [],
  recent_documents: [],
  recent_threads: [],
};

export interface HistoryPanelProps {
  mode?: UiMode;
  onOpenDocument?: (id: string) => void;
  onOpenChat?: (threadId: string) => void;
  onRerunSearch?: (query: string, filters?: Record<string, unknown>) => void;
}

export function HistoryPanel({
  mode = "simple",
  onOpenDocument,
  onOpenChat,
  onRerunSearch,
}: HistoryPanelProps) {
  const [tab, setTab] = useState<HistoryTab>(() => parseHistoryHash(window.location.hash).tab);
  const [data, setData] = useState<UserHistoryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [filter, setFilter] = useState(() => parseHistoryHash(window.location.hash).filter);
  const [confirmClear, setConfirmClear] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [undoSnapshot, setUndoSnapshot] = useState<RestoreSearchItem[] | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setLoadError(null);
    fetchMyHistory({ limit: 50 })
      .then((res) => {
        setData(res);
        setLoading(false);
      })
      .catch((e: unknown) => {
        setLoadError(e instanceof Error ? e.message : "Could not load history");
        setLoading(false);
      });
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    function syncFromHash() {
      const parsed = parseHistoryHash(window.location.hash);
      setTab(parsed.tab);
      setFilter(parsed.filter);
    }
    window.addEventListener("hashchange", syncFromHash);
    window.addEventListener("popstate", syncFromHash);
    return () => {
      window.removeEventListener("hashchange", syncFromHash);
      window.removeEventListener("popstate", syncFromHash);
    };
  }, []);

  function selectTab(next: HistoryTab) {
    setTab(next);
    window.history.replaceState(
      window.history.state,
      "",
      `${window.location.pathname}${window.location.search}#/history?tab=${next}`,
    );
  }

  function snapshotItems(items: SearchHistoryItem[]): RestoreSearchItem[] {
    return items.map((s) => ({
      query: s.query,
      filters: s.filters,
      result_count: s.result_count,
      created_at: s.created_at,
    }));
  }

  async function handleDeleteOne(id: string) {
    if (busy) return;
    const target = data?.searches.find((s) => s.id === id);
    setBusy(true);
    setActionError(null);
    try {
      await deleteMySearch(id);
      setData((prev) =>
        prev ? { ...prev, searches: prev.searches.filter((s) => s.id !== id) } : prev,
      );
      setUndoSnapshot(target ? snapshotItems([target]) : null);
      setToast("Search deleted");
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not delete search");
    } finally {
      setBusy(false);
    }
  }

  async function handleClearAll() {
    if (busy) return;
    const snapshot = snapshotItems(data?.searches ?? []);
    setBusy(true);
    setActionError(null);
    try {
      const res = await clearMySearches();
      setData((prev) => (prev ? { ...prev, searches: [] } : prev));
      setConfirmClear(false);
      setUndoSnapshot(snapshot.length > 0 ? snapshot : null);
      setToast(res.deleted === 1 ? "Cleared 1 search" : `Cleared ${res.deleted} searches`);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not clear searches");
    } finally {
      setBusy(false);
    }
  }

  async function handleUndo() {
    if (!undoSnapshot || undoSnapshot.length === 0) return;
    try {
      await restoreMySearches(undoSnapshot);
      setUndoSnapshot(null);
      load();
    } catch (e) {
      setActionError("Could not undo deletion");
      throw e;
    }
  }

  function rerun(item: SearchHistoryItem) {
    if (onRerunSearch) {
      onRerunSearch(item.query, item.filters);
      return;
    }
    const params = new URLSearchParams({ q: item.query });
    const category = item.filters?.category;
    if (typeof category === "string" && category) params.set("category", category);
    window.location.hash = `#/documents?${params.toString()}`;
  }

  function openChat(threadId: string) {
    if (onOpenChat) {
      onOpenChat(threadId);
      return;
    }
    window.location.hash = `#/chat?thread=${encodeURIComponent(threadId)}`;
  }

  const current = data ?? EMPTY_HISTORY;
  const needle = filter.trim().toLowerCase();
  const filteredSearches = current.searches.filter((s) =>
    !needle ? true : s.query.toLowerCase().includes(needle),
  );

  return (
    <section className="hist-panel" aria-label="History" data-mode={mode}>
      <header className="hist-header">
        <h2 className="hist-title">History</h2>
        {tab === "searches" && current.searches.length > 0 && (
          <button
            type="button"
            className="hist-link-btn danger"
            disabled={busy}
            onClick={() => setConfirmClear(true)}
          >
            Clear searches
          </button>
        )}
      </header>

      <div className="hist-tabs" role="tablist" aria-label="History sections">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className={`hist-tab${tab === t.key ? " active" : ""}`}
            onClick={() => selectTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>

      {mode === "advanced" && tab === "searches" && (
        <div className="hist-toolbar">
          <input
            type="search"
            className="hist-filter-input"
            aria-label="Filter searches"
            placeholder="Filter searches…"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </div>
      )}
      {mode !== "advanced" && tab === "searches" && filter.trim() && (
        <p className="hist-muted">
          <span>Filtered by “{filter.trim()}”</span>{" "}
          <button
            type="button"
            className="hist-link-btn"
            onClick={() => {
              setFilter("");
              window.history.replaceState(
                window.history.state,
                "",
                `${window.location.pathname}${window.location.search}#/history?tab=${tab}`,
              );
            }}
          >
            Clear filter
          </button>
        </p>
      )}

      {loading && <p className="hist-muted">Loading history…</p>}
      {!loading && loadError && (
        <div className="hist-error" role="alert">
          {loadError}{" "}
          <button type="button" className="hist-link-btn" onClick={load}>
            Retry
          </button>
        </div>
      )}
      {actionError && (
        <div className="hist-error" role="alert">
          {actionError}
        </div>
      )}

      {!loading && !loadError && tab === "searches" && (
        <>
          {filteredSearches.length === 0 ? (
            <p className="hist-empty">
              {current.searches.length === 0 ? "No searches recorded yet." : "No matching searches."}
            </p>
          ) : (
            <ul className="hist-list" aria-label="Searches list">
              {filteredSearches.map((s) => (
                <li key={s.id} className="hist-row" data-testid={`search-row-${s.id}`}>
                  <button
                    type="button"
                    className="hist-row-main"
                    onClick={() => rerun(s)}
                    title="Re-run this search"
                  >
                    <span className="hist-row-icon" aria-hidden="true">⌕</span>
                    <span className="hist-row-body">
                      <span className="hist-row-text">{s.query}</span>
                      <span className="hist-row-meta">
                        {s.result_count != null ? `${s.result_count} results · ` : ""}
                        {formatRelativeTime(s.created_at)}
                      </span>
                    </span>
                  </button>
                  {mode === "advanced" && (
                    <button
                      type="button"
                      className="hist-delete-btn"
                      aria-label={`Delete search ${s.query}`}
                      disabled={busy}
                      onClick={() => void handleDeleteOne(s.id)}
                    >
                      ×
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {!loading && !loadError && tab === "chats" && (
        <>
          {current.recent_threads.length === 0 ? (
            <p className="hist-empty">No recent chats.</p>
          ) : (
            <ul className="hist-list" aria-label="Chats list">
              {current.recent_threads.map((t) => (
                <li key={t.id} className="hist-row" data-testid={`chat-row-${t.id}`}>
                  <button type="button" className="hist-row-main" onClick={() => openChat(t.id)}>
                    <span className="hist-row-icon" aria-hidden="true">▢</span>
                    <span className="hist-row-body">
                      <span className="hist-row-text">{t.title || "Untitled chat"}</span>
                      <span className="hist-row-meta">
                        {t.message_count} message{t.message_count === 1 ? "" : "s"} ·{" "}
                        {formatRelativeTime(t.updated_at)}
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {!loading && !loadError && tab === "documents" && (
        <>
          {current.recent_documents.length === 0 ? (
            <p className="hist-empty">No recently viewed documents.</p>
          ) : (
            <ul className="hist-list" aria-label="Viewed documents list">
              {current.recent_documents.map((d) => (
                <li key={d.id} className="hist-row" data-testid={`doc-row-${d.id}`}>
                  <button
                    type="button"
                    className="hist-row-main"
                    onClick={() => onOpenDocument?.(d.document_id)}
                  >
                    <span className="hist-row-icon" aria-hidden="true">▤</span>
                    <span className="hist-row-body">
                      <span className="hist-row-text">{d.title}</span>
                      <span className="hist-row-meta">Viewed · {formatRelativeTime(d.occurred_at)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {confirmClear && (
        <div className="hist-confirm-overlay">
          <div
            className="hist-confirm-box"
            role="dialog"
            aria-modal="true"
            aria-label="Clear search history"
          >
            <p className="hist-subhead">Clear search history</p>
            <p className="hist-muted">
              Clear all your search history? Viewed documents and chats are not changed. You can
              undo right after clearing.
            </p>
            <div className="hist-confirm-actions">
              <button
                type="button"
                className="hist-link-btn"
                disabled={busy}
                onClick={() => setConfirmClear(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="hist-link-btn danger"
                disabled={busy}
                onClick={() => void handleClearAll()}
              >
                {busy ? "Clearing…" : "Clear all"}
              </button>
            </div>
          </div>
        </div>
      )}

      <ActionToast
        open={toast !== null}
        message={toast ?? ""}
        actionLabel={undoSnapshot ? "Undo" : null}
        onAction={undoSnapshot ? handleUndo : null}
        durationMs={4000}
        onClose={() => {
          setToast(null);
          setUndoSnapshot(null);
        }}
      />
    </section>
  );
}
