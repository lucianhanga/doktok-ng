import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  fetchDocumentActivity,
  type DocumentActivityCategory,
  type DocumentActivityItem,
} from "./api";

type CategoryKey = DocumentActivityCategory;
type ItemCategory = DocumentActivityItem["category"];

const CATEGORY_META: Record<ItemCategory, { label: string; color: string }> = {
  processing: { label: "Processing", color: "var(--accent)" },
  access: { label: "Access", color: "var(--success)" },
  edits: { label: "Edits", color: "var(--dv-orange)" },
  chat: { label: "Chat · AI", color: "var(--dv-purple)" },
};

const FILTER_CHIPS: { key: CategoryKey; label: string }[] = [
  { key: "all", label: "All" },
  { key: "processing", label: "Processing" },
  { key: "access", label: "Access" },
  { key: "edits", label: "Edits" },
  { key: "chat", label: "Chat · AI" },
];

const DETAIL_EXCLUDE = new Set([
  "snippet",
  "thread_title",
  "agent_mode",
  "page_start",
  "changes",
  "summary",
]);

function catColor(cat: string): string {
  return CATEGORY_META[cat as ItemCategory]?.color ?? "var(--muted)";
}

function catLabel(cat: string): string {
  return CATEGORY_META[cat as ItemCategory]?.label ?? cat;
}

