import { useCallback, useEffect, useState } from "react";

import { ActionToast } from "./ActionToast";
import "./history.css";
import {
  type UserHistoryResponse,
  clearAdminUserSearches,
  deleteAdminUserSearch,
  fetchAdminUserHistory,
  formatRelativeTime,
} from "./historyApi";

export interface UserHistoryPanelProps {
  userId: string;
  userLabel?: string;
}

/**
 * Admin per-user history detail (#1203): lazy-mounted ONLY for the selected user by AdminUsersPanel.
 * Renders search history (delete one / clear all with confirm), viewed-document activity, and
 * metadata-only summary counts. Never renders chat message bodies or memory text.
 */
export function UserHistoryPanel({ userId, userLabel }: UserHistoryPanelProps) {
  const [data, setData] = useState<UserHistoryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    fetchAdminUserHistory(userId, { limit: 50 })
      .then((res) => {
        setData(res);
        setLoading(false);
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : "Could not load user history");
        setLoading(false);
      });
  }, [userId]);

  useEffect(() => {
    setData(null);
    load();
  }, [load]);

  async function handleDeleteOne(searchId: string) {
    if (busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await deleteAdminUserSearch(userId, searchId);
      setData((prev) =>
        prev ? { ...prev, searches: prev.searches.filter((s) => s.id !== searchId) } : prev,
      );
      setToast("Search entry deleted");
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not delete search entry");
    } finally {
      setBusy(false);
    }
  }

  async function handleClearAll() {
    if (busy) return;
    setBusy(true);
    setActionError(null);
    try {
      const res = await clearAdminUserSearches(userId);
      setData((prev) => (prev ? { ...prev, searches: [] } : prev));
      setConfirmClear(false);
      setToast(`Cleared ${res.deleted} search entr${res.deleted === 1 ? "y" : "ies"}`);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not clear searches");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      className="hist-user-panel"
      aria-label={userLabel ? `History for ${userLabel}` : `History for ${userId}`}
      data-user-id={userId}
    >
      {loading && <p className="hist-muted">Loading user history…</p>}
      {error && (
        <div className="hist-error" role="alert">
          {error}{" "}
          <button type="button" className="hist-link-btn" onClick={load}>
            Retry
          </button>
        </div>
      )}

      {!loading && !error && data && (
        <>
          <div className="hist-section" aria-label="Summary counts">
            <div className="hist-section-head">
              <p className="hist-subhead">Summary counts</p>
              <button
                type="button"
                className="hist-link-btn"
                onClick={() => {
                  window.location.hash = `#/activity?actor=${encodeURIComponent(userId)}`;
                }}
              >
                View activity
              </button>
            </div>
            <div className="hist-chips">
              <span className="hist-chip">
                <strong data-testid="summary-searches">{data.searches.length}</strong>
                <span>searches</span>
              </span>
              <span className="hist-chip">
                <strong data-testid="summary-chats">{data.recent_threads.length}</strong>
                <span>chats</span>
              </span>
              <span className="hist-chip">
                <strong data-testid="summary-docs">{data.recent_documents.length}</strong>
                <span>viewed docs</span>
              </span>
            </div>
            <p className="hist-muted" style={{ margin: "6px 0 0", fontSize: "11px" }}>
              Metadata counts only — chat bodies and memories stay private to the user.
            </p>
          </div>

          <div className="hist-section" aria-label="Search history">
            <div className="hist-section-head">
              <p className="hist-subhead">Search history</p>
              {data.searches.length > 0 && (
                <button
                  type="button"
                  className="hist-link-btn danger"
                  disabled={busy}
                  onClick={() => setConfirmClear(true)}
                >
                  Clear searches
                </button>
              )}
            </div>
            {actionError && (
              <p className="hist-error" role="alert">
                {actionError}
              </p>
            )}
            {data.searches.length === 0 ? (
              <p className="hist-empty">No searches recorded for this user.</p>
            ) : (
              <ul className="hist-list" aria-label={`Search history of ${userLabel ?? userId}`}>
                {data.searches.map((s) => (
                  <li key={s.id} className="hist-row" data-testid={`user-search-${s.id}`}>
                    <div className="hist-row-main hist-row-static">
                      <span className="hist-row-body">
                        <span className="hist-row-text">{s.query}</span>
                        <span className="hist-row-meta">
                          {s.result_count != null ? `${s.result_count} results · ` : ""}
                          {formatRelativeTime(s.created_at)}
                        </span>
                      </span>
                    </div>
                    <button
                      type="button"
                      className="hist-delete-btn"
                      aria-label={`Delete search ${s.query}`}
                      disabled={busy}
                      onClick={() => void handleDeleteOne(s.id)}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="hist-section" aria-label="Activity / recent documents">
            <p className="hist-subhead">Activity / recent documents</p>
            {data.recent_documents.length === 0 ? (
              <p className="hist-empty">No recent document views.</p>
            ) : (
              <ul className="hist-list" aria-label="Recent documents">
                {data.recent_documents.map((d) => (
                  <li key={d.id} className="hist-row" data-testid={`user-doc-${d.id}`}>
                    <div className="hist-row-main hist-row-static">
                      <span className="hist-row-body">
                        <span className="hist-row-text">{d.title}</span>
                        <span className="hist-row-meta">
                          Viewed · {formatRelativeTime(d.occurred_at)}
                        </span>
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}

      {confirmClear && (
        <div className="hist-confirm-overlay">
          <div
            className="hist-confirm-box"
            role="dialog"
            aria-modal="true"
            aria-label="Clear user search history"
          >
            <p className="hist-subhead">Clear user searches</p>
            <p className="hist-muted">
              Clear search history for {userLabel ?? "this user"}? The action is recorded in the
              audit log with counts only.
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
        durationMs={4000}
        onClose={() => setToast(null)}
      />
    </section>
  );
}
