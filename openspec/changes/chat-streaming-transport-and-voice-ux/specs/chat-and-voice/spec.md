# Spec Delta

## MODIFIED Requirements

### Requirement: Chat access and concurrency guardrails
Chat answer endpoints SHALL require editor role or higher and tenant membership, returning 403 to lower roles and 404 to inaccessible threads. Generations SHALL be capped per caller principal (default 2 concurrent) and process-wide (default 8 concurrent) so one user cannot starve others. Excess callers SHALL receive HTTP 429 with Retry-After and a structured busy reason instead of queueing. Disconnecting SHALL stop the stream and release its slots.

#### Scenario: Viewer cannot run chat answers
- **GIVEN** an authenticated user whose role is viewer
- **WHEN** the user submits a question to either the streaming or non-streaming chat answer endpoint
- **THEN** the server rejects the request with HTTP 403

#### Scenario: Concurrency cap returns retry-after
- **GIVEN** a caller already has two concurrent chat generations holding that principal's default two slots
- **WHEN** that same caller starts a third non-streaming or streaming chat generation
- **THEN** it fails fast with HTTP 429, Retry-After 5, and a structured busy reason rather than starting a queued model run

#### Scenario: Process ceiling returns retry-after
- **GIVEN** concurrent chat generations hold all eight default process-wide slots across several users
- **WHEN** any caller submits a new chat generation
- **THEN** the request fails fast with HTTP 429, Retry-After 5, and a structured busy reason without queueing

#### Scenario: One user at cap does not starve another user
- **GIVEN** one user already holds two concurrent generations while another user holds none and process slots remain free
- **WHEN** the second user submits a chat generation in the same tenant
- **THEN** admission succeeds and starts the second user's generation

#### Scenario: Client disconnect releases capacity
- **GIVEN** a chat stream is producing tokens
- **WHEN** the HTTP client disconnects before completion
- **THEN** the server closes the pipeline generator and releases the concurrency slot for later requests

### Requirement: Simple query understanding and auto-cascade
Simple mode SHALL correct names against canonical corpus entities (protecting frequent spellings, separating negated names), build a DE/EN/RO plan, and run a seven-stage cascade: understand, memory answer check, memory context, Fast index+KAG, Fast self-checked draft, Deep/RAG draft, Agentic tools+judge. It SHALL stop at the first sufficient answer and stream compose drafts live into the answer box as generated with markers stripped, never forcing step rows open.

#### Scenario: Misspelled surname corrected from corpus
- **GIVEN** a canonical person spelling used across many documents and a user question misspelling that surname
- **WHEN** name correction and post-model entity linking run
- **THEN** the standalone query, search phrases, and entity list use the confirmed spelling and the step detail records the before-and-after fix

#### Scenario: Exact known names protected from LLM drift
- **GIVEN** a name token matching a protected canonical person or place spelling with at least five mention documents
- **WHEN** the understand model outputs a mutated near-spelling of that token
- **THEN** the protected original token is restored in the search plan

#### Scenario: Ordinary words not offered name candidates
- **WHEN** a question contains ordinary lowercase topic or filler words and no name-like positions
- **THEN** pre-model candidate bullets are limited to capitalized or name-marker-adjacent words, joint name pairs, or confirmed surname followers

#### Scenario: Negated person separated from positive phrases
- **GIVEN** a question asking for invoices of Lucian but not Daniel
- **WHEN** the search plan is parsed
- **THEN** Daniel appears in exclude entities and is stripped from positive entities and positive search phrases

#### Scenario: Time capability shortcut before stage one
- **WHEN** a user asks a short current-time or date question matching the strict time pattern of at most 12 words
- **THEN** Python formats the localized time/date answer immediately with zero model calls and no retrieval

#### Scenario: Memory direct answer skips retrieval stages
- **GIVEN** recalled memories are non-empty and the question is neither a dynamic aggregate nor a latest/most-recent question
- **WHEN** the memory-check model finds memory alone sufficient and the rejection streak is zero
- **THEN** the cascade emits the clean memory answer tokens with hidden markers stripped and empty citations and grounded=true and never runs retrieval stages 3–7

#### Scenario: Memory LLM check skipped without usable memory candidates
- **WHEN** recall is disabled or returns no memories, or the question is a dynamic aggregate or recency question
- **THEN** no memory-check model call runs and the step records why the shortcut did not apply

