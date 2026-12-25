# Chat Option B + L2 Streaming Implementation Plan (#922)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship Option B classic-assistant layout with L2 live narration step/reasoning streaming, per-step duration & LLM token usage, S1 unique-doc source list under answers, `+` composer options menu, and phone history/source sheets.

**Architecture:** Extend `TraceStep`/`ChatEvent` additively; emit `step_start` (running) events ahead of single completion `type="step"` events (plus `step_progress` draft chunks in Multi); classic/agent generators use `TraceTimer` directly and Multi uses LangGraph `StreamWriter` with `stream_mode=["custom", "updates"]`. UI merges step start/end by `id` via pure `upsertLiveStep`, renders L2 via pure narration segment reducers in `ChatNarrationStream.tsx`, and styles Option B via appended `#922` CSS rules.

**Tech Stack:** Python (Pydantic, LangGraph 1.3.6 StreamWriter, pytest, mypy, ruff), React 18/TypeScript (Vitest, RTL), real-Chrome CDP script.

**Spec:** `docs/superpowers/specs/2026-12-25-chat-b-l2-streaming-design.md` (exact contracts and constraints — read first).

## Global Constraints

- Worktree `/Users/lucian.hanga/private/lgit/doktok-ng/.kimi/worktrees/chat-922`, branch `feat/chat-streaming-rework-922` off `origin/main` (`d8ffe59`).
- User saved choices verbatim: `base=B/S1/docs/railPreview/+menu | liveLayout=L2 | reasoning=streamWhenAvailable | tokens=advancedOnly | details=expandable | after=autoCollapse`.
- Backward compatibility: every new `TraceStep`/`ChatEvent` field has a default; `type="step"` stays one completion per step with existing labels/kinds/order contracts (Classic: `Understanding your question` → `Searching and ranking your documents` → `Composing the answer`; Agent `kinds[0]=="understand"`, `kinds[-1]=="compose"`, `types[-1]=="done"`; Multi `types[-3:]==["token","sources","done"]`, first `token` has full answer, all 7 trace kinds & `stage` labels & ISO `at` on `type="step"` steps).
- `step_start` and `step_progress` are forwarded over SSE and **never** appended to persisted `steps`.
- `reasoning` and `mode` arguments passed to `chatStream` keep existing wiring (`mode === "advanced" ? showReasoning || undefined : undefined` and `mode === "advanced" ? chatMode : "classic"`).
- No DB migration (`steps` is jsonb).

## Review Focus

1. Blocking `chat_with_tools` decision round runs 2s -> `step_start` reaches client before it finishes so timer ticks live; completion `type="step"` has same `id` and real `turn.usage` tokens.
2. Mid-tool exception or abort -> running steps never falsely marked completed with wrong duration; on exception inside `TraceTimer` context/block emit `failed` completion or close cleanly without leaking stale timers (generator `try/finally` safety where practical).
3. Multi revise loop (`critic` verdict `revise` -> second `researcher` attempt) -> draft 1 and draft 2 step ids distinct, attempt numbers 1 and 2, draft 2 streams its own `step_progress` text without mixing draft 1 text.
4. Legacy persisted `steps` rows without `id`/`status`/`duration_ms` -> UI renders completed rows (`status` fallback `"done"`), no `NaN` tokens, toggle summary still works.
5. Background stream finishing on another thread (`ChatPanel` per-thread `liveRef` patch map) -> narration/upsert reducers run inside `patchThread` state updates without dropping deltas or touching wrong thread; expanded/collapsed UI state is per turn.

---

### Task 1: TraceStep/ChatEvent schema fields and `TraceTimer` builder

**Files:**
- Modify: `contracts/doktok_contracts/schemas.py` (`TraceStep`, `ChatEvent`)
- Modify: `core/doktok_core/agent/trace.py`
- Test: `core/tests/test_trace_timer.py` (new)

