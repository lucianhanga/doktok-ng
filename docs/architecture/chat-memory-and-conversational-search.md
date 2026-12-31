# Architecture Overview — Chat, Memory, and Conversational Search

A high-level map of how conversational answers, personal long-term memory, and LLM-assisted Boolean search fit together in DokTok NG, and where to go for deep dives and current behavior contracts.

> **Companion deep dives (read these for full stage-by-stage detail — this page does not repeat them):**
>
> - **[Chat with documents — user guide & under-the-hood architecture](chat-with-documents.md)**: the canonical deep dive on chat modes, SSE frames, deterministic SQL shortcuts, the Simple auto-cascade, hybrid retrieval + KAG, the Agentic loop, Document Bucket, voice/TTS, and configuration tables.
> - **[Animated chat pipelines](chat-pipelines-animated.html)**: self-contained offline HTML page that animates the actual Simple / Quick / Deep / Agentic step sequences and includes a searchable plain-language glossary. Open directly in a browser.
> - **[Interactive chat reference](chat-with-documents.html)**: self-contained offline HTML with the pipeline player, simulated SSE terminal (including Simple auto-cascade), memory/privacy simulator, scenario router, and copyable curl recipes.
>
> Related architecture docs: [Search and extraction](search-and-extraction.md) ([HTML version](search-and-extraction.html)) and [Knowledge graph entities](knowledge-graph-entities.md). Relevant ADRs: [ADR-0018](../adr/ADR-0018-conversational-document-chat.md) (grounded chat), [ADR-0022](../adr/ADR-0022-agentic-chat-with-tools.md) (agent and tools), [ADR-0027](../adr/ADR-0027-mem0-long-term-memory.md) (Mem0 long-term memory).

---

## 1. Current behavior contracts (OpenSpec) and user manuals

These are the shipped-behavior contracts for the three capabilities on this page. They describe what code does today — **not** unimplemented backlog items.

| Capability | OpenSpec spec (strict-validated) | Human manual |
| --- | --- | --- |
| `chat-and-voice` | [`openspec/specs/chat-and-voice/spec.md`](../../openspec/specs/chat-and-voice/spec.md) | [`docs/manuals/chat-and-voice.md`](../manuals/chat-and-voice.md) |
| `long-term-memory` | [`openspec/specs/long-term-memory/spec.md`](../../openspec/specs/long-term-memory/spec.md) | [`docs/manuals/memory-and-conversational-search.md`](../manuals/memory-and-conversational-search.md) |
| `conversational-search` | [`openspec/specs/conversational-search/spec.md`](../../openspec/specs/conversational-search/spec.md) | [`docs/manuals/memory-and-conversational-search.md`](../manuals/memory-and-conversational-search.md) |

Behavior changes and new features follow Spec-Driven Development via OpenSpec (`openspec/config.yaml`, schema `spec-driven`): propose a change delta against these capability slugs rather than inventing near-duplicate names.

---

## 2. System layering and isolation spine

DokTok NG is a modular monolith using hexagonal ports and adapters (enforced by import-linter). Each feature obeys the same dependency direction: UI → HTTP routers → core domain services / pure core logic → port protocols → storage/provider adapters.

