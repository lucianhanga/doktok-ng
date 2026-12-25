import { useRef, useState } from "react";

import type { TraceStep, TurnMetrics } from "./api";
import {
  legacyStepKey,
  narrationFromStored,
  resolveSegmentStep,
  type NarrationSegment,
} from "./chatNarration";
import { useInterval } from "./hooks";
import type { UiMode } from "./mode";

const ROLE_COLORS: Record<string, string> = {
  planner: "#1558b0",
  researcher: "#8ab4d8",
  critic: "#b06f00",
  verifier: "#c2185b",
};
const ROLE_LABELS: Record<string, string> = {
  planner: "Planner",
  researcher: "Researcher",
  critic: "Critic",
  verifier: "Verifier",
};

export function formatStepMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "0.0s";
  return ms < 10_000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms / 1000)}s`;
}

function fmtK(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}

function RunningElapsed({ at }: { at?: string | null }) {
  const fallback = useRef(Date.now());
  const [, setTick] = useState(0);
  useInterval(() => setTick((n) => n + 1), 1000);
  const parsed = at ? Date.parse(at) : NaN;
  const base = Number.isNaN(parsed) ? fallback.current : parsed;
  const elapsed = Math.max(0, Date.now() - base);
  return (
    <span data-testid="running-elapsed" className="chat-step-time is-live">
      {formatStepMs(elapsed)}…
    </span>
  );
}

const VERDICT_COLORS: Record<string, string> = {
  pass: "#1a7f37",
  revise: "#b06f00",
  fail: "#b00020",
};

function TokenChip({ step }: { step: TraceStep }) {
  const est = step.tokens_estimated ? "~" : "";
  const inTok = step.input_tokens ?? 0;
  const outTok = step.output_tokens ?? 0;
  return (
    <span
      className="chat-step-tokens"
      title={`Input tokens: ${inTok} · Output tokens: ${outTok}`}
    >
      {`${est}↑ ${fmtK(inTok)} ↓ ${fmtK(outTok)}`}
    </span>
  );
}

function StepCard({
  step,
  stepKey,
  mode,
  liveText,
  superseded = false,
  streaming = false,
}: {
  step: TraceStep;
  stepKey: string;
  mode: UiMode;
  liveText?: string;
  superseded?: boolean;
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const status = step.status ?? "done";
  const hasDetails = Boolean(
    step.input_summary || step.output_summary || step.detail || liveText,
  );
  const role = step.role ? ROLE_LABELS[step.role] ?? step.role : null;
  const roleColor = step.role ? ROLE_COLORS[step.role] ?? "#9aa2ae" : undefined;

  if (status === "running" && streaming) {
    return (
      <div
        className="chat-narr-step is-running"
        role="status"
        data-step-key={stepKey}
      >
        <div className="chat-narr-step-top">
          <span className="chat-step-spin" aria-hidden="true">
            ◐
          </span>
          <span className="chat-narr-step-label">{step.label}</span>
          {role && (
            <span data-testid="step-role-tag" className="chat-step-role" style={{ color: roleColor }}>
              {role}
            </span>
          )}
          <span className="chat-step-meta">
            <RunningElapsed at={step.at} />
          </span>
        </div>
        <div className="chat-narr-step-body">
          {step.input_summary && (
            <div className="chat-step-io-line">
              <strong>Input:</strong> {step.input_summary}
            </div>
          )}
          {liveText ? (
            <div className="chat-narr-live-draft">{liveText}</div>
          ) : (
            <div className="chat-step-io-line muted">
              {step.detail || "Working…"}
            </div>
          )}
        </div>
      </div>
    );
  }

  const ok = status !== "failed";
  const draftTestId =
    step.kind === "draft"
      ? superseded
        ? "draft-step-superseded"
        : "draft-step-current"
      : undefined;
  const rowContent = (
    <>
      <span className={`chat-step-mark ${ok ? "is-ok" : "is-err"}`} aria-hidden="true">
        {ok ? "✓" : "!"}
      </span>
      <span className="chat-narr-step-label">{step.label}</span>
      {step.kind === "draft" && step.attempt != null && (
        <span className="chat-step-attempt muted tiny">attempt {step.attempt}</span>
      )}
      {role && (
        <span data-testid="step-role-tag" className="chat-step-role" style={{ color: roleColor }}>
          {role}
        </span>
      )}
      {superseded && <span className="muted tiny">(superseded)</span>}
      {step.verdict && (
        <span
          data-testid="verdict-badge"
          className={`chat-step-verdict is-${step.verdict}`}
          style={{ color: VERDICT_COLORS[step.verdict] }}
        >
          {step.verdict}
        </span>
      )}
      <span className="chat-step-meta">
        {step.hit_count != null && step.input_tokens == null && (
          <span className="chat-step-hits">{step.hit_count} hits</span>
        )}
        {mode === "advanced" && step.input_tokens != null && <TokenChip step={step} />}
        <span className="chat-step-time">
          {step.duration_ms != null ? formatStepMs(step.duration_ms) : "—"}
        </span>
        {hasDetails && <span className="chat-step-caret">{open ? "▾" : "▸"}</span>}
      </span>
    </>
  );
  return (
    <div
      className={`chat-narr-step ${ok ? "is-done" : "is-failed"}${superseded ? " is-superseded" : ""}`}
      data-step-key={stepKey}
      data-testid={draftTestId}
    >
      {hasDetails ? (
        <button
          type="button"
          className="chat-narr-step-btn"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {rowContent}
        </button>
      ) : (
        <div className="chat-narr-step-btn">{rowContent}</div>
      )}
      {open && hasDetails && (
        <div className="chat-narr-step-detail">
          {(step.input_summary || step.detail) && (
            <div className="chat-step-io-line">
              <strong>Input:</strong> {step.input_summary || step.detail}
            </div>
          )}
          {(step.output_summary || (step.input_summary && step.detail)) && (
            <div className="chat-step-io-line">
              <strong>Output:</strong>{" "}
              {step.output_summary ||
                (step.input_summary ? step.detail : step.output_summary)}
            </div>
          )}
          {liveText && <div className="chat-narr-live-draft">{liveText}</div>}
        </div>
      )}
    </div>
  );
}

export function ChatNarrationStream({
  steps,
  segments,
  streaming,
  reasoningFallback = "",
  showReasoning = true,
  stopped = false,
  mode,
  liveTextById = {},
  rewrittenQuery = null,
  filtersText = null,
  metrics = null,
}: {
  steps: TraceStep[];
  segments?: NarrationSegment[];
  streaming: boolean;
  reasoningFallback?: string;
  showReasoning?: boolean;
  stopped?: boolean;
  mode: UiMode;
  liveTextById?: Record<string, string>;
  rewrittenQuery?: string | null;
  filtersText?: string | null;
  metrics?: TurnMetrics | null;
}) {
  const [expandedAfter, setExpandedAfter] = useState(false);

  const segs =
    segments && segments.length > 0
      ? segments
      : narrationFromStored(steps, reasoningFallback);
  const hasReasoning = segs.some((s) => s.kind === "reasoning" && s.text.length > 0);
  if (!streaming && steps.length === 0 && !hasReasoning && !rewrittenQuery && !filtersText) {
    return null;
  }

  const showFull = streaming || expandedAfter;

  let lastDraftKey = "";
  steps.forEach((s, i) => {
    if (s.kind === "draft") lastDraftKey = legacyStepKey(s, i);
  });
  const sumIn = steps.reduce((acc, s) => acc + (s.input_tokens ?? 0), 0);
  const sumOut = steps.reduce((acc, s) => acc + (s.output_tokens ?? 0), 0);
  const anyEst = steps.some((s) => s.tokens_estimated && s.input_tokens != null);
  const knownDur = steps.reduce((acc, s) => acc + (s.duration_ms ?? 0), 0);
  const totalMs = metrics && metrics.total_ms > 0 ? metrics.total_ms : knownDur;
  const showSumTok = mode === "advanced" && sumIn > 0;

  const summaryLabel = (
    <>
      <span className={stopped && !streaming ? "chat-l2-ok is-stopped" : "chat-l2-ok"} aria-hidden="true">
        {streaming ? "◐" : stopped ? "!" : "✓"}
      </span>
      <strong>
        {steps.length > 0
          ? `${steps.length} step${steps.length === 1 ? "" : "s"}`
          : "Reasoning"}
      </strong>
      <span className="chat-l2-state">{streaming ? "in progress" : stopped ? "stopped" : "completed"}</span>
      {totalMs > 0 && <span className="chat-step-time">· {formatStepMs(totalMs)}</span>}
      <span className="chat-l2-right">
        {showSumTok && (
          <span className="chat-step-tokens">
            {`${anyEst ? "~" : ""}↑ ${fmtK(sumIn)} ↓ ${fmtK(sumOut)}`}
          </span>
        )}
        <span className="chat-l2-trace">{showFull ? "Hide trace ▾" : "Show trace ▸"}</span>
      </span>
    </>
  );

  if (!showFull) {
    return (
      <div className="chat-narr-wrap is-collapsed">
        <button
          type="button"
          data-testid="l2-summary"
          className="chat-l2-summary"
          aria-expanded={false}
          onClick={() => setExpandedAfter(true)}
        >
          {summaryLabel}
        </button>
      </div>
    );
  }

  return (
    <div className="chat-narr-wrap">
      <button
        type="button"
        data-testid="l2-summary"
        className="chat-l2-summary"
        aria-expanded={true}
        disabled={streaming}
        onClick={() => setExpandedAfter(false)}
      >
        {summaryLabel}
      </button>
      <div className="chat-narr" data-testid="chat-narration">
        {mode === "advanced" && rewrittenQuery && (
          <p className="muted chat-rewritten">searched for: {rewrittenQuery}</p>
        )}
        {mode === "advanced" && filtersText && (
          <p className="muted chat-rewritten">filtered to: {filtersText}</p>
        )}
        {segs.map((seg, i) => {
          if (seg.kind === "reasoning") {
            if (!showReasoning || !seg.text) return null;
            return (
              <div key={`r-${i}`} className="chat-narr-reason" data-testid="narr-reason">
                {seg.text}
              </div>
            );
          }
          const st = resolveSegmentStep(steps, seg.stepId);
          if (!st) return null;
          const key = st.id && st.id.length > 0 ? st.id : seg.stepId;
          return (
            <StepCard
              key={`s-${seg.stepId}-${i}`}
              step={st}
              stepKey={seg.stepId}
              mode={mode}
              streaming={streaming}
              liveText={liveTextById[key] ?? (st.id ? liveTextById[st.id] : undefined)}
              superseded={
                st.kind === "draft" &&
                lastDraftKey !== "" &&
                legacyStepKey(st, steps.indexOf(st)) !== lastDraftKey
              }
            />
          );
        })}
        {steps.length === 0 && streaming && (
          <div className="chat-narr-step is-running" role="status">
            <span className="chat-step-spin" aria-hidden="true">
              ◐
            </span>{" "}
            Starting…
          </div>
        )}
      </div>
    </div>
  );
}