#### Scenario: Fast draft passes and finishes before Deep
- **GIVEN** Fast sources are retrieved without a model call for search and graph gathering
- **WHEN** the concise Fast draft passes self-check, the cited-evidence gate, and the recency gate
- **THEN** its draft tokens stream live into the answer box as generated while marked as a checking draft, hidden sufficiency markers are never shown, and sources, metrics, and one done event with grounded=true are emitted and stages 6 and 7 are skipped

#### Scenario: Agentic unavailable falls back cleanly
- **GIVEN** stages 5 and 6 drafts were insufficient and no Agentic model bundle or agent runner is available
- **WHEN** stage 7 runs
- **THEN** it uses the Deep pipeline when only the model bundle is missing, otherwise returns the best Deep draft or localized refusal with one final done event

#### Scenario: Failed Fast draft resets live answer and retains superseded draft
- **GIVEN** a Fast draft is streaming live into the answer box marked as a checking draft
- **WHEN** verification or a cited-evidence gate fails and the cascade escalates to the Deep draft
- **THEN** the completed Fast step detail retains the superseded draft, the answer stream emits an answer_reset for the new attempt, and only the Deep draft's tokens form the live answer block

### Requirement: Agentic tools and grounded judge
Agentic SHALL run a tenant-scoped tool loop under bounded budgets—default 4 tool rounds (at least 12 tool calls allowed), 12 model calls, and 90 seconds wall time—then a judge check and at most one bounded revision. Synthesis tokens SHALL stream live into the answer box with a verifying indicator, revisions SHALL reset and stream replacement tokens, and done SHALL carry the final answer once. Memory tools require recall; web search requires opt-in, non-Incognito, and egress.

#### Scenario: Numeric claim without verbatim quote forced to revise
- **GIVEN** an Agentic draft states a specific number and the judge returns verdict pass but an evidence quote absent verbatim from collected tool outputs
- **WHEN** the numeric evidence check runs
- **THEN** the verdict is flipped to revise and revision is attempted only if model-call budget remains and elapsed time is under 80 percent of the wall budget

#### Scenario: Budget cut marks answer ungrounded
- **WHEN** the agent loop hits its model-call limit or wall-clock timeout before finishing
- **THEN** the result is flagged interrupted or budget-cut and completed with grounded=false

#### Scenario: Web search disabled by default and under privacy limits
- **WHEN** an Agentic request leaves web search unset (default false), sets Incognito, belongs to a tenant with egress disabled, or sets the web provider to off
- **THEN** no internet search tool is offered to the agent

#### Scenario: Memory search tool follows recall toggle
- **GIVEN** the user turns memory recall off while using Agentic
- **WHEN** the agent tool list is built
- **THEN** the personal memory search tool is not registered for that turn

#### Scenario: Final verified text emitted once
- **GIVEN** tools and inner steps have run within budget and sources are available
- **WHEN** final synthesis tokens are generated by the model without a judge revision
- **THEN** answer tokens stream live into the answer box as generated rather than fixed-length slices after completion, with a verifying indicator, sources (up to 20 shown, cited first), and exactly one metrics and done frame carrying the final answer

#### Scenario: Agentic judge revision replaces streamed draft
- **GIVEN** a first synthesis answer has streamed live into the answer box and the judge verdict is revise within budget
- **WHEN** the bounded revision pass begins
- **THEN** the superseded draft is kept in its step detail, an answer_reset advances the attempt counter and clears the live answer text, revised tokens stream live, and the single final done frame carries grounded verdict and authoritative final answer

### Requirement: Spoken narration and hands-free loop
Answers SHALL use a browser voice matching the answer's resolved language (falling back to picker language only for legacy answers lacking it), stripped of citations and formatting, capped at 3000 characters, never in an unmatched voice. Each finished answer in Simple and Advanced SHALL offer Speak/Stop for its own text and language; the composer Stop / Narrate again toggle remains. Voice answers SHALL auto-play when Read answers aloud (default on) is on.

#### Scenario: Toggle between Stop and Narrate again
- **GIVEN** a non-empty last answer exists and no stream is running
- **WHEN** the user activates narration from the control above the composer
- **THEN** the button switches to Stop while speaking, returns to Narrate again when playback ends, and Stop halts speech immediately

#### Scenario: Unmatched voice avoids wrong-language speech
- **GIVEN** no installed voice matches the target language tag after waiting up to 1.5 seconds
- **WHEN** narration is requested or auto-started
- **THEN** no default mismatched voice speaks and a localized notice tells the user the answer is shown as text only

#### Scenario: Auto-narration only for successful voice turns
- **WHEN** a voice-originated question completes in the active thread without failure or manual stop and Read answers aloud is on
- **THEN** its answer is read aloud in the voice-question language; failed or stopped turns are never auto-narrated