| Layer | Chat & voice | Long-term memory | Conversational search |
| --- | --- | --- | --- |
| **UI (React 18, `apps/ui/src/`)** | `ChatPanel.tsx`, `ChatSpineLadder.tsx`, `ChatNarrationStream.tsx`, `DocumentBucket.tsx`, `FavoriteInlineSelector.tsx`, `NarrationToggleButton.tsx`, `CopyAnswerButton.tsx`, `speechRecognition.ts`, `tts.ts`, `chatBucketPrefs.ts`, `documentFavorites.ts` | `MemoryPanel.tsx`, `memoryPrefs.ts`, `memoryAdminApi.ts` (plus bucket memory feedback in `DocumentBucket.tsx`) | `ConversationalSearchPanel.tsx`, `searchAst.ts`, `searchQueryApi.ts` |
| **HTTP API (FastAPI, `apps/backend/doktok_api/routers/`)** | `chat.py` (chat answers, SSE stream, thread CRUD/truncate/retrieve) | `memory.py` (`router` self-scoped `/api/v1/chat/memories*` and `admin_router` `/admin/users/{user_id}/memories`) | `search_query.py` (`POST /api/v1/search/query`, `POST /api/v1/search/refine`), plus `history.py` for saved history |
| **Core logic (`core/doktok_core/`)** | `chat/` (`auto_cascade.py`, `quick.py`, `deep.py`, `agentic_pai.py`, `corpus_asr.py`, `escalation.py`, `doc_gate.py`, `language.py`, `pipeline_common.py`, `query_expansion.py`), `aggregation/` (`query_plan.py`, `query_executor.py`, `semantic_executor.py`, `scoped_plan.py`, `format.py`) | `memory/service.py` (`Mem0LongTermMemoryService`, turn keys, category classifier, suppression tracker, background pool) | `search/query_ast.py` (pure Pydantic schema, validation, normalization, formula formatting) |
| **Storage & provider adapters** | `storage/postgres/` thread/message repositories, `retrieval/hybrid/` retriever, `providers/*` chat/embeddings/reranker, `core/doktok_core/tools/` + `ToolGateway` | `storage/postgres/doktok_storage_postgres/mem0_store.py` (`LongTermMemoryStore`), Mem0 Python engine over bridges, tenant LLM & embedder factories | `storage/postgres/doktok_storage_postgres/search_query.py` (parameterized AST→SQL compiler & runner), `PostgresSearchHistoryRepository`, `get_quick_model` provider |

### Isolation and RBAC rules (enforced server-side, not just in UI)

- **Tenant boundary:** every query and write carries `tenant_id`. Cross-tenant records are invisible.
- **Personal principal boundaries:**
  - **Threads** filter by `t.user_id` via `_access_sql` in the Postgres thread repository: named users see only their own threads; admins additionally see legacy unowned threads (`user_id IS NULL`); callers without `user_id` (user-less API tokens) get tenant-wide thread visibility. Cross-scope thread access returns 404.
  - **Memory** resolves an explicit principal via `memory_principal(tenant)` in `dependencies.py`: `tenant.user_id` for named users (including user-bound tokens), `token:<token_id>` for standalone DB API tokens, and `tenant.tenant_id` only for static/operator callers. The service wraps that in `tenant:user:`-style keys and filters every read/write (`_owned_hit` checks both `tenant_id` and `user_id`). Non-owners always get 404, never 403 (no existence leak).
  - **Search history** uses `history_principal(tenant)`: `tenant.user_id`, else `token:<token_id>`, else `None` for static/operator callers (which skips history recording entirely).
  - **Bucket ratings/favorites and single-document favorites** are per-principal as well: bucket/rating state is stored under `doktok.favorites.v3` scoped to `(tenant_id, principal)` and synced through user preferences (`persist.ts` `hydratePreferences()` + `enablePrefSync()` after login in `AuthGate.tsx`); single-document stars live server-side in the `user_document_favorites` store behind `bulkUpdateDocumentFavorites`.
- **Role guards (`main.py` mounting):**
  - `chat.router` is mounted with `editor_writes` (`make_write_guard(Role.EDITOR)`), which **only blocks unsafe HTTP methods** (POST/PUT/PATCH/DELETE) for viewers. So viewers can `GET` their own threads/messages but get 403 on `/chat`, `/chat/stream`, or thread writes.
  - `memory.router` and `search_query.router` are mounted **without** `editor_writes` because they are personal self-service or read-only search operations. Viewers manage their own memories and run conversational search; cross-user access is still blocked inside the service.
  - `memory.admin_router` is mounted with `require_admin` for `/api/v1/admin/users/{user_id}/memories`. There is intentionally **no admin endpoint that reads memory text**.

