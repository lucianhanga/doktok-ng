# Proposal: Live chat streaming, transport resilience, and voice UX

GitHub: #1392 (also closes #1174 on merge)

## Why

Chat today fakes answer streaming: verified drafts and judged answers are dumped into the answer box in fixed 24- or 30-character slices after generation already finished, while Simple drafts stream only into hidden step progress. A process-wide semaphore of 2 429s users immediately on transient contention, the client never retries or reads `Retry-After`, pre-cascade title/summary/snapshot work delays SSE first byte, and idle non-streaming model calls emit no heartbeats. Stopping or disconnecting a first answer loses the partial text on reload and resubmits duplicate user messages; failed turns offer only the expensive Deep dive; narration uses the dictation picker language instead of the resolved answer language; source badges match prose keywords; and #1174 has no UI control for opt-in Agentic web search.

## What Changes

- **Real live answer streaming (user decision):** stream Simple cascade compose tokens and Agentic synthesis tokens live into the answer box as generated (model chunks with bounded ≤50 ms coalescing only to avoid tiny-chunk overhead, no artificial pacing slices). While an unverified draft streams, the answer header shows a spartan live `Draft — checking…` state; Simple step ladder rows stay collapsed by default. A streaming tail-hold filter strips `[[SUFFICIENT:...]]` and `[[MEMORY_ANSWER:...]]` markers without leaking partial tokens.
- **Honest escalation and reconciliation:** compose attempts carry a monotonic `attempt` counter. A passing draft becomes final via an authoritative optional `answer` field on the `done` frame. A failing draft or judge-triggered revision emits `answer_reset` (`{stage, reason}`) so the UI starts a fresh answer block for the next attempt, retains the superseded draft in the completed step's expandable detail, and ignores stale-attempt frames. Early `meta` first frame is yielded before thread title, summary fold, or structured-plan LLM work (title update delivered later via stream metadata); `: keepalive` comments keep idle sockets alive every 5 seconds and surface disconnects promptly.
- **Fair admission and 429 recovery:** replace single global-2 admission with a per-principal concurrency cap (default 2) plus a process-wide ceiling sized to model backend capacity (default 8, env-configurable). Server 429s keep `Retry-After: 5` and return a structured busy reason; the web client automatically retries a busy 429 up to 2 times honoring `Retry-After` capped at 5 s per wait, cancellable via Stop, then shows a friendly busy message.
- **Retry, idempotency, and partial persistence:** add `client_turn_id` (UUID per submission, partial unique index on `(tenant_id, thread_id, client_turn_id)` via a new sequential migration) so resends never append a duplicate user message. Show a plain `Retry` button on failed, stopped, and finished answers alongside (not replacing) `Deep dive`; `Retry` uses in-place `target_user_message_id` replacement keeping up to 9 prior versions, and a failed/stopped manual retry still preserves the prior saved answer. Stopping/disconnecting a **new** saved non-Incognito turn persists partial tokens marked stopped (`grounded=false`, never auto-learned); zero-token failure persists a localized failed-turn marker so reload matches what the user saw.
- **TTS answer language and per-turn controls:** include resolved `answer_language` (`de`/`en`/`ro`) in stream `meta` and persisted message data; speak in `answer_language` (picker language is fallback only when legacy metadata lacks it). Add per-turn `Speak`/`Stop` on every finished answer in Simple and Advanced using that turn's own text and language, with one speech player per tab, while keeping the composer `Stop`/`Narrate again` toggle.
- **Structured badges, web toggle, and UI hygiene:** emit explicit `source_lanes` on step records and derive badges from `kind`/`source_lanes` (legacy fallback maps `kind` only), never regex-matching `detail`, snippets, or answer prose. Add an opt-in Advanced `Web search` toggle (closes #1174), enabled only for Agentic when non-Incognito and egress is allowed, serialized as `web_search` only when enabled and eligible. Group Advanced source rail cards by `document_id` with page references, use existing `AuthImg lazy` viewport loading for off-screen source thumbnails, batch stream renders to at most 1 per animation frame with memoized completed turns, and cap/clear per-step live text buffers (≤8,000 chars).

## Capabilities

### New Capabilities

- None

### Modified Capabilities

- `chat-and-voice`: all deltas live here to avoid cross-wave header conflicts with `ui-shell-and-preferences`. MODIFIED requirements (5 exact headers): `Chat access and concurrency guardrails`, `Simple query understanding and auto-cascade`, `Agentic tools and grounded judge`, `Spoken narration and hands-free loop`, and `Step ladder and source badges` (only Wave 3 modifies this header). ADDED requirements cover live stream reconciliation (`answer_reset`/`attempt`/`done`), early SSE first byte and keepalives, idempotent user turns, partial persistence on stop/disconnect, the `Retry` turn action, bounded 429 auto-retry, `Web search` opt-in UI control, streaming render batching and bounded live buffers, and grouped source cards with lazy thumbnails.

## Impact

- **Contracts & DB:** `contracts/doktok_contracts/schemas.py` (`ChatRequest.client_turn_id`, `ChatEvent.answer`/`attempt`/`stage`/`reason`/`answer_language`, `TraceStep.source_lanes`, optional `ChatMessage` language/status fields, `TurnMetrics` unchanged); new SQL migration in `storage/postgres/migrations/` (next monotonic number after the current `0077`, coordinating with Wave 1/2 migrations if merged first) adding `client_turn_id` plus partial unique index and optional `answer_language`/`turn_status` columns; thread repository port & Postgres/in-memory implementations (`storage/postgres/doktok_storage_postgres/repositories.py`, `core/doktok_core/chat/inmemory.py`, `contracts/doktok_contracts/ports.py`).
- **Backend & core:** `apps/backend/doktok_api/routers/chat.py` (admission, generator restructure for early `meta`, 429 detail, partial persistence `try/finally`, heartbeat/disconnect pump), `apps/backend/doktok_api/main.py` and `core/doktok_core/config.py` (per-user and process semaphores/settings), `core/doktok_core/chat/auto_cascade.py`, `agentic_pai.py`, and `pipeline_common.py` (live compose tokens instead of 24/30-char slice helpers, tail-hold marker filter, `answer_reset` on escalation/revision, `source_lanes` on steps).
- **Frontend:** `apps/ui/src/api.ts` (`chatStream` request fields, 429 retry helper, `ChatEvent`/`TraceStep` optional fields, handlers for `answer_reset` and `meta.answer_language`, `done.answer`), `apps/ui/src/ChatPanel.tsx` (live answer/draft indicator, attempt-scoped reset, `Retry` button, per-turn `Speak`/`Stop`, `Web search` toggle, memoized turn rendering and rAF batching, grouped source cards with `AuthImg lazy`), `apps/ui/src/ChatSpineLadder.tsx` (structured badges), `apps/ui/src/chatNarration.ts` or `tts.ts` (language/state helpers as needed). No changes to `DocumentBucket.tsx` polling (owned by Wave 1); `AuthImg.tsx` already supports `lazy` so it needs at most reuse, not modification.
- **Ops/config:** `docker-compose.prod.yml` documents/sets `DOKTOK_CHAT_MAX_CONCURRENT` (and optional `DOKTOK_CHAT_MAX_CONCURRENT_PER_USER`) consistently with `OLLAMA_NUM_PARALLEL` (4) and `DOKTOK_OPENAI_MAX_CONCURRENCY` (10); Caddy config unchanged (verify flush/timeout behavior only). No new third-party dependencies.
- **Waves & coordination:** sequential merge order Wave 1 → Wave 2 → Wave 3, rebasing after each; this change is implemented last, after Wave 1, Wave 2, and the embeddings PR are merged. No deltas on `Document bucket, ratings, and favorites` (Wave 1) or `ui-shell-and-preferences` (Wave 2 uses ADDED only).

## Out of scope

- Document bucket polling, rating, or favorite logic (Wave 1 scope); UI shell, routing, or preference-sync changes (`ui-shell-and-preferences` scope).
- New TTS engine, server-side audio synthesis, or uploading audio for dictation (browser speech synthesis and recognition only).
- Mobile app (`apps/mobile`) streaming/voice parity; changes to non-chat endpoints or RAG retrieval ranking itself.
- Changing the Deep dive extended budget or the judge's maximum of one bounded revision.

## Production rollout

User executes production commands only (agents never deploy). Apply after Wave 1 and Wave 2 are deployed or with this release train, taking a normal pre-deploy backup per operations runbook:

```bash
git pull --ff-only origin main
docker compose -f docker-compose.prod.yml up -d --no-deps --build backend caddy
```

Database migration runs automatically on backend startup. New stream fields (`attempt`, `answer_reset`, `meta.answer_language`, `done.answer`) and request fields (`client_turn_id`, `web_search`) are optional so cached/older web clients continue to tolerate responses, but a hard refresh of open tabs is recommended so the browser runs the updated streaming client. Default admission allows 2 concurrent generations per user and 8 process-wide; operators on pure local Ollama deployments (`OLLAMA_NUM_PARALLEL=4`) may set `DOKTOK_CHAT_MAX_CONCURRENT=4` to match local parallel slots. Verify manually on phone and laptop Chrome: live Simple token flow and escalation reset, stop-and-reload partial persistence, `Retry` version history, German answer narration with English picker, `Web search` gating, and lazy/grouped sources.
