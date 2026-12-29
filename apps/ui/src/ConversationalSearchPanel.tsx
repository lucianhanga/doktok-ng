import { Fragment, useCallback, useEffect, useRef, useState } from "react";

import { ActionToast } from "./ActionToast";
import { fetchMyHistory, type SearchHistoryItem } from "./historyApi";
import type { UiMode } from "./mode";
import { loadJSON, saveJSON } from "./persist";
import {
  changedNodeIds,
  cloneAst,
  collectRules,
  emptySearchAst,
  findNodeById,
  findPathById,
  formatFormula,
  highlightParts,
  insertAtPath,
  isSearchGroup,
  leafActive,
  removeById,
  STARTER_PRESETS,
  toggleGroupCombinator,
  toggleGroupNot,
  updateValueById,
  type SearchAstNode,
  type SearchGroup,
  type SearchRule,
} from "./searchAst";
import {
  postSearchQuery,
  postSearchRefine,
  type SearchResultItem,
} from "./searchQueryApi";
import {
  getSpeechRecognitionConstructor,
  tagForCode,
  VoiceDictationSession,
  type VoiceLangCode,
} from "./speechRecognition";
import { useMediaQuery } from "./hooks";
import "./conversationalSearch.css";

const VOICE_LANG_KEY = "doktok.voice.lang";
const GLOW_MS = 1500;
const AI_UNDO_CAP = 10;
const PAUSE_MS = 1200;

const FIELD_LABELS: Record<string, string> = {
  title: "Title",
  any: "Text",
  entity: "Entity",
  tag: "Tag",
  summary: "Summary",
  ingestion_date: "Ingested",
  document_date: "Doc date",
};

const FIELD_DOTS: Record<string, string> = {
  title: "#5aa0e6",
  any: "#9aa2ae",
  entity: "#b197fc",
  tag: "#4cc266",
  summary: "#d8a53f",
  ingestion_date: "#4cc266",
  document_date: "#4cc266",
};

const MATCH_BADGE_LABELS: Record<string, string> = {
  title: "Title",
  summary: "Summary",
  entity: "Entity",
  tag: "Tag",
  date: "Date",
};

interface StatusInfo {
  kind: "llm" | "local" | "neutral";
  badge: string;
  text: string;
  meta?: string;
}

interface UndoToastState {
  seq: number;
  message: string;
  detail: string | null;
  path: number[];
  node: SearchAstNode;
}

interface EditingState {
  id: string;
  value: string;
  value2: string;
}

export interface ConversationalSearchPanelProps {
  mode?: UiMode;
  onOpenDocument?: (id: string) => void;
  initialAst?: SearchGroup | null;
  initialAstNonce?: number;
}

function operatorLabel(r: SearchRule): string {
  if (r.field === "tag") {
    if (r.operator === "has") return "has tag";
    return r.operator;
  }
  return r.operator;
}

function isDateRule(r: SearchRule): boolean {
  return r.field === "ingestion_date" || r.field === "document_date";
}

function renderHighlighted(text: string, needles: string[]) {
  return highlightParts(text, needles).map((part, i) =>
    part.hit ? (
      <mark key={i}>{part.text}</mark>
    ) : (
      <Fragment key={i}>{part.text}</Fragment>
    ),
  );
}

function docExt(filename: string): string {
  const ext = (filename.split(".").pop() || "").toLowerCase();
  if (ext === "pdf") return "PDF";
  if (["jpg", "jpeg", "png", "webp", "tif", "tiff"].includes(ext)) return "JPG";
  return ext ? ext.slice(0, 3).toUpperCase() : "DOC";
}

function DocThumb({ ext }: { ext: string }) {
  const band = ext === "PDF" ? "#d94f59" : "#4a90d9";
  return (
    <svg className="cs-doc-thumb" viewBox="0 0 38 44" aria-hidden="true">
      <rect x="1" y="1" width="36" height="42" rx="4" fill="var(--thumb-bg)" stroke="#c9ced6" />
      <path d="M27 1l9 9h-9z" fill="#e2e5ea" />
      <rect x="6" y="15" width="24" height="2.5" rx="1" fill="#d3d7df" />
      <rect x="6" y="20" width="18" height="2.5" rx="1" fill="#e1e4ea" />
      <rect x="4" y="32" width="30" height="9" rx="2" fill={band} />
      <text x="19" y="38.5" textAnchor="middle" fontSize="7" fontFamily="sans-serif" fontWeight="700" fill="#ffffff">
        {ext}
      </text>
    </svg>
  );
}

