import { useEffect, useState } from "react";

import { CategoriesPanel } from "./CategoriesPanel";
import { EmbeddingMapPanel } from "./EmbeddingMapPanel";
import { KnowledgeGraphPanel } from "./KnowledgeGraphPanel";
import { KgDuplicatesPanel } from "./KgDuplicatesPanel";
import { MemoryPanel } from "./MemoryPanel";
import { TagsPanel } from "./TagsPanel";
import { WordCloudPanel } from "./WordCloudPanel";
import { loadJSON, saveJSON } from "./persist";

type InsightsSub =
  | "memory"
  | "graph"
  | "map"
  | "cloud"
  | "categories"
  | "tags";

const SUB_TABS: { id: InsightsSub; label: string }[] = [
  { id: "memory", label: "Memory" },
  { id: "graph", label: "Knowledge Graph" },
  { id: "map", label: "Embedding Map" },
  { id: "cloud", label: "Word Cloud" },
  { id: "categories", label: "Categories" },
  { id: "tags", label: "Tags" },
];

const SUB_IDS = new Set<string>(SUB_TABS.map((t) => t.id));
const STORAGE_KEY = "insights-sub";
const COLLAPSE_KEY = "insights-subnav-collapsed";
const DEFAULT_SUB: InsightsSub = "memory";

/** One- or two-letter initials shown in the collapsed rail (full names stay in title/aria-label). */
const SUB_INITIALS: Record<InsightsSub, string> = {
  memory: "M",
  graph: "KG",
  map: "EM",
  cloud: "WC",
  categories: "C",
  tags: "T",
};

/** Extract the insights sub-tab from the current hash, e.g. "#/insights/map" -> "map".
 *  Returns null when the hash has no valid sub-segment. */
function subFromHash(): InsightsSub | null {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const parts = hash.split("/");
  // Legacy/direct link #/insights/duplicates opens the Duplicates inbox inside Knowledge Graph.
  if (parts[0] === "insights" && parts[1] === "duplicates") return "graph";
  if (parts.length >= 2 && parts[0] === "insights" && SUB_IDS.has(parts[1] ?? "")) {
    return parts[1] as InsightsSub;
  }
  return null;
}

function kgInnerFromHash(): "graph" | "duplicates" | null {
  const parts = window.location.hash.replace(/^#\/?/, "").split("/");
  if (parts[0] !== "insights") return null;
  if (parts[1] === "duplicates") return "duplicates";
  if (parts[1] === "graph") return "graph";
  return null;
}

function initialSub(): InsightsSub {
  const fromHash = subFromHash();
  if (fromHash) return fromHash;
  const stored = loadJSON<string>(STORAGE_KEY, DEFAULT_SUB);
  return SUB_IDS.has(stored) ? (stored as InsightsSub) : DEFAULT_SUB;
}

export function InsightsPanel({
  onFilterByCategory,
  onOpenDocument,
}: {
  onFilterByCategory: (category: string) => void;
  onOpenDocument?: (documentId: string) => void;
}) {
  const [sub, setSub] = useState<InsightsSub>(initialSub);
  const [kgInner, setKgInner] = useState<"graph" | "duplicates">(
    () => kgInnerFromHash() ?? "graph",
  );
  const [collapsed, setCollapsed] = useState<boolean>(() =>
    loadJSON<boolean>(COLLAPSE_KEY, false),
  );

  // Sync the active sub-tab when the user navigates with back/forward or opens a deep-link
  // that includes a sub-segment (e.g. "#/insights/map").
  useEffect(() => {
    function onHashChange() {
      const fromHash = subFromHash();
      if (fromHash) setSub(fromHash);
      const inner = kgInnerFromHash();
      if (inner) setKgInner(inner);
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  function selectSub(next: InsightsSub) {
    setSub(next);
    saveJSON(STORAGE_KEY, next);
    // Reflect the sub-tab in the hash so the user can share or bookmark a specific view.
    // App.tsx's sync() will fire, but viewFromHash() extracts "insights" (first segment)
    // so the top-level view stays unchanged.
    if (next === "graph") setKgInner("graph");
    window.location.hash = `#/insights/${next}`;
  }

  function toggleCollapsed() {
    setCollapsed((prev) => {
      const next = !prev;
      saveJSON(COLLAPSE_KEY, next);
      return next;
    });
  }

  return (
    <section className="panel settings-page" aria-label="Insights">
      <div className="settings-layout">
        <nav
          className={`settings-submenu${collapsed ? " collapsed" : ""}`}
          role="tablist"
          aria-label="Insights sections"
        >
          <button
            type="button"
            className="settings-submenu-toggle"
            aria-expanded={!collapsed}
            aria-label={collapsed ? "Expand Insights sections" : "Collapse Insights sections"}
            title={collapsed ? "Expand sections" : "Collapse sections"}
            onClick={toggleCollapsed}
          >
            <span aria-hidden="true" className="settings-submenu-chevron">
              {collapsed ? "»" : "«"}
            </span>
          </button>
          {SUB_TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={sub === t.id}
              aria-label={collapsed ? t.label : undefined}
              title={collapsed ? t.label : undefined}
              className={sub === t.id ? "active" : ""}
              onClick={() => selectSub(t.id)}
            >
              <span className="settings-submenu-full">{t.label}</span>
              <span className="settings-submenu-short" aria-hidden="true">
                {SUB_INITIALS[t.id]}
              </span>
            </button>
          ))}
        </nav>
        <div className="settings-pane">
          {sub === "memory" && <MemoryPanel />}
          {sub === "graph" && (
            <>
              <div className="kg-inner-tabs" role="tablist" aria-label="Knowledge graph sections">
                <button
                  type="button"
                  role="tab"
                  aria-selected={kgInner === "graph"}
                  className={`kg-inner-tab${kgInner === "graph" ? " active" : ""}`}
                  onClick={() => { setKgInner("graph"); window.location.hash = "#/insights/graph"; }}
                >
                  Graph view
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={kgInner === "duplicates"}
                  className={`kg-inner-tab${kgInner === "duplicates" ? " active" : ""}`}
                  onClick={() => { setKgInner("duplicates"); window.location.hash = "#/insights/duplicates"; }}
                >
                  Duplicates inbox
                </button>
              </div>
              {kgInner === "graph" ? (
                <KnowledgeGraphPanel onOpenDocument={onOpenDocument} />
              ) : (
                <KgDuplicatesPanel />
              )}
            </>
          )}
          {sub === "map" && <EmbeddingMapPanel />}
          {sub === "cloud" && <WordCloudPanel />}
          {sub === "categories" && (
            <CategoriesPanel onFilterByCategory={onFilterByCategory} />
          )}
          {sub === "tags" && <TagsPanel />}
        </div>
      </div>
    </section>
  );
}
