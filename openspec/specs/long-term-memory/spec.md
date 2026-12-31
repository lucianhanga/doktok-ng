# Long-Term Memory Specification

## Purpose

Defines per-user long-term memory across conversations: recall and learning toggles, explicit Remember commands, background consolidation and quality filters, manual add/edit/delete with version history, per-turn feedback and Undo, browser pinning, admin content-free purge, and audit/status visibility.

## Requirements

### Requirement: Per-principal memory isolation and access
Every memory pool SHALL be scoped by tenant and principal: named users and user-bound tokens by user ID, standalone database API tokens by token ID (never sharing a pool with another token), and static operator callers by tenant ID. Cross-user get, update, delete, or history by memory ID SHALL return 404 rather than 403. Any authenticated user including viewers MAY manage their own memories.

#### Scenario: Two machine tokens never share a pool
- **GIVEN** two distinct user-less database API tokens in the same tenant
- **WHEN** token A adds a memory and token B lists its memories
- **THEN** each token maps to its own principal key and token B does not see token A's memory

#### Scenario: Cross-user memory access returns 404
- **GIVEN** a memory owned by user A
- **WHEN** user B in the same tenant requests, updates, deletes, or fetches history for that memory ID
- **THEN** each operation returns 404 and the memory is unchanged

#### Scenario: Viewer manages own memory without editor role
- **GIVEN** an authenticated user with viewer role
- **WHEN** they list, add, edit, or delete items in their own memory pool via the memory endpoints
- **THEN** the operations are allowed because self-scoped memory routes do not apply the editor write guard

### Requirement: Independent recall and learning toggles
Recall and learning SHALL be controlled by separate preferences persisted in the browser and shared between the Memory page and Advanced chat options, both defaulting to on. Legacy callers omitting explicit flags SHALL fall back to the legacy remember flag. Disabling auto-learn SHALL still allow explicit Remember commands, and Incognito SHALL override both toggles.

#### Scenario: Recall off stops personalization context
- **GIVEN** the user turns Reference saved memories (Use memories) off
- **WHEN** a new chat turn runs outside Incognito
- **THEN** no memories are recalled into prompts or memory chips, while auto-learn still follows the separate learning toggle

#### Scenario: Learning off blocks auto-learn but not explicit save
- **GIVEN** the Save new memories (Learn memories) toggle is off and Incognito is off
- **WHEN** the user sends a turn starting with a supported explicit remember prefix
- **THEN** the explicit text is saved synchronously with the explicit category while ordinary turns schedule no background learning

#### Scenario: Toggles synchronized across views
- **WHEN** a user changes a memory toggle in the Memory page and then opens Advanced chat composer options
- **THEN** the corresponding Use memories or Learn memories checkbox reflects the saved value

### Requirement: Memory recall relevance and context rules
Recall SHALL search only the caller's pool with a default minimum similarity of 0.35 and default maximum of 5 memories (service search top-k bounded 1–20), deduplicate results case-insensitively by normalized text, and increment usage counts best-effort. Recalled memories SHALL enter prompts as personal context marked never citable as document evidence, and recall failures SHALL return empty results without failing chat.

#### Scenario: Similarity threshold and deduplication
- **GIVEN** the caller's pool has items below 0.35 similarity and two case variants of the same fact above threshold
- **WHEN** recall runs with default settings
- **THEN** below-threshold items are excluded, duplicate facts appear once, and at most 5 distinct items are returned

#### Scenario: Recall failure degrades gracefully
- **WHEN** the memory engine raises an error during recall
- **THEN** recall returns an empty list, records the error message (truncated to 300 characters) in the memory status tracker, and chat continues without personal memories

#### Scenario: Memories never cited as documents and usage tracked
- **GIVEN** two memories are recalled into an answer's prompt
- **WHEN** the answer and persistence complete
- **THEN** the prompt block labels them personal context that must not be cited with citation brackets, usage counts are touched best-effort, and their sources are saved on the assistant message

### Requirement: Explicit remember commands
Case-insensitive chat prefixes in English, German, and Romanian—including remember:, remember this:, remember that:, merke dir..., and retine ca: variants—SHALL save the remaining non-blank text synchronously before retrieval without an extraction model call, using category explicit and linking the source thread. Saves SHALL skip Incognito and manual retries, run even with auto-learn off, and never block the chat answer on failure.

#### Scenario: Explicit command saved verbatim without LLM extraction
- **GIVEN** a saved non-Incognito thread and auto-learn disabled
- **WHEN** the user sends "Remember this: Always answer with metric units."
- **THEN** the trimmed statement is stored immediately with category explicit and the thread ID recorded, appears in saved-memory sources, and skips background auto-learning for that turn

#### Scenario: German and Romanian prefixes recognized
- **WHEN** a question begins with "merke dir:" or "reține că:" followed by non-empty content
- **THEN** the prefix is stripped and only the remaining fact is stored