#### Scenario: Barge-in and navigation stop speech
- **WHEN** the user starts dictation, switches or resets a thread, or turns off Read answers aloud
- **THEN** ongoing speech synthesis is cancelled immediately and the hands-free loop does not schedule a new listening session from stale timers

#### Scenario: Hands-free resumes listening after speech
- **GIVEN** Hands-free continue listening (default off) is enabled and the tab and thread are active and idle
- **WHEN** narrated playback finishes (or finishes its wait when narration is off)
- **THEN** dictation restarts automatically after a short delay so the user can continue without clicking the mic

#### Scenario: Typed answer narrates in resolved answer language not picker
- **GIVEN** a typed question whose resolved answer language is German and the voice picker is set to English
- **WHEN** that answer completes and narration starts for it
- **THEN** speech synthesis selects a German (de) voice and never an English voice, or shows the text-only notice when no German voice is installed

#### Scenario: Per-turn Speak uses own answer text and stops other speech
- **GIVEN** two finished answers where the first is speaking through its per-turn control
- **WHEN** the user activates Speak on the second answer
- **THEN** the first playback stops immediately, the second speaks its own text, and only the second turn's control shows Stop

### Requirement: Step ladder and source badges
Simple mode SHALL render trace steps as numbered rows collapsed by default during and after streaming, never forcing rows open. Source badges (Corpus, Memory, Index, KAG, RAG, Agent, Tools, Judge, Web) SHALL come from step kind and source-lane metadata, never from keywords in snippets, labels, detail, or answer prose; legacy steps without lane metadata map kind only. Live Judge analyzing and verdict badges (pass, revise, fail) SHALL show when applicable.

#### Scenario: Ladder stays collapsed while streaming
- **GIVEN** a Simple chat turn is actively streaming stages and draft deltas
- **WHEN** new steps arrive and complete
- **THEN** every row stays closed until clicked, running rows show a live elapsed timer, and expanding a draft row shows live text with hidden markers stripped

#### Scenario: Badges reflect sources and judge lifecycle
- **GIVEN** a verification step currently in running status
- **WHEN** its row header renders
- **THEN** Judge analyzing is shown and the static Judge badge is suppressed until completion, after which recorded pass or revise verdicts appear as badges

#### Scenario: Only completed steps persisted
- **GIVEN** live step-start and step-progress events arrived during streaming
- **WHEN** the assistant message is persisted and later reopened
- **THEN** completed step records reload with their duration and token counts while uncommitted live progress frames alone do not add duplicate rows

#### Scenario: Prose keywords never create source badges
- **GIVEN** a completed retrieval step whose label, detail, or output summary mentions the words web, internet, and index and whose structured source lanes contain only rag
- **WHEN** the step row header renders
- **THEN** the RAG badge is shown and neither Web nor Index badges appear from those words

#### Scenario: Legacy step without source lanes maps kind only
- **GIVEN** a saved legacy step with no structured source-lane metadata and prose mentioning index and web
- **WHEN** badges are computed for that step
- **THEN** only badges mapped from the step's kind enum are shown and prose words contribute nothing

## ADDED Requirements

### Requirement: Live answer stream reconciliation
Live answer streams SHALL carry a monotonically increasing compose attempt number on token, answer_reset, and done frames for one turn. On escalation or revision the stream SHALL emit answer_reset with stage and reason; clients SHALL discard stale-attempt frames and clear current live answer text on a newer attempt. The done frame SHALL carry optional authoritative final answer text and answer_language, and superseded drafts SHALL be retained in completed step detail.

#### Scenario: Stale attempt tokens ignored after reset
- **GIVEN** a client has processed attempt 1 tokens and an answer_reset opening attempt 2
- **WHEN** late token frames tagged with attempt 1 arrive after attempt 2 tokens
- **THEN** the client ignores the stale frames and the answer box shows only attempt 2 text

#### Scenario: Authoritative done text converges client state
- **GIVEN** a stream emitted draft tokens whose filtered concatenation differs slightly from the final cleaned text
- **WHEN** the final done frame arrives with its authoritative answer text and grounded flag
- **THEN** the client replaces the displayed answer with that exact text, marks the turn grounded accordingly, and stops the live draft indicator

#### Scenario: Answer header marks live checking state
- **GIVEN** an unverified compose draft is streaming tokens into the answer box
- **WHEN** the turn renders during generation
- **THEN** a spartan answer header indicator marks the text as a draft being checked, the step ladder rows remain collapsed by default, and the indicator clears when done arrives

