# ADR-0027: Long-term chat memory on Mem0 OSS with PostgreSQL/pgvector storage

- **Status:** Accepted (2026-12-26)
- **Supersedes:** the long-term semantic-memory portion of [ADR-0022](ADR-0022-agentic-chat-with-tools.md)
  (the opt-in `chat_memories` prototype). Agentic tool runtime (`Pydantic AI`) and thread persistence
  remain unchanged; short-term thread history uses the same rolling summary as before, fixed for Quick.
- **Tickets:** Epic #995, child issues #996, #997, #998.

## Context

The original long-term memory prototype (`chat_memories`, migration `0037`) distilled turns with a
custom one-shot prompt on a single-thread in-process pool and recalled by pure pgvector cosine. In
production use and code review it showed structural weaknesses:

1. **Topic-interest noise instead of durable facts.** Real production rows were
   `"User is interested in medical insurance details for Viviana-Cornelia Cotirlea."` — research
   topics stored as personal facts and later recalled into unrelated answers (`min_similarity=0.35`).
2. **Corrections not retired reliably.** `consolidate_memory_now` returned early when `add` was
   empty or all candidates deduped — before `supersede` ran — so pure corrections never superseded.
3. **Cross-user leakage risk.** `chat_memories` and `chat_threads` are keyed only by `tenant_id`.
   In a multi-user tenant every user would share recalled personal facts and `Forget everything`
   wiped the whole tenant.
4. **UX / control gaps.** `Remember` bundled recall and save into one checkbox, defaulted `true` in
   React state on every page reload (while backend schema default was `remember=False`), and the
   Memory panel offered only list + delete (`"conversation"` legacy kinds), no add/edit/history.
5. **Silent failures & fragile plumbing.** Every memory error was swallowed at `logger.debug`;
   consolidation ran on a 1-worker queue that dropped turns after 6 items and was lost on restart;
   `embedding vector(1024)` hardcoded one embedding model's dimension.
6. **Short-term memory loss in Quick.** Quick threads read the existing summary and sliced
   `history[-8:]` without folding overflow into the summary — older turns silently vanished after
   ~4–5 exchanges.

## Research: frameworks and product best practices

We reviewed the actively maintained memory frameworks and mainstream product memory UX in December
2026:

| Option | Model | Why / why not for DokTok |
| --- | --- | --- |
| **Mem0 OSS (`mem0ai` 2.x)** | Python memory engine: LLM extraction + hybrid retrieval + metadata/history CRUD; Mem0 paper (arXiv:2504.19413), V3 additive + entity-linking pipeline in 2.2.x | **Chosen.** ~58k GitHub stars, Apache-2.0, $24M Series A (Oct 2025), actively released (2.2.1 Sep 2026), integrates with arbitrary LLMs, embedders, vector stores and agent frameworks (incl. Pydantic AI). Keeps our Pydantic AI agent runtime and our ports. |
| Letta (MemGPT) | Full stateful agent runtime with self-editing core/archival memory blocks | Rejected: replaces the whole agent loop and owns the LLM loop/state; we just standardized agentic chat on Pydantic AI (`ADR` / #963). |
| LangMem (LangChain) | Semantic/episodic/procedural extraction primitives over LangGraph `BaseStore` | Rejected: tied to LangChain/LangGraph runtime and store abstractions; adds a second agent stack. |
| Zep / Graphiti | Temporal knowledge graph memory (Neo4j/FalkorDB) | Rejected: adds a second graph database service and overlaps our own Postgres KG; Zep Community Edition stopped active maintenance in Apr 2025 in favor of cloud/Graphiti. |
| OpenAI ChatGPT Memory (UX reference) | Separate "Reference saved memories" personalization switch; saved-memory manager (search, edit, delete, history); **Sources** links under answers; Temporary chat for non-personalized sessions; explicit "remember this" and corrections | Adopted in our UX: separate recall vs save toggles, explicit `"Remember this:"`, incognito override, manager with edit/history/source link, and per-answer `"Memory used"` sources chips. |

## Decision

Use **Mem0 OSS (`mem0ai>=2.2.1,<3`)** as the long-term memory engine inside `doktok-core`
(`core/doktok_core/memory/service.py`, `Mem0LongTermMemoryService` implementing the
`LongTermMemoryService` Protocol), with **all external boundaries replaced by our own adapters** so
nothing writes outside our database, opens SQLite files, contacts telemetry, or downloads models.

### How Mem0 is embedded

We construct `mem0.memory.main.Memory` without calling its stock `__init__` (which creates a Qdrant
client, SQLite `SQLiteManager` file, OpenAI clients and telemetry vector store) and wire four bridges:

1. **`self.llm` (`_LLMBridge`)** — implements `generate_response(messages, response_format=...)` by
   formatting system/user messages and delegating to our `ChatModelProvider.complete` port via a
   **factory** (`get_quick_model` resolved per run). Respects Settings → AI model selection and
   `DOKTOK_NO_EGRESS` through the existing provider layer. No Mem0 OpenAI client is ever built.
2. **`self.embedding_model` (`_EmbedderBridge`)** — delegates `embed` / `embed_batch` to our
   `EmbeddingProvider` port (batch-native).
3. **`self.vector_store` (`_VectorStoreBridge`)** — forwards `insert`, `search`, `keyword_search`,
   `get`, `update`, `delete`, `list` to `LongTermMemoryStore` (Postgres implementation
   `PostgresLongTermMemoryStore`). Because `keyword_search` returns real Postgres full-text scores,
   Mem0's **hybrid semantic + BM25 score fusion** (`score_and_rank`, threshold gating on semantic
   similarity before fusion) is active.