**Interfaces:**
- Produces:
  - `TraceStep` new optional fields (`id: str = ""`, `status: str = "done"`, `duration_ms: int | None = None`, `input_tokens: int | None = None`, `output_tokens: int | None = None`, `tokens_estimated: bool = False`, `hit_count: int | None = None`, `input_summary: str = ""`, `output_summary: str = ""`).
  - `ChatEvent.step_id: str = ""`.
  - `step_start_event(trace_step: TraceStep) -> ChatEvent` (`type="step_start"`, `delta=label`, `trace_step=...`).
  - `step_progress_event(step_id: str, delta: str) -> ChatEvent` (`type="step_progress"`, `step_id=...`, `delta=...`).
  - `class TraceTimer`: `begin(kind, label, *, detail="", role=None, verdict=None, attempt=None, input_summary="") -> TraceStep` (running, uuid hex12 id, `at` ISO); `end(start, *, label=None, detail=None, status="done", output_summary="", usage: LlmUsage | None = None, hit_count=None, verdict=None) -> TraceStep` (same `id`/`kind`/`role`/`at` as start unless overridden, `duration_ms` monotonic ms rounded int, tokens from usage). Summaries clamped to 600 chars.

- [ ] Steps: write failing unit tests (`begin` status running + id non-empty + at ISO; `end` same id + status done + duration_ms >= 0 + usage tokens summed out = answer+reasoning + estimated flag; `end` without usage leaves tokens None; summaries >600 clamped; `step_start_event`/`step_progress_event` fields) -> run RED -> implement -> run GREEN + ruff/mypy -> commit.

---

### Task 2: Classic RAG and Agent loop paired lifecycle steps

**Files:**
- Modify: `core/doktok_core/rag/answerer.py` (`answer_thread_stream`)
- Modify: `core/doktok_core/agent/loop.py` (`run_agent_stream`)
- Test: `core/tests/test_rag_answerer.py`, `core/tests/test_agent_loop.py`

**Interfaces:**
- Consumes Task 1 `TraceTimer`, `step_start_event`, `step_progress_event`, `step_event`.
- Produces: classic 3 completion steps (`understand`, `retrieve`, `compose`) matching spec labels/order and lifecycle fields; agent `step_start` before understand/decide/tool/compose and completion steps with `kinds[0]=="understand"`, `kinds[-1]=="compose"`.

- [ ] Write failing tests first:
  - Classic: `step_start` count >= 3, each running `id` has matching later `type="step"` completion with same `id`, `status=="done"`, `duration_ms is not None`; compose completion `input_tokens` matches fake chat usage; retrieve completion `hit_count` set; phase reasoning windows verified between phase `step_start` and phase completion (update `test_stream_surfaces_rewrite_and_rerank_reasoning` to step_start/completion windows).
  - Agent: each tool has `step_start` running before completion with same `id`, completion has `input_summary` (args), `output_summary` (`result.summary`), `duration_ms`, `hit_count`; `decide` step carries `turn.usage` tokens; compose `type="step"` last in `type=="step"` kinds; `step_progress` emitted for streamed final answer chunks if used (agent compose may emit `token` directly — keep `token` events for main answer; no `step_progress` needed on agent compose). Keep existing tests passing.
- Run RED -> implement in `answerer.py` and `loop.py` -> run GREEN (full `test_rag_answerer.py`, `test_agent_loop.py`, `test_rag_answerer_graph.py`) + ruff/mypy -> commit.

---

### Task 3: Multi-agent graph live custom stream + chat.py SSE forwarding/persistence

**Files:**
- Modify: `apps/backend/doktok_api/orchestration/graph.py` (`build_chat_graph`, `run_graph_stream`, `run_graph`)
- Modify: `apps/backend/doktok_api/routers/chat.py` (`events()` agent/multi branch)
- Test: `apps/backend/tests/test_chat_graph.py`, `apps/backend/tests/test_chat_api.py` (or `test_chat_stream_persistence.py` matching existing fixtures)

**Interfaces:**
- `build_chat_graph` node signatures accept `writer: StreamWriter` (`from langgraph.types import StreamWriter`); custom payloads `{"sse": ChatEvent}` emitted via `writer`; `run_graph_stream` runs `compiled.stream(..., stream_mode=["custom", "updates"])` yielding `payload["sse"]` on `"custom"` tuples and merging non-`trace` keys from `"updates"`.
- Node trace lists returned in state retain existing entries (labels/kinds/roles/verdicts) with `id`s matching emitted completion steps.