#### Scenario: Empty or overlong explicit payload does not break chat
- **WHEN** an explicit prefix has no remaining text or text exceeding 2000 characters is passed to the store
- **THEN** bare prefixes without text are not treated as explicit commands, and store validation failures on non-empty overlong text are caught, recorded in status, and never prevent the answer

#### Scenario: Explicit save skipped in Incognito and retries
- **WHEN** a Remember-prefixed question runs in Incognito or as a manual retry of a stored message
- **THEN** no new memory item is created from the command

### Requirement: Background learning quality and queue guardrails
Background learning SHALL be scheduled only for non-failed, non-empty answers when learning is enabled, outside Incognito, and not on explicit-command turns. It SHALL skip turns shorter than 12 characters in question or answer and refusals, run on a bounded pool of 2 workers with 16 queued slots, save at most 5 items per turn, and deterministically discard topic-interest or out-of-size noise.

#### Scenario: Low-quality topic summaries filtered out
- **GIVEN** background extraction proposes items starting with "User is interested in" or shorter than 10 or longer than 400 characters
- **WHEN** the post-extraction quality filter runs
- **THEN** those items are deleted immediately and never persist, while surviving items receive classified categories

#### Scenario: Short or refusal turns skipped
- **WHEN** a turn has a question under 12 characters, an answer under 12 characters, or a recognized localized refusal answer
- **THEN** no background extraction call is made

#### Scenario: Full learning queue drops non-blockingly
- **GIVEN** all 16 background learning slots are occupied
- **WHEN** another completed turn requests learning
- **THEN** the new learning task is skipped immediately without blocking the response and a queue-full warning is recorded in the status tracker

#### Scenario: Turn suppression during background run
- **GIVEN** a turn's background extraction starts while not suppressed and the user marks Not good before extraction finishes
- **WHEN** extraction completes
- **THEN** items saved by that run are deleted because suppression is re-checked after saving, and stored items carry a deterministic turn key derived from bounded question and answer text

### Requirement: Manual memory creation and categories
Users SHALL be able to add a memory directly from the Memory page or by posting to the memory collection, returning the created record with 201. Text SHALL be normalized and non-blank between 1 and 2000 characters and saved without an extraction model call. Categories SHALL be limited to preference, profile, instruction, explicit, and general, with unrecognized create categories stored as explicit.

#### Scenario: Add from Memory page
- **GIVEN** the user opens + Add memory in the Memory manager
- **WHEN** they enter text and pick Preference, Profile, Instruction, or Explicit note (Preference preselected) and save
- **THEN** the item is stored immediately under that category and inserted into the list, and blank text leaves Save disabled

#### Scenario: Invalid create text rejected with 422
- **WHEN** a create or update request supplies text that is empty/whitespace-only or longer than 2000 characters after validation
- **THEN** the request fails with HTTP 422 and no item is created or modified

#### Scenario: Category filter taxonomy
- **WHEN** memories are listed without a category filter or filtered by a specific category
- **THEN** items expose one of preference, profile, instruction, explicit, or general (derived on read if metadata lacks a category), and unknown filter values match only exact category names

### Requirement: Memory editing and version history
Owners SHALL be able to update a memory's text (1–2000 characters after normalization), which re-classifies its category by keywords with profile as default and marks it user-edited. Version history SHALL record ADD, UPDATE with old and new text, and DELETE without deleted content; only the owner can read history, and the History button SHALL appear in Advanced mode.

#### Scenario: Edit records revision and updates category
- **GIVEN** an existing owned memory categorized as profile
- **WHEN** the owner updates its text to a standing instruction containing "always answer in German"
- **THEN** the updated text is stored with instruction category and an UPDATE revision retaining old and new text

#### Scenario: History shown in Advanced only
- **GIVEN** a memory with ADD and UPDATE revisions
- **WHEN** the owner expands History in Advanced mode
- **THEN** UPDATE entries show old text to new text, ADD entries show the added text, and empty or deleted-only histories show an explanatory note rather than deleted content

#### Scenario: Deleting single memory leaves redacted history entry
- **WHEN** an owned memory is deleted individually through the memory engine
- **THEN** the memory is removed and subsequent history reads for it return 404 to its former owner

### Requirement: Single delete and self forget-all
Deleting one owned memory SHALL return 204 (404 if not owned or missing). Forget all SHALL remove every memory in the caller's pool together with its version history and session learning messages, but SHALL NOT delete chat threads, messages, or documents. The UI SHALL require confirmation warning that the action cannot be undone.

#### Scenario: Forget all clears memory and history only
- **GIVEN** a user with saved memories, revision history, and existing chat threads and documents
- **WHEN** they confirm Forget everything
- **THEN** all memories in their pool, their version history rows, and their session learning messages are deleted, their UI list resets to zero, and chat threads and documents remain intact

