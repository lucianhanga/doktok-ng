import { useEffect, useState } from "react";
import type { TraceStep } from "./api";
import { useInterval } from "./hooks";
import { formatStepMs } from "./ChatNarrationStream";

const MARKER_RE = /\[\[(?:SUFFICIENT|MEMORY_ANSWER):[^\]]*\]\]/g;

function stripMarkers(text: string): string {
  return text.replace(MARKER_RE, "").trim();
}

function LiveElapsed({ at }: { at?: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useInterval(() => setNow(Date.now()), 500);
  const parsed = at ? Date.parse(at) : NaN;
  const base = Number.isNaN(parsed) ? now : parsed;
  return <span className="csl-live-time">{formatStepMs(Math.max(0, now - base))}…</span>;
}

function fmtTokensCount(step: TraceStep): string | null {
  if (step.input_tokens == null && step.output_tokens == null) return null;
  const sum = (step.input_tokens ?? 0) + (step.output_tokens ?? 0);
  const prefix = step.tokens_estimated ? "~" : "";
  return `${prefix}${sum.toLocaleString()} tok`;
}

/**
 * Option B auto-cascade spine ladder for Chat Simple (#1081): numbered stage nodes on a left
 * hairline, all sections expanded by default during and after the run, with rich flow content
 * (memory texts, KAG relations, index terms, RAG doc names/snippets) and live step progress.
 */
export function ChatSpineLadder({
  steps,
  liveTextById = {},
  streaming = false,
}: {
  steps: TraceStep[];
  liveTextById?: Record<string, string>;
  streaming?: boolean;
}) {
  const [closedKeys, setClosedKeys] = useState<Set<string>>(new Set());
  // A brand-new run should reopen any manually collapsed steps.
  useEffect(() => {
    if (streaming) setClosedKeys(new Set());
  }, [streaming]);

  if (!steps.length) return null;

  function toggle(key: string) {
    setClosedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  return (
    <div className="csl-ladder" data-testid="chat-spine-ladder">
      {steps.map((step, idx) => {
        const key = step.id || `step-${idx}`;
        const isRunning = streaming && step.status === "running";
        const isOpen = !closedKeys.has(key);
        const detailLines = (step.detail || "")
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean);
        const liveRaw = step.id ? liveTextById[step.id] : "";
        const liveClean = liveRaw ? stripMarkers(liveRaw) : "";
        const dur = step.duration_ms != null ? formatStepMs(step.duration_ms) : null;
        const tok = fmtTokensCount(step);

        return (
          <div key={key} className={`csl-step${isRunning ? " is-running" : ""}`} data-step-id={step.id || undefined}>
            <span className={`csl-node ${isRunning ? "is-run" : "is-done"}`} aria-hidden="true" />
            <button
              type="button"
              className="csl-head"
              aria-expanded={isOpen}
              onClick={() => toggle(key)}
            >
              <span className="csl-title">{`${idx + 1}. ${step.label}`}</span>
              <span className="csl-meta muted">
                {isRunning ? (
                  <LiveElapsed at={step.at} />
                ) : (
                  [dur, tok].filter(Boolean).join(" · ")
                )}
              </span>
            </button>
            {isOpen && (detailLines.length > 0 || liveClean || isRunning) && (
              <div className="csl-body">
                {isRunning ? (
                  <>
                    {liveClean ? (
                      <div className="csl-live-draft">{liveClean}</div>
                    ) : (
                      <div className="csl-run-note">{step.detail || "Working…"}</div>
                    )}
                  </>
                ) : (
                  detailLines.map((line, li) => (
                    <div key={li} className="csl-line">
                      {line}
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