---

## 3. Chat request lifecycle (high level)

Both `POST /api/v1/chat` (non-streaming, via draining the same pipeline) and `POST /api/v1/chat/stream` (`text/event-stream`) share one lifecycle:

```text
JWT / API token -> tenant + user principal + role
        |
        v
Concurrency slot (Semaphore(chat_max_concurrent=2))  --full--> HTTP 429, Retry-After: 5
        |
        v
Resolve question & mode (strip leading '!'; force_agentic -> Agentic; normalize mode names)
        |
        v
Thread load (if thread_id and not incognito; 404 if outside scope)
  - first turn -> best-effort short LLM title
  - history context -> rolling summary fold keeping last 8 messages verbatim
        |
        v
Memory preparation (all skipped/disabled in Incognito)
  - explicit "Remember..." prefix -> synchronous add_explicit (infer=False) before retrieval
  - recall callback (memory_read) -> Mem0 hybrid search (threshold 0.35, limit 5)
        |
        v
Answer language: voice query_language hint wins (de/en/ro);
                 else Simple auto uses detect_question_language (>=0.45, >=6 chars, fallback en)
        |
        v
_try_structured (skipped for explicit agentic, force/!, manual retry, or rejection follow-ups)
  1. Document aggregate: gate -> quick-model AggregatePlan -> exact SQL (active docs)
     + Tier B batched semantic judge (candidate cap 400, batch 20, max 12 calls, rollback on 0)
  2. Scoped money aggregation: fail-closed scope gate (merchant | topic | <=366d, no unmapped)
     -> verified topic docs -> materialized <=300 rows -> outlier quarantine -> per-currency sum
        | (returns None on no match / truncation / failure)
        v
_level_events by level:
  auto (Simple) -> run_auto_cascade_stream (7-stage ladder below)
  quick         -> understand plan + 4-lane retrieval + concise live-streamed compose
  deep          -> rewrite + wide retrieval + rerank + CRAG-lite weak-evidence retry + stream
  agentic       -> Pydantic AI tool loop + quote-grounded judge + <=1 revision -> final text once
  (Agentic bundle missing -> falls back to _deep_events)
        |
        v
SSE events: meta, step_start, step_progress (drafts only), step, reasoning, token, memory,
            ranking, sources, metrics, error, done(grounded, agent_mode)
Persistence before final done (only completed steps, citations, memories, metrics, agent_mode;
manual retries replace in place via previous_answers capped at 9 and never overwrite on abort/fail)
        |
        v
Background learning scheduled if memory_write && !incognito && !explicit && !failed && text
        |
        v
Disconnect guard closes generator on client disconnect -> semaphore released in finally
```

### Simple auto-cascade in one picture

`core/doktok_core/chat/auto_cascade.py` implements the 7-stage cascade plus pre-stages and route branches:

1. **Pre-stages:** pure-Python `current_time` capability (≤12 words, 0 LLM calls); **Corpus name check** (`corpus_hints_provider` over canonical `PERSON`/`GPE` labels via trigram similarity ≥0.25 + 3-char LIKE fallback; high-mention canonical tokens protected).
2. **Stage 1 — Understand, correct & translate** (`get_quick_model`, 1 LLM call): standalone rewrite, DE/EN/RO phrases/terms, entities, filters, `intent_kind` (`fact_qa`, `document_lookup`, `count_or_enumeration`, `multi_hop`), `exclude_entities`. Post-LLM entity linking (`entity_linker` using LLM-extracted entity spans against canonical KG person labels) and protected-token enforcement run after the call.
3. **Direct route branches (before drafts):** `rejection_streak >= 2` → route straight to stage 7 Agentic (if enabled/configured); `plan.intent_kind == "multi_hop"` → route straight to stage 7 Agentic.
4. **Stage 2 — Check memory for a direct answer:** recalls memories first; only runs the LLM memory check when memories exist and it is not a dynamic aggregate (`passes_aggregate_gate`) and not a recency question. Early-exits with clean answer tokens (24-char slices), empty sources and `done(grounded=True)` only when sufficient and `streak == 0`.
5. **Stage 3 — Build context from memory** (no LLM) → **Stage 4 — Gather Fast sources (index + KAG)** (no LLM; 3-way parallel multi-query hybrid + FTS + KAG, recency/exclusion filters, ≤2 chunks per document diversification).
6. **Stage 5 — Try answer & self-check:** streams draft only into `step_progress` on step 5, runs `[[SUFFICIENT:...]]` marker check **plus** deterministic `draft_gate_failure` (long identifiers ≥6 digits, target vs excluded person whole-word tokens, doc-kind terms) **plus** `recency_gate_failure`. Skipped entirely on `streak == 1`. Pass → strip marker, emit `token`/`sources`/`metrics`/`done`, stop.
7. **Stage 6 — Add Deep / RAG sources & try again:** wider pool, `run_doc_gate` pre-rerank document gate (fail-open), reranker, recency promotion, second draft + same gates. Pass → stop.
8. **Stage 7 — Agentic investigation (tools · web · judge):** forwards inner `step`/`step_start` events so tool and verifier steps persist with real timings, suppresses duplicate inner `meta`/`sources`/`metrics`/`done`, and emits one clean final stream. Without `agent_runner` falls back to best Deep draft or localized refusal.

Full per-frame and per-prompt details live in [chat-with-documents.md §8](chat-with-documents.md) and the two HTML views linked at the top.

### Agentic judge and tool safety

- **Budgets:** `AgenticBudget` defaults from settings: 4 tool rounds (translated to `tool_calls_limit = max(rounds*4, 12)`), 12 model requests, 90 s wall clock, `max_revisions = 1`. Manual Deep dive / `!` retries pass `manual_heavy` budgets of at least 6 rounds / 18 model calls / 150 s.
- **Tools:** validated per tool with Pydantic arg schemas inside `ToolGateway`, executed tenant-scoped, failures returned as `ToolResult(ok=False)` so the loop can recover. `query_documents` uses exact SQL + shared per-turn Tier-B judge call budget (`JudgeCallBudget`). `retrieve_passages` applies the document pre-gate before chunk reranking. `GlobalCitations` maintains one global `[1..N]` numbering across all tool calls.
- **Judge:** runs only if LLM budget remains and elapsed wall time is < **85%** of budget. Numeric drafts must return an `evidence_quote` found verbatim (case/whitespace-normalized) in collected tool evidence; missing quote flips pass → revise. Revision runs at most once and only when verdict is `revise`, model calls remain, elapsed < **80%** of wall budget, and the run was not interrupted. Timeout / `UsageLimitExceeded` sets budget-cut/interrupted and `grounded=False`.
- **Web and memory tools:** `enable_web = request.web_search and not request.incognito`, and `build_web_searcher` still returns `None` when `no_egress` is active or `web_search_provider` is `off`. `memory_search` is registered only when recall is enabled (`memory_read` and not Incognito). Model bundle selection respects tenant `no_egress` (`get_agentic_model_bundle` returns `None` when blocked → Deep fallback).

---

## 4. Memory subsystem architecture

`core/doktok_core/memory/service.py` wraps the Mem0 Python library inside `Mem0LongTermMemoryService`, but replaces Mem0's storage, LLM, and embedding access with adapters over DokTok ports so tenant isolation and model settings stay under DokTok control:

- **Bridges:**
  - `_VectorStoreBridge` → `LongTermMemoryStore` port (implemented in Postgres at `storage/postgres/doktok_storage_postgres/mem0_store.py`, table `mem0_memories` with vectors and payload JSON).
  - `_HistoryBridge` → Postgres `mem0_memory_history` and session message tables (`mem0_session_messages`).
  - `_LLMBridge` → tenant-configured `ChatModelProvider` factory (`llm_factory`).
  - `_EmbedderBridge` → tenant `EmbeddingProvider`.
