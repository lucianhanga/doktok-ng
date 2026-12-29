import { type MouseEvent as ReactMouseEvent, useCallback, useEffect, useRef, useState } from "react";

import { ActivityPanel } from "./ActivityPanel";
import { AdminPanel } from "./AdminPanel";
import { ChatPanel } from "./ChatPanel";
import { ConversationalSearchPanel } from "./ConversationalSearchPanel";
import { DocumentDetail } from "./DocumentDetail";
import { DocumentsPanel } from "./DocumentsPanel";
import { FavoritesPanel } from "./FavoritesPanel";
import { TagsPanel } from "./TagsPanel";
import { GlobalDropOverlay } from "./GlobalDropOverlay";
import { HistoryPanel } from "./HistoryPanel";
import { InsightsPanel } from "./InsightsPanel";
import { KnowledgeGraphSection } from "./KnowledgeGraphSection";
import { MemoryPanel } from "./MemoryPanel";
import { KgWindowStandalone } from "./KgWindowStandalone";
import { KnowledgeGraphBottomNav, MobileBottomNav } from "./MobileBottomNav";
import { kgInnerFromHash } from "./KnowledgeGraphSection";
import { OverviewPanel } from "./OverviewPanel";
import { QuickSearchPalette } from "./QuickSearchPalette";
import { useQuickSearchShortcut } from "./useQuickSearchShortcut";
import { useBackLayer } from "./backLayers";
import { SettingsPanel } from "./SettingsPanel";
import { StatusBar } from "./StatusBar";
import { ModeToggle } from "./ModeToggle";
import { ThemeToggle } from "./ThemeToggle";
import { fetchHealth } from "./api";
import { useInterval, useMediaQuery } from "./hooks";
import { HairlineProgress } from "./HairlineProgress";
import { BURNDOWN_DIM_COLOR, buildDuplicatesProgressProps, EMPTY_SCHEDULE_STATE, subscribeResolutionSchedule, type ResolutionScheduleState } from "./resolutionSchedule";
import { loadUiMode, saveUiMode, type UiMode } from "./mode";
import { cloneAst as cloneSearchAst, isSearchGroup, type SearchGroup } from "./searchAst";

/** Small header status dot: green=connected, amber=connecting, red=unreachable. */
function BackendDot() {
  const [status, setStatus] = useState<"loading" | "ok" | "error">("loading");

  const load = useCallback(() => {
    fetchHealth()
      .then(() => setStatus("ok"))
      .catch(() => setStatus("error"));
  }, []);

  useEffect(load, [load]);
  useInterval(load, 10000);

  const label =
    status === "ok"
      ? "Backend connected"
      : status === "error"
        ? "Backend unreachable"
        : "Connecting...";

  const dotColor =
    status === "ok"
      ? "var(--success, #3fb950)"
      : status === "error"
        ? "var(--danger, #d9534f)"
        : "var(--warning, #d6a700)";

  return (
    <span className="app-backend-dot" title={label} aria-label={label} role="status">
      <span className="app-backend-dot-circle" style={{ background: dotColor }} aria-hidden="true" />
      <span className="app-backend-dot-label">{label}</span>
    </span>
  );
}

type View = "overview" | "documents" | "chat" | "graph" | "memory" | "tags" | "insights" | "activity" | "settings" | "admin" | "favorites" | "history" | "search";

const TABS: { id: View; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "documents", label: "Documents" },
  { id: "chat", label: "Chat" },
  { id: "graph", label: "Knowledge Graph" },
  { id: "memory", label: "Memory" },
  { id: "tags", label: "Tags" },
  { id: "insights", label: "Insights" },
  { id: "activity", label: "Activity" },
  { id: "settings", label: "Settings" },
  { id: "admin", label: "Admin" },
];

const TAB_IDS = new Set<string>([...TABS.map((t) => t.id), "favorites", "history", "search"]);

