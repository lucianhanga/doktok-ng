import { type ColumnDef } from "@tanstack/react-table";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  fetchActivity,
  fetchAdminUsers,
  type ActivitySeverity,
  type AdminUser,
  type AuditEvent,
} from "./api";
import { DataTable } from "./DataTable";
import { useInterval } from "./hooks";
import { loadJSON, removeKey, saveJSON } from "./persist";
import { currentUser } from "./session";
import { useCallerInfo } from "./useCallerInfo";

const PAGE_SIZE = 100;
const MAX_PAGE_SIZE = 500;
const FILTERS_KEY = "doktok.activity.filters";
const TABLE_KEY = "doktok.activity.table";

interface PersistedFilters {
  search?: string;
  severity?: "all" | ActivitySeverity;
  phase?: string;
}

type State =
  | { kind: "loading" }
  | { kind: "ok"; events: AuditEvent[] }
  | { kind: "error"; message: string };

const SEVERITY_META: Record<ActivitySeverity, { icon: string; label: string }> = {
  info: { icon: "ℹ", label: "Info" },
  warning: { icon: "⚠", label: "Warning" },
  error: { icon: "✖", label: "Error" },
};

function when(ts: string): string {
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? ts : d.toLocaleString();
}

function severityOf(e: AuditEvent): ActivitySeverity {
  return e.severity ?? "info";
}

function describe(e: AuditEvent): string {
  if (e.description) return e.description;
  const m = e.metadata ?? {};
  if (typeof m.summary === "string") return m.summary;
  if (typeof m.error_code === "string") return `error: ${m.error_code}`;
  if (typeof m.error === "string") return String(m.error);
  return e.event_type;
}

function docLabel(e: AuditEvent): string {
  return e.doc_title || e.doc_filename || (e.document_id ? e.document_id.slice(0, 8) : "-");
}

function actorFromHash(hash = window.location.hash): string {
  return new URLSearchParams(hash.split("?")[1] ?? "").get("actor") ?? "";
}

