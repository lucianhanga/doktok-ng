import { useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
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
import { NarrationToggleButton } from "./NarrationToggleButton";
import { CopyAnswerButton } from "./CopyAnswerButton";
import { ChatSpineLadder } from "./ChatSpineLadder";
import { DocumentBucket } from "./DocumentBucket";
import { TurnRatingControls } from "./TurnRatingControls";
import {
  TurnMemoryPollerRegistry,
  TurnMemoryPollingContext,
} from "./turnMemoryPolling";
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
import { loadJSON, removeKey, saveJSON } from "./persist";
import { currentUser } from "./session";
import {
  LEGACY_LAST_THREAD_KEY,
  chatDraftStorageKey,
  lastThreadStorageKey as buildLastThreadKey,
} from "./userScope";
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
// Chat level (Quick / Deep / Agentic); all stream. Persisted across sessions.
const CHAT_MODE_KEY = "doktok.chat.mode";
const VOICE_LANG_KEY = "doktok.voice.lang";
const VOICE_AUTOSEND_KEY = "doktok.voice.autosend";
// End-of-dictation silence pause (#1301): 5s thinking room instead of 2s (which cut longer texts).
const VOICE_SILENCE_AUTOSTOP_MS = 5000;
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
// Composer draft: persist the unsent text in sessionStorage scoped by (tenant, principal, thread)
// so a second user on a shared browser never inherits it. Cleared on send and on logout.
let localKeySeq = 0;
function makeLocalKey(): string {
  localKeySeq += 1;
  return `__local__:${Date.now().toString(36)}-${localKeySeq}-${Math.random().toString(36).slice(2, 8)}`;
}

function loadDraft(key: string): string {
  try { return sessionStorage.getItem(key) ?? ""; } catch { return ""; }
}

function saveDraft(key: string, v: string): void {
  try {
    if (v) sessionStorage.setItem(key, v);
    else sessionStorage.removeItem(key);
  } catch { /* best-effort */ }
}

function loadInitialLastThread(scopedKey: string): string | null {
  const scoped = loadJSON<string | null>(scopedKey, null);
  if (typeof scoped === "string" && scoped) return scoped;
  try {
    const legacyRaw = localStorage.getItem(LEGACY_LAST_THREAD_KEY);
    if (legacyRaw !== null) {
      localStorage.removeItem(LEGACY_LAST_THREAD_KEY);
      const parsed: unknown = JSON.parse(legacyRaw);
      return typeof parsed === "string" && parsed ? parsed : null;
    }
  } catch { /* ignore */ }
  return null;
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
  failed?: boolean; // stream errored or ended prematurely (local-only; backend did not persist)
  errorMessage?: string;
  startedAt?: number; // epoch-ms when the question was submitted (for relative timestamps)
  agentMode?: string | null;
  superseded?: boolean; // historical previous_answers snapshot; edit/delete disabled
  userTurnIndex?: number; // 0-based ordinal of the backing user message in the thread
  keyId?: string;
  messageId?: string;
  learningStatus?: string | null;
  answerOrigin?: string | null;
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
  agentMode?: string | null;
  failed?: boolean;
  errorMessage?: string;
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
  failed?: boolean;
  errorMessage?: string;
  messageId?: string;
  learningStatus?: string | null;
  answerOrigin?: string | null;
  superseded?: boolean;
}

function exchangeHasAgentic(ex: Exchange): boolean {
  return ex.agentMode === "agentic";
}

function exchangesFromMessages(messages: ChatMessage[]): Exchange[] {
  const restored: Exchange[] = [];
  let userTurnIndex = -1;
  for (let i = 0; i < messages.length; i++) {
    if (messages[i].role !== "user") continue;
    userTurnIndex += 1;
    const userMsg = messages[i];
    const reply = messages[i + 1]?.role === "assistant" ? messages[i + 1] : null;
    if (!reply && i === messages.length - 1) continue;
    const makeExchange = (
      v: {
        content: string;
        citations?: Citation[];
        reasoning?: string;
        steps?: TraceStep[];
        ranking?: RankedChunk[];
        metrics?: TurnMetrics | null;
        memories?: MemorySource[];
        agent_mode?: string | null;
        created_at?: string | null;
        grounded?: boolean | null;
        learning_status?: string | null;
        answer_origin?: string | null;
      },
      suffix: string,
      superseded: boolean,
      messageId?: string,
    ): Exchange => ({
      question: userMsg.content,
      answer: {
        answer: v.content,
        citations: v.citations ?? [],
        grounded: v.grounded ?? ((v.citations?.length ?? 0) > 0),
        memories: v.memories ?? [],
      },
      reasoning: v.reasoning || undefined,
      steps: v.steps ?? [],
      ranking: v.ranking ?? [],
      metrics: v.metrics ?? null,
      agentMode: v.agent_mode ?? null,
      startedAt: Date.parse(v.created_at || userMsg.created_at) || undefined,
      userTurnIndex,
      superseded,
      keyId: `${userMsg.id || userTurnIndex}-${suffix}`,
      messageId: superseded ? undefined : messageId,
      learningStatus: v.learning_status ?? null,
      answerOrigin: v.answer_origin ?? null,
    });
    (reply?.previous_answers ?? []).forEach((v, vi) => {
      restored.push(makeExchange(v, `prev-${vi}`, true));
    });
    restored.push(
      makeExchange(
        {
          content: reply?.content ?? "",
          citations: reply?.citations,
          reasoning: reply?.reasoning,
          steps: reply?.steps,
          ranking: reply?.ranking,
          metrics: reply?.metrics,
          memories: reply?.memories,
          agent_mode: reply?.agent_mode,
          created_at: reply?.created_at,
          grounded: reply?.grounded,
          learning_status: reply?.learning_status,
          answer_origin: reply?.answer_origin,
        },
        "current",
        false,
        reply?.id,
      ),
    );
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
  const idxBadge = (docId: string) => {
    const inds = Array.from(
      new Set(
        citations
          .filter((c) => c.document_id === docId && typeof c.index === "number" && c.index > 0)
          .map((c) => c.index),
      ),
    ).sort((a, b) => a - b);
    if (!inds.length) return null;
    return (
      <span className="src-idx-badge" title={`Citation marker ${inds.map((n) => `[${n}]`).join(" ")}`}>
        {`[${inds.slice(0, 2).join(", ")}]`}
      </span>
    );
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
                  {idxBadge(r.document_id)}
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

export function AnswerBlock({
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
  learningEnabled = true,
  threadId = null,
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
  learningEnabled?: boolean;
  threadId?: string | null;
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
  const isFailed = Boolean(turn.failed) && !turn.streaming;
  const ungrounded = !turn.grounded && turn.citations.length === 0 && turn.ranking.length === 0;
  const canRate =
    Boolean(turn.messageId) &&
    !turn.streaming &&
    !isFailed &&
    !turn.stopped &&
    !turn.superseded;
  const bucketDocCount =
    mode === "simple" && turn.citations.length > 0
      ? aggregateCitations(turn.citations).length
      : 0;
  const onCitationClick =
    onOpenDocument && citeMap.size > 0
      ? (index: number) => {
          const docId = citeMap.get(index);
          if (docId) onOpenDocument(docId);
        }
      : undefined;

  return (
    <div className={`${mode === "simple" ? "chat-answer-block chat-b-turn cs-simple-turn" : "chat-answer-block chat-b-turn"}${isFailed ? " chat-b-turn--failed" : ""}`}>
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
          {!turn.streaming && !isFailed && turn.answer.trim().length > 0 && (
            <div className="chat-answer-actions">
              <CopyAnswerButton text={turn.answer} />
            </div>
          )}
          {isFailed && (
            <p role="alert" className="chat-turn-error status-error">
              {turn.errorMessage || "Answer failed or was interrupted"}
            </p>
          )}
          {!turn.streaming && ungrounded && !turn.stopped && !isFailed && (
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
                  recalledMemories={turn.memories}
                  messageId={canRate ? turn.messageId : undefined}
                  answerOrigin={turn.answerOrigin}
                  threadId={threadId}
                  learningEnabled={learningEnabled}
                  onOpenDocument={onOpenDocument}
                />
              )}
              {!turn.streaming && turn.citations.length === 0 && turn.memories.length > 0 && (
                <p className="cs-memory-note muted">Answered from memory</p>
              )}
              {canRate && (turn.citations.length === 0 || bucketDocCount === 0) && (
                <TurnRatingControls
                  messageId={turn.messageId!}
                  question={turn.question}
                  answer={turn.answer}
                  savedMemories={turn.savedMemories}
                  recalledMemories={turn.memories}
                  answerOrigin={turn.answerOrigin}
                  citationsCount={turn.citations.length}
                  layout="row"
                  learningEnabled={learningEnabled}
                  threadId={threadId}
                />
              )}
            </>
          ) : (
            <div className="trc-adv-footer">
              <MemorySourcesStrip memories={turn.memories} savedMemories={turn.savedMemories} />
              {canRate && (
                <TurnRatingControls
                  messageId={turn.messageId!}
                  question={turn.question}
                  answer={turn.answer}
                  savedMemories={turn.savedMemories}
                  recalledMemories={turn.memories}
                  answerOrigin={turn.answerOrigin}
                  citationsCount={turn.citations.length}
                  layout="advanced"
                  learningEnabled={learningEnabled}
                  threadId={threadId}
                />
              )}
              {!turn.streaming && <InlineSourcesS1 citations={turn.citations} onOpenDocument={onOpenDocument} />}
              {!turn.streaming && turn.citations.length > 0 && (
                <AdvancedChatFavorite
                  citations={turn.citations}
                  question={turn.question}
                  answer={turn.answer}
                />
              )}
            </div>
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
          {!turn.streaming && showDeepDive && onDeepDive && (
            <div className="chat-inv-footer">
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
              <h5 className="chat-mem-panel-title">Recalled personal context (not cited document evidence)</h5>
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
  failed = false,
  onResume,
  onDelete,
  onRename,
}: {
  thread: ChatThread;
  active: boolean;
  streaming: boolean;
  unread: boolean;
  failed?: boolean;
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
        {!streaming && failed && (
          <span className="chat-thread-failed" role="status" aria-label="Answer failed" title="Answer failed">
            !
          </span>
        )}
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
  failedIds,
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
  failedIds?: Set<string>;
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
            failed={failedIds?.has(t.id)}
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
  const sessionUser = currentUser();
  const principalId = sessionUser?.id ?? "operator";
  const tenantId = sessionUser?.tenant_id ?? "default";
  const lastThreadScopedKey = buildLastThreadKey(tenantId, principalId);
  const [question, setQuestion] = useState(() =>
    loadDraft(chatDraftStorageKey(tenantId, principalId, null)),
  );
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [streaming, setStreamingState] = useState<Streaming | null>(null);
  const streamingRef = useRef<Streaming | null>(null);
  function setStreaming(next: Streaming | null) {
    streamingRef.current = next;
    setStreamingState(next);
  }
  const [showReasoning, setShowReasoning] = useState(true);
  // Chat level (#942): Quick (fast multilingual), Deep (RAG+KAG+rerank), Agentic (tools+judge).
  const [chatMode, setChatMode] = useState<ChatMode>(() =>
    migrateChatMode(loadJSON<unknown>(CHAT_MODE_KEY, "deep")),
  );
  useEffect(() => {
    saveJSON(CHAT_MODE_KEY, chatMode);
  }, [chatMode]);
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
  const voiceAlternativesRef = useRef<{ text: string; alternatives: string[] } | null>(null);
  const voiceAutoSendTimerRef = useRef<number | null>(null);
  const voiceLoopTimersRef = useRef<Set<number>>(new Set());
  const voiceSessionGenRef = useRef(0);
  const mountedRef = useRef(true);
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
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearVoiceAutoSendTimer();
      clearVoiceLoopTimers();
      voiceSessionGenRef.current += 1;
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
  const [threadsLoaded, setThreadsLoaded] = useState(false);
  const [threadId, setThreadId] = useState<string | null>(null);
  const activePollerKey = threadId ?? "local";
  const turnPollerRegistry = useMemo(() => new TurnMemoryPollerRegistry(), [activePollerKey]);
  useEffect(() => () => turnPollerRegistry.dispose(), [turnPollerRegistry]);
  const activeDraftKey = chatDraftStorageKey(tenantId, principalId, threadId);
  const draftKeyRef = useRef(activeDraftKey);
  // Persist composer draft per (tenant, principal, thread); switch to that thread's own saved draft
  // when the open thread changes without writing the previous thread's text into the new key.
  useEffect(() => {
    if (draftKeyRef.current !== activeDraftKey) {
      draftKeyRef.current = activeDraftKey;
      setQuestion(loadDraft(activeDraftKey));
    } else {
      saveDraft(activeDraftKey, question);
    }
  }, [activeDraftKey, question]);
  // Per-thread background streaming: a conversation keeps streaming (and persists) when you switch
  // to another one. These track which threads are mid-stream (sidebar spinner) and which finished
  // while you were away (sidebar unread dot, cleared when you open them).
  const [streamingThreads, setStreamingThreads] = useState<Set<string>>(new Set());
  const [unreadThreads, setUnreadThreads] = useState<Set<string>>(new Set());
  const [failedThreads, setFailedThreads] = useState<Set<string>>(new Set());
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
  const localKeyRef = useRef<string>(makeLocalKey());
  const navSeqRef = useRef(0);
  const truncateSeqRef = useRef(0);
  const resumeAbortRef = useRef<AbortController | null>(null);
  // Latest `active` for the async completion handler (props are captured stale in the closure).
  const activeRef = useRef(active);
  activeRef.current = active;
  useEffect(() => {
    if (!active) {
      cancelVoiceCapture();
      clearVoiceLoopTimers();
      stopSpeaking();
      narratingRef.current = false;
      if (mountedRef.current) setNarrating(false);
    }
  }, [active]);

  function refreshThreads() {
    listChatThreads()
      .then((list) => {
        setThreads(list);
        setThreadsLoaded(true);
      })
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

  // In-app thread deep links (#1203, History view): ChatPanel stays mounted across tab switches,
  // so also follow later `#/chat?thread=<id>` hash changes, not just the initial mount.
  useEffect(() => {
    function onHashChange() {
      const q = window.location.hash.split("?")[1] ?? "";
      const targetId = new URLSearchParams(q).get("thread");
      if (targetId) {
        didDeepLinkThread.current = true;
        didAutoResume.current = true;
        resume(targetId);
      }
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // Restore the last active thread on return so Chat doesn't come back to an empty panel. The id is
  // captured at mount (before the persist effect below can overwrite it) and resumed once the thread
  // list confirms it still exists. Runs at most once, and never overrides an already-open thread.
  const lastThreadOnMount = useRef<string | null>(loadInitialLastThread(lastThreadScopedKey));
  const didAutoResume = useRef(false);
  useEffect(() => {
    if (didAutoResume.current) return;
    const last = lastThreadOnMount.current;
    if (!last || threadId !== null) {
      didAutoResume.current = true;
      return;
    }
    if (!threads.some((t) => t.id === last)) {
      if (threadsLoaded) {
        // Stale or cross-user thread id in lastThread: clear quietly once the list has loaded.
        didAutoResume.current = true;
        removeKey(lastThreadScopedKey);
      }
      return;
    }
    didAutoResume.current = true;
    resume(last, { silentOnMissing: true });
  }, [threads, threadId, threadsLoaded, lastThreadScopedKey]);

  // Persist the active thread id per (tenant, principal) (removes key on a fresh chat).
  useEffect(() => {
    if (threadId) saveJSON(lastThreadScopedKey, threadId);
    else removeKey(lastThreadScopedKey);
  }, [threadId, lastThreadScopedKey]);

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

  // Stream key for an unthreaded conversation; unique per local conversation so streams from a
  // reset conversation never mix tokens with a later local conversation.
  const currentKey = () => threadRef.current ?? localKeyRef.current;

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

  function appendExchange(
    s: Streaming,
    grounded: boolean,
    agentMode: string | null = null,
    completion?: { messageId?: string | null; learningStatus?: string | null; answerOrigin?: string | null },
  ) {
    const isFailed = Boolean(s.failed);
    const draftText = Object.values(s.stepLiveText ?? {}).join("\n\n").trim();
    const answerText = s.answer.trim() ? s.answer : s.stopped ? draftText : s.answer;
    if (!isFailed && !answerText.trim() && (!s.stopped || (s.steps.length === 0 && !s.reasoning.trim()))) {
      return;
    }
    setExchanges((prev) => {
      const nextUserTurnIndex =
        prev.reduce((max, ex) => Math.max(max, ex.userTurnIndex ?? -1), -1) + 1;
      return [
        ...prev,
        {
          question: s.question,
          reasoning: s.reasoning || undefined,
          steps: s.steps.map((st) =>
            st.status === "running" ? { ...st, status: s.stopped || isFailed ? "failed" : "done" } : st,
          ),
          segments: s.segments,
          stepLiveText: s.stepLiveText,
          ranking: s.ranking,
          metrics: s.metrics,
          stopped: s.stopped,
          failed: isFailed,
          errorMessage: isFailed ? s.errorMessage || "Answer failed or was interrupted" : undefined,
          startedAt: s.startedAt,
          agentMode,
          userTurnIndex: nextUserTurnIndex,
          superseded: false,
          keyId: `live-${s.startedAt}-${nextUserTurnIndex}`,
          messageId: completion?.messageId ?? undefined,
          learningStatus: completion?.learningStatus ?? null,
          answerOrigin: completion?.answerOrigin ?? null,
          answer: {
            answer: answerText,
            citations: s.citations,
            grounded,
            memories: s.memories,
            saved_memories: s.savedMemories,
            rewritten_query: s.rewrittenQuery,
            filters: s.filters,
            message_id: completion?.messageId ?? null,
            learning_status: completion?.learningStatus ?? null,
            answer_origin: completion?.answerOrigin ?? null,
          },
        },
      ];
    });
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

  function clearVoiceLoopTimers() {
    for (const id of voiceLoopTimersRef.current) window.clearTimeout(id);
    voiceLoopTimersRef.current.clear();
  }

  function scheduleVoiceLoop(fn: () => void, ms: number) {
    if (!mountedRef.current || !activeRef.current) return;
    const id = window.setTimeout(() => {
      voiceLoopTimersRef.current.delete(id);
      if (!mountedRef.current || !activeRef.current) return;
      fn();
    }, ms);
    voiceLoopTimersRef.current.add(id);
  }

  function maybeLoopVoice() {
    if (!mountedRef.current || !activeRef.current || !handsFreeRef.current) return;
    // Only consider the current thread's in-flight stream, not other threads' background streams.
    if (liveRef.current.has(currentKey())) return;
    scheduleVoiceLoop(() => startVoiceIdleRef.current?.(), 350);
  }

  function startNarration(text: string, lang: VoiceLangCode, fromAuto: boolean) {
    if (fromAuto && (!mountedRef.current || !activeRef.current)) return;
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
        if (mountedRef.current) setNarrating(false);
        if (fromAuto) maybeLoopVoice();
      },
      undefined,
      { onUnavailable: () => {
        if (mountedRef.current) showTtsNotice(lang);
      } },
    );
    narratingRef.current = started;
    setNarrating(started);
  }

  function stopNarration() {
    clearVoiceLoopTimers();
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

  function completeStream(
    key: string,
    grounded: boolean,
    agentMode: string | null,
    controller: AbortController,
    completion?: { messageId?: string | null; learningStatus?: string | null; answerOrigin?: string | null },
  ) {
    // Per-run identity guard: an older completing stream must never delete a newer stream's entries.
    if (controllersRef.current.get(key) !== controller) return;
    controllersRef.current.delete(key);
    const acc = liveRef.current.get(key);
    liveRef.current.delete(key);
    if (mountedRef.current) setFlag(setStreamingThreads, key, false);
    refreshThreads(); // title seeded from the first message; updated_at bumped
    if (!mountedRef.current) return;
    const isFailed = Boolean(acc?.failed);
    if (key === currentKey()) {
      if (acc) appendExchange(acc, isFailed ? false : grounded, agentMode, completion);
      setStreaming(null);
    } else if (!isFailed && acc?.answer.trim() && !key.startsWith("__local__:")) {
      setFlag(setUnreadThreads, key, true); // finished in the background -> unread badge
    }
    if (isFailed && key !== currentKey() && !key.startsWith("__local__:")) {
      // Background failures never set the unread badge, but get a visible failure indicator.
      setFlag(setFailedThreads, key, true);
    }
    if (!activeRef.current && !isFailed) onBackgroundDone?.(); // Chat tab unread only on success

    // Option E: speak voice-originated answers aloud in their question language, and optionally
    // continue hands-free listening once speech playback finishes. Never narrate failed turns.
    if (
      mountedRef.current &&
      activeRef.current &&
      !isFailed &&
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
        scheduleVoiceLoop(maybeLoopVoice, 500);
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
    const voiceAltEntry = voiceAlternativesRef.current;
    const voiceAsrAlternatives =
      voiceAltEntry && voiceAltEntry.text.trim() === q ? voiceAltEntry.alternatives : undefined;
    voiceAlternativesRef.current = null;
    // Read live refs so stale closures or concurrent starts on the same conversation never overlap.
    const originThreadId = threadRef.current;
    const originKey = originThreadId ?? localKeyRef.current;
    if (!q || streamingRef.current !== null || controllersRef.current.has(originKey)) return;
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

    // Register controller + live accumulator synchronously BEFORE any await so Stop works during
    // createChatThread and concurrent streams cannot overwrite each other's map entries.
    const controller = new AbortController();
    const originNavSeq = navSeqRef.current;
    liveRef.current.set(originKey, init);
    controllersRef.current.set(originKey, controller);
    setFlag(setStreamingThreads, originKey, true);
    if (originThreadId) setFlag(setFailedThreads, originThreadId, false);
    setStreaming(init); // instant feedback in the current view

    const cleanupOrigin = () => {
      if (controllersRef.current.get(originKey) !== controller) return;
      controllersRef.current.delete(originKey);
      liveRef.current.delete(originKey);
      setFlag(setStreamingThreads, originKey, false);
      if (mountedRef.current && originKey === currentKey()) setStreaming(null);
    };
    // Pre-stream abort cleans up immediately even if createChatThread is still pending.
    const onPreStreamAbort = () => cleanupOrigin();
    controller.signal.addEventListener("abort", onPreStreamAbort);

    void (async () => {
      // Persist conversations server-side: create a thread on the first turn, then reuse it. The
      // server loads history from the thread, so the client-sent history is empty when threaded.
      let tid = originThreadId;
      // Incognito: never create a thread - the backend is stateless without a thread_id, so the
      // conversation lives only in client-held history and nothing is persisted.
      if (!tid && !incognito) {
        try {
          tid = (await createChatThread()).id;
        } catch {
          if (controller.signal.aborted || controllersRef.current.get(originKey) !== controller) {
            controller.signal.removeEventListener("abort", onPreStreamAbort);
            cleanupOrigin();
            return;
          }
          tid = null; // persistence unavailable -> fall back to stateless client-held history
        }
      }
      controller.signal.removeEventListener("abort", onPreStreamAbort);
      // Bail cleanly if Stop was pressed or the user navigated elsewhere while creating the thread.
      if (
        controller.signal.aborted ||
        controllersRef.current.get(originKey) !== controller ||
        navSeqRef.current !== originNavSeq ||
        threadRef.current !== originThreadId
      ) {
        cleanupOrigin();
        return;
      }
      const key = tid ?? localKeyRef.current;
      if (key !== originKey) {
        if (controllersRef.current.has(key)) {
          cleanupOrigin();
          return; // another run already owns that thread's slot; never overwrite it
        }
        controllersRef.current.set(key, controller);
        liveRef.current.set(key, liveRef.current.get(originKey) ?? init);
        controllersRef.current.delete(originKey);
        liveRef.current.delete(originKey);
        setFlag(setStreamingThreads, originKey, false);
        setFlag(setStreamingThreads, key, true);
      }
      if (tid && tid !== originThreadId) {
        threadRef.current = tid;
        setThreadId(tid);
      }
      const history: ChatTurn[] = tid
        ? []
        : exchanges.flatMap((ex) => [
            { role: "user" as const, content: ex.question },
            { role: "assistant" as const, content: ex.answer.answer },
          ]);
      try {
        const {
          grounded,
          agentMode: doneAgentMode,
          completed,
          error: streamError,
          messageId,
          learningStatus,
          answerOrigin,
        } = await chatStream(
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
              patchThread(key, (s) => ({ ...s, failed: true, errorMessage: m }));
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
            ...(voiceAsrAlternatives?.length ? { asrAlternatives: voiceAsrAlternatives } : {}),
          },
          forceA ? { forceAgentic: true } : undefined,
        );
        if (!completed) {
          patchThread(key, (s) => ({
            ...s,
            failed: true,
            errorMessage: s.errorMessage || streamError || "Answer stream ended before completion.",
          }));
        }
        completeStream(key, completed && grounded, doneAgentMode, controller, {
          messageId,
          learningStatus,
          answerOrigin,
        });
      } catch (err) {
        if (controllersRef.current.get(key) !== controller) return;
        if (controller.signal.aborted) {
          patchThread(key, (s) => ({ ...s, stopped: true })); // mark the turn as user-stopped
          completeStream(key, false, null, controller); // keep whatever streamed before Stop
          return;
        }
        // Non-abort failure (HTTP status, network drop): surface persistently on the failed turn
        // (with partial tokens if any) instead of discarding tokens or failing silently off-thread.
        const msg = err instanceof Error ? err.message : "unknown error";
        patchThread(key, (s) => ({ ...s, failed: true, errorMessage: s.errorMessage || msg }));
        completeStream(key, false, null, controller);
      }
    })();
  }

  function stop() {
    controllersRef.current.get(currentKey())?.abort();
  }

  function clearVoiceAutoSendTimer() {
    if (voiceAutoSendTimerRef.current !== null) {
      window.clearTimeout(voiceAutoSendTimerRef.current);
      voiceAutoSendTimerRef.current = null;
    }
  }

  // Cancel active dictation without ever auto-sending or dropping partial text into a new thread.
  function cancelVoiceCapture() {
    clearVoiceAutoSendTimer();
    voiceAlternativesRef.current = null;
    voiceSessionGenRef.current += 1;
    const s = voiceSessionRef.current;
    voiceSessionRef.current = null; // detach before abort so its onEnd("abort") is ignored as stale
    if (s) s.abort();
    if (mountedRef.current) {
      setListening(false);
      setVoiceLiveText("");
      setVoiceInterim("");
      setDraftVoiceLang(null);
    }
  }

  // New conversation: switch to a fresh empty thread. Any in-flight stream keeps running in the
  // background (we do NOT abort it) and lands as an unread conversation when it finishes.
  function toggleVoiceInput(langCode?: VoiceLangCode) {
    const existing = voiceSessionRef.current;
    if (listening && existing) {
      existing.stop("stop"); // explicit user Stop button ("Stop and send question")
      return;
    }
    // Barge-in: starting to speak stops any ongoing spoken answer.
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    voiceFatalRef.current = false;
    voiceAlternativesRef.current = null;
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
        silenceAutoStopMs: VOICE_SILENCE_AUTOSTOP_MS,
        ctor: Ctor,
      },
      {
        onStart: () => {
          if (mountedRef.current && voiceSessionRef.current === session) setListening(true);
        },
        onUpdate: (fullText, interimText) => {
          if (!mountedRef.current || voiceSessionRef.current !== session) return;
          voiceAlternativesRef.current = { text: fullText, alternatives: session.getAlternatives() };
          setVoiceLiveText(fullText);
          setVoiceInterim(interimText);
          setDraftVoiceLang(langAtStart);
        },
        onEnd: (finalText, reason) => {
          if (!mountedRef.current || voiceSessionRef.current !== session) return;
          voiceSessionRef.current = null;
          setListening(false);
          setVoiceInterim("");
          if (reason === "abort") {
            voiceAlternativesRef.current = null;
            setVoiceLiveText("");
            return;
          }
          const t = finalText.trim();
          voiceAlternativesRef.current = t
            ? { text: t, alternatives: session.getAlternatives() }
            : null;
          setVoiceLiveText(t);
          if (t) setDraftVoiceLang(langAtStart);
          const latest = voiceStateRef.current;
          if (
            !voiceFatalRef.current &&
            latest.autoSendVoice &&
            t &&
            latest.streaming === null
          ) {
            clearVoiceAutoSendTimer();
            const gen = voiceSessionGenRef.current;
            voiceAutoSendTimerRef.current = window.setTimeout(() => {
              voiceAutoSendTimerRef.current = null;
              if (!mountedRef.current || voiceSessionGenRef.current !== gen) return;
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
          if (!mountedRef.current || voiceSessionRef.current !== session) return;
          voiceFatalRef.current = true;
          setVoiceError(message);
          setListening(false);
        },
      },
    );
    clearVoiceAutoSendTimer();
    voiceSessionGenRef.current += 1;
    const prevSession = voiceSessionRef.current;
    voiceSessionRef.current = null;
    prevSession?.dispose();
    voiceSessionRef.current = session;
    setDraftVoiceLang(langAtStart);
    const ok = session.start();
    setListening(ok);
    if (!ok) voiceSessionRef.current = null;
  }

  useEffect(() => {
    startVoiceIdleRef.current = () => {
      if (!mountedRef.current || !activeRef.current) return;
      if (!voiceSessionRef.current && !listening && streaming === null && !liveRef.current.has(currentKey())) {
        toggleVoiceInput();
      }
    };
  });

  function selectInputMethod(method: "write" | "speak") {
    if (method === "write") {
      cancelVoiceCapture();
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
    navSeqRef.current += 1;
    truncateSeqRef.current += 1;
    resumeAbortRef.current?.abort();
    resumeAbortRef.current = null;
    stopSpeaking();
    clearVoiceLoopTimers();
    narratingRef.current = false;
    setNarrating(false);
    cancelVoiceCapture();
    setVoiceError(null);
    threadRef.current = null;
    localKeyRef.current = makeLocalKey(); // fresh local key isolates prior unthreaded streams
    setStreaming(null);
    setExchanges([]);
    setErrorMsg(null);
    setRail({ mode: "none" });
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

  async function runDeepDive(turnIndex: number) {
    const tid = threadRef.current;
    const key = tid ?? localKeyRef.current;
    if (streamingRef.current !== null || controllersRef.current.has(key)) return;
    const ex = exchanges[turnIndex];
    if (!ex || (exchangeHasAgentic(ex) && !ex.failed)) return;
    setErrorMsg(null);
    const q = ex.question;
    const priorHistory: ChatTurn[] = tid
      ? []
      : exchanges.flatMap((item) => [
          { role: "user" as const, content: item.question },
          { role: "assistant" as const, content: item.answer.answer },
        ]);
    const ttsLang = isVoiceLangCode(draftVoiceLang)
      ? draftVoiceLang
      : isVoiceLangCode(voiceLang)
        ? voiceLang
        : undefined;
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
      voiceTtsLang: ttsLang,
    };
    clearTtsNotice();
    stopSpeaking();
    narratingRef.current = false;
    setNarrating(false);
    setStreaming(init);
    liveRef.current.set(key, init);
    setFlag(setStreamingThreads, key, true);
    const controller = new AbortController();
    controllersRef.current.set(key, controller);
    setFlag(setFailedThreads, key, false);
    try {
      const {
        grounded,
        agentMode: doneAgentMode,
        completed,
        error: streamError,
        messageId,
        learningStatus,
        answerOrigin,
      } = await chatStream(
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
            patchThread(key, (s) => ({ ...s, failed: true, errorMessage: m }));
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
        { forceAgentic: true },
      );
      const accError = liveRef.current.get(key)?.errorMessage;
      if (!completed || accError || liveRef.current.get(key)?.failed) {
        // A failed Deep dive never appends a turn over prior answers; keep the original turns and
        // surface the failure banner while the original turn's Deep dive stays available to retry.
        if (controllersRef.current.get(key) !== controller) return;
        controllersRef.current.delete(key);
        liveRef.current.delete(key);
        if (mountedRef.current) setFlag(setStreamingThreads, key, false);
        if (mountedRef.current && key === currentKey()) {
          setStreaming(null);
          setErrorMsg(accError || streamError || "Deep dive failed");
        }
        return;
      }
      completeStream(key, grounded, doneAgentMode ?? "agentic", controller, {
        messageId,
        learningStatus,
        answerOrigin,
      });
    } catch (err) {
      if (controllersRef.current.get(key) !== controller) return;
      if (controller.signal.aborted) {
        patchThread(key, (s) => ({ ...s, stopped: true }));
        completeStream(key, false, null, controller);
        return;
      }
      controllersRef.current.delete(key);
      liveRef.current.delete(key);
      if (mountedRef.current) setFlag(setStreamingThreads, key, false);
      if (mountedRef.current && key === currentKey()) {
        setStreaming(null);
        setErrorMsg(err instanceof Error ? err.message : "Deep dive failed");
      }
    }
  }

  // Delete a turn (and everything after it) from the UI + the persisted thread. Maps the turn index
  // to its backing user message ordinal so flattened previous_answers snapshots never shift targets.
  async function truncateFrom(turnIndex: number): Promise<boolean> {
    setRail({ mode: "none" });
    const uIdx = exchanges[turnIndex]?.userTurnIndex;
    const serverUserOrdinal = uIdx ?? turnIndex;
    const sliceIdx =
      uIdx != null
        ? Math.max(0, exchanges.findIndex((e) => e.userTurnIndex === uIdx))
        : turnIndex;
    const tid = threadRef.current;
    const seq = ++truncateSeqRef.current;
    let serverOk = true;
    if (tid) {
      try {
        const msgs = await getThreadMessages(tid);
        const target = msgs.filter((m) => m.role === "user")[serverUserOrdinal];
        if (target) await deleteMessagesFrom(tid, target.id);
      } catch {
        serverOk = false; // best-effort: still trim UI if still on the same thread & truncation
      }
    }
    if (!mountedRef.current || threadRef.current !== tid || truncateSeqRef.current !== seq) return false;
    setExchanges((prev) => prev.slice(0, sliceIdx));
    if (tid && serverOk) refreshThreads();
    return true;
  }

  function remainingUserTurns(fromIndex: number): number {
    const uIdx = exchanges[fromIndex]?.userTurnIndex;
    if (uIdx == null) return exchanges.length - fromIndex;
    return new Set(exchanges.slice(fromIndex).map((e) => e.userTurnIndex ?? uIdx)).size;
  }

  function deleteQuestion(turnIndex: number) {
    if (streamingRef.current !== null) return; // never modify history mid-stream
    void truncateFrom(turnIndex);
  }

  function editQuestion(turnIndex: number) {
    if (streamingRef.current !== null) return;
    const tid = threadRef.current;
    const q = exchanges[turnIndex]?.question ?? "";
    void truncateFrom(turnIndex).then((applied) => {
      if (applied && mountedRef.current && threadRef.current === tid) setQuestion(q);
    });
  }

  function resume(id: string, opts?: { silentOnMissing?: boolean }) {
    cancelVoiceCapture();
    stopSpeaking();
    clearVoiceLoopTimers();
    narratingRef.current = false;
    setNarrating(false);
    setErrorMsg(null);
    setRail({ mode: "none" }); // a turnIndex from the previous thread must not leak across
    threadRef.current = id; // set synchronously so patches/routing target the new thread immediately
    const seq = ++navSeqRef.current;
    truncateSeqRef.current += 1;
    resumeAbortRef.current?.abort();
    const fetchCtrl = new AbortController();
    resumeAbortRef.current = fetchCtrl;
    setThreadId(id);
    const liveNow = liveRef.current.get(id);
    const ctrlNow = controllersRef.current.get(id);
    setStreaming(liveNow && ctrlNow && !ctrlNow.signal.aborted ? liveNow : null);
    setExchanges([]); // never display the previous thread's exchanges while loading
    setFlag(setUnreadThreads, id, false); // opening it clears the unread badge
    setFlag(setFailedThreads, id, false);
    getThreadMessages(id, fetchCtrl.signal)
      .then((messages) => {
        if (!mountedRef.current || navSeqRef.current !== seq || threadRef.current !== id) return;
        // Re-read live state at apply time: stream may have finished or been replaced during fetch.
        const live = liveRef.current.get(id);
        const ctrl = controllersRef.current.get(id);
        const attach = live && ctrl && !ctrl.signal.aborted ? live : null;
        // Pair consecutive user -> assistant messages back into exchanges. Reasoning + citations
        // are persisted with the assistant turn, so a resumed thread re-shows them (and the
        // top-documents source cards). A trailing user turn with no reply is the in-flight question
        // of a still-streaming thread - the live accumulator renders it, so skip it here.
        setExchanges(exchangesFromMessages(messages));
        setStreaming(attach);
      })
      .catch((err: unknown) => {
        if (!mountedRef.current || navSeqRef.current !== seq || threadRef.current !== id) return;
        if (err instanceof Error && err.name === "AbortError") return;
        if (opts?.silentOnMissing && err instanceof ApiError && err.status === 404) {
          // Last thread belonged to another user or was deleted: reset quietly, no error banner.
          threadRef.current = null;
          setThreadId(null);
          setExchanges([]);
          removeKey(lastThreadScopedKey);
          return;
        }
        setErrorMsg(err instanceof Error ? err.message : "unknown error");
      });
  }

  function removeThread(id: string) {
    controllersRef.current.get(id)?.abort();
    controllersRef.current.delete(id);
    liveRef.current.delete(id);
    setFlag(setStreamingThreads, id, false);
    setFlag(setUnreadThreads, id, false);
    setFlag(setFailedThreads, id, false);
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

  const completedTurns: TurnView[] = exchanges.map((ex) => ({
    question: ex.question,
    reasoning: ex.reasoning ?? "",
    steps: ex.steps ?? [],
    segments: ex.segments,
    stepLiveText: ex.stepLiveText,
    answer: ex.answer.answer,
    citations: ex.answer.citations,
    memories: ex.answer.memories ?? [],
    savedMemories: ex.answer.saved_memories ?? [],
    rewrittenQuery: ex.answer.rewritten_query ?? null,
    filters: ex.answer.filters ?? null,
    grounded: ex.answer.grounded,
    streaming: false,
    ranking: ex.ranking ?? [],
    metrics: ex.metrics ?? null,
    stopped: ex.stopped ?? false,
    startedAt: ex.startedAt,
    failed: ex.failed,
    errorMessage: ex.errorMessage,
    messageId: ex.messageId ?? ex.answer.message_id ?? undefined,
    learningStatus: ex.learningStatus ?? ex.answer.learning_status ?? null,
    answerOrigin: ex.answerOrigin ?? ex.answer.answer_origin ?? null,
    superseded: ex.superseded,
  }));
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
    turns = [...completedTurns, sView];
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
          failedIds={failedThreads}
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

          <TurnMemoryPollingContext.Provider value={turnPollerRegistry}>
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
              <li
                key={`${threadId ?? "local"}-${exchanges[i]?.keyId ?? i}-${turn.startedAt ?? 0}`}
                className="chat-exchange"
              >
                <AnswerBlock
                  turn={turn}
                  onOpenDocument={openInRail}
                  canModify={streaming === null && !exchanges[i]?.superseded}
                  onEdit={() => editQuestion(i)}
                  onDelete={() => deleteQuestion(i)}
                  onCopyQuestion={() => setQuestion(turn.question)}
                  showReasoning={showReasoning}
                  turnsToRemove={remainingUserTurns(i)}
                  mode={mode}
                  showDeepDive={!turn.streaming && exchanges[i] ? !exchangeHasAgentic(exchanges[i]) || Boolean(exchanges[i].failed) : false}
                  deepDiveDisabled={streaming !== null}
                  onDeepDive={() => void runDeepDive(i)}
                  learningEnabled={memoryWrite && !incognito}
                  threadId={threadId}
                />
              </li>
            ))}
          </ol>
          </TurnMemoryPollingContext.Provider>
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
                {lastNarratableAnswer && streaming === null ? (
                  <div className="chat-simple-narr-row">
                    <NarrationToggleButton
                      narrating={narrating}
                      onStop={stopNarration}
                      onNarrate={() =>
                        startNarration(
                          lastNarratableAnswer,
                          lastVoiceLang ?? voiceLang,
                          false,
                        )
                      }
                    />
                  </div>
                ) : null}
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
                        <NarrationToggleButton
                          narrating={narrating}
                          onStop={stopNarration}
                          onNarrate={() =>
                            startNarration(
                              lastNarratableAnswer,
                              lastVoiceLang ?? voiceLang,
                              false,
                            )
                          }
                        />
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
