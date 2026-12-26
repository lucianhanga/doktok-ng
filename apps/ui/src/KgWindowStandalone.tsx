import type { JSX } from "react";

import { KnowledgeGraphPanel } from "./KnowledgeGraphPanel";

function paramsFromHash(): URLSearchParams {
  const q = window.location.hash.split("?")[1] ?? "";
  return new URLSearchParams(q);
}

/** Standalone Knowledge Graph window opened via "New window" at #/kg-window?mode=...&seed=... .
 * Wrapped by AuthGate + session bootstrap in main.tsx just like the main app. */
export function KgWindowStandalone(): JSX.Element {
  const params = paramsFromHash();
  const mode = params.get("mode") === "flow" ? "flow" : "canvas";
  const seed = params.get("seed");

  return (
    <div className="kg-window-shell">
      <header className="kg-window-topbar">
        <div className="kg-window-title">
          <strong>Knowledge Graph — Explorer</strong>
          <span className="kg-window-sub">New window · move to another monitor or go full screen</span>
        </div>
        <div className="kg-window-actions">
          <a className="kg-ctrl-btn kg-window-link" href="#/insights/graph">
            Open in app
          </a>
          <button type="button" className="kg-ctrl-btn" onClick={() => window.close()}>
            Close window
          </button>
        </div>
      </header>
      <div className="kg-window-body">
        <KnowledgeGraphPanel standalone initialMode={mode} initialSeedId={seed} />
      </div>
    </div>
  );
}