function groupSummaryText(g: SearchGroup): string {
  const activeKids = g.children.filter((c) =>
    c.kind === "group" ? c.children.length > 0 : leafActive(c),
  );
  if (!activeKids.length) return "No active filters";
  return `${activeKids.length} item${activeKids.length === 1 ? "" : "s"}${g.not ? " · inverted" : ""}`;
}

export function ConversationalSearchPanel({
  mode = "simple",
  onOpenDocument,
  initialAst,
  initialAstNonce = 0,
}: ConversationalSearchPanelProps) {
  const isPhoneLayout = useMediaQuery("(max-width: 640px)");

  const [ast, setAst] = useState<SearchGroup>(() =>
    initialAst && isSearchGroup(initialAst) ? cloneAst(initialAst) : emptySearchAst(),
  );
  const astRef = useRef(ast);
  astRef.current = ast;

  const [results, setResults] = useState<SearchResultItem[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);
  const [hasRun, setHasRun] = useState<boolean>(() => Boolean(initialAst));

  const [status, setStatus] = useState<StatusInfo>({
    kind: "neutral",
    badge: "Ready",
    text: "Speak or type a filter to start",
  });
  const [querying, setQuerying] = useState(false);
  const [refining, setRefining] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const [changedIds, setChangedIds] = useState<Set<string>>(new Set());
  const glowTimerRef = useRef<number | null>(null);

  const [aiUndoCount, setAiUndoCount] = useState(0);
  const aiUndoStackRef = useRef<SearchGroup[]>([]);
  const recentUtterancesRef = useRef<string[]>([]);

  const seqRef = useRef(0);
  const querySeqRef = useRef(0);
  const refineAbortRef = useRef<AbortController | null>(null);
  const queryAbortRef = useRef<AbortController | null>(null);

  const [editing, setEditing] = useState<EditingState | null>(null);
  const editingRef = useRef<EditingState | null>(null);
  const setEditingBoth = useCallback((next: EditingState | null) => {
    editingRef.current = next;
    setEditing(next);
  }, []);

  const [toast, setToast] = useState<UndoToastState | null>(null);
  const toastSeqRef = useRef(0);

  const [draft, setDraft] = useState("");
  const [voiceLang, setVoiceLang] = useState<VoiceLangCode>(() => {
    const saved = loadJSON<string>(VOICE_LANG_KEY, "de");
    return saved === "en" || saved === "de" || saved === "ro" ? saved : "de";
  });
  const [voicePickerOpen, setVoicePickerOpen] = useState(false);
  const [listening, setListening] = useState(false);
  const [liveTranscript, setLiveTranscript] = useState("");
  const [pauseTick, setPauseTick] = useState(0);

  const voiceRef = useRef<{
    session: VoiceDictationSession;
    cancelled: boolean;
  } | null>(null);
  const mountedRef = useRef(true);

  const [recentSearches, setRecentSearches] = useState<SearchHistoryItem[]>([]);
  const historyAbortRef = useRef<AbortController | null>(null);

  const stopVoiceWithoutSubmit = useCallback(() => {
    const cur = voiceRef.current;
    if (cur) {
      cur.cancelled = true;
      voiceRef.current = null;
      cur.session.abort();
    }
    setListening(false);
    setLiveTranscript("");
  }, []);

  const triggerGlow = useCallback((ids: Set<string>) => {
    if (glowTimerRef.current !== null) window.clearTimeout(glowTimerRef.current);
    setChangedIds(ids);
    if (ids.size > 0) {
      glowTimerRef.current = window.setTimeout(() => {
        glowTimerRef.current = null;
        if (mountedRef.current) setChangedIds(new Set());
      }, GLOW_MS);
    }
  }, []);

  const executeQuery = useCallback(
    async (
      target: SearchGroup,
      opts: { record: boolean; revertAst?: SearchGroup },
    ): Promise<boolean> => {
      queryAbortRef.current?.abort();
      const ac = new AbortController();
      queryAbortRef.current = ac;
      const qseq = ++querySeqRef.current;
      setQuerying(true);
      try {
        const res = await postSearchQuery(
          target,
          { limit: 30, offset: 0, record: opts.record },
          ac.signal,
        );
        if (ac.signal.aborted || qseq !== querySeqRef.current) return false;
        setResults(Array.isArray(res.items) ? res.items : []);
        setTotal(res.total);
        setElapsedMs(res.elapsed_ms);
        setHasRun(true);
        setQuerying(false);
        return true;
      } catch (err) {
        if (ac.signal.aborted || qseq !== querySeqRef.current) return false;
        setQuerying(false);
        const statusCode = (err as { status?: unknown } | null)?.status;
        if (opts.revertAst && statusCode === 400) {
          astRef.current = opts.revertAst;
          setAst(opts.revertAst);
          setStatus({
            kind: "neutral",
            badge: "Reverted",
            text: "Previous query kept",
          });
          setNotice(
            `Invalid regex from last step — reverted: ${
              err instanceof Error ? err.message : "bad pattern"
            }`,
          );
        } else {
          setNotice(err instanceof Error ? err.message : "Search query failed");
        }
        return false;
      }
    },
    [],
  );

  const applyLocalEdit = useCallback(
    (nextAst: SearchGroup, opts?: { meta?: string }) => {
      seqRef.current += 1;
      refineAbortRef.current?.abort();
      refineAbortRef.current = null;
      setRefining(false);
      astRef.current = nextAst;
      setAst(nextAst);
      setStatus({
        kind: "local",
        badge: "Local edit",
        text: "Updated filter directly",
        meta: opts?.meta ?? "Refetched immediately — 0 LLM calls",
      });
      void executeQuery(nextAst, { record: false });
    },
    [executeQuery],
  );

  const runRefine = useCallback(
    async (utterance: string, lang: string | null) => {
      const u = utterance.trim();
      if (!u) return;
      stopVoiceWithoutSubmit();
      setDraft("");
      setNotice(null);

      refineAbortRef.current?.abort();
      const ac = new AbortController();
      refineAbortRef.current = ac;
      const seq = ++seqRef.current;
      const prevAst = cloneAst(astRef.current);
      setRefining(true);
      setStatus({
        kind: "llm",
        badge: "LLM interpreting…",
        text: u,
      });

      try {
        const res = await postSearchRefine(
          {
            current_ast: prevAst,
            utterance: u,
            language: lang,
            history: recentUtterancesRef.current.slice(-4),
          },
          ac.signal,
        );
        if (ac.signal.aborted || seq !== seqRef.current || !mountedRef.current) return;
        setRefining(false);

        const changed = changedNodeIds(prevAst, res.ast);
        if (res.no_change || changed.size === 0) {
          setStatus({
            kind: "neutral",
            badge: "No change",
            text: res.applied_summary || "No change — nothing to add",
          });
          return;
        }

        aiUndoStackRef.current = [...aiUndoStackRef.current.slice(-(AI_UNDO_CAP - 1)), prevAst];
        setAiUndoCount(aiUndoStackRef.current.length);
        recentUtterancesRef.current = [...recentUtterancesRef.current.slice(-7), u];

        astRef.current = res.ast;
        setAst(res.ast);
        triggerGlow(changed);
        setStatus({
          kind: "llm",
          badge: "LLM applied",
          text: res.applied_summary || "Updated query",
          meta: "Refetching results…",
        });
        const ok = await executeQuery(res.ast, { record: true, revertAst: prevAst });
        if (ok && mountedRef.current && seq === seqRef.current) {
          setStatus({
            kind: "llm",
            badge: "LLM applied",
            text: res.applied_summary || "Updated query",
            meta: "Recorded in search history",
          });
        }
      } catch (err) {
        if (ac.signal.aborted || seq !== seqRef.current || !mountedRef.current) return;
        setRefining(false);
        setStatus({
          kind: "neutral",
          badge: "Refine failed",
          text: err instanceof Error ? err.message : "Could not refine query",
        });
      }
    },
    [executeQuery, stopVoiceWithoutSubmit, triggerGlow],
  );

  const startVoiceDictation = useCallback(
    (langCode?: VoiceLangCode) => {
      stopVoiceWithoutSubmit();
      setVoicePickerOpen(false);
      setNotice(null);
      const langAtStart = langCode ?? voiceLang;
      const Ctor = getSpeechRecognitionConstructor();
      if (!Ctor) {
        setNotice(
          "Voice recognition is not available in this browser. Open DokTok in Chrome over HTTPS or localhost, or type your filter below and press Enter.",
        );
        return;
      }

      const holder: { session: VoiceDictationSession; cancelled: boolean } = {
        session: null as unknown as VoiceDictationSession,
        cancelled: false,
      };
      const session = new VoiceDictationSession(
        {
          tag: tagForCode(langAtStart),
          continuous: true,
          autoRestart: false,
          silenceAutoStopMs: PAUSE_MS,
          stopFallbackMs: 800,
          ctor: Ctor,
        },
        {
          onStart: () => {
            if (!mountedRef.current || holder.cancelled || voiceRef.current !== holder) return;
            setListening(true);
          },
          onUpdate: (fullText) => {
            if (!mountedRef.current || holder.cancelled || voiceRef.current !== holder) return;
            setLiveTranscript(fullText);
            setPauseTick((n) => n + 1);
          },
          onEnd: (finalText, reason) => {
            if (!mountedRef.current || holder.cancelled || voiceRef.current !== holder) return;
            voiceRef.current = null;
            setListening(false);
            setLiveTranscript("");
            if (reason === "abort") return;
            const text = finalText.trim();
            if (text) {
              void runRefine(text, langAtStart);
            } else {
              setStatus({
                kind: "neutral",
                badge: "Nothing heard",
                text: "Speak a filter or type below and press Enter",
              });
            }
          },
          onError: (message) => {
            if (!mountedRef.current || holder.cancelled || voiceRef.current !== holder) return;
            holder.cancelled = true;
            voiceRef.current = null;
            setListening(false);
            setLiveTranscript("");
            setNotice(message);
          },
        },
      );
      holder.session = session;
      voiceRef.current = holder;
      setLiveTranscript("");
      const ok = session.start();
      if (!ok && voiceRef.current === holder) {
        voiceRef.current = null;
      } else if (ok) {
        setListening(true);
      }
    },
    [runRefine, stopVoiceWithoutSubmit, voiceLang],
  );

  const handleMicClick = useCallback(() => {
    const cur = voiceRef.current;
    if (cur && cur.session.isActive && !cur.cancelled) {
      cur.session.stop("stop");
      return;
    }
    startVoiceDictation(voiceLang);
  }, [startVoiceDictation, voiceLang]);

  const submitDraft = useCallback(() => {
    const text = draft.trim();
    if (!text) return;
    void runRefine(text, voiceLang);
  }, [draft, runRefine, voiceLang]);

  const handleRemoveNode = useCallback(
    (id: string) => {
      const current = astRef.current;
      const node = findNodeById(current, id);
      const path = findPathById(current, id);
      if (!node || path === null) return;
      const next = removeById(current, id);
      toastSeqRef.current += 1;
      setToast({
        seq: toastSeqRef.current,
        message: node.kind === "group" ? (path.length === 0 ? "Cleared conditions" : "Group removed") : "Condition removed",
        detail: node.kind === "rule" ? node.value : null,
        path,
        node: cloneAst(node),
      });
      applyLocalEdit(next);
    },
    [applyLocalEdit],
  );

  const handleUndoRemove = useCallback(() => {
    if (!toast) return;
    const restored = insertAtPath(astRef.current, toast.path, toast.node);
    applyLocalEdit(restored);
  }, [applyLocalEdit, toast]);

  const commitEditing = useCallback(() => {
    const cur = editingRef.current;
    if (!cur) return;
    setEditingBoth(null);
    const original = findNodeById(astRef.current, cur.id);
    if (!original || original.kind !== "rule") return;
    const origV2 = original.value2 ?? "";
    if (cur.value === original.value && cur.value2 === origV2) return;
    const next = updateValueById(
      astRef.current,
      cur.id,
      cur.value,
      original.operator === "between" ? cur.value2 : undefined,
    ) as SearchGroup;
    applyLocalEdit(next);
  }, [applyLocalEdit, setEditingBoth]);

  const handleUndoAi = useCallback(() => {
    const stack = aiUndoStackRef.current;
    if (!stack.length) return;
    const prev = stack[stack.length - 1];
    aiUndoStackRef.current = stack.slice(0, -1);
    setAiUndoCount(aiUndoStackRef.current.length);
    applyLocalEdit(cloneAst(prev), { meta: "Undid last AI step — 0 LLM calls" });
  }, [applyLocalEdit]);

  const handleReset = useCallback(() => {
    seqRef.current += 1;
    refineAbortRef.current?.abort();
    refineAbortRef.current = null;
    queryAbortRef.current?.abort();
    queryAbortRef.current = null;
    stopVoiceWithoutSubmit();
    setRefining(false);
    setQuerying(false);
    setEditingBoth(null);
    aiUndoStackRef.current = [];
    setAiUndoCount(0);
    recentUtterancesRef.current = [];
    const empty = emptySearchAst();
    astRef.current = empty;
    setAst(empty);
    setResults([]);
    setTotal(null);
    setElapsedMs(null);
    setHasRun(false);
    setNotice(null);
    triggerGlow(new Set());
    setStatus({ kind: "neutral", badge: "Reset", text: "Cleared query — speak or type to start" });
  }, [setEditingBoth, stopVoiceWithoutSubmit, triggerGlow]);

  // Initial load: recent search history chips (best-effort, never blocks panel).
  useEffect(() => {
    mountedRef.current = true;
    const ac = new AbortController();
    historyAbortRef.current = ac;
    fetchMyHistory({ limit: 10 }, ac.signal)
      .then((res) => {
        if (!ac.signal.aborted && mountedRef.current) setRecentSearches(res.searches);
      })
      .catch(() => {
        // History chips are a convenience; ignore fetch errors.
      });
    return () => {
      mountedRef.current = false;
      ac.abort();
      stopVoiceWithoutSubmit();
      refineAbortRef.current?.abort();
      queryAbortRef.current?.abort();
      if (glowTimerRef.current !== null) window.clearTimeout(glowTimerRef.current);
    };
  }, [stopVoiceWithoutSubmit]);

  // History re-run / external AST injection: restore exact tree and execute once (record:false).
  const lastInitialKeyRef = useRef<string | null>(null);
  useEffect(() => {
    if (!initialAst || !isSearchGroup(initialAst)) return;
    const key = `${initialAstNonce}:${JSON.stringify(initialAst)}`;
    if (lastInitialKeyRef.current === key) return;
    lastInitialKeyRef.current = key;
    const target = cloneAst(initialAst);
    astRef.current = target;
    setAst(target);
    setStatus({
      kind: "local",
      badge: "Saved search",
      text: "Loaded from search history",
      meta: "Refetched immediately — 0 LLM calls",
    });
    void executeQuery(target, { record: false });
  }, [executeQuery, initialAst, initialAstNonce]);

  function handleRecentClick(item: SearchHistoryItem) {
    const filters = item.filters || {};
    const savedAst = filters.ast;
    if (filters.kind === "boolean_query" && isSearchGroup(savedAst)) {
      const target = cloneAst(savedAst);
      astRef.current = target;
      setAst(target);
      setStatus({
        kind: "local",
        badge: "Saved search",
        text: item.query,
        meta: "Refetched immediately — 0 LLM calls",
      });
      void executeQuery(target, { record: false });
      return;
    }
    const q = item.query.trim();
    if (!q) return;
    const target: SearchGroup = {
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [
        { kind: "rule", id: "h1", field: "any", operator: "contains", value: q.slice(0, 200) },
      ],
    };
    applyLocalEdit(target, { meta: "Re-ran recent search — 0 LLM calls" });
  }

  function handlePresetClick(preset: (typeof STARTER_PRESETS)[number]) {
    const target = preset.build();
    astRef.current = target;
    setAst(target);
    setNotice(null);
    setStatus({
      kind: "local",
      badge: "Preset",
      text: preset.title,
      meta: "Local SQL query — 0 LLM calls",
    });
    void executeQuery(target, { record: true });
  }

  function handleRemoveLastCondition() {
    const rules = collectRules(astRef.current);
    if (!rules.length) return;
    handleRemoveNode(rules[rules.length - 1].id);
  }

  function renderLeaf(rule: SearchRule) {
    const isEditing = editing?.id === rule.id;
    const dateRule = isDateRule(rule);
    const glow = changedIds.has(rule.id) ? " just-changed" : "";
    const shownVal = rule.operator === "regex" ? `/${rule.value}/` : rule.value || "…";

    return (
      <div className={`cs-leaf-chip${glow}`} data-node-id={rule.id} key={rule.id}>
        <span className="cs-field-badge">
          <span
            className="cs-field-dot"
            style={{ ["--cs-dot" as string]: FIELD_DOTS[rule.field] || "#9aa2ae" }}
          />
          {FIELD_LABELS[rule.field] || rule.field}
        </span>
        <span className={`cs-op-text${rule.operator === "regex" ? " mono" : ""}`}>
          {operatorLabel(rule)}
        </span>

        {isEditing ? (
          <span className="cs-edit-wrap" onBlur={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) commitEditing();
          }}>
            <input
              type="text"
              className={`cs-inline-input${dateRule ? " date-input" : ""}`}
              aria-label={dateRule ? "From date YYYY-MM-DD" : "Edit value"}
              value={editing.value}
              autoFocus
              onFocus={(e) => e.currentTarget.select()}
              onChange={(e) => setEditingBoth({ ...editing, value: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  commitEditing();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  setEditingBoth(null);
                }
              }}
            />
            {dateRule ? (
              <>
                <span className="cs-date-sep">–</span>
                <input
                  type="text"
                  className="cs-inline-input date-input"
                  aria-label="To date YYYY-MM-DD"
                  value={editing.value2}
                  onChange={(e) => setEditingBoth({ ...editing, value2: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      commitEditing();
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      setEditingBoth(null);
                    }
                  }}
                />
              </>
            ) : null}
          </span>
        ) : dateRule && rule.operator === "between" ? (
          <span className="cs-edit-wrap">
            <button
              type="button"
              className="cs-val-btn date-bound"
              title="Click to edit from date"
              aria-label={`Edit from date ${rule.value || "from"}`}
              onClick={() =>
                setEditingBoth({ id: rule.id, value: rule.value, value2: rule.value2 ?? "" })
              }
            >
              {rule.value || "from"}
            </button>
            <span className="cs-date-sep">–</span>
            <button
              type="button"
              className="cs-val-btn date-bound"
              title="Click to edit to date"
              aria-label={`Edit to date ${rule.value2 || "to"}`}
              onClick={() =>
                setEditingBoth({ id: rule.id, value: rule.value, value2: rule.value2 ?? "" })
              }
            >
              {rule.value2 || "to"}
            </button>
          </span>
        ) : (
          <button
            type="button"
            className={`cs-val-btn${rule.operator === "regex" ? " cs-regex-val" : ""}`}
            title="Click to edit value"
            onClick={() =>
              setEditingBoth({ id: rule.id, value: rule.value, value2: rule.value2 ?? "" })
            }
          >
            {shownVal}
          </button>
        )}

        <button
          type="button"
          className="cs-x-btn"
          aria-label={`Remove condition ${rule.value || rule.field}`}
          onClick={() => handleRemoveNode(rule.id)}
        >
          ×
        </button>
      </div>
    );
  }

  function renderNode(node: SearchAstNode, isRoot: boolean) {
    if (node.kind === "rule") return renderLeaf(node);
    const combLabel = node.combinator === "or" ? "OR" : "AND";
    const glow = changedIds.has(node.id) ? " just-changed" : "";
    return (
      <div
        className={`cs-v2-group${node.not ? " is-not" : ""}`}
        data-node-id={node.id}
        key={node.id}
      >
        <div className={`cs-v2-group-head${glow}`}>
          {isRoot ? <span className="cs-root-tag">Root</span> : null}
          <button
            type="button"
            className="cs-g-badge"
            title="Toggle AND / OR (instant local refetch, no LLM)"
            aria-label={`Combinator ${combLabel}, click to toggle`}
            onClick={() => {
              const next = toggleGroupCombinator(astRef.current, node.id) as SearchGroup;
              applyLocalEdit(next);
            }}
          >
            {combLabel}
          </button>
          <button
            type="button"
            className={`cs-g-badge ${node.not ? "not-on" : "not-off"}`}
            aria-pressed={node.not}
            title="Toggle NOT group (invert)"
            aria-label={`Toggle NOT on group (${node.not ? "on" : "off"})`}
            onClick={() => {
              const next = toggleGroupNot(astRef.current, node.id) as SearchGroup;
              applyLocalEdit(next);
            }}
          >
            NOT
          </button>
          <span className="cs-group-summary">{groupSummaryText(node)}</span>
          <button
            type="button"
            className="cs-x-btn cs-group-x"
            aria-label={isRoot ? "Clear all conditions" : `Remove group ${node.id}`}
            onClick={() => handleRemoveNode(node.id)}
          >
            ×
          </button>
        </div>
        <div className="cs-v2-flow">
          {node.children.length ? (
            node.children.map((ch, i) => (
              <Fragment key={ch.id}>
                {i > 0 ? (
                  <button
                    type="button"
                    className="cs-flow-conn"
                    title={`Toggle ${combLabel} (instant local refetch)`}
                    aria-label={`Toggle connector ${combLabel}`}
                    onClick={() => {
                      const next = toggleGroupCombinator(astRef.current, node.id) as SearchGroup;
                      applyLocalEdit(next);
                    }}
                  >
                    {combLabel}
                  </button>
                ) : null}
                {renderNode(ch, false)}
              </Fragment>
            ))
          ) : (
            <div className="cs-empty-children">
              <span>Empty group — add a condition via voice or text.</span>
            </div>
          )}
        </div>
      </div>
    );
  }

  const showStarter = !hasRun && collectRules(ast).length === 0;
  const needles = collectRules(ast)
    .filter((r) => r.operator === "contains" && r.field !== "tag" && r.value.trim().length >= 2)
    .map((r) => r.value.trim());
  const presets = STARTER_PRESETS.filter((p) => !p.advancedOnly || mode === "advanced");
  const burndownMode =
    refining
      ? "refining"
      : listening && liveTranscript.trim()
        ? "countdown"
        : listening
          ? "listening"
          : null;

  const inputValue = listening ? liveTranscript : draft;

  return (
    <section className="cs-root" aria-label="Conversational Search" data-phone={isPhoneLayout ? "true" : "false"}>
      <div className="cs-head">
        <h2 className="cs-title">Search</h2>
        <span className="cs-subtitle">Speak or type filters · edit chips directly for instant results</span>
      </div>

      {/* Composer at TOP (owner-approved V2 placement) */}
      <div className="cs-composer-wrap">
        <div className="cs-composer-status">
          <span className="cs-composer-phase">
            <span
              className={`cs-phase-pill${
                refining ? " refining" : listening ? " active" : ""
              }`}
            >
              {refining
                ? "LLM refining…"
                : listening
                  ? liveTranscript.trim()
                    ? "Listening… pause to apply"
                    : "Listening… speak now"
                  : "Ready"}
            </span>
          </span>
          <span className="cs-lang-text">
            Voice language: {voiceLang.toUpperCase()} · 1.2s pause applies
          </span>
        </div>

        <div
          className={`cs-composer-bar${listening ? " is-active" : ""}${refining ? " is-refining" : ""}`}
        >
          <div className="cs-mic-wrap">
            <button
              type="button"
              className={`cs-mic-btn${listening ? " recording" : ""}`}
              aria-label={listening ? "Stop voice dictation" : "Speak search refinement"}
              aria-pressed={listening}
              title={listening ? "Stop and apply dictation" : "Speak a search filter"}
              onClick={handleMicClick}
            >
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                <rect x="9" y="2" width="6" height="12" rx="3" />
                <path d="M5 10a7 7 0 0 0 14 0M12 17v4M8 21h8" />
              </svg>
              <span className="cs-lang-badge">{voiceLang.toUpperCase()}</span>
            </button>
            <button
              type="button"
              className="cs-flag-btn"
              aria-label="Choose voice language"
              aria-expanded={voicePickerOpen}
              aria-haspopup="menu"
              onClick={() => setVoicePickerOpen((o) => !o)}
            >
              ▾
            </button>
            {voicePickerOpen && (
              <div className="cs-flag-popover" role="menu" aria-label="Voice language">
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
                    aria-checked={voiceLang === code}
                    aria-label={`Speak in ${full}`}
                    onClick={() => {
                      setVoiceLang(code);
                      saveJSON(VOICE_LANG_KEY, code);
                      startVoiceDictation(code);
                    }}
                  >
                    <span aria-hidden="true">{flag}</span>
                    <span>{short}</span>
                    <span>{full}</span>
                  </button>
                ))}
              </div>
            )}
          </div>

          <input
            type="text"
            className="cs-composer-input"
            aria-label="Search refinement input"
            placeholder='Try "title contains Lucian" or "tag Versicherung" — Enter applies'
            value={inputValue}
            onChange={(e) => {
              if (listening) {
                stopVoiceWithoutSubmit();
                setDraft(e.target.value);
              } else {
                setDraft(e.target.value);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault();
                submitDraft();
              }
            }}
          />

          <button
            type="button"
            className="cs-send-btn"
            aria-label="Apply search refinement"
            disabled={refining || (!listening && !draft.trim())}
            onClick={() => {
              if (listening) {
                handleMicClick();
              } else {
                submitDraft();
              }
            }}
          >
            →
          </button>

          <div className="cs-burndown-track" aria-hidden="true">
            {burndownMode ? (
              <div
                key={burndownMode === "countdown" ? pauseTick : burndownMode}
                className={`cs-burndown-line ${burndownMode}`}
                data-testid="cs-burndown-line"
                data-mode={burndownMode}
              />
            ) : null}
          </div>
        </div>
      </div>

      {notice ? (
        <div className="cs-notice" role="status">
          <span>{notice}</span>
          <button
            type="button"
            className="cs-notice-close"
            aria-label="Dismiss message"
            onClick={() => setNotice(null)}
          >
            ×
          </button>
        </div>
      ) : null}

      <div className="cs-status-strip" data-testid="cs-status-strip" data-kind={status.kind}>
        <span className={`cs-st-badge ${status.kind}`}>{status.badge}</span>
        <span className="cs-st-text">{status.text}</span>
        {status.meta ? <span className="cs-st-meta">{status.meta}</span> : null}
      </div>

      <div className="cs-tree-section">
        <div className="cs-section-bar">
          <h3 className="cs-section-title">Query tree</h3>
          <span className="cs-section-hint">Click badges or values to edit locally (0 LLM calls)</span>
        </div>
        <div className="cs-tree-root">{renderNode(ast, true)}</div>
      </div>

      <div className="cs-formula-bar" data-testid="cs-formula-bar">
        <span className="cs-formula-label">Formula</span>
        <code className="cs-formula-code">{formatFormula(ast)}</code>
      </div>

      {mode === "advanced" ? (
        <details className="cs-json-panel">
          <summary>JSON AST</summary>
          <pre>{JSON.stringify(ast, null, 2)}</pre>
        </details>
      ) : null}

      {showStarter ? (
        <div className="cs-empty-state">
          <p className="cs-empty-title">Start with a phrase or a starter query</p>
          <p className="cs-empty-sub">
            Build complex filters conversationally; refine with follow-ups like “but not Viviana” or click any chip to edit it directly.
          </p>
          <div className="cs-preset-cards">
            {presets.map((p) => (
              <button
                key={p.key}
                type="button"
                className="cs-preset-card"
                onClick={() => handlePresetClick(p)}
              >
                <strong>{p.title}</strong>
                <span>{p.formula}</span>
              </button>
            ))}
          </div>
          {recentSearches.length > 0 ? (
            <div className="cs-recent-row" aria-label="Recent searches">
              <span className="cs-recent-label">Recent:</span>
              {recentSearches.slice(0, 6).map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className="cs-story-chip"
                  title={s.query}
                  onClick={() => handleRecentClick(s)}
                >
                  <span>{s.query}</span>
                </button>
              ))}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="cs-results-section">
          <div className="cs-results-head">
            <h2>
              Matching <strong data-testid="cs-match-total">{total ?? 0}</strong>{" "}
              {total === 1 ? "document" : "documents"}
            </h2>
            {elapsedMs !== null ? (
              <span className="cs-fetch-badge">fetched in {elapsedMs} ms · local SQL</span>
            ) : null}
            {querying ? <span className="cs-fetch-badge">Searching…</span> : null}
            <div className="cs-results-actions">
              <button
                type="button"
                className="cs-btn-ghost"
                disabled={aiUndoCount === 0}
                onClick={handleUndoAi}
              >
                Undo last AI change
              </button>
              <button type="button" className="cs-btn-ghost" onClick={handleReset}>
                Reset
              </button>
            </div>
          </div>

          {results.length > 0 ? (
            <div className="cs-results-list">
              {results.map((item) => (
                <button
                  key={item.document_id}
                  type="button"
                  className="cs-doc-row"
                  onClick={() => onOpenDocument?.(item.document_id)}
                >
                  <DocThumb ext={docExt(item.original_filename)} />
                  <div className="cs-doc-main">
                    <div className="cs-doc-title-line">
                      <span className="cs-doc-title">
                        {renderHighlighted(item.title || item.original_filename, needles)}
                      </span>
                      <span className="cs-doc-filename">{item.original_filename}</span>
                    </div>
                    <div className="cs-doc-meta">
                      <span>Doc date: {item.document_date || "—"}</span>
                      <span>
                        Ingested: {item.ingested_at ? item.ingested_at.slice(0, 10) : "—"}
                      </span>
                    </div>
                    {item.tags.length > 0 ? (
                      <div className="cs-doc-tags">
                        {item.tags.map((t) => (
                          <span key={t} className="cs-tag-chip">
                            {t}
                          </span>
                        ))}
                      </div>
                    ) : null}
                    {mode === "advanced" && item.summary ? (
                      <p className="cs-doc-summary">{renderHighlighted(item.summary, needles)}</p>
                    ) : null}
                    {mode === "advanced" && item.matched_fields.length > 0 ? (
                      <div className="cs-match-badges">
                        {item.matched_fields.map((f) => (
                          <span key={f} className="cs-match-field-badge">
                            {MATCH_BADGE_LABELS[f] || f}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </button>
              ))}
            </div>
          ) : !querying ? (
            <div className="cs-no-results">
              <span>No documents matched this query</span>
              <span>Try removing a NOT condition or widening the date range</span>
              {collectRules(ast).length > 0 ? (
                <button
                  type="button"
                  className="cs-btn-ghost"
                  onClick={handleRemoveLastCondition}
                >
                  Remove last condition
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      <ActionToast
        key={toast?.seq ?? 0}
        open={toast !== null}
        message={toast?.message ?? ""}
        detail={toast?.detail ?? null}
        actionLabel="Undo"
        durationMs={5000}
        onAction={() => handleUndoRemove()}
        onClose={() => setToast(null)}
      />
    </section>
  );
}