4. **`self.db` (`_HistoryBridge`)** — replaces Mem0's `SQLiteManager` with methods backed by
   `LongTermMemoryStore` on PostgreSQL: `add_history`, `batch_add_history`, `get_history`,
   `save_messages`, `get_last_messages`, `reset`, `close`. Mem0's session-context phase
   (`get_last_messages`) works unchanged, and revision history lives in Postgres backups.

**Storage (`0063_mem0_memory.sql`)**:
- `mem0_memories` — `id`, `tenant_id`, `scope_user_id`, `embedding vector` (**dimensionless** — no
  embedding model size lock-in), `payload jsonb`, generated `fts tsvector` (plus `unaccent` extension
  for accent-insensitive keyword matching). Every vector SQL statement filters `tenant_id` (and
  `scope_user_id` for list/search), with a `vector_dims(embedding) = vector_dims(query)` guard so
  changing embedding models never raises vector-type errors.
- Per-user memory sets are small (hundreds to low thousands of rows), so exact cosine distance over
  a user's rows is both fast and higher-recall than approximate HNSW search on tiny scopes.
- `mem0_memory_history` — revision timeline (`ADD` / `UPDATE` / `DELETE` events with timestamps).
  **Privacy invariant enforced at the store boundary:** `DELETE` events store `NULL` for
  `old_memory` and `new_memory`, so deleting a memory removes its text from history too.
- `mem0_session_messages` — bounded recent-message context for Mem0 extraction.
- `chat_messages.memories jsonb` — per-assistant-turn list of `MemorySource` (`id`, `text`, `score`)
  so resumed threads re-display `"Memory used"`.

### Telemetry, egress and spaCy auto-download hard-blocks

- `os.environ["MEM0_TELEMETRY"] = "false"` is set **before** importing `mem0`, and
  `mem0.memory.telemetry.MEM0_TELEMETRY` / `mem0.memory.main.MEM0_TELEMETRY` are set `False` after
  import. This disables all PostHog telemetry **and** Mem0's OSS notices feature (which otherwise
  fetches a JSON config from `raw.githubusercontent.com` over the network).
- Mem0's `spacy_models._ensure_model_available` auto-downloads `en_core_web_sm` from the internet
  if `spacy` is installed and the model missing. We set `spacy_models._load_failed_full = True` and
  `_load_failed_lemma = True` — the official early-return flags — so spaCy is never imported or
  downloaded. Mem0's lemma helper returns raw text and its entity helper returns `[]`; our Postgres
  `tsvector`/`unaccent` keyword search supplies the lexical BM25 signal without spaCy.

### Write paths and extraction quality

- **Explicit `"Remember this: …"`** (plus prefixes `remember:`, `please remember:`, German
  `merke dir:`, `bitte merke dir:`, Romanian `retine ca:` / `reține că:`) is saved **synchronously**
  via `Memory.add(..., infer=False)` — one embedding call, no extraction LLM, immediate read-back.
  Explicit commands are honored even when auto-learning is off; only **Incognito** suppresses them.
- **Manual add** in the Memory manager UI uses the same explicit path.
- **Automatic learning** runs in a bounded background pool (2 workers, 16 in-flight slot semaphore)
  via `Memory.add(messages, infer=True)` (Mem0 V3 pipeline). It receives strict
  `custom_instructions` forbidding `"User is interested in..."` topic summaries and document-fact
  extraction, and then applies a **deterministic post-filter** (`is_low_quality_auto_memory`) that
  **deletes** any auto-extracted `"User is interested in …" / "User wants to know …"` strings from
  the vector store so local-model prompt non-compliance cannot pollute memory. Saved items get a
  deterministic category (`preference`, `profile`, `instruction`) and short-language statements.
- All failures are logged at **WARNING** (never silent debug-only) and recorded in a thread-safe
  `MemoryStatusTracker` (`last_error`, `last_consolidation_at`, `total_saved`) exposed at
  `GET /api/v1/chat/memories/status` and shown as a banner in the Memory manager UI.