#### Scenario: Cancel keeps memories
- **WHEN** the Forget everything confirmation dialog is dismissed
- **THEN** no deletion request is sent and all memories remain listed

### Requirement: Per-turn memory feedback and suppression
The system SHALL identify memories learned from a specific question-and-answer pair by a deterministic turn key and provide endpoints to list turn saves, suppress a turn and delete its auto-learned items, and lift suppression. Suppression state SHALL be tracked per tenant and turn key and shared by the background learning path.

#### Scenario: Turn saves endpoint returns matching items
- **WHEN** a caller posts the exact question and answer text whose turn key tagged background saves
- **THEN** only memories in that caller's own pool carrying that turn key (up to 20) are returned, and other users' items with the same text are excluded

#### Scenario: Forget-turn deletes turn items and records reason
- **WHEN** forget-turn is called for a question and answer
- **THEN** that turn key is marked suppressed, owned items tagged with the key are deleted, deleted items are returned, and an audit event records reason chat_not_good with turn key and count but no memory text

#### Scenario: Unsuppress-turn re-enables learning for pair
- **WHEN** unsuppress-turn is called after a turn was suppressed
- **THEN** subsequent learning runs for the same question and answer are no longer blocked by turn suppression

### Requirement: Memory browser filtering, paging, and local pinning
Listing memories SHALL support case-insensitive substring search (query up to 200 characters), exact category filter, and pagination with limit 1–500 (default 100, max offset nonnegative) returning full total and items sorted newest-first by creation date. The UI SHALL page in blocks of 100 with 250 ms debounced search and group unfiltered results by category. Pinning SHALL only reorder cards locally in browser storage and SHALL NOT inject pinned items into prompts.

#### Scenario: Search and category filter narrow totals
- **GIVEN** a caller has memories across several categories
- **WHEN** they type a search phrase (applied after 250 ms) or select a category chip
- **THEN** items and total counts reflect only matches, displayed as a flat list while filtered and grouped by category (Pinned first, then fixed category order) when browsing All with blank search

#### Scenario: Load more pages without duplicates
- **GIVEN** a filtered total of 150 memories
- **WHEN** the page initially loads 100 and the user clicks Load more
- **THEN** the remaining 50 are appended by offset without duplicate IDs and the control hides once showing 150 of 150

#### Scenario: Pin is a display-only local preference
- **GIVEN** the user pins a memory card on a browser
- **WHEN** the card list re-renders and a chat turn later recalls memories
- **THEN** the pinned card moves into the local Pinned group on that browser, but pinning alone never forces that memory into every chat context window

#### Scenario: Card provenance and usage links
- **GIVEN** a memory with a recorded source thread ID and use_count greater than 0
- **WHEN** its card renders
- **THEN** it shows Used in N answers and a Source chat link to that conversation's thread URL, plus an edited date when last updated differs from creation

### Requirement: Admin content-free memory purge
Admins SHALL have a tenant-scoped endpoint and Admin Users UI action to purge another user's personal memory pool that returns only the deleted count. No admin endpoint SHALL allow reading another user's memory text; purge requests for a user outside the admin's tenant SHALL return 404.

#### Scenario: Admin purges target user memories
- **GIVEN** an admin viewing the tenant's Users admin page and a target user with saved memories in that tenant
- **WHEN** the admin clicks Purge memories and confirms the dialog
- **THEN** the target user's pool and its version/session history are permanently deleted, the API responds with the integer deleted count, and the UI shows that count without displaying any memory text

#### Scenario: Admin cannot read target user's memory content
- **GIVEN** an admin authenticated in a tenant
- **WHEN** the admin attempts to fetch a memory ID owned by another user through the self-scoped memory route
- **THEN** the server returns 404 and no memory text is disclosed

#### Scenario: Unknown target user purge returns 404
- **WHEN** an admin requests purge for a user ID not found in their tenant
- **THEN** the server returns 404 and deletes nothing

### Requirement: Memory audit and status observability
Memory delete, self clear-all, admin purge, and forget-turn operations SHALL write audit events containing identifiers, counts, and reason codes but never memory text. The status endpoint SHALL return background learning health (last error up to 300 characters, last consolidation time, total saved) plus principal scope, and the Memory page SHALL surface recent background errors.

#### Scenario: Audit entries omit memory content
- **WHEN** a user deletes one memory, forgets all memories, or marks a turn Not good
- **THEN** audit records store the memory ID or turn key and deleted counts and scope labels only, never the memory's text

#### Scenario: Status chip scope and error banner
- **GIVEN** a background learning failure was recorded in the memory status tracker
- **WHEN** the Memory page loads and fetches the status snapshot
- **THEN** it displays the last error in a warning banner, reports scope as user for named users and tenant_token otherwise, and clears the stored last error on a later successful save