- [ ] Write failing tests:
  - Graph: `step_start` events emitted before corresponding `type="step"` completions (matching `trace_step.id`); all 7 existing kinds & `stage` labels still present on `type="step"`; `types[-3:] == ["token", "sources", "done"]`; draft `type="step_progress"` chunks concatenate to non-empty draft text containing researcher answer text; `reasoning` events forwarded when critic/model emits reasoning (fake model `stream_reply` support in test fake if needed — existing `_model` fake has `chat_with_tools` and `stream_reply` check via `getattr`); `metrics` event present before `token`.
  - `run_graph` with monkeypatched multi-chunk `run_graph_stream` (`token` "a", `token` "b") -> `answer.answer == "ab"` (regression for overwrite bug).
  - Agent loop inside `researcher`: inner steps forwarded with distinct draft ids per attempt (`revise` loop test: two `draft` completions have different `id` and `attempt` 1, 2; second draft `step_progress` text does not contain first draft text).
  - API SSE: fake answerer / agent path emitting `step_start`, `step`, `step_progress`, `reasoning`, `metrics` -> response text contains `event: step_start` and `event: step_progress`, persisted assistant message `steps` has ONLY completion steps (no running status rows, no duplicates), `reasoning` and `metrics` saved on agent branch. Run existing `test_chat_api.py`, `test_chat_graph.py`, `test_chat_capacity.py` green.
- Commit.

---

### Task 4: Frontend SSE parsing and pure step/narration reducers

**Files:**
- Modify: `apps/ui/src/api.ts` (`TraceStep`, `ChatEvent`, `ChatStreamHandlers`, `chatStream` switch)
- Create: `apps/ui/src/chatNarration.ts` (pure helpers)
- Test: `apps/ui/src/chatNarration.test.ts` (new), `apps/ui/src/api.test.ts` (add `chatStream` SSE dispatch test via mocked fetch `ReadableStream`)

**Interfaces:**
- Produces:
  - `upsertLiveStep(steps: TraceStep[], incoming: TraceStep): TraceStep[]`
  - `type NarrationSegment = { kind: "step"; stepId: string } | { kind: "reasoning"; text: string }`
  - `narrationWithStep(segments: NarrationSegment[], step: TraceStep): NarrationSegment[]` (step id key `step.id || fallback`; for steps without id pass synthetic key via `upsertLiveStep` assigning client-only stable key? Simpler: `upsertLiveStep` when `incoming.id` empty generates deterministic client key only in returned copy `_key`? Avoid extra fields: pure helpers take `(steps, narration)` together OR `stepKey(step, index)` — cleanest single pure state function: `applyTraceEvent(state: { steps: TraceStep[]; segments: NarrationSegment[] }, step: TraceStep, indexHint?: number)` — simpler: `upsertLiveStep` replaces by `id` if non-empty else appends, and `narrationWithStep` keys by `step.id` for new events (all backend live steps have ids); restored legacy steps use `legacyStepKey(step, i)` = `step.id || \`legacy-\${i}\`` consistently in both functions).
  - `narrationWithReasoning(segments, delta): NarrationSegment[]`.
  - `narrationFromStored(steps: TraceStep[], reasoning?: string): NarrationSegment[]` (legacy reasoning segment first if non-empty, then step segments).

- [ ] TDD pure functions + `chatStream` handler dispatch for `step_start` and `step_progress` frames (mock `fetch` returning SSE body stream chunks including split frames across chunk boundary to verify `parseSse` + handlers receive correct order and fields). Commit.

---

### Task 5: `ChatNarrationStream` component (L2) and Option B + S1 + `+` menu integration in `ChatPanel`

**Files:**
- Create: `apps/ui/src/ChatNarrationStream.tsx`
- Modify: `apps/ui/src/ChatPanel.tsx` (`Streaming`, `Exchange`, `TurnView`, `resume`, `ask` handlers, `AnswerBlock`, `ThreadList` filter input, main layout/composer markup)
- Modify: `apps/ui/src/styles.css` (append `#922` block at end — later than all prior rules)
- Test: `apps/ui/src/ChatNarrationStream.test.tsx` (new), `apps/ui/src/ChatPanel.test.tsx` (update tests intentionally affected by approved layout moves; add new integration tests)