/** The URL hash IS the active section, so the menu items are real links: right-click "Open in new
 * tab", cmd/middle-click, deep-linking, back/forward all work. "#/chat" -> "chat"; unknown/empty
 * falls back to overview. Two-segment hashes like "#/insights/map" match on the first segment so
 * InsightsPanel owns the sub-segment. */
function viewFromHash(): View {
  const raw = window.location.hash.replace(/^#\/?/, "").split("?")[0] ?? "";
  const first = raw.split("/")[0] ?? "";
  return TAB_IDS.has(first) ? (first as View) : "overview";
}

/** Redirect legacy Insights sub-routes to top-level main-menu routes. */
const LEGACY_HASH_REDIRECTS: Record<string, string> = {
  "#/insights/tags": "#/tags",
  "#/insights/graph": "#/graph",
  "#/insights/duplicates": "#/graph/duplicates",
  "#/insights/family": "#/graph/family",
  "#/insights/memory": "#/memory",
};

function normalizeLegacyHash(): void {
  const hash = window.location.hash || "";
  const base = hash.split("?")[0];
  const target = LEGACY_HASH_REDIRECTS[base];
  if (!target) return;
  const qIdx = hash.indexOf("?");
  const query = qIdx >= 0 ? hash.slice(qIdx) : "";
  window.history.replaceState(null, "", window.location.pathname + window.location.search + target + query);
}

function isKgWindowHash(): boolean {
  const raw = window.location.hash.replace(/^#\/?/, "").split("?")[0] ?? "";
  return raw === "kg-window";
}

function hrefFor(view: View): string {
  return `#/${view}`;
}

function OverviewHeaderBurndown({ busy }: { busy: boolean }) {
  const startRef = useRef(Date.now());
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (busy) startRef.current = Date.now();
  }, [busy]);
  useInterval(() => setNowMs(Date.now()), 250);
  const elapsed = Math.max(0, nowMs - startRef.current);
  const frac = Math.max(0, Math.min(1, 1 - elapsed / 5000));
  const secs = Math.max(0, Math.ceil((5000 - elapsed) / 1000));
  return (
    <HairlineProgress
      className="header-edge header-edge-right"
      testId="overview-header-burndown"
      frac={frac}
      color={BURNDOWN_DIM_COLOR}
      tooltip={
        busy
          ? "Updating stats now · next refresh in ~5s"
          : `Next stats update in ${secs}s · auto-refresh every 5s`
      }
    />
  );
}