function ActivityDetail({ event }: { event: AuditEvent }) {
  const meta = event.metadata ?? {};
  const hasMeta = Object.keys(meta).length > 0;
  return (
    <div className="activity-detail">
      <dl className="activity-detail-grid">
        <dt>Description</dt>
        <dd>{describe(event)}</dd>
        <dt>Event</dt>
        <dd>
          <code>{event.event_type}</code>
        </dd>
        <dt>Phase</dt>
        <dd>{event.phase || "-"}</dd>
        <dt>Actor</dt>
        <dd>
          {event.actor}
          {event.actor_kind ? ` (${event.actor_kind})` : ""}
        </dd>
        {event.record_kind && (
          <>
            <dt>Record</dt>
            <dd>
              {event.record_kind}
              {event.record_id ? `: ${event.record_id}` : ""}
            </dd>
          </>
        )}
        {event.document_id && (
          <>
            <dt>Document ID</dt>
            <dd>
              <code>{event.document_id}</code>
            </dd>
          </>
        )}
        {event.job_id && (
          <>
            <dt>Job ID</dt>
            <dd>
              <code>{event.job_id}</code>
            </dd>
          </>
        )}
      </dl>
      {hasMeta && (
        <details className="activity-raw">
          <summary>Raw detail</summary>
          <pre>{JSON.stringify(meta, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}

export function ActivityPanel({
  onOpenDocument,
  focusId,
}: {
  onOpenDocument?: (id: string) => void;
  focusId?: string | null;
}) {
  const initialFilters = useMemo(() => loadJSON<PersistedFilters>(FILTERS_KEY, {}), []);
  const [state, setState] = useState<State>({ kind: "loading" });
  const [search, setSearch] = useState(initialFilters.search ?? "");
  const [severity, setSeverity] = useState<"all" | ActivitySeverity>(
    initialFilters.severity ?? "all",
  );
  const [phase, setPhase] = useState<string>(initialFilters.phase ?? "all");
  const [actor, setActor] = useState<string>(() => actorFromHash());
  const [users, setUsers] = useState<AdminUser[]>([]);
  const sessionUser = currentUser();
  const callerInfo = useCallerInfo(sessionUser === null);
  const isAdmin = (sessionUser?.role ?? callerInfo?.role) === "admin";
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [resetNonce, setResetNonce] = useState(0);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [moreError, setMoreError] = useState<string | null>(null);

  // Remember filters across tab switches / reloads.
  useEffect(() => {
    saveJSON(FILTERS_KEY, { search, severity, phase });
  }, [search, severity, phase]);

  const reset = useCallback(() => {
    setSearch("");
    setSeverity("all");
    setPhase("all");
    setActor("");
    window.history.replaceState(null, "", "#/activity");
    removeKey(FILTERS_KEY);
    setResetNonce((n) => n + 1); // resets the table layout (sorting/sizing/visibility)
  }, []);
  const changeActor = useCallback((next: string) => {
    setActor(next);
    window.history.replaceState(
      null,
      "",
      next ? `#/activity?actor=${encodeURIComponent(next)}` : "#/activity",
    );
  }, []);
  // How many rows are currently loaded; the live refresh re-fetches exactly this window so paging
  // position is preserved while new events still appear at the top.
  const loadedCount = useRef(PAGE_SIZE);
  const eventsRef = useRef<AuditEvent[]>([]);
  const loadedOnceRef = useRef(false);
  const inFlightRef = useRef(false);
  const refreshAbortRef = useRef<AbortController | null>(null);
  const actorRef = useRef(actor);
  actorRef.current = actor;
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      refreshAbortRef.current?.abort();
    };
  }, []);

  // Tenant user list is fetched ONLY for admins (non-admins get 403 from /admin/users).
  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    fetchAdminUsers()
      .then((list) => {
        if (!cancelled && Array.isArray(list)) setUsers(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [isAdmin]);

  // Follow deep-link changes to #/activity?actor=<id> while the panel stays mounted.
  useEffect(() => {
    const onHashChange = () => setActor(actorFromHash());
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // Changing actor resets the loaded page window back to offset 0 (page 1).
  useEffect(() => {
    loadedCount.current = PAGE_SIZE;
    eventsRef.current = [];
    loadedOnceRef.current = false;
    setHasMore(false);
  }, [actor]);

  const refresh = useCallback(() => {
    refreshAbortRef.current?.abort();
    const ctrl = new AbortController();
    refreshAbortRef.current = ctrl;
    const count = Math.max(PAGE_SIZE, loadedCount.current);
    const requests: Promise<AuditEvent[]>[] = [];
    for (let offset = 0; offset < count; offset += MAX_PAGE_SIZE) {
      requests.push(
        fetchActivity({
          limit: Math.min(MAX_PAGE_SIZE, count - offset),
          offset,
          actor: actor || undefined,
          signal: ctrl.signal,
        }),
      );
    }
    Promise.all(requests)
      .then((pages) => {
        if (!mountedRef.current || ctrl.signal.aborted || actorRef.current !== actor) return;
        const seen = new Set<string>();
        const merged: AuditEvent[] = [];
        for (const page of pages) {
          for (const e of page) {
            if (!seen.has(e.id)) {
              seen.add(e.id);
              merged.push(e);
            }
          }
        }
        loadedCount.current = Math.max(PAGE_SIZE, merged.length);
        eventsRef.current = merged;
        loadedOnceRef.current = true;
        setHasMore(merged.length >= count);
        setRefreshError(null);
        setState({ kind: "ok", events: merged });
      })
      .catch((err: unknown) => {
        if (!mountedRef.current || ctrl.signal.aborted || actorRef.current !== actor) return;
        const message = err instanceof Error ? err.message : "unknown error";
        if (loadedOnceRef.current) {
          setRefreshError(message);
        } else {
          setState({ kind: "error", message });
        }
      });
  }, [actor]);

  const loadMore = useCallback(() => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setLoadingMore(true);
    setMoreError(null);
    fetchActivity({
      limit: PAGE_SIZE,
      offset: eventsRef.current.length,
      actor: actor || undefined,
    })
      .then((next) => {
        if (!mountedRef.current || actorRef.current !== actor) return;
        const existing = eventsRef.current;
        const seen = new Set(existing.map((e) => e.id));
        const merged = [...existing, ...next.filter((e) => !seen.has(e.id))];
        loadedCount.current = merged.length;
        eventsRef.current = merged;
        loadedOnceRef.current = true;
        setState({ kind: "ok", events: merged });
        setHasMore(next.length === PAGE_SIZE);
      })
      .catch((err: unknown) => {
        if (!mountedRef.current || actorRef.current !== actor) return;
        setMoreError(err instanceof Error ? err.message : "unknown error");
      })
      .finally(() => {
        inFlightRef.current = false;
        if (mountedRef.current) setLoadingMore(false);
      });
  }, [actor]);

  useEffect(refresh, [refresh]);
  useInterval(refresh, 5000);

  const events = state.kind === "ok" ? state.events : [];

  const phases = useMemo(() => {
    const set = new Set<string>();
    for (const e of events) if (e.phase) set.add(e.phase);
    return Array.from(set).sort();
  }, [events]);

  const filtered = useMemo(
    () =>
      events.filter(
        (e) =>
          (severity === "all" || severityOf(e) === severity) &&
          (phase === "all" || e.phase === phase),
      ),
    [events, severity, phase],
  );

  const columns = useMemo<ColumnDef<AuditEvent, unknown>[]>(
    () => [
      {
        id: "severity",
        header: "Severity",
        size: 120,
        minSize: 80,
        accessorFn: (e) => severityOf(e),
        cell: ({ getValue }) => {
          const sev = getValue<ActivitySeverity>();
          const meta = SEVERITY_META[sev];
          return (
            <span className={`severity severity-${sev}`} title={meta.label}>
              <span aria-hidden="true">{meta.icon}</span> {meta.label}
            </span>
          );
        },
      },
      {
        id: "time",
        header: "When",
        size: 185,
        minSize: 120,
        accessorFn: (e) => e.timestamp,
        cell: ({ getValue }) => when(getValue<string>()),
        sortingFn: "alphanumeric",
      },
      {
        id: "document",
        header: "Document",
        size: 220,
        minSize: 100,
        accessorFn: (e) => docLabel(e),
        cell: ({ row }) => {
          const e = row.original;
          const label = docLabel(e);
          if (e.document_id && onOpenDocument) {
            return (
              <button
                type="button"
                className="linklike"
                onClick={() => onOpenDocument(e.document_id as string)}
                title="Open document card"
              >
                {label}
              </button>
            );
          }
          return <span title={e.document_id ? "Document removed" : undefined}>{label}</span>;
        },
      },
      {
        id: "phase",
        header: "Phase",
        size: 110,
        minSize: 70,
        accessorFn: (e) => e.phase ?? "",
        cell: ({ getValue }) => getValue<string>() || "-",
      },
      {
        id: "event",
        header: "Event",
        size: 175,
        minSize: 100,
        accessorFn: (e) => e.event_type,
        cell: ({ getValue }) => <span className="badge">{getValue<string>()}</span>,
      },
      {
        id: "description",
        header: "Description",
        size: 400,
        minSize: 120,
        accessorFn: (e) => describe(e),
        cell: ({ getValue }) => getValue<string>(),
      },
    ],
    [onOpenDocument],
  );

  return (
    <section aria-label="Activity" className="panel">
      <div className="result-head">
        <h2>Activity</h2>
        <div className="result-head-actions">
          <button type="button" onClick={reset} title="Reset filters, sorting and column layout">
            Reset
          </button>
          <button type="button" onClick={refresh}>
            Refresh
          </button>
        </div>
      </div>

      <div className="activity-filters">
        <input
          type="search"
          placeholder="Filter activity..."
          value={search}
          onChange={(ev) => setSearch(ev.target.value)}
          aria-label="Filter activity"
        />
        <label>
          Severity
          <select
            value={severity}
            onChange={(ev) => setSeverity(ev.target.value as "all" | ActivitySeverity)}
          >
            <option value="all">All</option>
            <option value="info">Info</option>
            <option value="warning">Warning</option>
            <option value="error">Error</option>
          </select>
        </label>
        <label>
          Phase
          <select value={phase} onChange={(ev) => setPhase(ev.target.value)}>
            <option value="all">All</option>
            {phases.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        {isAdmin && (
          <label>
            User
            <select value={actor} onChange={(ev) => changeActor(ev.target.value)}>
              <option value="">All users</option>
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.display_name || u.email}
                </option>
              ))}
              {actor && !users.some((u) => u.id === actor) && (
                <option value={actor}>{actor}</option>
              )}
            </select>
          </label>
        )}
        {!isAdmin && actor && (
          <button
            type="button"
            className="linklike"
            onClick={() => changeActor("")}
            title="Clear user filter"
          >
            User: {actor} ×
          </button>
        )}
      </div>

      {state.kind === "loading" && <p role="status">Loading activity...</p>}
      {state.kind === "error" && (
        <p role="alert" className="status-error">
          Could not load activity: {state.message}
        </p>
      )}
      {state.kind === "ok" && events.length === 0 && (
        <p className="empty">No activity yet. Ingest a document to see its timeline here.</p>
      )}
      {state.kind === "ok" && refreshError && (
        <p role="status" className="status-error activity-refresh-note">
          Refresh failed (showing last loaded activity): {refreshError}
        </p>
      )}
      {state.kind === "ok" && events.length > 0 && (
        <>
          <DataTable<AuditEvent>
            data={filtered}
            columns={columns}
            getRowId={(e) => e.id}
            globalFilter={search}
            renderDetail={(e) => <ActivityDetail event={e} />}
            emptyLabel="No activity matches the current filters."
            persistKey={TABLE_KEY}
            resetNonce={resetNonce}
            highlightId={focusId ?? undefined}
          />
          <div className="activity-more">
            <span className="activity-count">
              Showing {filtered.length}
              {filtered.length !== events.length ? ` of ${events.length} loaded` : ""}
            </span>
            {hasMore && (
              <button type="button" onClick={loadMore} disabled={loadingMore}>
                {loadingMore ? "Loading..." : `Load ${PAGE_SIZE} more`}
              </button>
            )}
          </div>
          {moreError && (
            <p role="status" className="status-error activity-more-error">
              Could not load more: {moreError}{" "}
              <button type="button" onClick={loadMore} disabled={loadingMore}>
                Retry more
              </button>
            </p>
          )}
        </>
      )}
    </section>
  );
}
