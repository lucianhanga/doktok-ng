import { useEffect, useState } from "react";

import { CategoriesPanel } from "./CategoriesPanel";
import { EmbeddingMapPanel } from "./EmbeddingMapPanel";
import { KnowledgeGraphPanel } from "./KnowledgeGraphPanel";
import { KgDuplicatesPanel } from "./KgDuplicatesPanel";
import { KgFamilyHintsPanel } from "./KgFamilyHintsPanel";
import { MemoryPanel } from "./MemoryPanel";
import { TagsPanel } from "./TagsPanel";
import { WordCloudPanel } from "./WordCloudPanel";
import type { UiMode } from "./mode";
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
const DEFAULT_SUB: InsightsSub = "graph";

/** Extract the insights sub-tab from the current hash, e.g. "#/insights/map" -> "map".
 *  Returns null when the hash has no valid sub-segment. */
function subFromHash(): InsightsSub | null {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const parts = hash.split("/");
  // Legacy/direct link #/insights/duplicates opens the Duplicates inbox inside Knowledge Graph.
  if (parts[0] === "insights" && (parts[1] === "duplicates" || parts[1] === "family")) return "graph";
  if (parts.length >= 2 && parts[0] === "insights" && SUB_IDS.has(parts[1] ?? "")) {
    return parts[1] as InsightsSub;
  }
  return null;
}

type KgInnerTab = "graph" | "duplicates" | "family";

function kgInnerFromHash(): KgInnerTab | null {
  const parts = window.location.hash.replace(/^#\/?/, "").split("/");
  if (parts[0] !== "insights") return null;
  if (parts[1] === "duplicates") return "duplicates";
  if (parts[1] === "family") return "family";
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
  mode = "simple",
}: {
  onFilterByCategory: (category: string) => void;
  onOpenDocument?: (documentId: string) => void;
  mode?: UiMode;
}) {
  const [sub, setSub] = useState<InsightsSub>(initialSub);
  const [kgInner, setKgInner] = useState<KgInnerTab>(() => kgInnerFromHash() ?? "graph");
  const [graphSeedId, setGraphSeedId] = useState<string | null>(null);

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
    if (next === "graph") { setKgInner("graph"); setGraphSeedId(null); }
    window.location.hash = `#/insights/${next}`;
  }

  return (
    <section className="panel insights-page" aria-label="Insights">
      <nav className="insights-top-nav" role="tablist" aria-label="Insights sections">
        {SUB_TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={sub === t.id}
            className={`insights-top-tab${sub === t.id ? " active" : ""}`}
            onClick={() => selectSub(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      <div className="insights-pane">
        {sub === "memory" && <MemoryPanel mode={mode} />}
        {sub === "graph" && (
          <>
            <div className="kg-inner-tabs" role="tablist" aria-label="Knowledge graph sections">
              <button
                type="button"
                role="tab"
                aria-selected={kgInner === "graph"}
                className={`kg-inner-tab${kgInner === "graph" ? " active" : ""}`}
                onClick={() => { setKgInner("graph"); setGraphSeedId(null); window.location.hash = "#/insights/graph"; }}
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
              <button
                type="button"
                role="tab"
                aria-selected={kgInner === "family"}
                className={`kg-inner-tab${kgInner === "family" ? " active" : ""}`}
                onClick={() => { setKgInner("family"); window.location.hash = "#/insights/family"; }}
              >
                Family hints
              </button>
            </div>
            {kgInner === "graph" ? (
              <KnowledgeGraphPanel
                key={graphSeedId ?? "default"}
                initialSeedId={graphSeedId}
                mode={mode}
                onOpenDocument={onOpenDocument}
              />
            ) : kgInner === "duplicates" ? (
              <KgDuplicatesPanel />
            ) : (
              <KgFamilyHintsPanel
                onViewInGraph={(ent) => {
                  setGraphSeedId(ent.id);
                  setKgInner("graph");
                  window.location.hash = "#/insights/graph";
                }}
              />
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
    </section>
  );
}