### Recall, prompt boundary and per-answer transparency

- When recall is enabled (`memory_read`), pipelines receive a `recall_memories` callback that calls
  `Mem0LongTermMemoryService.recall` (Mem0 hybrid search, `threshold` =
  `DOKTOK_CHAT_MEMORY_MIN_SIMILARITY` default **0.35**, `top_k` = `DOKTOK_CHAT_MEMORY_RECALL_LIMIT`
  default **5**). Recall failures degrade gracefully to no memories **but** record the error in the
  status tracker and log WARNING.
- Recalled texts enter the prompt via the existing `format_memory_block` wrapper, explicitly labeled
  `"User memories from earlier conversations (personal context, NOT document evidence; never cite
  these with [n])"`. The agentic `memory_search` tool is also backed by the Mem0 service when recall
  is enabled.
- Recalled and saved items are surfaced to the user: the stream emits one `type="memory"` SSE event
  (`memories`, `saved_memories`), non-stream `RagAnswer` carries `memories` and `saved_memories`,
  and assistant messages persist `memories` in `chat_messages`. The UI renders `"Memory used (N)"`
  and `"Saved to memory (M)"` chips with expandable lists and a link to manage memories — ChatGPT's
  **Sources** transparency pattern.

### User isolation, RBAC and memory controls

- Principal scope for Mem0 `user_id` is `principal_key(tenant_id, user_id)` — user-private for
  session-JWT or user-bound API-token callers (`tenant.user_id` present), and a dedicated
  `<tenant>:tenant` scope for static tenant tokens without a user id (backward-compatible with
  single-operator token setups).
- `LongTermMemoryStore` filters `tenant_id` and `scope_user_id` in SQL; `Mem0LongTermMemoryService`
  additionally verifies row ownership on update/delete/history. `forget_all` purges only the
  caller's memory rows, their revision history and session messages in one transaction.
- Memory management endpoints live in `doktok_api/routers/memory.py` under `/api/v1/chat/memories*`
  and are mounted in `main.py` **without** `editor_writes` (same trust model as user preferences):
  any authenticated user (including `viewer`) can create, read, edit, view history of, and delete
  **only their own** memories. `DELETE` of a single id is idempotent (`204`) and audited.
- Per-user global preferences (`chat-memory-read`, `chat-memory-write`, both default `true`) are
  persisted via the existing per-user preferences sync (`persist.ts` / `loadJSON`/`saveJSON`), not
  React-only state that resets on reload. Chat options menu exposes **Use memories** (recall) and
  **Learn memories** (auto-save) separately; **Incognito** disables both for the conversation and
  also skips thread persistence (`ChatRequest.incognito`).

### Short-term thread memory fix

Quick threads now call `prepare_context` (`summary.py`, `keep_recent=8`) using the fast quick model
to fold overflow turns into the thread's persisted rolling summary — identical to Deep/Agentic —
instead of dropping messages past the last 8.

### Legacy data compatibility

Migration `0063` intentionally **keeps** the old `chat_memories` table (and its `MemoryRepository`
port / legacy helpers) for rollback safety. Old `user_fact` rows are **not** auto-imported into the
new Mem0 store, so legacy `"User is interested in..."` noise does not carry into the clean engine.
An operator can drop the old table manually after verifying the new system.

## Consequences

- **Positive:** state-of-the-art mainstream memory engine (Mem0) without changing our Pydantic AI
  agent runtime; one database of record for memories, vectors, history and sessions (existing
  pgBackRest + restic backups and DR consistency cover all of it automatically); zero SQLite or
  Qdrant sidecars; strong tenant + user isolation; no telemetry or model-download egress; transparent
  per-answer memory sources and full version-history management.
- **Costs / trade-offs:**
  - `mem0ai` base package pulls transitive `qdrant-client` (and `grpcio`), `posthog`, `sqlalchemy`,
    `protobuf<7` (downgraded from 7.x to 6.33.6 in `uv.lock` to satisfy Mem0; resolved cleanly with
    our `openai 3.76` and `pydantic-ai-slim`). These code paths are never used by our adapter and
    PostHog is hard-disabled.
  - Mem0 2.2.x's OSS `add(infer=True)` uses its V3 additive pipeline (hash dedup + additive facts)
    rather than destructive auto-updates. Conflicting preferences are handled by explicit user Edit
    in the manager and by our explicit `"Remember this:"` path (immediate deterministic fact); old
    items remain visible and editable rather than silently deleted by an LLM.
  - Background consolidation still uses in-process threads (best-effort personalization, never
    critical path): a backend restart can skip a very recent turn's auto-extraction. Explicit
    `"Remember this:"` and manual Add are synchronous and committed before returning.
