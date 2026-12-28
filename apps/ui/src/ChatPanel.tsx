import { useEffect, useRef, useState } from "react";

import {
  chatStream,
  createChatThread,
  deleteChatThread,
  deleteMessagesFrom,
  documentThumbnailUrl,
  getThreadMessages,
  listChatThreads,
  metricsTotalTokens,
  renameChatThread,
  type ChatThread,
  type ChatMessage,
  type ChatTurn,
  type Citation,
  type QueryFilters,
  type RagAnswer,
  type RankedChunk,
  type TraceStep,
  type TurnMetrics,
  type MemorySource,
} from "./api";
import {
  loadMemoryRead,
  loadMemoryWrite,
  saveMemoryRead,
  saveMemoryWrite,
  subscribeMemoryPrefs,
} from "./memoryPrefs";
import { AuthImg } from "./AuthImg";
import { ChatActivityTimeline } from "./ChatActivityTimeline";
import { InfoHint } from "./InfoHint";
import { DocumentDetail } from "./DocumentDetail";
import { aggregateCitations } from "./DocumentsUsedBar";
import { ChatNarrationStream } from "./ChatNarrationStream";
import { ChatSpineLadder } from "./ChatSpineLadder";
import { DocumentBucket } from "./DocumentBucket";
import { PhoneConversationsFull } from "./PhoneConversationsFull";
import { useBackLayer } from "./backLayers";
import { AdvancedChatFavorite } from "./FavoriteInlineSelector";
import {
  narrationWithReasoning,
  narrationWithStep,
  upsertLiveStep,
  type NarrationSegment,
} from "./chatNarration";
import { Markdown } from "./Markdown";
import { keyboardOffsetPx, useMediaQuery } from "./hooks";
import { loadJSON, saveJSON } from "./persist";
import { speakAnswerAloud, stopSpeaking } from "./tts";
import {
  VoiceDictationSession,
  checkOnDeviceAvailability,
  getSpeechRecognitionConstructor,
  installOnDeviceLanguage,
  isVoiceLangCode,
  labelForLangCode,
  tagForCode,
  type OnDeviceStatus,
  type VoiceLangCode,
} from "./speechRecognition";
import type { UiMode } from "./mode";

const SIDEBAR_KEY = "doktok.chat.sidebarCollapsed";
// Remember the active thread so returning to Chat re-opens it instead of an empty panel.
const LAST_THREAD_KEY = "doktok.chat.lastThread";
// Chat level (Quick / Deep / Agentic); all stream. Persisted across sessions.
const CHAT_MODE_KEY = "doktok.chat.mode";
const VOICE_LANG_KEY = "doktok.voice.lang";
const VOICE_AUTOSEND_KEY = "doktok.voice.autosend";
const VOICE_ONDEVICE_KEY = "doktok.voice.ondevice";
const VOICE_TTS_KEY = "doktok.voice.tts";
const VOICE_HF_KEY = "doktok.voice.handsfree";
export type ChatMode = "quick" | "deep" | "agentic";
const CHAT_LEVEL_OPTIONS: Array<{ value: ChatMode; label: string; hint: string }> = [
  { value: "quick", label: "Quick", hint: "Quick · index, KG & memory" },
  { value: "deep", label: "Deep", hint: "Deep · RAG rerank + retries" },
  { value: "agentic", label: "Agentic", hint: "Agentic · tools, web & judge" },
];

const VOICE_LANG_OPTIONS: Array<{ code: VoiceLangCode; short: string; label: string }> = [
  { code: "de", short: "DE", label: "Deutsch" },
  { code: "en", short: "EN", label: "English" },
  { code: "ro", short: "RO", label: "Română" },
];

const MIC_ICON = (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="9" y="2" width="6" height="12" rx="3" />
    <path d="M5 10v1a7 7 0 0 0 14 0v-1" />
    <line x1="12" y1="18" x2="12" y2="22" />
  </svg>
);

export function migrateChatMode(v: unknown): ChatMode {
  if (v === "quick") return "quick";
  if (v === "deep" || v === "classic") return "deep";
  if (v === "agentic" || v === "agent" || v === "multi") return "agentic";
  return "deep";
}
// Composer draft: persist the unsent text in sessionStorage (tab-scoped, like personalAI's
// DRAFT_KEY) so it survives remount/reload. Cleared on successful send.
const DRAFT_KEY = "doktok.chat.composerDraft";

function loadDraft(): string {
  try { return sessionStorage.getItem(DRAFT_KEY) ?? ""; } catch { return ""; }
}

function saveDraft(v: string): void {
  try {
    if (v) sessionStorage.setItem(DRAFT_KEY, v);
    else sessionStorage.removeItem(DRAFT_KEY);
  } catch { /* best-effort */ }
}

/** The shared right rail: closed, a turn's sources, retrieve-only "explore" evidence, or a
 * document preview. */
type RailState =
  | { mode: "none" }
  | { mode: "sources"; turnIndex: number }
  | { mode: "explore"; query: string; citations: Citation[] }
  | { mode: "preview"; docId: string; from: "sources" | "citation"; turnIndex: number | null };

function fmtMs(ms: number): string {
  if (ms <= 0) return "0s";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

function fmtTokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}