function humanizeEventType(eventType: string): string {
  const text = eventType.replace(/[._]+/g, " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "Activity";
}

function formatChangeValue(v: unknown): string {
  if (v == null || v === "") return "—";
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

export function metadataChangesText(changes: unknown): string {
  if (!changes || typeof changes !== "object" || Array.isArray(changes)) return "";
  const parts: string[] = [];
  for (const [field, raw] of Object.entries(changes as Record<string, unknown>)) {
    if (raw && typeof raw === "object" && !Array.isArray(raw) && ("old" in raw || "new" in raw)) {
      const entry = raw as { old?: unknown; new?: unknown };
      parts.push(`${field}: ${formatChangeValue(entry.old)} → ${formatChangeValue(entry.new)}`);
    } else {
      parts.push(`${field}: ${formatChangeValue(raw)}`);
    }
  }
  return parts.join(" · ");
}

function eventLabel(item: DocumentActivityItem): string {
  switch (item.event_type) {
    case "document.viewed":
      return "Viewed document";
    case "document.downloaded":
    case "file.downloaded":
      return "Downloaded";
    case "document.opened":
      return "Opened in new tab";
    case "document.renamed":
      return "Title renamed";
    case "document.metadata_updated":
      return "Metadata updated";
    case "document.rotated":
      return "Rotated";
    case "document.reingested":
      return "Re-ingested";
    case "document.note_added":
      return "Note added";
    case "document.note_deleted":
      return "Note deleted";
    case "document.tagged":
      return "Tag added";
    case "document.untagged":
      return "Tag removed";
    case "document.uploaded":
      return "Uploaded";
    case "document.received":
      return "Received";
    case "document.activated":
      return "Activated";
    case "document.quarantined":
      return "Quarantined";
    case "document.failed":
      return "Ingestion failed";
    case "document.duplicate":
      return "Marked as duplicate";
    case "feature.failed":
      return "Feature failed";
    case "feature.retried":
      return "Feature retried";
    case "feature.completed":
      return item.summary?.trim() || "Feature completed";
    case "chat.citation":
      return `Used in chat · ${item.agent_mode ?? "chat"}`;
    default:
      return humanizeEventType(item.event_type);
  }
}

function eventSub(item: DocumentActivityItem): string {
  if (item.event_type === "document.metadata_updated") {
    return metadataChangesText(item.details?.changes) || item.summary || "";
  }
  if (item.event_type === "chat.citation") {
    return item.thread_title || item.summary || "";
  }
  if (item.event_type === "document.tagged" || item.event_type === "document.untagged") {
    const tag = item.details?.tag_name ?? item.details?.tag;
    if (typeof tag === "string" && tag) return tag;
  }
  const summary = item.summary?.trim() ?? "";
  const label = eventLabel(item);
  if (!summary || summary === label || summary === item.event_type) return "";
  return summary;
}

function localDayKey(d: Date): string {
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

function dayInfo(ts: string, now: Date): { key: string; label: string; sortTs: number } {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return { key: "unknown", label: "Other", sortTs: 0 };
  const todayKey = localDayKey(now);
  const yesterdayKey = localDayKey(
    new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1),
  );
  const key = localDayKey(d);
  if (key === todayKey) return { key, label: "Today", sortTs: d.getTime() };
  if (key === yesterdayKey) return { key, label: "Yesterday", sortTs: d.getTime() };
  const sameYear = d.getFullYear() === now.getFullYear();
  return {
    key,
    label: d.toLocaleDateString(undefined, {
      day: "numeric",
      month: "short",
      ...(sameYear ? {} : { year: "numeric" }),
    }),
    sortTs: d.getTime(),
  };
}

function relativeTime(ts: string, nowMs: number): string {
  const ms = new Date(ts).getTime();
  if (Number.isNaN(ms)) return ts;
  const diff = Math.max(0, nowMs - ms);
  const mins = Math.floor(diff / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const d = new Date(ms);
  const n = new Date(nowMs);
  if (localDayKey(d) === localDayKey(n)) return `${Math.floor(mins / 60)}h ago`;
  const yesterdayKey = localDayKey(new Date(n.getFullYear(), n.getMonth(), n.getDate() - 1));
  if (localDayKey(d) === yesterdayKey) return "Yesterday";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function formatScalar(v: unknown): string | null {
  if (v == null) return null;
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") return String(v);
  if (Array.isArray(v) && v.every((x) => x == null || typeof x !== "object")) {
    return v.map((x) => formatScalar(x) ?? "").filter(Boolean).join(", ");
  }
  return null;
}

function scalarDetails(details: Record<string, unknown> | undefined): [string, string][] {
  if (!details || typeof details !== "object") return [];
  const out: [string, string][] = [];
  for (const [k, v] of Object.entries(details)) {
    if (DETAIL_EXCLUDE.has(k)) continue;
    const s = formatScalar(v);
    if (s !== null && s !== "") out.push([k.replace(/_/g, " "), s]);
  }
  return out;
}

function dotColorFor(item: DocumentActivityItem): string {
  if (item.severity === "error") return "var(--danger)";
  if (item.severity === "warning") return "var(--warning)";
  return catColor(item.category);
}

export function DocumentActivityTimeline({
  documentId,
  mode,
  variant,
  active = true,
  refreshNonce = 0,
}: {
  documentId: string;
  mode: "simple" | "advanced";
  variant: "spine" | "dayGroups";
  active?: boolean;
  refreshNonce?: number;
}) {
  const pageSize = mode === "simple" ? 20 : 50;
  const [category, setCategory] = useState<CategoryKey>("all");
  const [search, setSearch] = useState("");
  const [items, setItems] = useState<DocumentActivityItem[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState<DocumentActivityPageCounts>({
    all: 0,
    processing: 0,
    access: 0,
    edits: 0,
    chat: 0,
  });
  const [state, setState] = useState<"loading" | "ok" | "error">("loading");
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [dayOpen, setDayOpen] = useState<Record<string, boolean>>({});
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const loadMoreCtrlRef = useRef<AbortController | null>(null);
  const loadMoreInFlightRef = useRef(false);
  const prevActiveRef = useRef(active);
  const lastLoadKeyRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadMoreCtrlRef.current?.abort();
      loadMoreCtrlRef.current = null;
      loadMoreInFlightRef.current = false;
    };
  }, []);

  const loadKey = `${documentId}|${category}|${pageSize}|${reloadNonce}|${refreshNonce}`;

  useEffect(() => {
    const becameActive = active && !prevActiveRef.current;
    prevActiveRef.current = active;
    if (!becameActive && lastLoadKeyRef.current === loadKey) return;
    lastLoadKeyRef.current = loadKey;

    const gen = ++genRef.current;
    loadMoreCtrlRef.current?.abort();
    loadMoreCtrlRef.current = null;
    loadMoreInFlightRef.current = false;
    setLoadingMore(false);

    const c = new AbortController();
    setState("loading");
    setError(null);
    setItems([]);
    fetchDocumentActivity(
      documentId,
      { category, limit: pageSize, offset: 0 },
      c.signal,
    )
      .then((page) => {
        if (c.signal.aborted || genRef.current !== gen || !mountedRef.current) return;
        setItems(Array.isArray(page.items) ? page.items : []);
        setTotal(page.total ?? 0);
        if (page.counts) setCounts(page.counts);
        setState("ok");
      })
      .catch((err: unknown) => {
        if (c.signal.aborted || genRef.current !== gen || !mountedRef.current) return;
        setError(err instanceof Error ? err.message : "unknown error");
        setState("error");
      });
    return () => {
      c.abort();
      loadMoreCtrlRef.current?.abort();
      loadMoreCtrlRef.current = null;
      loadMoreInFlightRef.current = false;
    };
  }, [loadKey, active]);

  const selectCategory = useCallback((next: CategoryKey) => {
    setCategory(next);
    setExpanded({});
  }, []);

  function loadMore() {
    if (loadMoreInFlightRef.current) return;
    const gen = ++genRef.current;
    const ctrl = new AbortController();
    loadMoreCtrlRef.current = ctrl;
    loadMoreInFlightRef.current = true;
    setLoadingMore(true);
    fetchDocumentActivity(
      documentId,
      { category, limit: pageSize, offset: items.length },
      ctrl.signal,
    )
      .then((page) => {
        if (ctrl.signal.aborted || genRef.current !== gen || !mountedRef.current) return;
        const incoming = (page.items ?? []).filter(
          (i) => category === "all" || i.category === category,
        );
        setItems((prev) => {
          const seen = new Set(prev.map((i) => i.id));
          return [...prev, ...incoming.filter((i) => !seen.has(i.id))];
        });
        setTotal(page.total ?? 0);
        if (page.counts) setCounts(page.counts);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted || genRef.current !== gen || !mountedRef.current) return;
        setError(err instanceof Error ? err.message : "unknown error");
      })
      .finally(() => {
        if (loadMoreCtrlRef.current === ctrl) {
          loadMoreCtrlRef.current = null;
          loadMoreInFlightRef.current = false;
          if (mountedRef.current) setLoadingMore(false);
        }
      });
  }

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const sorted = [...items].sort(
      (a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime(),
    );
    if (!q) return sorted;
    return sorted.filter((item) => {
      const snippet = typeof item.details?.snippet === "string" ? item.details.snippet : "";
      const hay = [
        item.summary,
        eventLabel(item),
        eventSub(item),
        item.actor,
        item.event_type,
        item.thread_title ?? "",
        snippet,
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [items, search]);

  const now = useMemo(() => new Date(), [items.length, state]);
  const groups = useMemo(() => {
    const map = new Map<string, { key: string; label: string; items: DocumentActivityItem[] }>();
    for (const item of filtered) {
      const info = dayInfo(item.timestamp, now);
      const existing = map.get(info.key);
      if (existing) existing.items.push(item);
      else map.set(info.key, { key: info.key, label: info.label, items: [item] });
    }
    return [...map.values()];
  }, [filtered, now]);

  function renderRow(item: DocumentActivityItem, showDot: boolean) {
    const open = !!expanded[item.id];
    const exact = new Date(item.timestamp).toLocaleString();
    const label = eventLabel(item);
    const sub = eventSub(item);
    const snippet = typeof item.details?.snippet === "string" ? item.details.snippet : "";
    const changesText = metadataChangesText(item.details?.changes);
    const extraFields = scalarDetails(item.details);
    const sevCls =
      item.severity === "error"
        ? " dv-act-item--error"
        : item.severity === "warning"
          ? " dv-act-item--warning"
          : "";
    return (
      <div key={item.id} className={`dv-act-item${sevCls}`} data-category={item.category} data-severity={item.severity}>
        <button
          type="button"
          className="dv-act-row"
          aria-expanded={open}
          title={`${exact} · ${item.actor}`}
          onClick={() => setExpanded((cur) => ({ ...cur, [item.id]: !cur[item.id] }))}
        >
          {showDot && (
            <span
              className="dv-act-row-dot"
              style={{ backgroundColor: dotColorFor(item) }}
              aria-hidden="true"
            />
          )}
          <span className="dv-act-main">
            <span className="dv-act-kind">{label}</span>
            {sub && <span className="dv-act-sub muted"> — {sub}</span>}
            <span className="dv-act-actor muted"> · {item.actor}</span>
          </span>
          <time className="dv-act-time muted" dateTime={item.timestamp} title={exact}>
            {relativeTime(item.timestamp, now.getTime())}
          </time>
          <span className="dv-act-chev muted" aria-hidden="true">
            {open ? "▾" : "›"}
          </span>
        </button>
        {open && (
          <div className="dv-act-detail">
            <dl className="dv-act-kv">
              <div>
                <dt>Time</dt>
                <dd>{exact}</dd>
              </div>
              <div>
                <dt>Actor</dt>
                <dd>
                  {item.actor}
                  {item.actor_kind ? ` · ${item.actor_kind}` : ""}
                </dd>
              </div>
              <div>
                <dt>Severity</dt>
                <dd className={`dv-sev-${item.severity}`}>{item.severity || "info"}</dd>
              </div>
              {item.phase && (
                <div>
                  <dt>Phase</dt>
                  <dd>{item.phase}</dd>
                </div>
              )}
              <div>
                <dt>Category</dt>
                <dd>{catLabel(item.category)}</dd>
              </div>
              {item.event_type === "chat.citation" && (
                <>
                  {item.thread_title && (
                    <div>
                      <dt>Thread</dt>
                      <dd>{item.thread_title}</dd>
                    </div>
                  )}
                  <div>
                    <dt>Mode</dt>
                    <dd>
                      <span className="dv-mode-chip">{item.agent_mode ?? "chat"}</span>
                    </dd>
                  </div>
                  {item.page_start != null && (
                    <div>
                      <dt>Page</dt>
                      <dd>p. {item.page_start}</dd>
                    </div>
                  )}
                </>
              )}
              {item.event_type !== "chat.citation" && item.agent_mode && (
                <div>
                  <dt>Mode</dt>
                  <dd>{item.agent_mode}</dd>
                </div>
              )}
              {item.event_type === "document.metadata_updated" && changesText && (
                <div>
                  <dt>Changes</dt>
                  <dd>{changesText}</dd>
                </div>
              )}
              {extraFields.map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
            {snippet && <blockquote className="dv-act-snippet">{snippet}</blockquote>}
            {item.thread_id && (
              <div className="dv-act-detail-actions">
                <a
                  className="dv-btn dv-btn-sm"
                  href={`#/chat?thread=${encodeURIComponent(item.thread_id)}`}
                >
                  Open chat ↗
                </a>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="dv-activity" data-variant={variant}>
      <div className="dv-act-filters" role="group" aria-label="Activity filters">
        {FILTER_CHIPS.map((chip) => {
          const on = category === chip.key;
          return (
            <button
              key={chip.key}
              type="button"
              className={`dv-act-chip${on ? " on" : ""}`}
              aria-pressed={on}
              onClick={() => selectCategory(chip.key)}
            >
              {chip.key !== "all" && (
                <span
                  className="dv-act-cat-dot"
                  style={{ backgroundColor: catColor(chip.key) }}
                  aria-hidden="true"
                />
              )}
              {chip.label} ({counts[chip.key] ?? 0})
            </button>
          );
        })}
        <input
          type="search"
          className="dv-act-search"
          aria-label="Filter activity text"
          placeholder="Filter…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {state === "loading" && (
        <p role="status" className="muted dv-act-status">
          Loading activity…
        </p>
      )}
      {state === "error" && (
        <div role="alert" className="dv-act-error">
          <span>Could not load activity: {error}</span>
          <button
            type="button"
            className="dv-btn dv-btn-sm"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            Retry
          </button>
        </div>
      )}
      {state === "ok" && filtered.length === 0 && (
        <div className="dv-act-empty muted">
          <p>No activity for this filter</p>
          {search.trim() && (
            <button type="button" className="dv-btn dv-btn-sm" onClick={() => setSearch("")}>
              Clear text filter
            </button>
          )}
        </div>
      )}

      {state === "ok" &&
        (variant === "spine" ? (
          <div className="dv-spine">
            {groups.map((g) => (
              <section key={g.key} className="dv-spine-group" aria-label={g.label}>
                <h4 className="dv-spine-day">{g.label}</h4>
                <div className="dv-spine-list">
                  {g.items.map((item) => (
                    <div key={item.id} className="dv-spine-item">
                      <span
                        className="dv-spine-dot"
                        style={{ backgroundColor: dotColorFor(item) }}
                        title={catLabel(item.category)}
                        aria-hidden="true"
                      />
                      {renderRow(item, false)}
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </div>
        ) : (
          <div className="dv-day-groups">
            {groups.map((g) => {
              const isOpen = g.key in dayOpen ? dayOpen[g.key] : g.label === "Today";
              return (
                <div key={g.key} className="dv-act-day">
                  <button
                    type="button"
                    className="dv-act-day-head"
                    aria-expanded={isOpen}
                    onClick={() =>
                      setDayOpen((cur) => ({ ...cur, [g.key]: !(g.key in cur ? cur[g.key] : g.label === "Today") }))
                    }
                  >
                    <span>
                      {g.label} <span className="muted dv-act-day-cnt">({g.items.length})</span>
                    </span>
                    <span className="dv-act-chev muted" aria-hidden="true">
                      {isOpen ? "▾" : "›"}
                    </span>
                  </button>
                  {isOpen && (
                    <div className="dv-act-day-body">
                      {g.items.map((item) => renderRow(item, true))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ))}

      {state === "ok" && items.length < total && (
        <div className="dv-act-more">
          <button
            type="button"
            className="dv-btn"
            disabled={loadingMore}
            onClick={loadMore}
          >
            {loadingMore ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
      {error && state === "ok" && (
        <p role="alert" className="status-error dv-act-inline-err">
          {error}
        </p>
      )}
    </div>
  );
}

type DocumentActivityPageCounts = {
  all: number;
  processing: number;
  access: number;
  edits: number;
  chat: number;
};