### Requirement: Early stream headers and SSE keepalive
The streaming chat endpoint SHALL send HTTP response headers and yield its first meta event (carrying resolved answer_language) before running thread auto-titling, rolling-summary model folds, or structured-plan model calls. The stream SHALL emit colon-prefixed keepalive comment frames after 5 seconds without stream output and check client disconnects on those ticks; later meta frames SHALL deliver updated query metadata and auto-generated thread title.

#### Scenario: First meta frame precedes slow pre-cascade model work
- **GIVEN** thread auto-titling and rolling-summary folding would each block for 30 seconds if run before streaming starts
- **WHEN** the client opens a streaming chat request on a saved thread
- **THEN** response headers and the first meta event arrive promptly before either model call finishes, and the title update arrives in a later meta frame

#### Scenario: Keepalive comments bridge non-streaming model calls
- **GIVEN** a non-streaming retrieval or judge model call produces no stream events for longer than 5 seconds
- **WHEN** the inactivity interval elapses
- **THEN** the stream yields colon-prefixed keepalive comment lines that clients ignore as events and checks whether the HTTP client has disconnected

#### Scenario: Disconnect during silent model call noticed on heartbeat tick
- **GIVEN** a pipeline model call is running without emitting tokens
- **WHEN** the client disconnects before the next pipeline event is ready
- **THEN** the server detects the disconnect on a keepalive tick, stops consuming new pipeline frames for that client, and never persists the aborted turn as a completed answer

### Requirement: Idempotent user turn submission
A client submission for a saved non-Incognito thread SHALL include a unique per-submission turn identifier; requests from older clients omitting it SHALL still be accepted. The server SHALL enforce uniqueness per tenant, thread, and non-null turn identifier and reuse the existing user message row on duplicate delivery instead of appending a second user message.

#### Scenario: Duplicate submission reuses existing user message
- **GIVEN** a saved thread already contains a user message stored with a given turn identifier
- **WHEN** a retry of the same submission arrives with the same thread and turn identifier before or during generation
- **THEN** the server reuses that existing user message row and does not append another user message to the thread

#### Scenario: Separate submissions with distinct identifiers both persist
- **GIVEN** a saved thread with one user message carrying a turn identifier
- **WHEN** the user intentionally sends a new question with a different turn identifier
- **THEN** a new user message row is appended normally

### Requirement: Partial persistence on stop or disconnect
When a brand-new generation on a saved non-Incognito thread is stopped or disconnected after producing answer text, the server SHALL persist the partial text with stopped status, grounded=false, and no background memory learning. A zero-token failure SHALL persist a localized failed-turn marker with failed status so reload shows the same outcome. Manual in-place retries that fail or stop SHALL leave the previously saved answer unchanged.

#### Scenario: Stopped brand-new turn reloads with partial text
- **GIVEN** a brand-new non-Incognito saved turn has streamed 40 characters of answer tokens
- **WHEN** the user clicks Stop or closes the connection and the thread is later reloaded from the server
- **THEN** the assistant message contains that partial text with a stopped marker and ungrounded state, no background learning was scheduled for it, and no duplicate user message exists

#### Scenario: Zero-token failure persists failed turn marker
- **GIVEN** a brand-new saved non-Incognito turn fails before producing any answer text
- **WHEN** the thread is reloaded after the failure
- **THEN** an assistant message marked failed with localized failure text and grounded=false is present alongside the user question and offers Retry

### Requirement: Retry action on turn answers
Failed, stopped, and finished answers on non-Incognito threads SHALL show a Retry action alongside the separate Deep dive action. Retry SHALL rerun the existing user message in place by targeting its stored identifier, creating no duplicate user message, and replacing the saved answer only on success while keeping up to 9 prior answer versions. Deep dive SHALL keep its heavier budget and separate availability rules.

#### Scenario: Failed or stopped turn offers Retry beside Deep dive
- **GIVEN** a saved non-Incognito turn whose answer failed or was stopped
- **WHEN** the answer footer renders with no active stream
- **THEN** a Retry button is shown next to Deep dive when Deep dive is eligible, and activating Retry does not force the heavier Deep dive budget

#### Scenario: Retry on completed turn keeps user message count unchanged
- **GIVEN** a finished turn with a stored user message and an existing assistant answer
- **WHEN** the user clicks Retry and the rerun completes successfully
- **THEN** the existing assistant answer is replaced in place with the previous text kept in prior versions and the user message count is unchanged