/** Coarse relative label from an epoch-ms timestamp: "just now" / "Ns ago" / "Nm ago" / "Nh ago". */
function fmtRelTime(ts: number): string {
  const s = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

interface ExchangeVersion {
  answer: RagAnswer;
  reasoning?: string;
  steps?: TraceStep[];
  segments?: NarrationSegment[];
  stepLiveText?: Record<string, string>;
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  startedAt?: number;
  agentMode?: string | null;
}

interface Exchange {
  question: string;
  answer: RagAnswer;
  reasoning?: string;
  steps?: TraceStep[]; // live chronological trace; persisted with the assistant message
  segments?: NarrationSegment[];
  stepLiveText?: Record<string, string>;
  ranking?: RankedChunk[];
  metrics?: TurnMetrics | null;
  stopped?: boolean; // the user pressed Stop (or Esc) mid-stream
  startedAt?: number; // epoch-ms when the question was submitted (for relative timestamps)
  agentMode?: string | null;
  versions?: ExchangeVersion[]; // oldest -> newest, set once a turn has multiple versions
  activeVersion?: number;
}

/** The in-progress turn while tokens stream in. */
interface Streaming {
  question: string;
  answer: string;
  reasoning: string;
  steps: TraceStep[];
  segments?: NarrationSegment[];
  stepLiveText?: Record<string, string>;
  citations: Citation[];
  memories: MemorySource[];
  savedMemories: MemorySource[];
  rewrittenQuery: string | null;
  filters: QueryFilters | null;
  ranking: RankedChunk[];
  metrics: TurnMetrics | null;
  stopped: boolean;
  startedAt: number; // epoch-ms when the question was submitted
  voiceTtsLang?: VoiceLangCode;
  retryTurnIndex?: number; // when set, stream overlays this existing turn instead of appending
  agentMode?: string | null;
  failed?: boolean;
}

/** A unified view of either a completed exchange or the streaming turn, for rendering. */
interface TurnView {
  question: string;
  reasoning: string;
  steps: TraceStep[];
  segments?: NarrationSegment[];
  stepLiveText?: Record<string, string>;
  answer: string;
  citations: Citation[];
  memories: MemorySource[];
  savedMemories: MemorySource[];
  rewrittenQuery: string | null;
  filters: QueryFilters | null;
  grounded: boolean;
  streaming: boolean;
  ranking: RankedChunk[];
  metrics: TurnMetrics | null;
  stopped: boolean;
  startedAt?: number; // epoch-ms when the question was submitted
}

function legacyVersionOf(ex: Exchange): ExchangeVersion {
  return {
    answer: ex.answer,
    reasoning: ex.reasoning,
    steps: ex.steps,
    segments: ex.segments,
    stepLiveText: ex.stepLiveText,
    ranking: ex.ranking,
    metrics: ex.metrics,
    startedAt: ex.startedAt,
    agentMode: ex.agentMode ?? null,
  };
}

function currentVersionOf(ex: Exchange): ExchangeVersion {
  if (ex.versions && ex.versions.length > 0) {
    const idx = Math.max(0, Math.min(ex.activeVersion ?? ex.versions.length - 1, ex.versions.length - 1));
    return ex.versions[idx];
  }
  return legacyVersionOf(ex);
}

function exchangeHasAgentic(ex: Exchange): boolean {
  if (ex.agentMode === "agentic") return true;
  return (ex.versions ?? []).some((v) => v.agentMode === "agentic");
}

function exchangesFromMessages(messages: ChatMessage[]): Exchange[] {
  const restored: Exchange[] = [];
  for (let i = 0; i < messages.length; i++) {
    if (messages[i].role !== "user") continue;
    const reply = messages[i + 1]?.role === "assistant" ? messages[i + 1] : null;
    if (!reply && i === messages.length - 1) continue;
    const cur: ExchangeVersion = {
      answer: {
        answer: reply?.content ?? "",
        citations: reply?.citations ?? [],
        grounded: true,
        memories: reply?.memories ?? [],
      },
      reasoning: reply?.reasoning || undefined,
      steps: reply?.steps ?? [],
      ranking: reply?.ranking ?? [],
      metrics: reply?.metrics ?? null,
      agentMode: reply?.agent_mode ?? null,
    };
    const prior: ExchangeVersion[] = (reply?.previous_answers ?? []).map((v) => ({
      answer: {
        answer: v.content,
        citations: v.citations ?? [],
        grounded: true,
        memories: v.memories ?? [],
      },
      reasoning: v.reasoning || undefined,
      steps: v.steps ?? [],
      ranking: v.ranking ?? [],
      metrics: v.metrics ?? null,
      agentMode: v.agent_mode ?? null,
    }));
    const versions = prior.length ? [...prior, cur] : undefined;
    restored.push({
      question: messages[i].content,
      reasoning: cur.reasoning,
      steps: cur.steps,
      ranking: cur.ranking,
      metrics: cur.metrics,
      agentMode: cur.agentMode ?? null,
      startedAt: Date.parse(messages[i].created_at) || undefined,
      answer: cur.answer,
      ...(versions ? { versions, activeVersion: versions.length - 1 } : {}),
    });
    if (reply) i++;
  }
  return restored;
}

/** Render the inferred retrieval filters (category / date range) as a short readable phrase. */
function bucketTitleForQuestion(question: string): string {
  const cleaned = question.replace(/[?？]+\s*$/, "").trim();
  if (!cleaned) return "Relevant documents";
  return cleaned.length > 64 ? `${cleaned.slice(0, 61)}…` : cleaned;
}

function describeFilters(f: QueryFilters | null): string | null {
  if (!f) return null;
  const parts: string[] = [];
  if (f.category) parts.push(f.category);
  if (f.date_from || f.date_to) parts.push(`${f.date_from ?? "…"} → ${f.date_to ?? "…"}`);
  return parts.length ? parts.join(" · ") : null;
}

/** A compact source card: thumbnail + title + page + snippet + an importance bar. Clicking opens
 * the document. Mirrors the document-card style but slim, for the chat sources column. */
const SOURCE_KIND_LABELS: Record<string, string> = {
  passage: "Retrieved",
  graph: "Knowledge graph",
  document: "Document match",
  transaction: "Transaction",
  web: "Web",
};

function SourceCard({
  citation,
  rank,
  onOpen,
}: {
  citation: Citation;
  rank: number;
  onOpen?: (id: string) => void;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  const label = citation.original_filename ?? citation.title ?? citation.document_id.slice(0, 8);
  // Show the document title too (besides the filename) when it adds information.
  const subtitle =
    citation.title && citation.title !== citation.original_filename ? citation.title : null;
  const pct = citation.relevance != null ? Math.round(citation.relevance * 100) : null;
  // A qualitative strength word alongside the bar - friendlier than a bare number, and the score is
  // a rank-normalized relevance, not a raw cosine (UI/UX guidance).
  const strength = pct == null ? null : pct >= 80 ? "Strong" : pct >= 50 ? "Moderate" : "Weak";
  // How this source reached the model (ADR-0022) - shown as a small badge so multi-source agent
  // answers are legible (a retrieved passage vs a knowledge-graph link vs a counted document).
  const kindLabel = SOURCE_KIND_LABELS[citation.source_kind ?? ""] ?? null;
  const cardBody = (
    <>
        {pct != null && (
          <span className="chat-source-meter">
            <span
              className="importance-bar"
              role="meter"
              aria-valuenow={pct}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label={`Relevance ${pct} percent, rank ${rank}`}
            >
              <span className="importance-fill" style={{ width: `${pct}%` }} />
            </span>
            <span className="importance-label muted">
              {strength} match &middot; {pct}% &middot; #{rank}
            </span>
          </span>
        )}
        <span className="chat-source-main">
          {imgFailed || citation.url ? (
            <span className="chat-source-thumb chat-source-thumb-fallback">
              {citation.url ? "WEB" : "DOC"}
            </span>
          ) : (
            <AuthImg
              cached
              className="chat-source-thumb"
              src={documentThumbnailUrl(citation.document_id)}
              alt=""
              loading="lazy"
              onError={() => setImgFailed(true)}
            />
          )}
          <span className="chat-source-body">
            <span className="chat-source-title">
              <em className="source-rank" aria-hidden="true">#{rank}</em>
              [{citation.index}] {label}
              {citation.page_start ? <span className="muted"> p.{citation.page_start}</span> : null}
              {kindLabel && <span className="chat-source-kind">{kindLabel}</span>}
            </span>
            {subtitle && <span className="chat-source-doctitle">{subtitle}</span>}
            {citation.snippet && <span className="snippet">{citation.snippet}</span>}
          </span>
        </span>
      </>
  );
  return (
    <li>
      {citation.url ? (
        <a
          className="chat-source-card link-button"
          href={citation.url}
          target="_blank"
          rel="noopener noreferrer"
          title={`Open ${label} (web)`}
        >
          {cardBody}
        </a>
      ) : (
        <button
          type="button"
          className="chat-source-card link-button"
          onClick={() => onOpen?.(citation.document_id)}
          disabled={!onOpen}
          title={`Open ${label}`}
        >
          {cardBody}
        </button>
      )}
    </li>
  );
}

/** The ranked source cards (most relevant first), shown inside the shared right rail (M8). */
function SourcesList({
  citations,
  onOpenDocument,
}: {
  citations: Citation[];
  onOpenDocument?: (id: string) => void;
}) {
  const ranked = [...citations].sort((a, b) => {
    const ac = a.cited === false ? 1 : 0;
    const bc = b.cited === false ? 1 : 0;
    return ac !== bc ? ac - bc : (b.relevance ?? 0) - (a.relevance ?? 0);
  });
  return (
    <ol className="chat-source-list">
      {ranked.map((c, i) => (
        <SourceCard key={c.chunk_id} citation={c} rank={i + 1} onOpen={onOpenDocument} />
      ))}
    </ol>
  );
}

/** Collapsed-by-default context breakdown under the assistant answer footer (personalAI
 * MessageContext parity). Shows per-turn context window composition from turn.metrics.context. */
function InlineContextDisclosure({ metrics }: { metrics: TurnMetrics | null }): React.ReactElement | null {
  const [open, setOpen] = useState(false);

  const segs = metrics?.context ?? [];
  const limit = metrics?.context_limit ?? 0;
  if (segs.length === 0) return null;

  const total = segs.reduce((s, x) => s + x.tokens, 0);
  const pct = limit > 0 ? Math.round((total / limit) * 100) : null;
  const summary = `Context (~${fmtTokens(total)} tok${pct != null ? `, ${pct}%` : ""})`;

  return (
    <div className="chat-inline-context" data-testid="inline-context">
      <button
        type="button"
        className="chat-inline-context-toggle"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-label={open ? "Collapse context breakdown" : "Show context breakdown"}
      >
        {open ? "▾" : "▸"} {summary}
      </button>
      {open && (
        <div className="chat-inline-context-body">
          <ul className="chat-inline-context-segs">
            {segs.map((seg) => (
              <li key={seg.label}>
                <span>{seg.label}</span>
                <span>~{fmtTokens(seg.tokens)}</span>
              </li>
            ))}
          </ul>
          {pct != null && (
            <p className="muted chat-inline-context-total">
              {fmtTokens(total)} / {fmtTokens(limit)} tokens ({pct}% of budget)
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** The per-turn ranked candidate chunks (M8 #4/#7): winners first, with RRF score + rank %. */
function InlineSourcesS1({
  citations,
  onOpenDocument,
}: {
  citations: Citation[];
  onOpenDocument?: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const hasCitedFlags = citations.some((c) => c.cited !== undefined);
  const ordered = hasCitedFlags
    ? [...citations].sort((a, b) => (a.cited === false ? 1 : 0) - (b.cited === false ? 1 : 0))
    : citations;
  const rows = aggregateCitations(ordered);
  const citedDocIds = new Set(
    citations.filter((c) => c.cited !== false).map((c) => c.document_id),
  );
  const webUrlByDoc = new Map<string, string>(
    citations
      .filter((c) => typeof c.url === "string" && c.url.length > 0)
      .map((c) => [c.document_id, c.url as string]),
  );
  if (rows.length === 0) return null;
  const bestSnippet = (docId: string): string => {
    const cs = citations.filter((c) => c.document_id === docId);
    cs.sort((a, b) => (b.relevance ?? 0) - (a.relevance ?? 0));
    return cs[0]?.snippet ?? "";
  };
  return (
    <div className="chat-s1-sources">
      <button
        type="button"
        className="chat-s1-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span aria-hidden="true">{open ? "▾" : "▸"}</span>
        <span>Sources</span>
        <strong>{rows.length}</strong>
        <span className="muted">{rows.length === 1 ? "document" : "documents"}</span>
      </button>
      {open && (
        <div className="chat-s1-list" role="region" aria-label="Used sources">
          {rows.map((r) => {
            const pct = r.bestRelevance != null ? Math.round(r.bestRelevance * 100) : null;
            const strength =
              pct == null ? null : pct >= 80 ? "Strong" : pct >= 50 ? "Moderate" : "Weak";
            const snippet = bestSnippet(r.document_id);
            const webUrl = webUrlByDoc.get(r.document_id);
            const metaBase =
              r.dominantKind === "web"
                ? "Web source"
                : strength && pct != null
                  ? `${strength} · ${pct}% match`
                  : "Document source";
            const rowBody = (
              <>
                <div className="chat-s1-doc-top">
                  <span className="chat-s1-name">{r.displayTitle}</span>
                  {r.pageStart != null && <span className="chat-s1-page muted">p.{r.pageStart}</span>}
                </div>
                <div className="chat-s1-meta muted">
                  {metaBase}
                  {r.passageCount > 1 ? ` · ${r.passageCount} passages` : ""}
                  {hasCitedFlags
                    ? citedDocIds.has(r.document_id)
                      ? " · cited"
                      : " · also retrieved"
                    : ""}
                </div>
                {pct != null && (
                  <span
                    className="chat-s1-meter"
                    role="meter"
                    aria-valuenow={pct}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-label={`${r.displayTitle} relevance ${pct}%`}
                  >
                    <span className="chat-s1-fill" style={{ width: `${pct}%` }} />
                  </span>
                )}
                {snippet && <div className="chat-s1-snippet muted">{snippet}</div>}
              </>
            );
            return (
              <div key={r.document_id} className="chat-s1-row">
                <span className="chat-s1-letter" aria-hidden="true">
                  {r.displayTitle.slice(0, 1).toUpperCase() || "D"}
                </span>
                {webUrl ? (
                  <a
                    className="chat-s1-doc-btn"
                    href={webUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={`${r.fullTitle} — open web source in new tab`}
                  >
                    {rowBody}
                  </a>
                ) : (
                  <button
                    type="button"
                    className="chat-s1-doc-btn"
                    disabled={!onOpenDocument}
                    title={`${r.fullTitle} — open document preview`}
                    onClick={() => onOpenDocument?.(r.document_id)}
                  >
                    {rowBody}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function AnswerBlock({
  turn,
  onOpenDocument,
  onEdit,
  onDelete,
  onCopyQuestion,
  canModify = false,
  showReasoning = true,
  turnsToRemove = 1,
  mode,
  showDeepDive = false,
  deepDiveDisabled = false,
  onDeepDive,
  versionCount = 1,
  versionIndex,
  onVersionChange,
}: {
  turn: TurnView;
  onOpenDocument?: (id: string) => void;
  onEdit?: () => void;
  onDelete?: () => void;
  onCopyQuestion?: () => void;
  canModify?: boolean;
  showReasoning?: boolean;
  turnsToRemove?: number;
  mode: UiMode;
  showDeepDive?: boolean;
  deepDiveDisabled?: boolean;
  onDeepDive?: () => void;
  versionCount?: number;
  versionIndex?: number;
  onVersionChange?: (index: number) => void;
}) {
  const [questionExpanded, setQuestionExpanded] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [confirmingEdit, setConfirmingEdit] = useState(false);
  const confirmCancelRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (confirmingDelete || confirmingEdit) confirmCancelRef.current?.focus();
  }, [confirmingDelete, confirmingEdit]);
  const isLongQuestion = turn.question.length > 200;
  const citeMap = new Map(turn.citations.map((c) => [c.index, c.document_id]));
  const citationIndices = new Set(turn.citations.map((c) => c.index));
  const ungrounded = !turn.grounded && turn.citations.length === 0;
  const onCitationClick =
    onOpenDocument && citeMap.size > 0
      ? (index: number) => {
          const docId = citeMap.get(index);
          if (docId) onOpenDocument(docId);
        }
      : undefined;

  return (
    <div className={mode === "simple" ? "chat-answer-block chat-b-turn cs-simple-turn" : "chat-answer-block chat-b-turn"}>
      <div className="chat-user-bubble">
        <p
          className={`chat-question${isLongQuestion && !questionExpanded ? " is-clamped" : ""}`}
          title={turn.question}
        >
          {turn.question}
        </p>
        <div className="chat-q-actions-row">
          <button
            type="button"
            className="chat-collapse-toggle"
            aria-expanded={!collapsed}
            aria-label={collapsed ? "Expand answer" : "Collapse answer"}
            disabled={!!turn.streaming}
            onClick={() => setCollapsed((c) => !c)}
          >
            {collapsed ? "▸" : "▾"}
          </button>
          {!turn.streaming && turn.startedAt && (
            <time
              className="chat-turn-time muted"
              dateTime={new Date(turn.startedAt).toISOString()}
              title={new Date(turn.startedAt).toLocaleString()}
            >
              {fmtRelTime(turn.startedAt)}
            </time>
          )}
          {canModify && !turn.streaming && onCopyQuestion && (
            <button
              type="button"
              className="chat-q-action link-button"
              aria-label="Copy to composer"
              title="Copy question to composer for re-ask"
              onClick={onCopyQuestion}
            >
              &#8617;
            </button>
          )}
          {canModify && !turn.streaming && onEdit && (
            <button
              type="button"
              className="chat-q-action link-button"
              aria-label="Edit this question and resubmit"
              title="Edit & resubmit"
              onClick={() => setConfirmingEdit(true)}
            >
              &#9998;
            </button>
          )}
          {canModify && !turn.streaming && onDelete && (
            <button
              type="button"
              className="chat-q-action link-button"
              aria-label="Delete this question and everything after it"
              title="Delete from here"
              onClick={() => setConfirmingDelete(true)}
            >
              &times;
            </button>
          )}
        </div>
        {isLongQuestion && (
          <button
            type="button"
            className="chat-question-expand"
            onClick={() => setQuestionExpanded((e) => !e)}
            aria-expanded={questionExpanded}
          >
            {questionExpanded ? "Show less" : "Show more"}
          </button>
        )}
        {confirmingDelete && canModify && (
          <div className="chat-q-confirm chat-q-confirm--delete" role="dialog" aria-label="Confirm delete">
            <span className="chat-q-confirm-text">
              {turnsToRemove === 1
                ? "Delete this question and its answer? This can't be undone."
                : `Delete this and ${turnsToRemove - 1} later turn(s)? This can't be undone.`}
            </span>
            <button
              type="button"
              className="chat-q-confirm-btn chat-q-confirm-btn--danger"
              onClick={() => { setConfirmingDelete(false); onDelete?.(); }}
            >
              Delete {turnsToRemove} turn{turnsToRemove === 1 ? "" : "s"}
            </button>
            <button
              type="button"
              ref={confirmCancelRef}
              className="chat-q-confirm-btn"
              onClick={() => setConfirmingDelete(false)}
            >
              Cancel
            </button>
          </div>
        )}
        {confirmingEdit && canModify && (
          <div className="chat-q-confirm" role="dialog" aria-label="Confirm edit">
            <span className="chat-q-confirm-text">
              {turnsToRemove === 1
                ? "Resubmit will replace this question's current answer."
                : `Resubmit will remove ${turnsToRemove - 1} later turn(s) and their answers.`}
            </span>
            <button
              type="button"
              className="chat-q-confirm-btn"
              onClick={() => { setConfirmingEdit(false); onEdit?.(); }}
            >
              Edit &amp; resubmit
            </button>
            <button
              type="button"
              ref={confirmCancelRef}
              className="chat-q-confirm-btn"
              onClick={() => setConfirmingEdit(false)}
            >
              Cancel
            </button>
          </div>
        )}
      </div>
      {!collapsed && (
        <div className="chat-b-ai">
          {mode === "advanced" && (
            <div className="chat-ai-head">
              <span className="chat-ai-avatar" aria-hidden="true">D</span>
              <span className="chat-turn-who chat-turn-who--ai">DokTok</span>
            </div>
          )}
          {mode === "simple" ? (
            <ChatSpineLadder
              steps={turn.steps}
              liveTextById={turn.stepLiveText}
              streaming={turn.streaming}
            />
          ) : (
          <ChatNarrationStream
            steps={turn.steps}
            segments={turn.segments}
            streaming={turn.streaming}
            reasoningFallback={turn.reasoning}
            showReasoning={mode === "advanced" && showReasoning}
            stopped={turn.stopped}
            mode={mode}
            liveTextById={turn.stepLiveText}
            rewrittenQuery={turn.rewrittenQuery}
            filtersText={describeFilters(turn.filters)}
            metrics={turn.metrics}
          />
          )}
          <div
            className={!ungrounded || turn.streaming ? "answer" : "answer empty"}
            aria-live={turn.streaming ? "polite" : undefined}
            aria-atomic={turn.streaming ? "false" : undefined}
          >
            <Markdown citationIndices={citationIndices} onCitationClick={onCitationClick}>
              {turn.answer}
            </Markdown>
            {turn.streaming && turn.answer.length > 0 && (
              <span className="chat-caret" aria-hidden="true" />
            )}
          </div>
          {!turn.streaming && ungrounded && !turn.stopped && (
            <p role="status" className="banner-warning">
              This answer isn&apos;t grounded in your documents - no supporting sources were found, so
              treat it with caution.
            </p>
          )}
          {!turn.streaming && turn.stopped && (
            <p role="note" className="chat-stopped">
              Generation stopped.
            </p>
          )}
          {mode === "simple" ? (
            <>
              {!turn.streaming && turn.citations.length > 0 && (
                <DocumentBucket
                  citations={turn.citations}
                  title={bucketTitleForQuestion(turn.question)}
                  question={turn.question}
                  answer={turn.answer}
                  savedMemories={turn.savedMemories}
                  onOpenDocument={onOpenDocument}
                />
              )}
              {!turn.streaming && turn.citations.length === 0 && turn.memories.length > 0 && (
                <p className="cs-memory-note muted">Answered from memory</p>
              )}
            </>
          ) : (
            <>
              <MemorySourcesStrip memories={turn.memories} savedMemories={turn.savedMemories} />
              {!turn.streaming && <InlineSourcesS1 citations={turn.citations} onOpenDocument={onOpenDocument} />}
              {!turn.streaming && turn.citations.length > 0 && (
                <AdvancedChatFavorite
                  citations={turn.citations}
                  question={turn.question}
                  answer={turn.answer}
                />
              )}
            </>
          )}
          {mode === "advanced" && !turn.streaming && turn.metrics && metricsTotalTokens(turn.metrics) > 0 && (
            <p
              className="muted chat-usage"
              title={`${turn.metrics.prompt_tokens ?? 0} prompt + ${turn.metrics.answer_tokens ?? 0} reply = ${metricsTotalTokens(turn.metrics)} tokens in ${fmtMs(turn.metrics.total_ms ?? 0)}`}
            >
              {turn.metrics.estimated ? "~" : ""}
              {fmtTokens(metricsTotalTokens(turn.metrics))} tok ·{" "}
              {fmtMs(turn.metrics.total_ms ?? 0)}
            </p>
          )}
          {mode === "advanced" && !turn.streaming && (
            <InlineContextDisclosure metrics={turn.metrics} />
          )}
          {!turn.streaming && ((showDeepDive && onDeepDive) || (versionCount ?? 1) > 1) && (
            <div className="chat-inv-footer">
              {showDeepDive && onDeepDive && (
                <button
                  type="button"
                  className="chat-inv-btn"
                  disabled={deepDiveDisabled}
                  aria-label="Deep dive"
                  title="Deep dive: run Agentic (tools + judge) on this question — shortcut ⌘/Ctrl+Shift+Enter"
                  onClick={onDeepDive}
                >
                  Deep dive
                </button>
              )}
              {(versionCount ?? 1) > 1 && versionIndex != null && (
                <span className="chat-ver-pager" role="group" aria-label="Answer versions">
                  <button
                    type="button"
                    disabled={versionIndex <= 0}
                    aria-label="Previous answer version"
                    title="Previous answer version"
                    onClick={() => onVersionChange?.(versionIndex - 1)}
                  >
                    ‹
                  </button>
                  <span>{versionIndex + 1}/{versionCount}</span>
                  <button
                    type="button"
                    disabled={versionIndex >= (versionCount ?? 1) - 1}
                    aria-label="Next answer version"
                    title="Next answer version"
                    onClick={() => onVersionChange?.(versionIndex + 1)}
                  >
                    ›
                  </button>
                </span>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function MemorySourcesStrip({
  memories,
  savedMemories,
}: {
  memories: MemorySource[];
  savedMemories: MemorySource[];
}) {
  const [open, setOpen] = useState(false);
  if (memories.length === 0 && savedMemories.length === 0) return null;
  return (
    <div className="chat-mem-strip">
      {memories.length > 0 && (
        <button
          type="button"
          className="chat-mem-chip"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          Memory used ({memories.length})
        </button>
      )}
      {savedMemories.length > 0 && (
        <button
          type="button"
          className="chat-mem-saved-chip"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          Saved to memory ({savedMemories.length})
        </button>
      )}
      {open && (
        <div className="chat-mem-panel" role="region" aria-label="Memory sources">
          {memories.length > 0 && (
            <div>
              <h5 className="chat-mem-panel-title">Memories used as personal context</h5>
              <ul>
                {memories.map((m) => (
                  <li key={m.id}>{m.text}</li>
                ))}
              </ul>
            </div>
          )}
          {savedMemories.length > 0 && (
            <div>
              <h5 className="chat-mem-panel-title">Saved to memory this turn</h5>
              <ul>
                {savedMemories.map((m) => (
                  <li key={m.id}>{m.text}</li>
                ))}
              </ul>
            </div>
          )}
          <a className="chat-mem-manage-link" href="#/memory">
            Manage memories
          </a>
        </div>
      )}
    </div>
  );
}

/** One thread row, with inline rename (double-click the title or the pencil). */
function ThreadRow({
  thread,
  active,
  streaming,
  unread,
  onResume,
  onDelete,
  onRename,
}: {
  thread: ChatThread;
  active: boolean;
  streaming: boolean;
  unread: boolean;
  onResume: (id: string) => void;
  onDelete: (id: string) => void;
  onRename: (id: string, title: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(thread.title);
  const inputRef = useRef<HTMLInputElement>(null);
  const label = thread.title || "Untitled conversation";

  useEffect(() => {
    if (editing) inputRef.current?.focus();
  }, [editing]);

  function startEditing() {
    setDraft(thread.title);
    setEditing(true);
  }

  function commit() {
    const next = draft.trim();
    setEditing(false);
    if (next && next !== thread.title) onRename(thread.id, next);
    else setDraft(thread.title);
  }

  if (editing) {
    return (
      <li className={active ? "active" : undefined}>
        <input
          ref={inputRef}
          className="chat-thread-rename"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") commit();
            if (e.key === "Escape") {
              setDraft(thread.title);
              setEditing(false);
            }
          }}
          aria-label={`Rename conversation ${label}`}
        />
      </li>
    );
  }

  return (
    <li className={active ? "active" : undefined}>
      <button
        type="button"
        className="chat-thread-item"
        onClick={() => onResume(thread.id)}
        onDoubleClick={startEditing}
        title={label}
      >
        {streaming && (
          <span
            className="chat-thread-spinner"
            role="status"
            aria-label="Generating in the background"
          />
        )}
        {!streaming && unread && <span className="chat-thread-unread" aria-label="Unread reply" />}
        <span className="chat-thread-title">{label}</span>
        <span className="muted chat-thread-meta">{thread.message_count}</span>
      </button>
      <button
        type="button"
        className="chat-thread-rename-btn"
        aria-label={`Rename conversation ${label}`}
        title="Rename"
        onClick={startEditing}
      >
        &#9998;
      </button>
      <button
        type="button"
        className="chat-thread-delete"
        aria-label={`Delete conversation ${label}`}
        title="Delete"
        onClick={() => onDelete(thread.id)}
      >
        &times;
      </button>
    </li>
  );
}

/** The saved-conversations sidebar (M6.4 #248): resume, rename, or delete past threads, start a new
 * one, or collapse the whole rail. */
function ThreadList({
  threads,
  activeId,
  streamingIds,
  unreadIds,
  collapsed,
  onToggleCollapse,
  onResume,
  onDelete,
  onRename,
  onNew,
}: {
  threads: ChatThread[];
  activeId: string | null;
  streamingIds: Set<string>;
  unreadIds: Set<string>;
  collapsed: boolean;
  onToggleCollapse: () => void;
  onResume: (id: string) => void;
  onDelete: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onNew: () => void;
}) {
  const [filterText, setFilterText] = useState("");
  const q = filterText.trim().toLowerCase();
  const filteredThreads = q ? threads.filter((th) => (th.title || "Untitled conversation").toLowerCase().includes(q)) : threads;

  if (collapsed) {
    // personalAI parity: a small top-aligned text button "Conversations ›" (not an icon strip).
    return (
      <aside className="chat-threads chat-threads-collapsed" aria-label="Conversations">
        <button
          type="button"
          className="chat-threads-toggle-text"
          onClick={onToggleCollapse}
          aria-label="Expand conversations"
          title="Show conversations"
        >
          &#8250;
        </button>
      </aside>
    );
  }
  return (
    <aside className="chat-threads" aria-label="Conversations">
      {/* Header: title (left) + a thin "‹" collapse toggle (right), like personalAI's ChatsPanel. */}
      <div className="chat-threads-head">
        <strong className="chat-threads-title">Chats</strong>
        <button
          type="button"
          className="chat-threads-toggle-text"
          onClick={onToggleCollapse}
          aria-label="Collapse conversations"
          title="Collapse conversations"
        >
          &#8249;
        </button>
      </div>
      <button type="button" className="chat-thread-new" onClick={onNew}>
        + New conversation
      </button>
      <input
        type="search"
        className="chat-thread-filter"
        aria-label="Filter conversations"
        placeholder="Filter conversations…"
        value={filterText}
        onChange={(e) => setFilterText(e.target.value)}
      />
      <ol className="chat-thread-list">
        {filteredThreads.map((t) => (
          <ThreadRow
            key={t.id}
            thread={t}
            active={t.id === activeId}
            streaming={streamingIds.has(t.id)}
            unread={unreadIds.has(t.id) && t.id !== activeId}
            onResume={onResume}
            onDelete={onDelete}
            onRename={onRename}
          />
        ))}
        {threads.length === 0 && (
          <li className="muted chat-thread-empty">No saved conversations yet.</li>
        )}
        {threads.length > 0 && filteredThreads.length === 0 && (
          <li className="muted chat-thread-empty">No matching conversations</li>
        )}
      </ol>
    </aside>
  );
}

export function ChatPanel({
  onOpenDocument,
  active = true,
  onBackgroundDone,
  mode = "advanced",
  newConversationNonce = 0,
}: {
  onOpenDocument?: (id: string) => void;
  active?: boolean; // false when the Chat tab is not the visible one
  onBackgroundDone?: () => void; // called when a streamed answer finishes while inactive (off-tab)
  mode?: UiMode;
  newConversationNonce?: number; // increments to request a fresh conversation (#1118)
}) {
  const [question, setQuestion] = useState(() => loadDraft());
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [streaming, setStreaming] = useState<Streaming | null>(null);
  const [showReasoning, setShowReasoning] = useState(true);
  // Chat level (#942): Quick (fast multilingual), Deep (RAG+KAG+rerank), Agentic (tools+judge).
  const [chatMode, setChatMode] = useState<ChatMode>(() =>
    migrateChatMode(loadJSON<unknown>(CHAT_MODE_KEY, "deep")),
  );
  useEffect(() => {
    saveJSON(CHAT_MODE_KEY, chatMode);
  }, [chatMode]);
  // Persist the composer draft so it survives remount or page reload (clears on successful send).
  useEffect(() => {
    saveDraft(question);
  }, [question]);
  // Long-term memory (ADR-0027): split recall vs auto-learn controls, persisted per user and
  // synced live with the Memory manager panel. Incognito overrides both off for this conversation.
  const [memoryRead, setMemoryRead] = useState(loadMemoryRead);
  const [memoryWrite, setMemoryWrite] = useState(loadMemoryWrite);
  useEffect(
    () =>
      subscribeMemoryPrefs(() => {
        setMemoryRead(loadMemoryRead());
        setMemoryWrite(loadMemoryWrite());
      }),
    [],
  );
  // Incognito (personalAI parity): this conversation is not persisted - no thread is created (the
  // backend is stateless without a thread_id) and nothing is stored or recalled from memory.
  const [incognito, setIncognito] = useState(false);
  // Voice mode Option E (user choice): orb stage, auto-send default on, TTS default on, loop off.
  const [voiceLang, setVoiceLang] = useState<VoiceLangCode>(() => {
    const saved = loadJSON<string>(VOICE_LANG_KEY, "de");
    return isVoiceLangCode(saved) ? saved : "de";
  });
  const [autoSendVoice, setAutoSendVoice] = useState<boolean>(() =>
    loadJSON<boolean>(VOICE_AUTOSEND_KEY, true),
  );
  const [ttsEnabled, setTtsEnabled] = useState<boolean>(() =>
    loadJSON<boolean>(VOICE_TTS_KEY, true),
  );
  const [handsFree, setHandsFree] = useState<boolean>(() =>
    loadJSON<boolean>(VOICE_HF_KEY, false),
  );
  // Input method (Epic #848 Variant 1): default to Write so text composer is ready immediately.
  const [typeInstead, setTypeInstead] = useState(true);
  const [voiceLiveText, setVoiceLiveText] = useState("");
  const [voicePickerOpen, setVoicePickerOpen] = useState(false);
  const voicePickerRef = useRef<HTMLDivElement>(null);
  const [voiceInterim, setVoiceInterim] = useState("");
  const [lastVoiceAnswer, setLastVoiceAnswer] = useState("");
  const [lastVoiceLang, setLastVoiceLang] = useState<VoiceLangCode | null>(null);
  const [narrating, setNarrating] = useState(false);
  const narratingRef = useRef(false);
  narratingRef.current = narrating;
  const [ttsNotice, setTtsNotice] = useState<string | null>(null);
  const ttsNoticeTimerRef = useRef<number | null>(null);
  const [preferOnDevice, setPreferOnDevice] = useState<boolean>(() =>
    loadJSON<boolean>(VOICE_ONDEVICE_KEY, false),
  );
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [draftVoiceLang, setDraftVoiceLang] = useState<string | null>(null);
  const [onDeviceStatus, setOnDeviceStatus] = useState<OnDeviceStatus | null>(null);
  const [onDeviceBusy, setOnDeviceBusy] = useState(false);
  const voiceSessionRef = useRef<VoiceDictationSession | null>(null);
  const voiceFatalRef = useRef(false);
  const voiceStateRef = useRef({ autoSendVoice, voiceLang, streaming: null as unknown });
  voiceStateRef.current = { autoSendVoice, voiceLang, streaming };
  const ttsEnabledRef = useRef(ttsEnabled);
  ttsEnabledRef.current = ttsEnabled;
  const handsFreeRef = useRef(handsFree);
  handsFreeRef.current = handsFree;
  const startVoiceIdleRef = useRef<(() => void) | null>(null);
  const askRef = useRef<(
    (e?: { preventDefault?: () => void }, opts?: { text?: string; queryLanguage?: string; ttsLang?: VoiceLangCode }) => void
  ) | null>(null);

  useEffect(() => {
    return () => {
      voiceSessionRef.current?.dispose();
      voiceSessionRef.current = null;
      if (ttsNoticeTimerRef.current !== null) window.clearTimeout(ttsNoticeTimerRef.current);
      stopSpeaking();
    };
  }, []);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [mobileThreadsOpen, setMobileThreadsOpen] = useState(false);
  const [mobileRailSheetOpen, setMobileRailSheetOpen] = useState(false);
  const isPhoneLayout = useMediaQuery("(max-width: 820px)");
  const closeMobileThreadsLayer = useBackLayer(
    mobileThreadsOpen,
    () => setMobileThreadsOpen(false),
    "chat-conversations",
  );
  const closeMobileRailSheetLayer = useBackLayer(
    isPhoneLayout && mobileRailSheetOpen,
    () => {
      setRail({ mode: "none" });
      setActivityOpen(false);
      setMobileRailSheetOpen(false);
    },
    "chat-sheet",
  );
  useEffect(() => {
    if (!optionsOpen && !mobileThreadsOpen && !mobileRailSheetOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOptionsOpen(false);
        if (mobileThreadsOpen) closeMobileThreadsLayer();
        if (mobileRailSheetOpen) closeMobileRailSheetLayer();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [optionsOpen, mobileThreadsOpen, mobileRailSheetOpen, closeMobileThreadsLayer, closeMobileRailSheetLayer]);
  const pageRef = useRef<HTMLElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(Math.max(el.scrollHeight, 32), 120)}px`;
  }, [question, isPhoneLayout]);
  useEffect(() => {
    const vv = window.visualViewport;
    const el = pageRef.current;
    if (!vv || !el) return;
    const update = () => {
      el.style.setProperty(
        "--chat-kb-inset",
        `${keyboardOffsetPx(vv.height, vv.offsetTop, window.innerHeight)}px`,
      );
    };
    update();
    vv.addEventListener("resize", update);
    vv.addEventListener("scroll", update);
    return () => {
      vv.removeEventListener("resize", update);
      vv.removeEventListener("scroll", update);
    };
  }, []);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  // Per-thread background streaming: a conversation keeps streaming (and persists) when you switch
  // to another one. These track which threads are mid-stream (sidebar spinner) and which finished
  // while you were away (sidebar unread dot, cleared when you open them).
  const [streamingThreads, setStreamingThreads] = useState<Set<string>>(new Set());
  const [unreadThreads, setUnreadThreads] = useState<Set<string>>(new Set());
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() =>
    loadJSON(SIDEBAR_KEY, false),
  );
  // The shared right rail: a turn's Sources list, or a document Preview (M8). One at a time.
  const [rail, setRail] = useState<RailState>({ mode: "none" });
  // Persistent right pane collapse state (independent of rail content mode).
  const [activityOpen, setActivityOpen] = useState(false);
  // Live accumulator + abort controller PER thread key, so a background stream survives a switch.
  const liveRef = useRef<Map<string, Streaming>>(new Map());
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  // Latest thread id for the streaming callbacks (state is captured stale in the closure).
  const threadRef = useRef<string | null>(null);
  // Latest `active` for the async completion handler (props are captured stale in the closure).
  const activeRef = useRef(active);
  useEffect(() => {
    activeRef.current = active;
  }, [active]);

  function refreshThreads() {
    listChatThreads()
      .then(setThreads)
      .catch(() => undefined); // the thread list is a convenience; never break chat on its failure
  }

  useEffect(refreshThreads, []);

  // Support #/chat?thread=<id> deep links (e.g. "Source chat" links in the Memory manager).
  const didDeepLinkThread = useRef(false);
  useEffect(() => {
    if (didDeepLinkThread.current) return;
    const q = window.location.hash.split("?")[1] ?? "";
    const targetId = new URLSearchParams(q).get("thread");
    if (targetId) {
      didDeepLinkThread.current = true;
      didAutoResume.current = true; // deep link wins over last-opened thread auto-resume
      resume(targetId);
    }
  }, []);

  // Restore the last active thread on return so Chat doesn't come back to an empty panel. The id is
  // captured at mount (before the persist effect below can overwrite it) and resumed once the thread
  // list confirms it still exists. Runs at most once, and never overrides an already-open thread.
  const lastThreadOnMount = useRef<string | null>(loadJSON<string | null>(LAST_THREAD_KEY, null));
  const didAutoResume = useRef(false);
  useEffect(() => {
    if (didAutoResume.current) return;
    const last = lastThreadOnMount.current;
    if (!last || threadId !== null) {
      didAutoResume.current = true;
      return;
    }
    if (!threads.some((t) => t.id === last)) return; // wait for the list; skip if it was deleted
    didAutoResume.current = true;
    resume(last);
  }, [threads, threadId]);

  // Persist the active thread id (stores null when starting a fresh chat).
  useEffect(() => {
    saveJSON(LAST_THREAD_KEY, threadId);
  }, [threadId]);

  // Esc stops the in-flight turn (mirrors the Stop button). Only bound while streaming.
  useEffect(() => {
    if (streaming === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") stop();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [streaming]);

  // Jump-to-latest: track scroll position on the transcript <ol> itself (the scroll container).
  // IntersectionObserver on a sentinel outside the <ol> would not fire once the <ol> scrolls
  // internally — the sentinel never leaves the viewport.
  const transcriptRef = useRef<HTMLOListElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  function handleTranscriptScroll(e: React.UIEvent<HTMLOListElement>) {
    const el = e.currentTarget;
    setAtBottom(el.scrollTop + el.clientHeight >= el.scrollHeight - 80);
  }
  function scrollTranscriptToBottom(smooth = false) {
    const el = transcriptRef.current;
    if (!el || typeof el.scrollTo !== "function") return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "instant" });
    setAtBottom(true); // we are now at the end; the scroll handler won't fire when not scrollable
  }
  const simpleLiveChars =
    mode === "simple" && streaming
      ? Object.values(streaming.stepLiveText ?? {}).reduce((n, txt) => n + txt.length, 0)
      : 0;
  // Auto-scroll on answer tokens and (in Simple) live expanded trace progress while following.
  useEffect(() => {
    if (atBottom || (mode === "simple" && streaming !== null)) scrollTranscriptToBottom();
  }, [streaming?.answer, streaming?.steps.length, simpleLiveChars]);

  const LOCAL_KEY = "__local__"; // stream key when persistence is unavailable (no thread id)
  const currentKey = () => threadRef.current ?? LOCAL_KEY;

  function setFlag(setter: typeof setStreamingThreads, key: string, on: boolean) {
    setter((prev) => {
      const next = new Set(prev);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });
  }

  // Update a thread's live accumulator; only re-render the display if it is the current thread.
  function patchThread(key: string, fn: (s: Streaming) => Streaming) {
    const cur = liveRef.current.get(key);
    if (!cur) return;
    const next = fn(cur);
    liveRef.current.set(key, next);
    if (key === currentKey()) setStreaming(next);
  }

  function appendExchange(s: Streaming, grounded: boolean, agentMode: string | null = null) {
    const draftText = Object.values(s.stepLiveText ?? {}).join("\n\n").trim();
    const answerText = s.answer.trim() ? s.answer : s.stopped ? draftText : s.answer;
    if (!answerText.trim() && (!s.stopped || (s.steps.length === 0 && !s.reasoning.trim()))) {
      return;
    }
    setExchanges((prev) => [
      ...prev,
      {
        question: s.question,
        reasoning: s.reasoning || undefined,
        steps: s.steps.map((st) =>
          st.status === "running" ? { ...st, status: s.stopped ? "failed" : "done" } : st,
        ),
        segments: s.segments,
        stepLiveText: s.stepLiveText,
        ranking: s.ranking,
        metrics: s.metrics,
        stopped: s.stopped,
        startedAt: s.startedAt,
        agentMode,
        answer: {
          answer: answerText,
          citations: s.citations,
          grounded,
          memories: s.memories,
          saved_memories: s.savedMemories,
          rewritten_query: s.rewrittenQuery,
          filters: s.filters,
        },
      },
    ]);
  }

  function commitRetryExchange(s: Streaming, grounded: boolean, agentMode: string | null) {
    const draftText = Object.values(s.stepLiveText ?? {}).join("\n\n").trim();
    const answerText = s.answer.trim() ? s.answer : s.stopped ? draftText : s.answer;
    if (s.stopped || s.failed || !answerText.trim()) return;
    const newVer: ExchangeVersion = {
      answer: {
        answer: answerText,
        citations: s.citations,
        grounded,
        memories: s.memories,
        saved_memories: s.savedMemories,
        rewritten_query: s.rewrittenQuery,
        filters: s.filters,
      },
      reasoning: s.reasoning || undefined,
      steps: s.steps.map((st) => (st.status === "running" ? { ...st, status: "done" } : st)),
      segments: s.segments,
      stepLiveText: s.stepLiveText,
      ranking: s.ranking,
      metrics: s.metrics,
      agentMode,
    };
    setExchanges((prev) =>
      prev.map((ex, idx) => {
        if (idx !== s.retryTurnIndex) return ex;
        const priorVersions = ex.versions && ex.versions.length ? ex.versions : [legacyVersionOf(ex)];
        const versions = [...priorVersions, newVer];
        return {
          ...ex,
          answer: newVer.answer,
          reasoning: newVer.reasoning,
          steps: newVer.steps,
          segments: newVer.segments,
          stepLiveText: newVer.stepLiveText,
          ranking: newVer.ranking,
          metrics: newVer.metrics,
          agentMode,
          versions,
          activeVersion: versions.length - 1,
        };
      }),
    );
  }

  function clearTtsNotice() {
    if (ttsNoticeTimerRef.current !== null) {
      window.clearTimeout(ttsNoticeTimerRef.current);
      ttsNoticeTimerRef.current = null;
    }
    setTtsNotice(null);
  }

  function showTtsNotice(lang: VoiceLangCode) {
    if (ttsNoticeTimerRef.current !== null) window.clearTimeout(ttsNoticeTimerRef.current);
    const message =
      lang === "de"
        ? "Keine deutsche Stimme auf diesem Gerät verfügbar — Antwort wird nur als Text angezeigt."
        : lang === "ro"
          ? "Nicio voce română disponibilă pe acest dispozitiv — răspunsul este afișat doar ca text."
          : "No English voice available on this device — showing text only.";
    setTtsNotice(message);
    ttsNoticeTimerRef.current = window.setTimeout(() => {
      ttsNoticeTimerRef.current = null;
      setTtsNotice(null);
    }, 8000);
  }

  function maybeLoopVoice() {
    if (handsFreeRef.current && liveRef.current.size === 0) {
      window.setTimeout(() => startVoiceIdleRef.current?.(), 350);
    }
  }

  function startNarration(text: string, lang: VoiceLangCode, fromAuto: boolean) {
    clearTtsNotice();
    if (!text.trim()) {
      setNarrating(false);
      return;
    }
    setLastVoiceAnswer(text);
    setLastVoiceLang(lang);
    const started = speakAnswerAloud(
      text,
      lang,
      () => {
        narratingRef.current = false;
        setNarrating(false);
        if (fromAuto) maybeLoopVoice();
      },
      undefined,
      { onUnavailable: () => showTtsNotice(lang) },
    );
    narratingRef.current = started;
    setNarrating(started);
  }

  function stopNarration() {
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    clearTtsNotice();
  }

  let lastExchangeAnswer = "";
  for (let i = exchanges.length - 1; i >= 0; i--) {
    const text = exchanges[i]?.answer.answer ?? "";
    if (text.trim()) {
      lastExchangeAnswer = text;
      break;
    }
  }
  const lastNarratableAnswer = lastExchangeAnswer || lastVoiceAnswer;

  function completeStream(key: string, grounded: boolean, agentMode: string | null = null) {
    controllersRef.current.delete(key);
    const acc = liveRef.current.get(key);
    liveRef.current.delete(key);
    setFlag(setStreamingThreads, key, false);
    refreshThreads(); // title seeded from the first message; updated_at bumped
    if (key === currentKey()) {
      if (acc && acc.retryTurnIndex != null) commitRetryExchange(acc, grounded, agentMode);
      else if (acc) appendExchange(acc, grounded, agentMode);
      setStreaming(null);
    } else if (acc?.answer.trim()) {
      setFlag(setUnreadThreads, key, true); // finished in the background -> unread badge
    }
    if (!activeRef.current) onBackgroundDone?.(); // also flag the Chat tab unread when off-tab

    // Option E: speak voice-originated answers aloud in their question language, and optionally
    // continue hands-free listening once speech playback finishes.
    if (
      acc &&
      acc.voiceTtsLang &&
      key === currentKey() &&
      !acc.stopped &&
      acc.answer.trim()
    ) {
      const answerForTts = acc.answer.trim();
      const langForTts = acc.voiceTtsLang;
      setLastVoiceAnswer(answerForTts);
      setLastVoiceLang(langForTts);
      if (ttsEnabledRef.current) {
        startNarration(answerForTts, langForTts, true);
      } else if (handsFreeRef.current) {
        window.setTimeout(maybeLoopVoice, 500);
      }
    }
  }

  function ask(
    e?: { preventDefault?: () => void },
    opts?: { text?: string; queryLanguage?: string; ttsLang?: VoiceLangCode; forceAgentic?: boolean },
  ) {
    e?.preventDefault?.();
    let q = (opts?.text ?? question).trim();
    const forceA = opts?.forceAgentic === true || q.startsWith("!");
    if (q.startsWith("!")) q = q.slice(1).trim();
    const qLang = opts?.queryLanguage ?? draftVoiceLang ?? undefined;
    if (!q || streaming) return; // one in-flight turn per conversation
    setQuestion("");
    setDraftVoiceLang(null);
    setErrorMsg(null);
    const init: Streaming = {
      question: q,
      answer: "",
      reasoning: "",
      steps: [],
      segments: [],
      stepLiveText: {},
      citations: [],
      memories: [],
      savedMemories: [],
      rewrittenQuery: null,
      filters: null,
      ranking: [],
      metrics: null,
      stopped: false,
      startedAt: Date.now(),
      voiceTtsLang:
        opts?.ttsLang ??
        (isVoiceLangCode(draftVoiceLang)
          ? draftVoiceLang
          : isVoiceLangCode(voiceLang)
            ? voiceLang
            : undefined),
    };
    clearTtsNotice();
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    setLastVoiceAnswer("");
    setLastVoiceLang(null);
    setStreaming(init); // instant feedback in the current view

    void (async () => {
      // Persist conversations server-side: create a thread on the first turn, then reuse it. The
      // server loads history from the thread, so the client-sent history is empty when threaded.
      let tid = threadRef.current;
      // Incognito: never create a thread - the backend is stateless without a thread_id, so the
      // conversation lives only in client-held history and nothing is persisted.
      if (!tid && !incognito) {
        try {
          tid = (await createChatThread()).id;
        } catch {
          tid = null; // persistence unavailable -> fall back to stateless client-held history
        }
        threadRef.current = tid;
        setThreadId(tid);
      }
      const key = tid ?? LOCAL_KEY;
      liveRef.current.set(key, init);
      setFlag(setStreamingThreads, key, true);
      const controller = new AbortController();
      controllersRef.current.set(key, controller);
      const history: ChatTurn[] = tid
        ? []
        : exchanges.flatMap((ex) => [
            { role: "user" as const, content: ex.question },
            { role: "assistant" as const, content: ex.answer.answer },
          ]);
      try {
        const { grounded, agentMode: doneAgentMode } = await chatStream(
          q,
          history,
          // Advanced can force reasoning on; Simple follows the configured setting and hides it.
          mode === "advanced" ? showReasoning : undefined,
          {
            onMeta: (rq, flt) => patchThread(key, (s) => ({ ...s, rewrittenQuery: rq, filters: flt })),
            onStepStart: (step) =>
              patchThread(key, (s) => {
                const r = upsertLiveStep(s.steps, { ...step, status: "running" });
                return { ...s, steps: r.steps, segments: narrationWithStep(s.segments ?? [], r.key) };
              }),
            onStep: (step) =>
              patchThread(key, (s) => {
                const r = upsertLiveStep(s.steps, step);
                return { ...s, steps: r.steps, segments: narrationWithStep(s.segments ?? [], r.key) };
              }),
            onStepProgress: (stepId, d) =>
              patchThread(key, (s) => ({
                ...s,
                stepLiveText: { ...(s.stepLiveText ?? {}), [stepId]: (s.stepLiveText?.[stepId] ?? "") + d },
              })),
            onReasoning: (d) =>
              patchThread(key, (s) => ({
                ...s,
                reasoning: s.reasoning + d,
                segments: narrationWithReasoning(s.segments ?? [], d),
              })),
            onToken: (d) => patchThread(key, (s) => ({ ...s, answer: s.answer + d })),
            onSources: (c) => patchThread(key, (s) => ({ ...s, citations: c })),
            onMemory: (m, saved) =>
              patchThread(key, (s) => ({ ...s, memories: m, savedMemories: saved })),
            onRanking: (r) => patchThread(key, (s) => ({ ...s, ranking: r })),
            onMetrics: (m) => patchThread(key, (s) => ({ ...s, metrics: m })),
            onError: (m) => {
              patchThread(key, (s) => ({ ...s, failed: true }));
              if (key === currentKey()) setErrorMsg(m);
            },
          },
          controller.signal,
          tid,
          forceA ? "agentic" : mode === "simple" ? "auto" : chatMode,
          (memoryRead || memoryWrite) && !incognito,
          {
            memory_read: memoryRead && !incognito,
            memory_write: memoryWrite && !incognito,
            incognito,
            ...(qLang ? { query_language: qLang } : {}),
          },
          forceA ? { forceAgentic: true } : undefined,
        );
        completeStream(key, grounded, doneAgentMode);
      } catch (err) {
        if (controller.signal.aborted) {
          patchThread(key, (s) => ({ ...s, stopped: true })); // mark the turn as user-stopped
          completeStream(key, false); // keep whatever streamed before Stop
          return;
        }
        controllersRef.current.delete(key);
        liveRef.current.delete(key);
        setFlag(setStreamingThreads, key, false);
        if (key === currentKey()) {
          setStreaming(null);
          setErrorMsg(err instanceof Error ? err.message : "unknown error");
        }
      }
    })();
  }

  function stop() {
    controllersRef.current.get(currentKey())?.abort();
  }

  // New conversation: switch to a fresh empty thread. Any in-flight stream keeps running in the
  // background (we do NOT abort it) and lands as an unread conversation when it finishes.
  function toggleVoiceInput(langCode?: VoiceLangCode) {
    const existing = voiceSessionRef.current;
    if (listening && existing) {
      existing.stop();
      return;
    }
    // Barge-in: starting to speak stops any ongoing spoken answer.
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    voiceFatalRef.current = false;
    setVoiceLiveText("");
    setVoiceInterim("");
    const Ctor = getSpeechRecognitionConstructor();
    if (!Ctor) {
      setVoiceError(
        window.isSecureContext === false
          ? "Voice input needs Chrome over HTTPS or localhost (this page is on plain HTTP, which Chrome may block for voice recognition). See options for details."
          : "Voice recognition is not available in this browser. Open DokTok in Google Chrome to use voice dictation.",
      );
      return;
    }
    setVoiceError(null);
    const langAtStart = typeof langCode === "string" ? langCode : voiceLang;
    const tag = tagForCode(langAtStart);
    const session = new VoiceDictationSession(
      {
        tag,
        preferOnDevice,
        continuous: true,
        autoRestart: true,
        silenceAutoStopMs: 2000,
        ctor: Ctor,
      },
      {
        onStart: () => setListening(true),
        onUpdate: (fullText, interimText) => {
          setVoiceLiveText(fullText);
          setVoiceInterim(interimText);
          setDraftVoiceLang(langAtStart);
        },
        onEnd: (finalText) => {
          setListening(false);
          if (voiceSessionRef.current === session) voiceSessionRef.current = null;
          const t = finalText.trim();
          setVoiceLiveText(t);
          setVoiceInterim("");
          if (t) setDraftVoiceLang(langAtStart);
          const latest = voiceStateRef.current;
          if (
            !voiceFatalRef.current &&
            latest.autoSendVoice &&
            t &&
            latest.streaming === null
          ) {
            window.setTimeout(() => {
              askRef.current?.(undefined, {
                text: t,
                queryLanguage: langAtStart,
                ttsLang: langAtStart,
              });
            }, 0);
          } else if (t) {
            setQuestion(t);
          }
        },
        onError: (message) => {
          voiceFatalRef.current = true;
          setVoiceError(message);
          setListening(false);
        },
      },
    );
    voiceSessionRef.current?.dispose();
    voiceSessionRef.current = session;
    setDraftVoiceLang(langAtStart);
    const ok = session.start();
    setListening(ok);
    if (!ok) voiceSessionRef.current = null;
  }

  useEffect(() => {
    startVoiceIdleRef.current = () => {
      if (!voiceSessionRef.current && !listening && streaming === null) toggleVoiceInput();
    };
  });

  function selectInputMethod(method: "write" | "speak") {
    if (method === "write") {
      if (listening && voiceSessionRef.current) voiceSessionRef.current.stop();
      setTypeInstead(true);
      window.setTimeout(() => inputRef.current?.focus(), 0);
    } else {
      setTypeInstead(false);
    }
  }

  useEffect(() => {
    if (!voicePickerOpen) return;
    function onPointerDown(e: PointerEvent) {
      if (!voicePickerRef.current?.contains(e.target as Node)) setVoicePickerOpen(false);
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setVoicePickerOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [voicePickerOpen]);

  function selectVoiceLang(code: VoiceLangCode) {
    if (listening) return;
    setVoiceLang(code);
    saveJSON(VOICE_LANG_KEY, code);
  }

  useEffect(() => {
    askRef.current = ask;
  });

  useEffect(() => {
    if (!optionsOpen || !preferOnDevice) {
      setOnDeviceStatus(null);
      return;
    }
    let cancelled = false;
    void checkOnDeviceAvailability(tagForCode(voiceLang)).then((st) => {
      if (!cancelled) setOnDeviceStatus(st);
    });
    return () => {
      cancelled = true;
    };
  }, [optionsOpen, preferOnDevice, voiceLang]);

  async function downloadOnDevicePack() {
    setOnDeviceBusy(true);
    try {
      await installOnDeviceLanguage(tagForCode(voiceLang));
      setOnDeviceStatus(await checkOnDeviceAvailability(tagForCode(voiceLang)));
    } finally {
      setOnDeviceBusy(false);
    }
  }

  function reset() {
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    voiceSessionRef.current?.abort();
    voiceSessionRef.current = null;
    setListening(false);
    setDraftVoiceLang(null);
    setVoiceError(null);
    setStreaming(null);
    setExchanges([]);
    setErrorMsg(null);
    setRail({ mode: "none" });
    threadRef.current = null;
    setThreadId(null);
  }

  useEffect(() => {
    if (mode === "simple") setOptionsOpen(false);
  }, [mode]);

  const lastNewNonceRef = useRef(newConversationNonce);
  useEffect(() => {
    if (newConversationNonce !== lastNewNonceRef.current) {
      lastNewNonceRef.current = newConversationNonce;
      reset();
      closeMobileThreadsLayer();
    }
  }, [newConversationNonce]);

  function selectVersionAt(turnIndex: number, nextIndex: number) {
    setExchanges((prev) =>
      prev.map((ex, idx) => {
        if (idx !== turnIndex || !ex.versions || !ex.versions.length) return ex;
        const clamped = Math.max(0, Math.min(ex.versions.length - 1, nextIndex));
        const v = ex.versions[clamped];
        return {
          ...ex,
          activeVersion: clamped,
          answer: v.answer,
          reasoning: v.reasoning,
          steps: v.steps,
          segments: v.segments,
          stepLiveText: v.stepLiveText,
          ranking: v.ranking,
          metrics: v.metrics,
          agentMode: v.agentMode ?? null,
        };
      }),
    );
  }

  async function runDeepDive(turnIndex: number) {
    if (streaming) return;
    const ex = exchanges[turnIndex];
    if (!ex || exchangeHasAgentic(ex)) return;
    setErrorMsg(null);
    const q = ex.question;
    const tid = threadRef.current;
    const key = tid ?? LOCAL_KEY;
    let targetUserMessageId: string | undefined;
    if (tid && !incognito) {
      try {
        const msgs = await getThreadMessages(tid);
        if (threadRef.current !== tid || streaming) return;
        targetUserMessageId = msgs.filter((m) => m.role === "user")[turnIndex]?.id;
      } catch {
        targetUserMessageId = undefined;
      }
    }
    const priorHistory: ChatTurn[] = tid
      ? []
      : exchanges.slice(0, turnIndex).flatMap((item) => [
          { role: "user" as const, content: item.question },
          { role: "assistant" as const, content: item.answer.answer },
        ]);
    const init: Streaming = {
      question: q,
      answer: "",
      reasoning: "",
      steps: [],
      segments: [],
      stepLiveText: {},
      citations: [],
      memories: [],
      savedMemories: [],
      rewrittenQuery: null,
      filters: null,
      ranking: [],
      metrics: null,
      stopped: false,
      startedAt: Date.now(),
      retryTurnIndex: turnIndex,
    };
    setStreaming(init);
    liveRef.current.set(key, init);
    setFlag(setStreamingThreads, key, true);
    const controller = new AbortController();
    controllersRef.current.set(key, controller);
    try {
      const { grounded, agentMode: doneAgentMode } = await chatStream(
        q,
        priorHistory,
        mode === "advanced" ? showReasoning : undefined,
        {
          onMeta: (rq, flt) => patchThread(key, (s) => ({ ...s, rewrittenQuery: rq, filters: flt })),
          onStepStart: (step) =>
            patchThread(key, (s) => {
              const r = upsertLiveStep(s.steps, { ...step, status: "running" });
              return { ...s, steps: r.steps, segments: narrationWithStep(s.segments ?? [], r.key) };
            }),
          onStep: (step) =>
            patchThread(key, (s) => {
              const r = upsertLiveStep(s.steps, step);
              return { ...s, steps: r.steps, segments: narrationWithStep(s.segments ?? [], r.key) };
            }),
          onStepProgress: (stepId, d) =>
            patchThread(key, (s) => ({
              ...s,
              stepLiveText: { ...(s.stepLiveText ?? {}), [stepId]: (s.stepLiveText?.[stepId] ?? "") + d },
            })),
          onReasoning: (d) =>
            patchThread(key, (s) => ({
              ...s,
              reasoning: s.reasoning + d,
              segments: narrationWithReasoning(s.segments ?? [], d),
            })),
          onToken: (d) => patchThread(key, (s) => ({ ...s, answer: s.answer + d })),
          onSources: (c) => patchThread(key, (s) => ({ ...s, citations: c })),
          onMemory: (m, saved) => patchThread(key, (s) => ({ ...s, memories: m, savedMemories: saved })),
          onRanking: (r) => patchThread(key, (s) => ({ ...s, ranking: r })),
          onMetrics: (m) => patchThread(key, (s) => ({ ...s, metrics: m })),
          onError: (m) => {
            patchThread(key, (s) => ({ ...s, failed: true }));
            if (key === currentKey()) setErrorMsg(m);
          },
        },
        controller.signal,
        tid ?? null,
        "agentic",
        (memoryRead || memoryWrite) && !incognito,
        {
          memory_read: memoryRead && !incognito,
          memory_write: memoryWrite && !incognito,
          incognito,
        },
        { forceAgentic: true, ...(targetUserMessageId ? { targetUserMessageId } : {}) },
      );
      completeStream(key, grounded, doneAgentMode ?? "agentic");
    } catch (err) {
      controllersRef.current.delete(key);
      liveRef.current.delete(key);
      setFlag(setStreamingThreads, key, false);
      if (key === currentKey()) {
        setStreaming(null);
        if (!controller.signal.aborted) {
          setErrorMsg(err instanceof Error ? err.message : "Deep dive failed");
        }
      }
    }
  }

  // Delete a turn (and everything after it) from the UI + the persisted thread. Maps the turn index
  // to its user message by reloading the thread, so it works after resume without tracking ids.
  async function truncateFrom(turnIndex: number) {
    setRail({ mode: "none" });
    const tid = threadRef.current;
    if (tid) {
      try {
        const msgs = await getThreadMessages(tid);
        const target = msgs.filter((m) => m.role === "user")[turnIndex];
        if (target) await deleteMessagesFrom(tid, target.id);
      } catch {
        // best-effort: still trim the UI even if the server call fails
      }
    }
    setExchanges((prev) => prev.slice(0, turnIndex));
  }

  function deleteQuestion(turnIndex: number) {
    if (streaming) return; // never modify history mid-stream
    void truncateFrom(turnIndex);
  }

  function editQuestion(turnIndex: number) {
    if (streaming) return;
    const q = exchanges[turnIndex]?.question ?? "";
    void truncateFrom(turnIndex).then(() => setQuestion(q)); // load it back for editing + resubmit
  }

  function resume(id: string) {
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    setErrorMsg(null);
    setRail({ mode: "none" }); // a turnIndex from the previous thread must not leak across
    const liveForId = liveRef.current.get(id) ?? null; // re-attach if it is still streaming
    setFlag(setUnreadThreads, id, false); // opening it clears the unread badge
    getThreadMessages(id)
      .then((messages) => {
        // Pair consecutive user -> assistant messages back into exchanges. Reasoning + citations
        // are persisted with the assistant turn, so a resumed thread re-shows them (and the
        // top-documents source cards). A trailing user turn with no reply is the in-flight question
        // of a still-streaming thread - the live accumulator renders it, so skip it here.
        setExchanges(exchangesFromMessages(messages));
        threadRef.current = id;
        setThreadId(id);
        setStreaming(liveForId);
      })
      .catch((err: unknown) =>
        setErrorMsg(err instanceof Error ? err.message : "unknown error"),
      );
  }

  function removeThread(id: string) {
    controllersRef.current.get(id)?.abort();
    controllersRef.current.delete(id);
    liveRef.current.delete(id);
    setFlag(setStreamingThreads, id, false);
    setFlag(setUnreadThreads, id, false);
    void deleteChatThread(id).then(refreshThreads);
    if (id === threadRef.current) reset();
  }

  function renameThread(id: string, title: string) {
    // Optimistic: update the list immediately, then persist; refresh reconciles on success.
    setThreads((prev) =>
      prev.map((t) => (t.id === id ? { ...t, title, title_source: "manual" } : t)),
    );
    void renameChatThread(id, title)
      .then(refreshThreads)
      .catch(() => refreshThreads());
  }

  function toggleSidebar() {
    setSidebarCollapsed((c) => {
      saveJSON(SIDEBAR_KEY, !c);
      return !c;
    });
  }

  const railOpen = rail.mode !== "none" || activityOpen;
  const toggleActivityPanel = () => {
    if (railOpen) closeRail();
    else {
      setActivityOpen(true);
      if (isPhoneLayout) setMobileRailSheetOpen(true);
    }
  };

  const completedTurns: TurnView[] = exchanges.map((ex) => {
    const v = currentVersionOf(ex);
    return {
      question: ex.question,
      reasoning: v.reasoning ?? "",
      steps: v.steps ?? [],
      segments: v.segments,
      stepLiveText: v.stepLiveText,
      answer: v.answer.answer,
      citations: v.answer.citations,
      memories: v.answer.memories ?? [],
      savedMemories: v.answer.saved_memories ?? [],
      rewrittenQuery: v.answer.rewritten_query ?? null,
      filters: v.answer.filters ?? null,
      grounded: v.answer.grounded,
      streaming: false,
      ranking: v.ranking ?? [],
      metrics: v.metrics ?? null,
      stopped: ex.stopped ?? false,
      startedAt: v.startedAt ?? ex.startedAt,
    };
  });
  let turns: TurnView[] = completedTurns;
  if (streaming) {
    const sView: TurnView = {
      question: streaming.question,
      reasoning: streaming.reasoning,
      steps: streaming.steps,
      segments: streaming.segments,
      stepLiveText: streaming.stepLiveText,
      answer: streaming.answer,
      citations: streaming.citations,
      memories: streaming.memories,
      savedMemories: streaming.savedMemories,
      rewrittenQuery: streaming.rewrittenQuery,
      filters: streaming.filters,
      grounded: false,
      streaming: true,
      ranking: streaming.ranking,
      metrics: streaming.metrics,
      stopped: false,
      startedAt: streaming.startedAt,
    };
    if (
      streaming.retryTurnIndex != null &&
      streaming.retryTurnIndex >= 0 &&
      streaming.retryTurnIndex < completedTurns.length
    ) {
      turns = completedTurns.map((tv, idx) =>
        idx === streaming.retryTurnIndex ? { ...sView, question: tv.question } : tv,
      );
    } else {
      turns = [...completedTurns, sView];
    }
  }

  // Scroll to bottom when a new exchange completes (e.g., after question submission + answer).
  useEffect(() => { scrollTranscriptToBottom(); }, [turns.length]);

  // ⌘/Ctrl+Shift+Enter (#1152): composer text -> new Agentic turn; empty composer -> Deep dive last
  // non-Agentic turn without typing. Listener lives only while ChatPanel is mounted.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || !e.shiftKey || e.key !== "Enter") return;
      e.preventDefault();
      if (streaming) return;
      if (question.trim()) {
        ask(undefined, { text: question.trim(), forceAgentic: true });
        return;
      }
      for (let i = exchanges.length - 1; i >= 0; i -= 1) {
        if (!exchangeHasAgentic(exchanges[i])) {
          void runDeepDive(i);
          break;
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // Right-rail handlers. The "Sources (n)" chip opens a turn's sources; a citation/source-card
  // opens the document preview. Both share one rail track (never two right columns at once).
  // The "Sources" tab of the right pane: show the most recent turn that has sources
  // (falling back to the last turn). Activity vs Sources is the pane's local tab menu.
  const showSourcesTab = () => {
    if (isPhoneLayout) setMobileRailSheetOpen(true);
    let idx = -1;
    for (let i = turns.length - 1; i >= 0; i--) {
      if (turns[i].citations.length > 0) {
        idx = i;
        break;
      }
    }
    if (idx < 0) idx = turns.length - 1;
    if (idx < 0) return; // no turns yet
    setRail({ mode: "sources", turnIndex: idx });
  };
  const openInRail = (docId: string) => {
    if (isPhoneLayout) setMobileRailSheetOpen(true);
    setRail((r) => ({
      mode: "preview",
      docId,
      from: r.mode === "sources" ? "sources" : "citation",
      turnIndex: r.mode === "sources" ? r.turnIndex : null,
    }));
  };
  const closeRail = () => {
    if (isPhoneLayout && mobileRailSheetOpen) {
      closeMobileRailSheetLayer();
      return;
    }
    setRail({ mode: "none" });
    setActivityOpen(false);
    setMobileRailSheetOpen(false);
  };
  const backFromPreview = () => {
    if (rail.mode === "preview" && rail.from === "sources" && rail.turnIndex !== null) {
      setRail({ mode: "sources", turnIndex: rail.turnIndex });
    } else {
      closeRail();
    }
  };
  // Per-chat totals for the active conversation (M8 #11), from the server-computed thread figures.
  const activeThread = threads.find((t) => t.id === threadId);
  const threadTokens = activeThread?.total_tokens ?? 0;
  const threadMs = activeThread?.total_inference_ms ?? 0;
  // Only show the column header once the conversation has a real title (set after the first
  // question). A brand-new/empty conversation shows no title, giving the chat window more height.
  const columnTitle = activeThread?.title?.trim() ?? "";
  const hasTitle = columnTitle.length > 0;
  const isEmptyConversation = turns.length === 0;

  return (
    <section ref={pageRef} aria-label="Chat" className="panel chat-page" data-mode={mode}>
      <div className="chat-layout">
        <ThreadList
          threads={threads}
          activeId={threadId}
          streamingIds={streamingThreads}
          unreadIds={unreadThreads}
          collapsed={sidebarCollapsed}
          onToggleCollapse={toggleSidebar}
          onResume={resume}
          onDelete={removeThread}
          onRename={renameThread}
          onNew={reset}
        />
        <div className="chat-main">
          {mode === "simple" ? (
            <div className="chat-simple-titleline">
              <span className="chat-simple-titleline-text ellip" title={hasTitle ? columnTitle : undefined}>
                {hasTitle ? columnTitle : "New conversation"}
              </span>
              <button type="button" className="link-button" onClick={reset}>
                + New
              </button>
            </div>
          ) : (
          <div className="chat-mobile-topbar">
            <button
              type="button"
              className="chat-mobile-menu-btn"
              aria-label="Open conversations"
              onClick={() => setMobileThreadsOpen(true)}
            >
              ☰ Conversations
            </button>
            {hasTitle && <span className="chat-mobile-title ellip">{columnTitle}</span>}
          </div>
          )}
          <div className={mode === "simple" ? "chat-col-topbar chat-col-topbar-simple" : "chat-col-topbar"}>
            <span className="chat-topbar-title ellip" title={hasTitle ? columnTitle : undefined}>
              {hasTitle ? columnTitle : "New conversation"}
            </span>
            {mode === "advanced" && (
            <div className="chat-level-group" role="group" aria-label="Chat level">
              {CHAT_LEVEL_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  className={`chat-level-btn${chatMode === opt.value ? " active" : ""}`}
                  aria-pressed={chatMode === opt.value}
                  disabled={streaming !== null}
                  onClick={() => setChatMode(opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            )}
            <div className="chat-col-topbar-right">
              {mode === "advanced" && (
              <>
              <span className="chat-mode-hint muted">
                {CHAT_LEVEL_OPTIONS.find((o) => o.value === chatMode)?.hint}
              </span>
              <InfoHint label="Chat levels">
                <strong>Quick</strong> expands the question across languages and answers fast from
                index, knowledge graph, and memory. <strong>Deep</strong> rewrites follow-ups,
                searches RAG+KAG, reranks passages, and retries weak matches.{" "}
                <strong>Agentic</strong> calls tools in parallel, checks sources with a judge, and
                runs within a step budget. All levels stream the answer.
              </InfoHint>
              {mode === "advanced" && threadTokens > 0 && (
                <span className="chat-thread-totals">
                  {fmtTokens(threadTokens)} tokens · {fmtMs(threadMs)}
                </span>
              )}
              <button
                type="button"
                className="chat-sources-top-btn"
                aria-pressed={rail.mode === "sources"}
                onClick={showSourcesTab}
                disabled={turns.length === 0}
              >
                Sources
              </button>
              </>
              )}
              {mode === "advanced" && (
                <button
                  type="button"
                  className="chat-activity-toggle"
                  aria-label="Activity panel"
                  aria-pressed={railOpen}
                  onClick={toggleActivityPanel}
                >
                  Activity
                </button>
              )}
            </div>
          </div>

          <ol
            ref={transcriptRef}
            onScroll={handleTranscriptScroll}
            className="chat-transcript"
            role="log"
            aria-label="Conversation"
          >
            {isEmptyConversation && !streaming && (
              <li className="chat-empty-watermark" aria-hidden="true">
                <span className="chat-empty-watermark-text">Talk to your documents</span>
              </li>
            )}
            {turns.map((turn, i) => (
              <li key={`${threadId ?? "local"}-${i}-${turn.startedAt ?? 0}`} className="chat-exchange">
                <AnswerBlock
                  turn={turn}
                  onOpenDocument={openInRail}
                  canModify={streaming === null}
                  onEdit={() => editQuestion(i)}
                  onDelete={() => deleteQuestion(i)}
                  onCopyQuestion={() => setQuestion(turn.question)}
                  showReasoning={showReasoning}
                  turnsToRemove={exchanges.length - i}
                  mode={mode}
                  showDeepDive={!turn.streaming && exchanges[i] ? !exchangeHasAgentic(exchanges[i]) : false}
                  deepDiveDisabled={streaming !== null}
                  onDeepDive={() => void runDeepDive(i)}
                  versionCount={streaming?.retryTurnIndex === i ? 0 : exchanges[i]?.versions?.length ?? 1}
                  versionIndex={exchanges[i]?.activeVersion ?? Math.max(0, (exchanges[i]?.versions?.length ?? 1) - 1)}
                  onVersionChange={(next) => selectVersionAt(i, next)}
                />
              </li>
            ))}
          </ol>
          {!atBottom && turns.length > 0 && (
            <button
              type="button"
              className="chat-jump"
              onClick={() => scrollTranscriptToBottom(true)}
            >
              &#8595; Jump to latest
            </button>
          )}

          <form
            onSubmit={ask}
            className="search-form chat-ask-form chat-b-form chat-composer-v1"
          >
            {optionsOpen && mode === "advanced" && (
              <div className="chat-composer-menu" role="region" aria-label="Composer options menu">
                {mode === "advanced" && (
                  <span className="chat-menu-item">
                    <label className="chat-reasoning-toggle">
                      <input
                        type="checkbox"
                        checked={showReasoning}
                        onChange={(e) => setShowReasoning(e.target.checked)}
                        disabled={streaming !== null}
                      />
                      <span className="muted">Show reasoning</span>
                    </label>
                    <InfoHint label="Show reasoning">
                      Shows the model&apos;s <strong>step-by-step reasoning</strong> in the inline
                      answer details.
                    </InfoHint>
                  </span>
                )}

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={memoryRead && !incognito}
                      onChange={(e) => {
                        saveMemoryRead(e.target.checked);
                        setMemoryRead(e.target.checked);
                      }}
                      disabled={streaming !== null || incognito}
                    />
                    <span className="muted">Use memories</span>
                  </label>
                  <InfoHint label="Use memories">
                    Recalls relevant saved memories into this answer as personal context (never cited
                    as document evidence).
                  </InfoHint>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={memoryWrite && !incognito}
                      onChange={(e) => {
                        saveMemoryWrite(e.target.checked);
                        setMemoryWrite(e.target.checked);
                      }}
                      disabled={streaming !== null || incognito}
                    />
                    <span className="muted">Learn memories</span>
                  </label>
                  <InfoHint label="Learn memories">
                    Automatically saves lasting preferences and personal facts in the background.
                  </InfoHint>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={incognito}
                      onChange={(e) => setIncognito(e.target.checked)}
                      disabled={streaming !== null || threadId !== null}
                    />
                    <span className="muted">Incognito</span>
                  </label>
                  <InfoHint label="Incognito">
                    This conversation is <strong>not saved</strong> at all - no thread is stored, and
                    nothing is recalled from or written to long-term memory.
                  </InfoHint>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <span className="muted">Voice language</span>
                    <select
                      className="chat-mode-select"
                      aria-label="Voice recognition language"
                      value={voiceLang}
                      onChange={(e) => {
                        const next = e.target.value as VoiceLangCode;
                        if (isVoiceLangCode(next)) selectVoiceLang(next);
                      }}
                      disabled={listening}
                    >
                      <option value="de">Deutsch (de-DE)</option>
                      <option value="en">English (en-US)</option>
                      <option value="ro">Română (ro-RO)</option>
                    </select>
                  </label>
                  <InfoHint label="Voice input (Chrome)">
                    Dictates into Chat in German, English or Romanian. Answers are returned in the
                    dictated language. Chrome speech recognition needs HTTPS or localhost.
                  </InfoHint>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={autoSendVoice}
                      onChange={(e) => {
                        setAutoSendVoice(e.target.checked);
                        saveJSON(VOICE_AUTOSEND_KEY, e.target.checked);
                      }}
                    />
                    <span className="muted">Auto-send after dictation</span>
                  </label>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={ttsEnabled}
                      onChange={(e) => {
                        setTtsEnabled(e.target.checked);
                        saveJSON(VOICE_TTS_KEY, e.target.checked);
                        if (!e.target.checked) {
                          stopSpeaking();
                          narratingRef.current = false;
                          setNarrating(false);
                        }
                      }}
                    />
                    <span className="muted">Read answers aloud</span>
                  </label>
                </span>

                <span className="chat-menu-item">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={handsFree}
                      onChange={(e) => {
                        setHandsFree(e.target.checked);
                        saveJSON(VOICE_HF_KEY, e.target.checked);
                      }}
                    />
                    <span className="muted">Hands-free continue listening</span>
                  </label>
                </span>

                <span className="chat-menu-item chat-menu-item-col">
                  <label className="chat-reasoning-toggle">
                    <input
                      type="checkbox"
                      checked={preferOnDevice}
                      onChange={(e) => {
                        setPreferOnDevice(e.target.checked);
                        saveJSON(VOICE_ONDEVICE_KEY, e.target.checked);
                      }}
                    />
                    <span className="muted">On-device voice only (processLocally)</span>
                  </label>
                  {preferOnDevice && onDeviceStatus && (
                    <div className="chat-voice-pack-row" role="status">
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        {onDeviceStatus === "available" && "On-device pack installed for this language."}
                        {onDeviceStatus === "downloadable" && "On-device pack can be downloaded by Chrome."}
                        {onDeviceStatus === "downloading" && "Chrome is downloading the pack…"}
                        {onDeviceStatus === "unavailable" && "No on-device pack for this language (try turning this off for browser speech service)."}
                        {onDeviceStatus === "unsupported" && "This Chrome version has no on-device API (update Chrome 139+)."}
                      </span>
                      {onDeviceStatus === "downloadable" && (
                        <button
                          type="button"
                          className="kg-ctrl-btn"
                          disabled={onDeviceBusy}
                          onClick={() => void downloadOnDevicePack()}
                        >
                          {onDeviceBusy ? "Installing…" : "Install pack"}
                        </button>
                      )}
                    </div>
                  )}
                </span>
              </div>
            )}

            {mode === "simple" ? (
              <div className="chat-simple-composer" ref={voicePickerRef}>
                {listening && (
                  <div className="chat-simple-listening" role="status">
                    Listening ({labelForLangCode(voiceLang)}): {voiceLiveText || voiceInterim || "…"}
                  </div>
                )}
                <div className="chat-simple-outer">
                  <button
                    type="button"
                    className="chat-simple-conv-btn"
                    aria-label="Open conversations"
                    title="Conversations"
                    onClick={() => setMobileThreadsOpen(true)}
                  >
                    ☰
                  </button>
                  <div className="chat-simple-pill">
                  {voicePickerOpen && !listening && (
                    <div className="voice-lang-pop" role="menu" aria-label="Voice language">
                      {(
                        [
                          ["en", "🇬🇧", "EN", "English"],
                          ["de", "🇩🇪", "DE", "Deutsch"],
                          ["ro", "🇷🇴", "RO", "Română"],
                        ] as const
                      ).map(([code, flag, short, full]) => (
                        <button
                          key={code}
                          type="button"
                          role="menuitem"
                          className={`voice-lang-opt${voiceLang === code ? " active" : ""}`}
                          aria-label={`Speak in ${full}`}
                          title={full}
                          onClick={() => {
                            selectVoiceLang(code);
                            setVoicePickerOpen(false);
                            toggleVoiceInput(code);
                          }}
                        >
                          <span className="vlp-flag" aria-hidden="true">{flag}</span>
                          <span className="vlp-code">{short}</span>
                        </button>
                      ))}
                    </div>
                  )}
                  <button
                    type="button"
                    className={`chat-simple-mic${listening ? " is-on" : ""}`}
                    aria-label={listening ? "Stop voice dictation" : "Speak question (choose language)"}
                    aria-pressed={listening}
                    aria-expanded={!listening ? voicePickerOpen : undefined}
                    aria-haspopup={!listening ? "menu" : undefined}
                    disabled={streaming !== null && !listening}
                    onClick={() => {
                      if (listening) toggleVoiceInput();
                      else setVoicePickerOpen((o) => !o);
                    }}
                    title={listening ? "Stop and send question" : "Speak — choose EN, DE or RO"}
                  >
                    {listening ? (
                      <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" /></svg>
                    ) : (
                      MIC_ICON
                    )}
                  </button>
                  <textarea
                    ref={inputRef}
                    className="chat-ask-input"
                    rows={1}
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault();
                        if (streaming === null && question.trim()) ask(e);
                      }
                    }}
                    placeholder="Ask or speak…"
                    aria-label="Question"
                    disabled={streaming !== null}
                  />
                  {streaming !== null ? (
                    <button type="button" onClick={stop} className="chat-ask-submit is-stop">
                      Stop
                    </button>
                  ) : (
                    <button type="submit" className="chat-ask-submit csc-send" aria-label="Ask" title="Send">
                      ↑
                    </button>
                  )}
                  </div>
                </div>
              </div>
            ) : (
            <>
            <div className="chat-input-header">
              <div className="chat-ws-toggle" role="group" aria-label="Input method">
                <button
                  type="button"
                  className={`chat-ws-btn${typeInstead ? " active" : ""}`}
                  aria-pressed={typeInstead}
                  onClick={() => selectInputMethod("write")}
                >
                  Write
                </button>
                <button
                  type="button"
                  className={`chat-ws-btn${!typeInstead ? " active" : ""}`}
                  aria-pressed={!typeInstead}
                  onClick={() => selectInputMethod("speak")}
                >
                  Speak
                </button>
              </div>
              {!typeInstead ? (
                <div
                  className="voice-lang-chips chat-speak-langs"
                  role="group"
                  aria-label="Voice dictation language"
                >
                  {VOICE_LANG_OPTIONS.map((l) => (
                    <button
                      key={l.code}
                      type="button"
                      className={`voice-lang-chip${voiceLang === l.code ? " active" : ""}`}
                      aria-pressed={voiceLang === l.code}
                      aria-label={`Voice language ${l.label}`}
                      disabled={listening}
                      onClick={() => selectVoiceLang(l.code)}
                    >
                      {isPhoneLayout ? l.short : l.label}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>

            {typeInstead ? (
              <div className="chat-ask-controls-row">
                <button
                  type="button"
                  className="chat-options-btn"
                  aria-label="Composer options"
                  aria-expanded={optionsOpen}
                  title="Memory, incognito, reasoning &amp; voice options"
                  onClick={() => setOptionsOpen((o) => !o)}
                >
                  +
                </button>
                <textarea
                  ref={inputRef}
                  className="chat-ask-input"
                  rows={1}
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      if (streaming === null && question.trim()) ask(e);
                    }
                  }}
                  placeholder="Ask your documents…"
                  aria-label="Question"
                  disabled={streaming !== null}
                />
                {streaming !== null ? (
                  <button type="button" onClick={stop} className="chat-ask-submit is-stop">
                    Stop
                  </button>
                ) : (
                  <button type="submit" className="chat-ask-submit">Ask</button>
                )}
              </div>
            ) : (
              <div className="chat-speak-body" role="region" aria-label="Voice mode">
                <div className="chat-speak-bar">
                  <button
                    type="button"
                    className={`voice-orb chat-speak-orb${listening ? " is-on" : ""}`}
                    aria-label={listening ? "Stop voice dictation" : "Start voice dictation"}
                    aria-pressed={listening}
                    disabled={streaming !== null && !listening}
                    onClick={() => toggleVoiceInput()}
                    title={
                      listening
                        ? "Stop and send question"
                        : `Speak your question in ${labelForLangCode(voiceLang)}`
                    }
                  >
                    {listening ? (
                      <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true">
                        <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
                      </svg>
                    ) : (
                      MIC_ICON
                    )}
                  </button>
                  <div className="chat-speak-center">
                    <div className="voice-stage-status chat-speak-status" role="status" aria-live="polite">
                      {listening
                        ? `Listening · ${labelForLangCode(voiceLang)} · sends on pause`
                        : streaming !== null
                          ? streaming.answer.trim()
                            ? "Answering…"
                            : "Searching & thinking…"
                          : `Ready — click orb to speak in ${labelForLangCode(voiceLang)}`}
                    </div>
                    <div className="voice-stage-live chat-speak-live">
                      {listening || voiceLiveText ? (
                        voiceLiveText || voiceInterim ? (
                          voiceLiveText
                        ) : (
                          <em>Speak now…</em>
                        )
                      ) : lastVoiceAnswer && streaming === null ? (
                        <em>{lastVoiceAnswer}</em>
                      ) : (
                        <em>
                          Speak in {labelForLangCode(voiceLang)} — your question goes to normal Chat
                          with Documents.
                        </em>
                      )}
                    </div>
                    {lastNarratableAnswer && streaming === null ? (
                      <div>
                        {narrating ? (
                          <button
                            type="button"
                            className="chat-options-btn"
                            aria-label="Stop narration"
                            title="Narration stoppen (Stop)"
                            onClick={stopNarration}
                          >
                            <svg width="12" height="12" viewBox="0 0 24 24" aria-hidden="true">
                              <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
                            </svg>{" "}
                            Stop
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="chat-options-btn"
                            aria-label="Narrate again"
                            title="Antwort (erneut) vorlesen"
                            onClick={() =>
                              startNarration(
                                lastNarratableAnswer,
                                lastVoiceLang ?? voiceLang,
                                false,
                              )
                            }
                          >
                            🔊 Narrate again
                          </button>
                        )}
                      </div>
                    ) : null}
                    <div className="chat-ask-controls-row chat-speak-controls-row">
                      <button
                        type="button"
                        className="chat-options-btn"
                        aria-label="Composer options"
                        aria-expanded={optionsOpen}
                        title="Memory, incognito, reasoning &amp; voice options"
                        onClick={() => setOptionsOpen((o) => !o)}
                      >
                        +
                      </button>
                      <textarea
                        ref={inputRef}
                        className="chat-ask-input"
                        rows={1}
                        value={question}
                        onChange={(e) => setQuestion(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                            e.preventDefault();
                            if (streaming === null && question.trim()) ask(e);
                          }
                        }}
                        placeholder="Or type here…"
                        aria-label="Question"
                        disabled={streaming !== null}
                      />
                      {streaming !== null ? (
                        <button type="button" onClick={stop} className="chat-ask-submit is-stop">
                          Stop
                        </button>
                      ) : (
                        <button type="submit" className="chat-ask-submit">Ask</button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            )}
            </>
            )}
          </form>

          {voiceError && (
            <div role="alert" className="chat-voice-error status-error">
              <span>{voiceError}</span>
              <button
                type="button"
                className="chat-voice-dismiss"
                aria-label="Dismiss voice message"
                onClick={() => setVoiceError(null)}
              >
                ×
              </button>
            </div>
          )}

          {ttsNotice && (
            <div role="status" className="chat-voice-error">
              <span>{ttsNotice}</span>
              <button
                type="button"
                className="chat-voice-dismiss"
                aria-label="Dismiss voice hint"
                onClick={clearTtsNotice}
              >
                ×
              </button>
            </div>
          )}

          {incognito && (
            <p role="status" className="banner-warning chat-incognito-note">
              Incognito is on - this conversation will not be saved, and nothing is recalled or
              remembered.
            </p>
          )}

          {errorMsg && (
            <p role="alert" className="status-error">
              Chat failed: {errorMsg}
            </p>
          )}

          {mode === "advanced" && (
            <p className="chat-local-footer muted">
              Local-first. Network egress is disabled by default.
            </p>
          )}
        </div>
        {mobileThreadsOpen && mode === "simple" && (
          <PhoneConversationsFull
            threads={threads}
            activeId={threadId}
            streamingIds={streamingThreads}
            unreadIds={unreadThreads}
            onResume={resume}
            onDelete={removeThread}
            onRename={renameThread}
            onNew={reset}
            onClose={closeMobileThreadsLayer}
          />
        )}
        {mobileThreadsOpen && mode !== "simple" && (
          <div className="chat-mobile-drawer-wrap">
            <div className="chat-drawer-backdrop" onClick={closeMobileThreadsLayer} />
            <div className="chat-mobile-drawer" role="dialog" aria-modal="true" aria-label="Conversations drawer">
              <button
                type="button"
                className="chat-drawer-close"
                aria-label="Close conversations drawer"
                onClick={closeMobileThreadsLayer}
              >
                ×
              </button>
              <ThreadList
                threads={threads}
                activeId={threadId}
                streamingIds={streamingThreads}
                unreadIds={unreadThreads}
                collapsed={false}
                onToggleCollapse={closeMobileThreadsLayer}
                onResume={(id) => { closeMobileThreadsLayer(); resume(id); }}
                onDelete={removeThread}
                onRename={renameThread}
                onNew={() => { closeMobileThreadsLayer(); reset(); }}
              />
            </div>
          </div>
        )}
        {isPhoneLayout && mobileRailSheetOpen && railOpen && (
          <div className="chat-rail-backdrop" onClick={closeRail} />
        )}
        {railOpen && (
          <aside
            id="chat-right-pane"
            data-mobile-sheet={isPhoneLayout && mobileRailSheetOpen ? "true" : undefined}
            className="chat-right-pane"
            aria-label={
              rail.mode === "preview"
                ? "Document preview"
                : rail.mode === "sources" || rail.mode === "explore"
                  ? "Sources"
                  : "Activity"
            }
          >
            <div
              className="chat-rail-head chat-right-pane-head"
              data-sheet-title={rail.mode === "preview" ? "Document preview" : rail.mode === "sources" || rail.mode === "explore" ? "Sources" : "Activity"}
            >
              {(() => {
                const sourcesActive =
                  rail.mode === "sources" ||
                  rail.mode === "explore" ||
                  (rail.mode === "preview" && rail.from === "sources");
                return (
                  <div className="chat-rail-tabs" role="tablist" aria-label="Right panel">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={sourcesActive}
                      className={sourcesActive ? "active" : ""}
                      onClick={showSourcesTab}
                    >
                      Sources
                    </button>
                    {mode === "advanced" && (
                      <button
                        type="button"
                        role="tab"
                        aria-selected={!sourcesActive}
                        className={!sourcesActive ? "active" : ""}
                        onClick={() => { setRail({ mode: "none" }); setActivityOpen(true); }}
                      >
                        Activity
                      </button>
                    )}
                  </div>
                );
              })()}
              <button
                type="button"
                className="chat-threads-toggle-text chat-rail-close-btn"
                onClick={closeRail}
                aria-label={
                  rail.mode === "preview"
                    ? "Close document preview"
                    : rail.mode === "sources" || rail.mode === "explore"
                      ? "Close sources panel"
                      : "Close activity panel"
                }
                title="Close panel"
              >
                ×
              </button>
            </div>
            <div className="chat-right-pane-body">
              {rail.mode === "preview" ? (
                <DocumentDetail
                  key={rail.docId}
                  id={rail.docId}
                  mode={mode}
                  onClose={backFromPreview}
                  onOpenDocument={onOpenDocument}
                />
              ) : rail.mode === "sources" || rail.mode === "explore" ? (
                <div className="chat-rail-sources">
                  {rail.mode === "explore" && (
                    <>
                      <h4 className="chat-explore-title">
                        Evidence for "{rail.query}" ({rail.citations.length})
                      </h4>
                      <p className="muted chat-explore-note">
                        Retrieved evidence only — no answer was generated.
                      </p>
                    </>
                  )}
                  <SourcesList
                    citations={
                      rail.mode === "explore"
                        ? rail.citations
                        : (turns[rail.turnIndex]?.citations ?? [])
                    }
                    onOpenDocument={openInRail}
                  />
                </div>
              ) : (
                <ChatActivityTimeline
                  turns={turns}
                  streaming={streaming}
                  onOpenDocument={openInRail}
                />
              )}
            </div>
          </aside>
        )}
      </div>
    </section>
  );
}