- **Privacy hygiene:** `MEM0_TELEMETRY` is forced to `"false"` *before* importing Mem0 and telemetry flags are disabled on module import; spaCy model auto-loading in Mem0 is stubbed off (`_spacy_models._load_failed_full = True`). Mem0 uses DokTok's Postgres store and LLM/embedder rather than external cloud services.
- **Engine per call:** `_engine_for(tenant_id, user_id)` builds a scoped engine whose `user_id` is `principal_key(tenant_id, principal)` (whitespace-stripped `tenant:u:<principal>` or `tenant:tenant`). Every service method filters by that principal; `_owned_hit` additionally re-checks `tenant_id` and principal on point reads.
- **Two write paths:**
  - **Explicit (`add_explicit`):** `engine.add(..., infer=False)` — no extraction LLM; metadata `category` (validated against `CATEGORIES = (preference, profile, instruction, explicit, general)`, else `explicit`) and `origin="explicit"`, plus optional `thread_id`. Used by chat prefixes, manual Add, and Undo restoration.
  - **Auto-learn (`learn_from_turn` via `schedule_turn_learning`):** `engine.add(..., infer=True)` with strict `DEFAULT_MEMORY_INSTRUCTIONS` prompt rules. Runs on module-level `ThreadPoolExecutor(max_workers=2)` guarded by a non-blocking `BoundedSemaphore(16)`; resolved services are captured before the HTTP request ends (never touching FastAPI `Request` after response). Post-filter deletes low-quality outputs (`is_low_quality_auto_memory`: <10 or >400 chars or `_TOPIC_INTEREST_PREFIXES`), classifies categories via `classify_memory_category` keywords, caps at 5 saved items/turn, tags `turn_key` + `origin="auto"`, and re-checks `tracker.is_turn_suppressed` after saving to clean up items learned concurrently with a Not good.
- **Turn key and feedback loop:** `turn_key_for(question, answer)` = first 24 hex chars of SHA-256 over trimmed `q[:2000] + "\n" + a[:4000]`. `MemoryStatusTracker` holds an in-process set of suppressed `(tenant_id, turn_key)` pairs (bounded at 4096 entries before trimming half) plus last error (≤300 chars), last consolidation time, and total saved. `DocumentBucket` polls `POST /chat/memories/turn-saves` (every 3.5 s until items have been non-empty in two consecutive polls, or until unmounted) and calls `forget-turn` / `unsuppress-turn` on Not good / Undo. Note that tracker state is in-process (not shared across replicas) and unsuppressed Not good clears only the rating flag.
- **Forget scope vs single delete:** single delete goes through `engine.delete` (records a redacted `DELETE` revision); `forget_all` → `store.forget_scope` directly deletes all `mem0_memories` for `(tenant_id, scope_user_id)` **and** their `mem0_memory_history` rows **and** their session message rows, returning the count. Chat threads/messages live in separate tables and are untouched.
- **User preferences for toggles:** `memoryPrefs.ts` stores `chat-memory-read` and `chat-memory-write` in localStorage (default `true`) and dispatches `doktok-memory-prefs-changed` so `MemoryPanel` and `ChatPanel` stay in sync in the same tab. Chat requests send explicit `memory_read`/`memory_write` flags plus legacy `remember`; the backend `_memory_read_enabled`/`_memory_write_enabled` falls back to `remember` when explicit flags are `None`.

---

## 5. Conversational search architecture

Conversational search is deliberately **deterministic SQL over a small Boolean AST**, with the LLM used only to propose tree edits — never to write SQL and never to filter results in its own context.