### Requirement: Bounded admission retry on HTTP 429
When the chat client receives HTTP 429 with a busy-admission reason, it SHALL automatically retry up to 2 times, waiting the server Retry-After seconds capped at 5 seconds before each retry. Pending backoff waits SHALL abort immediately if the user presses Stop or submits a replacement for that turn. After retries are exhausted the UI SHALL show a friendly localized busy message with a manual Retry action.

#### Scenario: Busy 429 retried after Retry-After succeeds
- **GIVEN** the first chat stream request receives HTTP 429 with Retry-After 2 and busy reason, and the next request succeeds
- **WHEN** the client handles the rejection without user intervention
- **THEN** it waits 2 seconds, retries once with the same client turn identifier, and starts receiving answer events without showing an error

#### Scenario: Repeated 429 exhausts retries with friendly busy notice
- **GIVEN** every chat stream attempt returns HTTP 429 with Retry-After 30
- **WHEN** the client retries
- **THEN** each wait is at most 5 seconds, at most 2 retries run, and then a friendly localized model-busy message with Retry is shown

#### Scenario: Stop cancels pending 429 wait
- **GIVEN** the client is waiting in a backoff timer after a 429 response
- **WHEN** the user presses Stop
- **THEN** the timer is cancelled immediately and no further chat request is sent

### Requirement: Chat UI web search opt-in control
Advanced composer options SHALL provide a Web search toggle that defaults off and is enabled only when Agentic is selected, Incognito is off, and tenant egress is allowed; otherwise it SHALL be forced off and disabled with a tooltip stating why. The streaming client SHALL send web_search=true only when the toggle is enabled and eligible. The server SHALL continue enforcing privacy and egress gates independently.

#### Scenario: Toggle opt-in serializes web_search for eligible Agentic
- **GIVEN** Advanced mode with Agentic selected, Incognito off, and tenant egress enabled
- **WHEN** the user switches Web search on and sends a question
- **THEN** the stream request sets web_search=true, and leaving the toggle at its default off sends web_search false or leaves it unset

#### Scenario: Toggle disabled with reason under privacy or mode limits
- **GIVEN** Simple mode, a non-Agentic level, Incognito enabled, or tenant egress disabled
- **WHEN** chat composer options render
- **THEN** no enabled Web search control is available, the effective web_search value is false, and where the toggle is shown a tooltip explains why it is disabled

### Requirement: Streaming render performance and bounded live buffers
Chat UI SHALL coalesce live stream state updates to at most one state commit per browser animation frame per active thread, and SHALL memoize completed turn rendering so tokens arriving for an active turn do not re-render or re-parse earlier finished answers. Live per-step text accumulators SHALL be bounded to 8,000 characters per step and cleared when that step completes.

#### Scenario: Rapid token chunks batch per animation frame and skip prior turns
- **GIVEN** a thread containing three finished answers and a fourth answer actively streaming 60 token chunks across 50 ms
- **WHEN** stream chunks are processed between animation frames
- **THEN** stream state commits no more than once per animation frame and the three finished answer render bodies run zero times from those updates

#### Scenario: Live step text capped and cleared on step completion
- **GIVEN** a running step has received 12,000 characters of live progress deltas
- **WHEN** live text is accumulated and the step later completes
- **THEN** at most 8,000 characters are retained in the live step buffer while running and the live accumulator entry for that step is removed on completion

### Requirement: Grouped source cards and lazy thumbnails
Source lists SHALL render one card per distinct document identifier, grouping that document's cited passages with their page references and citation indices in ranked order. Document thumbnails in source cards SHALL defer loading until within the viewport prefetch margin using viewport intersection and the shared thumbnail cache, never requesting off-screen thumbnails at initial mount while serving already-cached thumbnails immediately.

#### Scenario: Multiple passages from one document render one card
- **GIVEN** a turn whose sources contain four passages from one document on pages 2, 3, and 7 plus one passage from a second document
- **WHEN** the source list renders
- **THEN** exactly two document cards render, the first listing its citation numbers and page references 2, 3, and 7, ordered by relevance with cited sources first

#### Scenario: Off-screen source thumbnails not fetched at mount
- **GIVEN** a source list whose cards extend beyond the viewport prefetch margin
- **WHEN** the source list first mounts before intersection is reported
- **THEN** no thumbnail fetch starts for off-screen cards, and once a card intersects near the viewport its thumbnail loads via the shared cache
- **AND** thumbnails already present in the shared cache render without a duplicate network fetch
