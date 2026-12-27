import { useEffect, useState } from "react";

import { CategoriesPanel } from "./CategoriesPanel";
import { EmbeddingMapPanel } from "./EmbeddingMapPanel";
import { TagsPanel } from "./TagsPanel";
import { WordCloudPanel } from "./WordCloudPanel";
import { loadJSON, saveJSON } from "./persist";

type InsightsSub = "map" | "cloud" | "categories" | "tags";

const SUB_TABS: { id: InsightsSub; label: string }[] = [
  { id: "map", label: "Embedding Map" },
  { id: "cloud", label: "Word Cloud" },
  { id: "categories", label: "Categories" },
  { id: "tags", label: "Tags" },
];

const SUB_IDS = new Set<string>(SUB_TABS.map((t) => t.id));
const STORAGE_KEY = "insights-sub";
const DEFAULT_SUB: InsightsSub = "map";

/** Extract the insights sub-tab from #/insights/<sub>. Returns null for unknown or legacy
 * segments (Knowledge Graph and Memory moved to main-menu routes). */
function subFromHash(): InsightsSub | null {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const parts = hash.split("/");
  if (parts.length >= 2 && parts[0] === "insights" && SUB_IDS.has(parts[1] ?? "")) {
    return parts[1] as InsightsSub;
  }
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
}: {
  onFilterByCategory: (category: string) => void;
}) {
  const [sub, setSub] = useState<InsightsSub>(initialSub);

  useEffect(() => {
    function onHashChange() {
      const fromHash = subFromHash();
      if (fromHash) setSub(fromHash);
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  function selectSub(next: InsightsSub) {
    setSub(next);
    saveJSON(STORAGE_KEY, next);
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