```text
Voice (Web Speech, 1.2s silence) or typed Enter
              |  utterance (1..500 chars) + current_ast + language + last 4 utterances
              v
POST /api/v1/search/refine   (no editor guard; get_quick_model provider)
  - normalize_ast(current_ast)  -> 400 on invalid input tree
  - prompt with delta rules, EN/DE/RO field mapping, field-inheritance & filler rules
  - llm.complete -> parse_first_json -> normalize_ast(parsed.ast)  [re-validated server-side!]
  - on ANY exception / bad JSON / invalid AST -> HTTP 200 unchanged tree, no_change=true
              |
              v  ast + limit + offset + record + incognito
POST /api/v1/search/query    (no editor guard; bound parameters only)
  - normalize_ast: parse -> field/op/size/date pre-check -> prune blank rules -> wrap root group
    -> normalize IDs -> validate bounds (depth<=5, nodes<=60, regex<=10 & <=160 chars)
  - compile_ast_where -> parameterized WHERE (folded LIKE / EXISTS tags & entities / FTS tsquery)
  - 5s statement timeout; validate regex via Postgres before main SELECT (invalid -> 400)
  - WHERE tenant_id=%s AND status='active' AND (where_sql)
  - ORDER BY document_date DESC NULLS LAST, created_at DESC LIMIT safe_limit (1..100) OFFSET (0..10000)
  - compute_matched_fields (Python, positive non-negated branches only)
  - optional history record (record=true, !incognito, history_principal != None, formula != '*')
              |
              v
UI executeQuery -> results list -> click row -> onOpenDocument(id) -> App.tsx setOpenDoc
                 -> DocumentDetail overlay; panel stays MOUNTED (hidden) underneath
```

### Tree model and editing layers

- **Pure core schema (`query_ast.py`):** `RuleNode` and `GroupNode` Pydantic models (`not_` aliased to `"not"` on the wire). `normalize_ast` returns a `GroupNode` root, strips inactive rules (`is_rule_active`), trims non-regex values, preserves valid unique IDs (`[A-Za-z0-9_-]{1,40}`) and assigns `rN`/`gN` for duplicates/missing ones, and validates post-prune bounds. `format_query_formula` produces the compact human string used both for the UI formula bar equivalent and stored history text.
- **Compiler semantics (`search_query.py` in storage):**
  - All values/patterns/dates are `%s` parameters; only fixed SQL fragments and `AND`/`OR`/`NOT` keywords are assembled. SQL leaf predicates wrap `coalesce(..., false)` so SQL NULL never behaves as three-valued logic.
  - `not_` on a group is applied as `NOT (...)` only when the group has active children; an empty group compiles to `true` (AND) or `false` (OR) with no negation wrapper.
  - `ingestion_date` compares `COALESCE(d.ingested_at, d.created_at)` against half-open day intervals so whole calendar days match and indexes stay usable; `after` is `>= value::date + 1`.
  - `not_contains` on tag wraps a `NOT (EXISTS ...)` fragment, and group NOT negates the combined group SQL.