**Interfaces:**
- `ChatNarrationStream(props: { steps: TraceStep[]; segments: NarrationSegment[]; streaming: boolean; reasoningFallback?: string; mode: UiMode; liveTextById?: Record<string, string> }): JSX.Element`
  - Uses internal `expandedAfter` state (default `false` = collapsed after completion per `afterComplete=autoCollapse`); while `streaming` full L2 list shown; on completion renders summary bar button (`aria-expanded={expandedAfter}`) with `✓ {steps.length} steps` (+ formatted duration when known) + Advanced token totals (`↑in ↓out`) when tokens present and `mode === "advanced"`. Clicking summary bar toggles full list.
  - Running step row: `role="status"` or class `.chat-step-running` with ticking elapsed timer (`useInterval` 1s computing from `at` timestamp — parse `Date.parse(step.at)`; if absent compute since mount) and expanded body (`input_summary` + `liveTextById[step.id]` or `detail`/progress note).
  - Done/failed step compact header `<button aria-expanded>` (expandable details when `input_summary`/`output_summary`/`detail` present) with duration formatted `X.Ys` (`<10s` one decimal, else integer `s`), `N hits` pill when `hit_count != null` and non-LLM (`input_tokens == null`), token chips `↑in ↓out` only when `mode === "advanced"` and `input_tokens != null` (`~` prefix when `tokens_estimated`). Role tag reuses `ROLE_COLORS`/`ROLE_LABELS` values; verdict badge (`pass`/`revise`/`fail`) preserved with `data-testid="verdict-badge"` and role header `data-testid` compatibility if existing tests query them inside steps — check `ChatPanel.test.tsx` tests referencing `inline-role-header`/`verdict-badge` and preserve those testids in step card header/role tag when `role`/`verdict` present.
  - Legacy `inline-role-header` / draft superseded styling: existing `EnrichedStepList` tests may assert role headers and superseded drafts — check `ChatPanel.test.tsx` for `inline-role-header`, `draft-step-superseded`, `chat-composition` before removing old DOM; keep `InlineReasoningDetails`/composition inside expandable step summary where sensible OR update those tests to new L2 equivalents without dropping behavior (keep superseded draft visual muting via class on draft cards `chat-step-superseded` and role tag testids — preserve testids where possible so tests pass).

