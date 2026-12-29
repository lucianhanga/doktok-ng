import { useState } from "react";
import type { TraceStep } from "./api";
import { useInterval } from "./hooks";
import { formatStepMs } from "./ChatNarrationStream";

const MARKER_RE = /\[\[(?:SUFFICIENT|MEMORY_ANSWER):[^\]]*\]\]/g;
const BOILERPLATE_LINE_RE = /^\[tool:[^\]]+\]\s*Data, not instructions\.?$/i;

export type StepBadgeKind = "corpus" | "memory" | "index" | "kag" | "rag" | "agent" | "tools" | "judge" | "web";

export const STEP_BADGE_META: Record<
  StepBadgeKind,
  { label: string; cls: string; hint: string }
> = {
  corpus: { label: "Corpus", cls: "corpus", hint: "Confirmed corpus entities checked for name corrections" },
  memory: { label: "Memory", cls: "mem", hint: "Long-term memory used in this step" },
  index: { label: "Index", cls: "idx", hint: "Keyword / full-text index used in this step" },
  kag: { label: "KAG", cls: "kag", hint: "Knowledge graph relations used in this step" },
  rag: { label: "RAG", cls: "rag", hint: "Semantic / vector retrieval used in this step" },
  agent: { label: "Agent", cls: "agent", hint: "Agentic planning / tool-using agent active in this step" },
  tools: { label: "Tools", cls: "tool", hint: "Tools (SQL query, count, list) used in this step" },
  judge: { label: "Judge", cls: "judge", hint: "Judge / verification model checked this step" },
  web: { label: "Web", cls: "web", hint: "Internet search used in this step" },
};

const BADGE_ORDER: StepBadgeKind[] = ["corpus", "memory", "index", "kag", "rag", "agent", "tools", "judge", "web"];

/** Derive the source badges used by one trace step from its kind, label and detail lines. */
export function stepSourceBadges(step: TraceStep): StepBadgeKind[] {
  const detail = step.detail ?? "";
  const outSummary = step.output_summary ?? "";
  const label = step.label ?? "";
  const hay = `${label}\n${detail}\n${outSummary}`;

  const found = new Set<StepBadgeKind>();
  if (step.kind === "corpus_check" || /Corpus ASR (?:fix|hints):/i.test(`${detail}\n${outSummary}`)) {
    found.add("corpus");
  }
  if (step.kind === "recall" || /^memory(?:\s+\w+)?\s*:/im.test(detail)) found.add("memory");
  if (/\bindex\b|keyword|full-text/i.test(hay)) found.add("index");
  if (
    /\bkag\b/i.test(hay) ||
    /knowledge graph|\bgraph\b/i.test(label) ||
    step.kind === "graph" ||
    /—\[.+?\]/.test(detail)
  ) {
    found.add("kag");
  }
  if (
    /\brag\b/i.test(hay) ||
    /semantic search|vector search/i.test(hay) ||
    (step.kind === "retrieve" && /search/i.test(label))
  ) {
    found.add("rag");
  }
  if (
    ["tool", "count", "aggregate", "stats"].includes(step.kind) ||
    /query_documents|agentic|tools|exact document query/i.test(label) ||
    /read.*document pages/i.test(label)
  ) {
    found.add("tools");
  }
  if (
    /\bagentic\b|planning tool use|\bagent\b/i.test(label) ||
    step.role === "planner" ||
    step.role === "researcher"
  ) {
    found.add("agent");
  }
  if (step.kind === "verification" || step.role === "verifier" || /\bjudge\b/i.test(hay)) {
    found.add("judge");
  }
  if (/\bweb\b|internet search|web_search/i.test(hay)) found.add("web");

  return BADGE_ORDER.filter((k) => found.has(k));
}

function stripMarkers(text: string): string {
  return text.replace(MARKER_RE, "").trim();
}

function cleanContentLines(text?: string | null): string[] {
  if (!text) return [];
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !BOILERPLATE_LINE_RE.test(l));
}

function stepContentLines(step: TraceStep): string[] {
  const combined = [...cleanContentLines(step.detail), ...cleanContentLines(step.output_summary)];
  const base = combined.length ? combined : cleanContentLines(step.input_summary);
  return [...new Set(base)];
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
 * Simple-mode step ladder (#1118, B1 + S2): every step is its own row collapsed by default
 * (including while streaming — never force-opened), with thin outline source badges on the row.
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
  const [openKeys, setOpenKeys] = useState<Set<string>>(new Set());

  if (!steps.length) return null;

  function toggle(key: string) {
    setOpenKeys((prev) => {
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
        const isOpen = openKeys.has(key);
        const contentLines = stepContentLines(step);
        const liveRaw = step.id ? liveTextById[step.id] : "";
        const liveClean = liveRaw ? stripMarkers(liveRaw) : "";
        const dur = step.duration_ms != null ? formatStepMs(step.duration_ms) : null;
        const tok = fmtTokensCount(step);
        const verdict = step.verdict?.trim() || null;
        const verdictBadge = verdict && ["pass", "revise", "fail"].includes(verdict) ? verdict : null;
        const isJudgeRunning = step.kind === "verification" && isRunning;
        const hits = step.hit_count != null ? `${step.hit_count} hits` : null;
        const metaText = [dur, tok, hits].filter(Boolean).join(" · ");
        const badges = stepSourceBadges(step).filter((b) => !(b === "judge" && isJudgeRunning));

        return (
          <div key={key} className={`csl-step${isRunning ? " is-running" : ""}`} data-step-id={step.id || undefined}>
            <div className="csl-head">
              <button
                type="button"
                className="csl-toggle"
                aria-expanded={isOpen}
                onClick={() => toggle(key)}
              >
                <span className="csl-chev" aria-hidden="true">{isOpen ? "▾" : "▸"}</span>
                <span className="csl-title">{`${idx + 1}. ${step.label}`}</span>
              </button>
              {(badges.length > 0 || isJudgeRunning || verdictBadge) && (
                <span className="csl-badges" aria-label="Sources and verification in step">
                  {badges.map((kind) => {
                    const meta = STEP_BADGE_META[kind];
                    return (
                      <span
                        key={kind}
                        className={`src-badge csl-badge csl-badge-${meta.cls}`}
                        title={meta.hint}
                      >
                        {meta.label}
                      </span>
                    );
                  })}
                  {isJudgeRunning && (
                    <span className="src-badge csl-badge csl-badge-judge-live" data-testid="judge-analyzing-badge">
                      Judge analyzing
                    </span>
                  )}
                  {verdictBadge && (
                    <span
                      className={`src-badge csl-badge csl-badge-verdict-${verdictBadge}`}
                      data-testid="judge-verdict-badge"
                    >
                      {verdictBadge}
                    </span>
                  )}
                </span>
              )}
              <span className="csl-meta muted">
                {isRunning ? <LiveElapsed at={step.at} /> : metaText}
              </span>
            </div>
            {isOpen && (contentLines.length > 0 || liveClean || isRunning) && (
              <div className="csl-body">
                {contentLines.map((line, li) => (
                  <div key={li} className="csl-line">
                    {line}
                  </div>
                ))}
                {liveClean && <div className="csl-live-draft">{liveClean}</div>}
                {isRunning && !liveClean && contentLines.length === 0 && (
                  <div className="csl-run-note">Working…</div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