- **UI state machine (`ConversationalSearchPanel.tsx` + `searchAst.ts`):**
  - Two request paths: `applyLocalEdit` (increments `seqRef`, aborts refine controller, calls `executeQuery` with `{record:false}` and **no** `revertAst`) vs `runRefine` (aborts prior refine, passes `history: recentUtterancesRef.current.slice(-4)` and `{record:true, revertAst: prevAst}` to `executeQuery`).
  - Race safety comes in pairs: `AbortController` on refine and query plus monotonic `seqRef` (refine sequence) and `querySeqRef` (query sequence) checked after each `await`. Local edits bump `seqRef` so late LLM replies are ignored.
  - `changedNodeIds` compares per-node structural signatures (for groups: combinator, `not`, and ordered child-id list) so a model reply with identical structure doesn't clear results or push a pointless AI undo entry. Changed nodes are highlighted for `GLOW_MS = 1500` ms.
  - AI undo stack stores up to `AI_UNDO_CAP = 10` snapshots (keeping the newest 10 via `slice(-(CAP-1))`), restored locally through `applyLocalEdit` (so AI undos also don't re-record history). Removal undo stores `{path, node}` and `insertAtPath` clamps indices to current parent bounds so restoring never drops a node.
  - History re-run flows through `App.tsx`: `handleRerunSearch` stores `pendingSearchAst` + bumps `searchAstNonce` and navigates to `#/search`; `ConversationalSearchPanel`'s `useEffect` keys on `${initialAstNonce}:${JSON.stringify(initialAst)}` so each explicit re-run executes once with `record:false` without re-triggering on unrelated renders.

---

## 6. End-to-end privacy and egress summary

| Concern | Guarantee in code |
| --- | --- |
| **Backend model egress** | Tenant `no_egress` overrides OpenAI / off-host Ollama selection (egress-blocked models are not selected; Agentic bundle becomes unavailable → Deep fallback). Web search requires `web_search=true`, non-Incognito, `no_egress` off, and provider ≠ `off`. |
| **Memory engine network calls** | Mem0 telemetry disabled at import; vector store, history, LLM, and embeddings all run through DokTok ports/providers under tenant config. |
| **Browser speech recognition audio** | Audio goes through the browser's Web Speech implementation, never to a DokTok upload endpoint. By default Chrome's speech service may send audio to Google regardless of backend `no_egress`; optional `preferOnDevice` sets `processLocally=true` on the recognition instance when supported (and reports pack availability/download honestly in Advanced options). |
| **Browser speech synthesis (TTS)** | Runs locally in the browser via `speechSynthesis` with a matched local/natural voice where available; never calls a server TTS endpoint. |
| **Cross-user leakage** | Thread cross-user reads → 404; memory cross-user get/update/delete/history → 404 even for admins; admin memory purge returns count only; audit details for all memory mutations contain IDs/counts/reasons only, never memory text. |
| **SQL injection / AST abuse** | Boolean search values bound via `%s` parameters; regex pre-validated; structural limits (depth 5, 60 nodes, 10 regex rules, 160-char regex, 200-char values); 5 s statement timeout. Aggregate shortcuts run parameterized SQL over `status='active'` with 15 s timeouts. |

---

## 7. Source map and verification pointers

- **Routers and mounting:** `apps/backend/doktok_api/routers/chat.py`, `memory.py`, `search_query.py`, `history.py`; mounting and guards in `apps/backend/doktok_api/main.py`; principal helpers and `get_tool_registry` in `apps/backend/doktok_api/dependencies.py`; web searcher policy in `apps/backend/doktok_api/web_search.py`.
- **Core logic:** `core/doktok_core/chat/auto_cascade.py`, `agentic_pai.py`, `escalation.py`, `corpus_asr.py`, `language.py`; `core/doktok_core/memory/service.py`; `core/doktok_core/search/query_ast.py`; `core/doktok_core/aggregation/query_plan.py`, `scoped_plan.py`.
- **Storage adapters:** `storage/postgres/doktok_storage_postgres/search_query.py`, `mem0_store.py`, thread repository and history repositories (`repositories.py`, `history.py`).
- **UI tests covering these flows:** `apps/ui/src/ChatSpineLadder.test.tsx`, `DocumentBucket.test.tsx`, `DocumentBucket.memory.test.tsx`, `DocumentBucket.favorite.test.tsx`, `ChatMemorySources.test.tsx`, `ChatGroundingSources.test.tsx`, `ChatPanelTts.test.tsx`, `ChatVoiceInput.test.tsx`, `ChatVoiceCancel.test.tsx`, `ChatHandsFree.test.tsx`, `ChatNarrationStream.test.tsx`, `ChatSimpleNarrationToggle.test.tsx`, `MemoryPanel.test.tsx`, `ConversationalSearchPanel.test.tsx`, `searchAst.test.ts`, `App.search.test.tsx`.

When behavior changes, update the matching OpenSpec spec (or propose a change delta first per SDD rules) and keep the two manuals and this overview consistent with the code — remember that the generated HTML files and `chat-with-documents.md` diagrams are maintained via `scripts/build_chat_docs.py` (do not hand-edit generated HTML/SVG output).