- Option B integration specifics in `ChatPanel.tsx`:
  - Add `stepLiveText` per streaming thread (in `Streaming` type `stepLiveText?: Record<string, string>` — simpler store on `Streaming` state field `stepLiveText: Record<string,string>` updated in `onStepProgress` via `patchThread`) and `segments: NarrationSegment[]` on `Streaming`/`Exchange` (`Exchange` field `segments?: NarrationSegment[]`; `TurnView` exposes `segments` and `stepLiveText`). On `completeStream` copy `s.segments` and `s.stepLiveText`? Completed `TurnView` from `exchanges` uses `segments ?? narrationFromStored(steps, reasoning)` and `steps` (final completed steps persisted in `s.steps` — `completeStream` already moves `live` into `exchanges` — check `completeStream` code and include `segments` in that transfer).
  - `ThreadList`: add local `filterText` state and `<input className="chat-thread-filter" aria-label="Filter conversations" placeholder="Filter conversations…" />` filtering `threads` by `title` before rendering `ThreadRow` (`No saved conversations yet.` when threads empty as today; when filtered empty show `No matching conversations`).
  - `AnswerBlock` layout restructure per Option B while preserving real handlers & aria-labels:
    - Outer `.chat-answer-block.chat-b-turn` → `.chat-user-bubble` (right aligned) containing collapse toggle (`aria-label` `"Collapse answer"`/`"Expand answer"`), `.chat-question` text (with `Show more`/`Show less` long clamp preserved), `.chat-question-actions` with `<time>` (keep `chat-turn-time`), Copy (`aria-label="Copy to composer"`), Edit (`aria-label="Edit this question and resubmit"`), Delete (`aria-label="Delete this question and everything after it"`), plus the inline `chat-q-confirm` dialogs unchanged. Remove `Sources (N)` chip from question row (replaced by S1 under answer).
    - AI section `.chat-b-ai` with header `.chat-ai-avatar` (`D`) + `<span className="chat-turn-who chat-turn-who--ai">DokTok</span>` (update tests expecting exact `"AI:"` text — grep test file for `"AI:"` to check count; if few update to `DokTok`).
    - `<ChatNarrationStream ...>` for L2 (replaces `InlineReasoningDetails` and old `.chat-composition` chip block above answer — move `searched for:` and `filtered to:` lines inside the L2 expanded details footer or keep them inside S1/expanded L2 meta area so Advanced tests can find them after expanding summary bar; simplest keep them in an expandable `Advanced retrieval details` `<details>` or inside `ChatNarrationStream` expanded body — pass `rewrittenQuery` and `filters` optional props to `ChatNarrationStream` so expanded stream shows `searched for: …` and `filtered to: …` muted lines above step list when present — tests expand summary then assert text).
    - Ungrounded `banner-warning` and `Generation stopped.` `role="note"` preserved unchanged.
    - Answer markdown `<Markdown citationIndices={citationIndices} onCitationClick={onCitationClick}>` preserved (inline `[n]` click → `openInRail` preview as today — keep `aria-live` / `aria-atomic` and `.chat-caret` streaming caret). Note `citationIndices` currently `new Set(turn.citations.map(c => c.index))` — keep existing behavior.
    - Advanced-only metrics line (`chat-usage`) and `InlineContextDisclosure` kept below answer (small, muted) so context transparency & token metrics tests still pass.
    - S1 expandable sources block below answer (`SourcesToggle` inside `AnswerBlock` using `useState(false)` — collapsed by default): button `aria-expanded`, text `Sources` + count `N` + `document`/`documents`; expanded panel renders unique doc rows from `aggregateCitations(turn.citations)` (import from `./DocumentsUsedBar`) with `bestRelevance` bar/meter, page, passageCount, best snippet lookup from `turn.citations`, click row `onClick={() => onOpenDocument?.(row.document_id)}` (uses existing `onOpenDocument` prop of AnswerBlock which is `openInRail`). Also give S1 panel `aria-label={`Sources for answer`}` or role region so tests can query expanded source rows cleanly.
  - Main layout: keep `.chat-layout` structure (`ThreadList` + `.chat-main` + right rail aside) — add mobile top bar button `☰` with `aria-label="Open conversations"` (CSS hidden on desktop via `.chat-mobile-menu-btn { display: none }` and shown in `@media (max-width: 820px)`), state `mobileThreadsOpen` in `ChatPanel` with backdrop overlay div `className="chat-drawer-backdrop"` on click close & Escape key handler; when `mobileThreadsOpen` render `<div className="chat-mobile-drawer"><ThreadList .../></div>` overlay plus backdrop (pass `onToggleCollapse` close to close drawer). Keep existing `ThreadList` props interface compatible (`ThreadList` tests if separate? grep imports of ThreadList — internal to ChatPanel). Right rail on phone styled via CSS `position: fixed` bottom sheet overlay with backdrop — add backdrop div on phone via CSS (`.chat-rail-backdrop` rendered only when phone sheet open? Use CSS `@media (max-width: 820px)` on `.chat-right-pane` fixed inset/bottom with high z-index and a `box-shadow`; render backdrop div `className="chat-rail-backdrop"` inside right-pane container when rail open on mobile — simple render always when rail expanded on phone with click close, CSS `display: none` on desktop).
  - Composer area: rounded pill form `.chat-ask-form` with `+` button `type="button"` `aria-label="Composer options"` `aria-expanded={optionsOpen}` (`setOptionsOpen(o => !o)`), textarea `.chat-ask-input` `aria-label="Question"` (keep existing onChange/onKeyDown — verify Enter behavior in existing code lines ~1560 — tests use `userEvent.type(..., "what?{Enter}")` expecting submit or newline — check existing test at line 893 before touching key handler; keep unchanged!), Ask/Stop buttons unchanged text/handlers. Menu `<div className="chat-composer-menu" role="menu" aria-label="Composer options menu">` rendered only when `optionsOpen` containing existing `Mode` `<select aria-label="Chat mode">` + `InfoHint` + `Show reasoning` checkbox (`checked={showReasoning}` same state) and `Remember` / `Incognito` checkboxes with exact same `checked`/`disabled` expressions from current lines 1505–1550. Move that existing JSX block into menu preserving all state/InfoHint expressions verbatim. Close menu on Escape (`onKeyDown` on menu or `useEffect` Escape listener when open). Incognito warning banner & footer note remain below composer as today.

