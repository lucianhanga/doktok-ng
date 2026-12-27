import { useEffect, useState } from "react";

import { KnowledgeGraphPanel } from "./KnowledgeGraphPanel";
import { KgDuplicatesPanel } from "./KgDuplicatesPanel";
import { KgFamilyHintsPanel } from "./KgFamilyHintsPanel";
import { useMediaQuery } from "./hooks";
import type { UiMode } from "./mode";

export type KgInnerTab = "graph" | "duplicates" | "family";

export function kgInnerFromHash(hash = window.location.hash): KgInnerTab {
  const parts = hash.replace(/^#\/?/, "").split("/");
  if (parts[0] !== "graph") return "graph";
  if (parts[1] === "duplicates") return "duplicates";
  if (parts[1] === "family") return "family";
  return "graph";
}

/**
 * Main-menu Knowledge Graph container (Option E, #1054):
 * - Laptop: flat borderless header with title + inline underline tabs (one compact row).
 * - Phone: no stacked inner tab strip — contextual bottom navigation bar lives in App.tsx.
 */
export function KnowledgeGraphSection({
  mode = "simple",
  onOpenDocument,
  onSwitchToAdvanced,
}: {
  mode?: UiMode;
  onOpenDocument?: (documentId: string) => void;
  onSwitchToAdvanced?: () => void;
}) {
  const [kgInner, setKgInner] = useState<KgInnerTab>(() => kgInnerFromHash());
  const [graphSeedId, setGraphSeedId] = useState<string | null>(null);
  const isPhone = useMediaQuery("(max-width: 640px)");

  useEffect(() => {
    function onHashChange() {
      const parts = window.location.hash.replace(/^#\/?/, "").split("/");
      if (parts[0] === "graph") setKgInner(kgInnerFromHash());
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  function selectInner(next: KgInnerTab) {
    setKgInner(next);
    if (next === "graph") {
      setGraphSeedId(null);
      window.location.hash = "#/graph";
    } else {
      window.location.hash = `#/graph/${next}`;
    }
  }

  return (
    <section className="kg-e-section" aria-label="Knowledge Graph">
      {!isPhone && (
        <div className="kg-e-header">
          <div className="kg-e-header-left">
            <h2 className="kg-e-title">Knowledge Graph</h2>
            <span className="kg-e-sep muted" aria-hidden="true">›</span>
            <div className="kg-e-tabs" role="tablist" aria-label="Knowledge graph sections">
              <button
                type="button"
                role="tab"
                aria-selected={kgInner === "graph"}
                className={`kg-e-tab${kgInner === "graph" ? " active" : ""}`}
                onClick={() => selectInner("graph")}
              >
                Graph view
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={kgInner === "duplicates"}
                className={`kg-e-tab${kgInner === "duplicates" ? " active" : ""}`}
                onClick={() => selectInner("duplicates")}
              >
                Duplicates inbox
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={kgInner === "family"}
                className={`kg-e-tab${kgInner === "family" ? " active" : ""}`}
                onClick={() => selectInner("family")}
              >
                Family hints
              </button>
            </div>
          </div>
        </div>
      )}

      {kgInner === "graph" ? (
        <KnowledgeGraphPanel
          key={graphSeedId ?? "default"}
          initialSeedId={graphSeedId}
          mode={mode}
          onOpenDocument={onOpenDocument}
        />
      ) : kgInner === "duplicates" ? (
        <KgDuplicatesPanel mode={mode} onSwitchToAdvanced={onSwitchToAdvanced} />
      ) : (
        <KgFamilyHintsPanel
          mode={mode}
          onSwitchToAdvanced={onSwitchToAdvanced}
          onViewInGraph={(ent) => {
            setGraphSeedId(ent.id);
            setKgInner("graph");
            window.location.hash = "#/graph";
          }}
        />
      )}
    </section>
  );
}