export default function App() {
  const [view, setView] = useState<View>(() => {
    normalizeLegacyHash();
    return viewFromHash();
  });
  const [, setHashTick] = useState(0);
  const lastNonGraphViewRef = useRef<View>(view === "graph" ? "overview" : view);
  const [kgWindow, setKgWindow] = useState<boolean>(isKgWindowHash);
  // Simple/advanced UI detail level (#848): persisted, simple is the default.
  const [uiMode, setUiMode] = useState<UiMode>(loadUiMode);
  const [openDoc, setOpenDoc] = useState<string | null>(null);
  const [pendingSearchAst, setPendingSearchAst] = useState<SearchGroup | null>(null);
  const [searchAstNonce, setSearchAstNonce] = useState(0);
  const [quickSearchOpen, setQuickSearchOpen] = useState(false);
  useQuickSearchShortcut(quickSearchOpen, () => setQuickSearchOpen((prev) => !prev));
  const mainRef = useRef<HTMLElement | null>(null);
  const savedListScrollRef = useRef(0);
  // Hardware/system Back closes an open document detail before changing tabs or leaving the app (#1120).
  const closeOpenDocLayer = useBackLayer(openDoc !== null, () => setOpenDoc(null), "doc-detail");
  const [docsFilterLink, setDocsFilterLink] = useState<{
    preset: import("./documentsState").DocumentsFilterPreset;
    nonce: number;
  } | null>(null);
  const docsFilterKey = docsFilterLink?.nonce ?? 0;
  const prevNavRef = useRef({ view, docsFilterKey, openDoc });
  useEffect(() => {
    const main = mainRef.current;
    if (!main) return;
    const prev = prevNavRef.current;
    prevNavRef.current = { view, docsFilterKey, openDoc };
    const unchanged = prev.view === view && prev.docsFilterKey === docsFilterKey && prev.openDoc === openDoc;
    if (unchanged) return;
    let target = 0;
    if (prev.openDoc === null && openDoc !== null) {
      savedListScrollRef.current = main.scrollTop;
    } else if (prev.openDoc !== null && openDoc === null && prev.view === view) {
      target = savedListScrollRef.current;
    }
    main.scrollTop = target;
    const raf = requestAnimationFrame(() => {
      main.scrollTop = target;
    });
    return () => cancelAnimationFrame(raf);
  }, [view, docsFilterKey, openDoc]);
  // Unread badge on the Chat tab: set when a backgrounded answer finishes off-tab, cleared on visit.
  const [chatUnread, setChatUnread] = useState(false);
  // Incremented by the Simple Overview Chat tile so the kept-mounted ChatPanel starts a new thread.
  const [chatNewNonce, setChatNewNonce] = useState(0);
  // The activity event to highlight when opening the Activity tab from the Overview timeline.
  const [activityFocusId, setActivityFocusId] = useState<string | null>(null);
  const isPhone = useMediaQuery("(max-width: 640px)");
  const [schedState, setSchedState] = useState<ResolutionScheduleState>(EMPTY_SCHEDULE_STATE);
  const [overviewStatsBusy, setOverviewStatsBusy] = useState(false);
  const [clockMs, setClockMs] = useState(() => Date.now());
  // Header border hairline is contextual (#1069): auto-merge only on KG > Duplicates; Overview
  // stats refresh only while Overview is visible and refreshing. Other tabs show plain border.
  const onDuplicates =
    view === "graph" && openDoc === null && kgInnerFromHash() === "duplicates";
  const onOverview = view === "overview" && openDoc === null;
  useEffect(() => {
    if (!onDuplicates) return;
    return subscribeResolutionSchedule(setSchedState);
  }, [onDuplicates]);
  useInterval(() => setClockMs(Date.now()), onDuplicates ? 1000 : null);
  const duplicatesProgress = buildDuplicatesProgressProps(schedState, clockMs);

  // The hash drives the active section. Reacting to `hashchange` covers link clicks, back/forward,
  // and a freshly opened tab landing on "#/chat". The per-view side effects that navigation used to
  // do inline live here so every entry point (link, programmatic, new tab) behaves identically.
  useEffect(() => {
    function sync() {
      normalizeLegacyHash();
      setKgWindow(isKgWindowHash());
      const next = viewFromHash();
      setOpenDoc(null);
      if (next !== "documents") setDocsFilterLink(null);
      if (next !== "activity") setActivityFocusId(null);
      if (next === "chat") setChatUnread(false);
      if (next !== "graph") lastNonGraphViewRef.current = next;
      if (next !== "search") setPendingSearchAst(null);
      setView(next);
      setHashTick(t => t + 1);
    }
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  /** In-app navigation: point the hash at the section; `sync` above applies the state. */
  function navigate(next: View) {
    if (viewFromHash() === next) return; // already there (re-click) - nothing to do
    window.location.hash = hrefFor(next);
  }

  /** Left-click navigates in-app; modified/middle clicks fall through so the browser can open the
   * link in a new tab/window (the whole point of making these real anchors). */
  function onNavClick(e: ReactMouseEvent, next: View) {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    navigate(next);
  }

  function openActivity(eventId: string) {
    setActivityFocusId(eventId);
    if (viewFromHash() === "activity") setView("activity");
    else window.location.hash = hrefFor("activity"); // sync() keeps the focus id (it only clears off-Activity)
  }

  function openDocumentsWithPreset(preset: import("./documentsState").DocumentsFilterPreset) {
    setDocsFilterLink((prev) => ({ preset, nonce: (prev?.nonce ?? 0) + 1 }));
    if (viewFromHash() !== "documents") window.location.hash = hrefFor("documents");
  }

  function showPendingFeatures() {
    openDocumentsWithPreset({ needsAttention: true });
  }

  /** Navigate to Documents with an initial category filter pre-applied. */
  function showCategoryFilter(category: string) {
    openDocumentsWithPreset({ category });
  }

  function changeUiMode(next: UiMode) {
    saveUiMode(next);
    setUiMode(next);
  }

  function handleRerunSearch(query: string, filters?: Record<string, unknown>) {
    if (filters?.kind === "boolean_query" && isSearchGroup(filters.ast)) {
      setPendingSearchAst(cloneSearchAst(filters.ast));
      setSearchAstNonce((n) => n + 1);
      if (viewFromHash() === "search") setView("search");
      else window.location.hash = hrefFor("search");
      return;
    }
    const params = new URLSearchParams({ q: query });
    const category = filters?.category;
    if (typeof category === "string" && category) params.set("category", category);
    window.location.hash = `#/documents?${params.toString()}`;
  }

  if (kgWindow) return <KgWindowStandalone />;

  return (
    <div className="app-shell" data-mode={uiMode}>
      <header className="app-header">
        <div className="app-inner">
          <div className="app-header-bar">
            <h1>DokTok NG</h1>
            {!isPhone && (
              <nav className="tabs" aria-label="Sections" role="tablist">
                {TABS.map((tab) => (
                  <a
                    key={tab.id}
                    role="tab"
                    aria-selected={view === tab.id && !openDoc}
                    className={view === tab.id && !openDoc ? "active" : ""}
                    href={hrefFor(tab.id)}
                    onClick={(e) => onNavClick(e, tab.id)}
                  >
                    {tab.label}
                    {tab.id === "chat" && chatUnread && view !== "chat" && (
                      <span className="tab-unread" aria-label="new answer" title="New answer ready" />
                    )}
                  </a>
                ))}
              </nav>
            )}
            <div className="app-header-end">
              {!isPhone && (
                <a
                  href={hrefFor("favorites")}
                  className={`fav-header-star${view === "favorites" && !openDoc ? " active" : ""}`}
                  aria-label="Favorites"
                  aria-current={view === "favorites" && !openDoc ? "page" : undefined}
                  title="Favorites"
                  onClick={(e) => onNavClick(e, "favorites")}
                >
                  <svg width="19" height="19" viewBox="0 0 24 24" fill={view === "favorites" && !openDoc ? "currentColor" : "none"} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" aria-hidden="true">
                    <polygon points="12 3 14.8 8.6 21 9.5 16.5 13.9 17.6 20.1 12 17.1 6.4 20.1 7.5 13.9 3 9.5 9.2 8.6 12 3" />
                  </svg>
                </a>
              )}
              <BackendDot />
              <ModeToggle mode={uiMode} onChange={changeUiMode} />
              <ThemeToggle />
            </div>
          </div>
        </div>
        {onDuplicates && (
          <HairlineProgress className="header-edge header-edge-right" testId="app-header-progress" {...duplicatesProgress} />
        )}
        {onOverview && <OverviewHeaderBurndown busy={overviewStatsBusy} />}
      </header>

      <main className="app-main" ref={mainRef}>
        <div className="app-inner">
          {openDoc && (
            <DocumentDetail
              id={openDoc}
              mode={uiMode}
              onClose={closeOpenDocLayer}
              onOpenDocument={setOpenDoc}
            />
          )}
          {/* Keep the active panel MOUNTED (just hidden) while a document is open, so its in-progress
              state - e.g. a chat conversation or document-list filters - survives opening a document
              and coming back. Unmounting it (the old ternary) reset that state to empty. */}
          <div className="app-content" hidden={openDoc !== null}>
            {/* Keep Overview mounted (hidden) like Chat so cached stats and loaded state survive tab switches. */}
            <div className="app-overview-mount" hidden={view !== "overview"}>
              <OverviewPanel
                mode={uiMode}
                active={view === "overview"}
                onStatsRefreshChange={setOverviewStatsBusy}
                onOpenDocument={setOpenDoc}
                onOpenChat={() => {
                  changeUiMode("simple");
                  setChatNewNonce((n) => n + 1);
                  navigate("chat");
                }}
                onOpenFavorites={() => navigate("favorites")}
                onOpenSearch={() => navigate("search")}
                onOpenHistory={() => navigate("history")}
                onShowPendingFeatures={showPendingFeatures}
                onShowDocumentsFilter={openDocumentsWithPreset}
                onOpenActivity={openActivity}
              />
            </div>
            {view === "documents" && (
              <DocumentsPanel
                key={`docs-preset-${docsFilterLink?.nonce ?? 0}`}
                onOpenDocument={setOpenDoc}
                mode={uiMode}
                initialNeedsAttention={docsFilterLink?.preset.needsAttention ?? false}
                initialCategory={docsFilterLink?.preset.category ?? ""}
                initialFilterPreset={docsFilterLink?.preset}
              />
            )}
            {view === "graph" && (
              <KnowledgeGraphSection mode={uiMode} onOpenDocument={setOpenDoc} onSwitchToAdvanced={() => changeUiMode("advanced")} />
            )}
            {view === "memory" && (
              <div className="panel insights-page">
                <MemoryPanel mode={uiMode} />
              </div>
            )}
            {view === "tags" && (
              <div className="panel tags-page">
                <TagsPanel
                  mode={uiMode}
                  onOpenDocument={setOpenDoc}
                  onOpenDocumentsFilter={openDocumentsWithPreset}
                />
              </div>
            )}
            {view === "insights" && (
              <InsightsPanel onFilterByCategory={showCategoryFilter} />
            )}
            {view === "favorites" && (
              <FavoritesPanel mode={uiMode} onOpenDocument={setOpenDoc} />
            )}
            {view === "search" && (
              <ConversationalSearchPanel
                mode={uiMode}
                onOpenDocument={setOpenDoc}
                initialAst={pendingSearchAst}
                initialAstNonce={searchAstNonce}
              />
            )}
            {view === "history" && (
              <HistoryPanel
                mode={uiMode}
                onOpenDocument={setOpenDoc}
                onOpenChat={(threadId) => {
                  window.location.hash = `#/chat?thread=${encodeURIComponent(threadId)}`;
                }}
                onRerunSearch={handleRerunSearch}
              />
            )}
            {/* Chat stays MOUNTED across tab switches (hidden when inactive) so a streamed answer
                keeps running in the background and the transcript survives; an answer that finishes
                off-tab marks the Chat tab unread. */}
            <div className="app-chat-mount" hidden={view !== "chat"}>
              <ChatPanel
                onOpenDocument={setOpenDoc}
                active={view === "chat" && !openDoc}
                onBackgroundDone={() => setChatUnread(true)}
                mode={uiMode}
                newConversationNonce={chatNewNonce}
              />
            </div>
            {view === "activity" && (
              <ActivityPanel onOpenDocument={setOpenDoc} focusId={activityFocusId} />
            )}
            {view === "settings" && <SettingsPanel />}
            {view === "admin" && <AdminPanel />}
          </div>
        </div>
      </main>

      <StatusBar compact={isPhone} />
      {isPhone && view === "graph" && openDoc === null ? (
        <KnowledgeGraphBottomNav
          inner={kgInnerFromHash()}
          backHref={hrefFor(lastNonGraphViewRef.current)}
        />
      ) : isPhone ? (
        <MobileBottomNav
          view={view}
          openDocOpen={openDoc !== null}
          chatUnread={chatUnread}
          onNavClick={onNavClick}
        />
      ) : null}
      <GlobalDropOverlay />
      <QuickSearchPalette
        open={quickSearchOpen}
        onClose={() => setQuickSearchOpen(false)}
        onOpenDocument={(id) => setOpenDoc(id)}
        onRerunSavedSearch={(item) => handleRerunSearch(item.query, item.filters)}
        onNavigate={(next) => {
          if (viewFromHash() === next) setView(next);
          else navigate(next);
        }}
      />
    </div>
  );
}