- [ ] TDD: write `ChatNarrationStream.test.tsx` first + update/add `ChatPanel.test.tsx` tests; run targeted vitest RED -> implement component & ChatPanel changes & CSS -> iterate until full `vitest run` passes (do not delete/weaken unrelated assertions — adjust selectors/interactions to approved layout) -> `tsc -b` & `eslint` clean -> commit.

---

### Task 6: Phone CSS/drawer/visualViewport + real-Chrome checks + whole-branch verification & review

**Files:**
- Modify: `apps/ui/src/hooks.ts` (`keyboardOffsetPx` pure function + optional `useKeyboardInset` hook) and `apps/ui/src/hooks.test.tsx`
- Modify: `apps/ui/src/ChatPanel.tsx` (wire keyboard inset CSS var on `.chat-page`)
- Modify: `apps/ui/src/styles.css` (phone overrides at end after #922 block: `.chat-layout` row always; phone `.chat-threads` hidden in normal flow unless inside drawer; `.chat-right-pane` fixed bottom sheet overlay; `.chat-ask-input` `font-size: 16px`; `.chat-kb-inset` margin/padding adjustment when inset > 0)
- Modify: `apps/ui/scripts/check-documents-layout.mjs` (mock chat stream SSE response with real `step_start`/`step`/`reasoning`/`token`/`sources`/`metrics`/`done` frames so real Chrome tests L2 running/done/auto-collapse; add desktop + phone assertions)

**Interfaces:**
- `keyboardOffsetPx(vvHeight: number | null | undefined, vvOffsetTop?: number | null, layoutHeight?: number | null): number` -> pure: if `vvHeight` or `layoutHeight` nullish -> `0`; else `Math.max(0, Math.round(layoutHeight - vvHeight - (vvOffsetTop ?? 0)))` (clamp to sane <= layoutHeight).

- [ ] Steps:
  - Unit tests for `keyboardOffsetPx` (no visualViewport -> 0; keyboard 300px -> 300; offsetTop subtracted; negative clamped 0).
  - In `check-documents-layout.mjs` add `apiResponse` route for `POST /api/v1/chat/stream` returning SSE `text/plain` or proper media type? CDP `Fetch.fulfillRequest` supports `responseHeaders` — check how script `Fetch.requestPaused` fulfills custom `contentType` (`apiResponse` return supports `contentType` field per earlier thumbnail mock: `contentType: "image/png"` — yes supported!). Return `{ status: 200, contentType: "text/event-stream", body: "<SSE string>" }` — check script body encoding (`body` passed to `Fetch.fulfillRequest` must be base64 if `isBase64Encoded` — read script lines 405–430 to match exact fulfill mechanism before adding!). Also mock `/api/v1/chat/threads` (already `[]`) and `/messages` if needed. SSE mock emits `step_start` running, short `reasoning`, `step` done with `duration_ms` & `input_tokens`/`output_tokens`, `step_start` compose, `token` answer with `[1]`, `sources` citation (matching existing citation mock shape used by script detail/document routes — construct minimal valid `Citation` fields `index, chunk_id, document_id, original_filename, snippet, page_start, relevance`), `metrics`, `done` so UI auto-collapses summary bar (settled state deterministic!). Check step auto-collapse summary bar visible (`Steps completed` or `✓` label), expand it and assert duration & `↑` token chip visible in Advanced; check S1 `Sources` toggle expands unique doc list and clicking doc opens preview panel/sheet; `+` `Composer options` button opens menu with `Chat mode` select in Advanced and `Incognito` checkbox; at phone 360×800 coarse touch: `.chat-ask-input` computed fontSize >= 16px, composer rect above StatusBar/bottom nav, `.app-bottom-nav` still visible, no horizontal overflow, `Open conversations` button opens drawer and close works. Run full vitest, `tsc -b`, `eslint .`, `vite build`, real-Chrome script -> all green, screenshots reviewed with `ReadMediaFile`.
  - Python full targeted chat tests (`apps/backend/tests` chat tests + `core/tests` rag/agent/trace tests + storage chat tests if DB available via local throwaway container) + ruff + mypy on all touched `.py` files.

## Execution note

User instructed native inline TDD execution in this session on a clean repo, with whole-branch review before PR. Do NOT merge or deploy production without explicit user instruction.
