import { useState } from "react";
import type { ChatThread } from "./api";

type DateGroup = "Today" | "Yesterday" | "Last 7 days" | "Earlier";
const GROUP_ORDER: DateGroup[] = ["Today", "Yesterday", "Last 7 days", "Earlier"];

function dayGroup(ts: number): DateGroup {
  const now = new Date();
  now.setHours(0, 0, 0, 0);
  const t0 = now.getTime();
  if (ts >= t0) return "Today";
  if (ts >= t0 - 86400e3) return "Yesterday";
  if (ts >= t0 - 7 * 86400e3) return "Last 7 days";
  return "Earlier";
}

function fmtTimeLabel(ts: number): string {
  if (Number.isNaN(ts)) return "";
  const d = new Date(ts);
  const now = new Date();
  now.setHours(0, 0, 0, 0);
  const t0 = now.getTime();
  if (ts >= t0) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString([], { day: "2-digit", month: "2-digit" });
}

/** L2 full-mode phone conversations list (#1118): date groups, title + question preview + meta, inline Rename/Delete. */
export function PhoneConversationsFull({
  threads,
  activeId,
  streamingIds,
  unreadIds,
  onResume,
  onDelete,
  onRename,
  onNew,
  onClose,
}: {
  threads: ChatThread[];
  activeId: string | null;
  streamingIds: Set<string>;
  unreadIds: Set<string>;
  onResume: (id: string) => void;
  onDelete: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onNew: () => void;
  onClose: () => void;
}) {
  const [search, setSearch] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameVal, setRenameVal] = useState("");

  const q = search.trim().toLowerCase();
  const sorted = [...threads].sort(
    (a, b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0),
  );
  const filtered = q
    ? sorted.filter((t) => {
        const title = (t.title || "Untitled conversation").toLowerCase();
        return title.includes(q) || (t.preview ?? "").toLowerCase().includes(q);
      })
    : sorted;

  function startRename(t: ChatThread) {
    setRenamingId(t.id);
    setRenameVal(t.title || "");
  }

  return (
    <div className="pcf-overlay" role="dialog" aria-modal="true" aria-label="Conversations full view">
      <div className="pcf-head">
        <button type="button" className="pcf-back" aria-label="Back to chat" onClick={onClose}>
          ‹
        </button>
        <h2 className="pcf-title">
          Conversations<span className="pcf-count">{threads.length}</span>
        </h2>
        <button
          type="button"
          className="pcf-new"
          onClick={() => {
            onNew();
            onClose();
          }}
        >
          + New
        </button>
      </div>
      <div className="pcf-search-row">
        <input
          type="search"
          className="pcf-search"
          aria-label="Search conversations"
          placeholder="Search title or question text…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="pcf-body">
        {GROUP_ORDER.map((g) => {
          const items = filtered.filter((t) => dayGroup(Date.parse(t.updated_at)) === g);
          if (items.length === 0) return null;
          return (
            <div key={g} className="pcf-group-block">
              <div className="pcf-group">{g}</div>
              <ul className="pcf-list">
                {items.map((t) => {
                  const isRunning = streamingIds.has(t.id);
                  const isUnread = unreadIds.has(t.id) && t.id !== activeId;
                  const title = t.title || "Untitled conversation";
                  const ts = Date.parse(t.updated_at);
                  return (
                    <li key={t.id} className="pcf-item" data-thread-id={t.id}>
                      {renamingId === t.id ? (
                        <form
                          className="pcf-rename-form"
                          onSubmit={(e) => {
                            e.preventDefault();
                            if (renameVal.trim()) onRename(t.id, renameVal.trim());
                            setRenamingId(null);
                          }}
                        >
                          <input
                            className="pcf-rename-in"
                            aria-label="Rename conversation"
                            value={renameVal}
                            onChange={(e) => setRenameVal(e.target.value)}
                            autoFocus
                          />
                          <button type="submit" className="link-button">Save</button>
                          <button
                            type="button"
                            className="link-button"
                            onClick={() => setRenamingId(null)}
                          >
                            Cancel
                          </button>
                        </form>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="pcf-main"
                            onClick={() => {
                              onResume(t.id);
                              onClose();
                            }}
                          >
                            <div className="pcf-t1">
                              <span className="pcf-name">{title}</span>
                              <span className="pcf-time">{fmtTimeLabel(ts)}</span>
                            </div>
                            {t.preview && <div className="pcf-q">{t.preview}</div>}
                            <div className="pcf-meta">
                              <span>{t.message_count} messages</span>
                              {isRunning && (
                                <>
                                  <span>·</span>
                                  <span className="pcf-dot run" aria-hidden="true" />
                                  <span>Running…</span>
                                </>
                              )}
                              {!isRunning && isUnread && (
                                <>
                                  <span>·</span>
                                  <span className="pcf-dot unread" aria-hidden="true" />
                                  <span>New answer</span>
                                </>
                              )}
                            </div>
                          </button>
                          <div className="pcf-actions">
                            <button
                              type="button"
                              className="link-button"
                              aria-label={`Rename ${title}`}
                              onClick={() => startRename(t)}
                            >
                              Rename
                            </button>
                            <button
                              type="button"
                              className="link-button danger"
                              aria-label={`Delete ${title}`}
                              onClick={() => onDelete(t.id)}
                            >
                              Delete
                            </button>
                          </div>
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })}
        {threads.length === 0 && (
          <p className="muted pcf-empty">No saved conversations yet.</p>
        )}
        {threads.length > 0 && filtered.length === 0 && (
          <p className="muted pcf-empty">No matching conversations</p>
        )}
      </div>
    </div>
  );
}
