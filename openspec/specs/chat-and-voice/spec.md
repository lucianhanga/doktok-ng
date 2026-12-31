# Chat and Voice Specification

## Purpose

Defines how signed-in users converse with their tenant's document library through text and browser voice: mode selection, exact query shortcuts, the Simple automatic pipeline, Advanced Quick/Deep/Agentic pipelines with verification, citations, personal threads and Incognito privacy, and spoken dictation and narration.

## Requirements

### Requirement: Chat UI modes and pipeline selection
The chat interface SHALL offer a minimal Simple mode that always runs the automatic pipeline without a level picker or options menu, and an Advanced mode offering Quick, Deep, and Agentic levels plus reasoning and source controls. Legacy or unrecognized pipeline names SHALL normalize to Quick, Auto, Deep, or Agentic rather than failing.

#### Scenario: Simple mode composer and layout
- **GIVEN** the caller has a signed-in session in Simple interface mode
- **WHEN** the chat view is opened
- **THEN** no Quick/Deep/Agentic level buttons or options menu are shown
- **AND** the composer shows the microphone button with language picker, question box, and Ask or Stop button

#### Scenario: Advanced mode level selection and normalization
- **WHEN** a caller explicitly requests legacy mode classic or multi or an unknown mode name in an API request
- **THEN** classic and unknown names run Deep while multi and agent run the single-agent Agentic pipeline

#### Scenario: Switching interface mode on an open thread
- **GIVEN** a conversation with saved turns is open
- **WHEN** the user switches between Simple and Advanced interface modes
- **THEN** existing turns re-render in the selected mode's step and source format without re-running the answers

### Requirement: Chat access and concurrency guardrails
Chat answer endpoints SHALL require editor role or higher and tenant membership, rejecting lower-role callers with 403 and inaccessible threads with 404. Concurrent answer generations SHALL be capped by a process-wide limit (default 2); callers over capacity SHALL receive 429 with Retry-After 5 seconds instead of queueing. Disconnecting SHALL stop the stream and release its slot.

#### Scenario: Viewer cannot run chat answers
- **GIVEN** an authenticated user whose role is viewer
- **WHEN** the user submits a question to either the streaming or non-streaming chat answer endpoint
- **THEN** the server rejects the request with HTTP 403

#### Scenario: Concurrency cap returns retry-after
- **GIVEN** two non-streaming or streaming chat generations are already holding the default two slots
- **WHEN** a third chat request arrives
- **THEN** it fails fast with HTTP 429 and Retry-After 5 rather than starting a queued model run

#### Scenario: Client disconnect releases capacity
- **GIVEN** a chat stream is producing tokens
- **WHEN** the HTTP client disconnects before completion
- **THEN** the server closes the pipeline generator and releases the concurrency slot for later requests

### Requirement: Exact document and money query shortcuts
Before retrieval, chat SHALL answer count, list, first/last and group-count questions over active documents via exact SQL and code-formatted numbers. Money sums SHALL pass a fail-closed scope gate (merchant, topic, or at most 366-day span; no unmapped terms), exclude and disclose outliers, and sum per currency with document breakdowns, falling back on zero clean rows or row-budget truncation.

#### Scenario: Exact count returns grounded zero
- **GIVEN** no active document matches the requested kind and time range
- **WHEN** a non-entity-specific count question passes the aggregate gate and plan validation
- **THEN** the answer reports exact count 0 with grounded=true and localized Assumptions text where applicable

#### Scenario: Non-count relaxes filters once and discloses it
- **GIVEN** a list request whose inferred date filter yields zero documents
- **WHEN** the shortcut runs
- **THEN** it retries without date bounds and then without category/tag/type narrowing, returning an explicit relaxation note if a retry finds documents

#### Scenario: False-positive gate protects non-aggregate questions
- **WHEN** a user asks how much they spent, how many pages a single invoice has, or when the last installment is due
- **THEN** the document-count plan gate rejects it without spending a planning model call and routes it elsewhere

#### Scenario: Unbounded or unmapped money plan fails closed
- **WHEN** a money question produces a plan with unmapped filter terms or with only an all-time date range spanning 900 days and no merchant or topic
- **THEN** the scope gate rejects the plan and chat falls back to normal retrieval or agent tools instead of summing all debits

#### Scenario: Topic candidates verified before summing
- **GIVEN** a money plan with topic terms
- **WHEN** candidate documents are filtered and verified by the configured model
- **THEN** if verification is truncated or finds zero verified candidate documents the shortcut returns no answer so chat falls back safely

#### Scenario: Suspect outliers excluded and disclosed
- **GIVEN** clean matching rows plus a row of 20,000,000 currency units and rows deviating more than the currency outlier threshold
- **WHEN** the sum is computed from rows within the 300-row materialization budget
- **THEN** the total sums clean rows per currency, lists a note naming the excluded row count and largest excluded amount, and marks the answer grounded=true

#### Scenario: Row budget truncation avoids partial totals
- **WHEN** matching payment rows exceed the 300-row materialization budget
- **THEN** the shortcut never emits a sum over a partial slice and instead falls back to normal chat retrieval

#### Scenario: Structured shortcut bypassed for explicit Agentic and manual retries
- **WHEN** a request explicitly sends Agentic mode, sets force-agentic, uses a manual retry target, or gives rejection feedback on a thread with a prior assistant answer
- **THEN** the structured SQL shortcut is skipped and the request reaches its Agentic or pipeline path instead

### Requirement: Simple query understanding and auto-cascade
Simple mode SHALL correct names against canonical corpus entities (protecting frequent spellings, separating negated names), build a DE/EN/RO plan, and run a seven-stage cascade: understand, memory answer check, memory context, Fast index+KAG, Fast self-checked draft, Deep/RAG draft, Agentic tools+judge. It SHALL stop at the first sufficient answer and stream unverified drafts only into step progress, never the answer box.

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
- **THEN** the cascade emits the clean memory answer in slices with empty citations and grounded=true and never runs retrieval stages 3–7

#### Scenario: Memory LLM check skipped without usable memory candidates
- **WHEN** recall is disabled or returns no memories, or the question is a dynamic aggregate or recency question
- **THEN** no memory-check model call runs and the step records why the shortcut did not apply

#### Scenario: Fast draft passes and finishes before Deep
- **GIVEN** Fast sources are retrieved without a model call for search and graph gathering
- **WHEN** the concise Fast draft passes self-check, the cited-evidence gate, and the recency gate
- **THEN** hidden sufficiency markers are stripped, clean answer tokens, sources, metrics and one grounded done event are emitted, and stages 6 and 7 are skipped

#### Scenario: Agentic unavailable falls back cleanly
- **GIVEN** stages 5 and 6 drafts were insufficient and no Agentic model bundle or agent runner is available
- **WHEN** stage 7 runs
- **THEN** it uses the Deep pipeline when only the model bundle is missing, otherwise returns the best Deep draft or localized refusal with one final done event

### Requirement: Escalation gates and manual Deep dive
Drafts failing identifier, person-name, document-kind, or recency gates SHALL override self-check pass and escalate. Multi-part plans and correction streaks of 2+ SHALL route straight to Agentic; a first rejection SHALL skip SQL and Fast drafts, exclude prior cited docs, and run Deep. Users SHALL also force Agentic with leading '!', Deep dive button, or Ctrl/Cmd+Shift+Enter using at least 6 tool rounds, 18 model calls, and 150 seconds.

#### Scenario: Identifier mismatch overrides pass marker
- **GIVEN** a draft containing a specific 8-digit identifier not present in its cited source passages
- **WHEN** the deterministic cited-evidence gate checks only the cited passages
- **THEN** the pass verdict is overridden and the cascade escalates to the next retrieval or agent stage

#### Scenario: First user rejection runs corrective Deep
- **GIVEN** an assistant answer exists and the user replies that it is the wrong person or wrong document in EN, DE, or RO
- **WHEN** rejection streak is 1
- **THEN** structured SQL shortcuts and the Fast draft are skipped, prior cited document IDs are excluded, and a corrective Deep draft runs with the rejection feedback

#### Scenario: Repeated corrections route to Agentic
- **GIVEN** a user message that continues a rejection streak of 2 or more
- **WHEN** Agentic is available
- **THEN** a route trace step records escalation after repeated correction and stage 7 Agentic investigation runs directly

#### Scenario: Complex multi-part plan routes directly to Agentic
- **WHEN** the understand plan classifies intent kind as multi-part and the agent runner is configured
- **THEN** the pipeline records the multi-part route step and invokes Agentic without running the draft ladder

#### Scenario: Bare exclamation mark rejected
- **WHEN** a chat request's question consists only of whitespace and a leading exclamation mark with nothing after it
- **THEN** the server rejects the request with HTTP 400

#### Scenario: Deep dive button availability
- **GIVEN** a finished turn that has not produced a successful Agentic answer and is not currently streaming
- **WHEN** the answer footer renders
- **THEN** a Deep dive button is shown, and it is hidden for turns that already have an Agentic version

### Requirement: Advanced Quick and Deep pipelines
Quick SHALL run an understand plan over hybrid, keyword, graph, and memory lanes, pack default top 10 passages without cross-encoder reranking, and stream a concise under-150-word answer, refusing without a compose call when no passages or graph facts exist. Deep SHALL rewrite follow-ups using history, search a wider default pool of 30 per query, rerank to top 10, and retry broadly when evidence is weak.

#### Scenario: Quick refuses without evidence without composing
- **GIVEN** Quick retrieval returns zero passages and zero graph triples
- **WHEN** the empty-evidence guard runs
- **THEN** Quick emits the localized refusal, empty sources, metrics and grounded=false without calling the compose model

#### Scenario: Deep broadens search on weak matches
- **GIVEN** reranked evidence scores fall below the default 0.25 minimum and no graph triples were found
- **WHEN** the weak-evidence check runs
- **THEN** Deep re-searches wider without the inferred category/date filters, merges and reranks again, and records a broadening-search step

#### Scenario: Deep reasoning defaults on and streams
- **GIVEN** a Deep request with no explicit reasoning override
- **WHEN** the answer model composes
- **THEN** reasoning events stream when supported and answer tokens stream live with default reasoning enabled unless the user disables it

### Requirement: Agentic tools and grounded judge
Agentic SHALL run a tenant-scoped tool loop under bounded budgets—default 4 tool rounds (at least 12 tool calls allowed), 12 model calls, and 90 seconds wall time—then a judge check and at most one bounded revision before emitting the final answer once. Memory tools SHALL appear only when recall is enabled, and internet search only when requested, non-Incognito, and egress is permitted.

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
- **WHEN** tools and any allowed judge or single revision finish within budget
- **THEN** the final judged text is emitted as answer tokens in 30-character slices after inner steps and sources (up to 20 shown, cited first) and exactly one metrics and done frame

### Requirement: Language, grounding, and source summaries
Spoken language choice SHALL pin German, English, or Romanian answers in every pipeline; typed Simple text SHALL auto-detect among them (probability at least 0.45, 6+ chars, fallback English). Citations [n] SHALL open sources, memories SHALL never be cited, and refusals or ungrounded turns SHALL be marked and warned on. Advanced SHALL show expandable memory chips and cited-first sources; memory-only Simple answers SHALL show an Answered from memory note.

#### Scenario: Spoken flag overrides transcript language appearance
- **GIVEN** the user dictated with the German flag and the transcript contains foreign words
- **WHEN** answer language is resolved for any pipeline
- **THEN** German is forced for the answer and prompt and refusals are localized in German

#### Scenario: Typed Simple language auto-detection fallback
- **WHEN** a typed Simple question has no voice hint and its best DE/EN/RO detection confidence is below 0.45 or text is shorter than 6 characters
- **THEN** the resolved answer language defaults to English

#### Scenario: Insufficient evidence yields localized ungrounded refusal
- **WHEN** retrieval or verification concludes evidence is insufficient in German, English, or Romanian
- **THEN** the matching localized refusal is returned, treated as a refusal rather than grounded content, and marked grounded=false

#### Scenario: Citations clickable and memory excluded from citation indices
- **GIVEN** a completed answer citing passages 1 and 3 and using two personal memories
- **WHEN** the user views the answer and clicks an inline [n] marker
- **THEN** only document sources occupy citation numbers and the cited document opens while memories remain non-cited personal context

#### Scenario: Ungrounded warning in the transcript
- **GIVEN** a finished non-stopped answer with grounded=false and zero citations and ranking entries
- **WHEN** the answer block renders outside an explicit failure
- **THEN** a caution banner warns that no supporting document sources were found

#### Scenario: Advanced memory chips expand
- **GIVEN** a turn that recalled 2 memories and explicitly saved 1
- **WHEN** Advanced mode renders its memory chips and the user clicks one
- **THEN** Memory used (2) and Saved to memory (1) expand to the exact memory texts and a link to the memory management view

#### Scenario: Memory-only Simple answer note
- **GIVEN** a Simple turn answered from memory with zero citations and non-empty recalled memories
- **WHEN** the answer completes
- **THEN** no source bucket is rendered and a muted Answered from memory note appears instead

### Requirement: Thread ownership, privacy, and Incognito
Saved conversations SHALL be isolated by tenant and owning user: named users can access only their own threads (admins additionally access legacy unowned threads), cross-user access returns 404, and user-less API tokens share a tenant-wide pool. Incognito SHALL prevent thread and message persistence and disable memory recall, memory learning, explicit memory saves, and web or memory agent tools.

#### Scenario: Cross-user thread access hidden
- **GIVEN** a thread owned by user A in a tenant
- **WHEN** non-admin user B requests its messages or sends a chat message with that thread ID
- **THEN** the server returns 404 rather than revealing the thread

#### Scenario: Incognito suppresses all personal persistence
- **GIVEN** Incognito is enabled for a new conversation
- **WHEN** the user asks a question prefixed with an explicit remember command
- **THEN** no thread is created, no messages or memory items are stored, no memories are recalled, and an on-screen banner confirms Incognito is on

#### Scenario: Incognito toggle locked to new conversations
- **GIVEN** the chat view is already attached to a saved thread ID
- **WHEN** Advanced composer options are opened
- **THEN** the Incognito checkbox is disabled until the user starts a new conversation

#### Scenario: Role of viewers in thread reads versus writes
- **GIVEN** a viewer user with an own saved thread
- **WHEN** the viewer lists threads or reads messages (safe HTTP methods) versus creating, renaming or deleting via unsafe methods
- **THEN** safe reads pass authentication but write methods under the chat router return 403

### Requirement: Thread history, turn actions, and versions
Threads SHALL auto-title on first turn, summarize history beyond the latest 8 messages, restore the last active thread per user, and open deep links; background streams SHALL keep running with unread indicators. Confirmed edit/delete SHALL truncate server turns. Retries on saved non-Incognito threads SHALL replace answers only on success, keeping up to 9 prior versions. Finished non-failed answers SHALL offer a Copy button showing Copied for 2 seconds.

#### Scenario: Overflow history summarized rather than dropped
- **GIVEN** a saved thread whose message count exceeds the recent-message window of 8 messages
- **WHEN** context is prepared for Quick, Deep, or Agentic
- **THEN** older messages are folded into the persisted rolling summary (using the fast model for Quick and main model for Deep/Agentic) and the latest 8 messages are kept verbatim

#### Scenario: Deep link and per-user last thread restoration
- **GIVEN** a caller has an existing saved thread or opens a chat URL with a thread query parameter
- **WHEN** Chat opens or the hash changes to that thread link
- **THEN** the specified thread is loaded when accessible, and otherwise returning to Chat restores the caller's last active thread or clears a stale inaccessible stored ID

#### Scenario: Background stream completion marked unread
- **GIVEN** a stream is running in thread A and the user switches to thread B or leaves the Chat tab
- **WHEN** thread A finishes successfully off-screen
- **THEN** its stream was not cancelled, thread A gets an unread badge, and the Chat navigation tab shows an unread indicator until visited

#### Scenario: Edit and resubmit removes later turns with confirmation
- **GIVEN** a user views an earlier question in a thread with multiple turns and no active stream
- **WHEN** they choose edit and resubmit and confirm the warning naming how many later turns will be removed
- **THEN** the message and its later turns are deleted from the server before the edited question runs

#### Scenario: Successful manual retry keeps previous answers
- **GIVEN** a stored user message with an existing answer in an accessible non-Incognito thread
- **WHEN** the user retries or runs Deep dive and the new answer completes without failure or stop
- **THEN** the existing answer row is updated in place, its prior snapshot is appended to previous answers capped at the newest 9, and a version switcher lets the user view earlier versions without deleting later turns

#### Scenario: Failed or aborted retry preserves prior answer
- **WHEN** a manual retry is stopped or fails mid-stream
- **THEN** the previously saved assistant answer remains intact in storage

#### Scenario: Retry target requires saved thread
- **WHEN** a manual retry specifies a target user message without a thread ID or with Incognito enabled
- **THEN** the request is rejected with HTTP 400 and missing threads or target messages return 404

#### Scenario: Copy answer to clipboard
- **GIVEN** a finished non-failed answer with non-blank text
- **WHEN** the user clicks Copy
- **THEN** the trimmed answer text is written to the clipboard (with a fallback copy method on plain HTTP) and the button reads Copied for 2 seconds

### Requirement: Browser voice dictation and language picker
Voice input SHALL use browser speech recognition for English (en-US), German (de-DE), or Romanian (ro-RO) without uploading audio to DokTok. In Simple mode the mic opens a flag menu that starts dictation immediately in the chosen language. Dictation SHALL auto-stop after 5 seconds without recognized-text change, avoid duplicate words across browser restarts, and auto-send on end by default.

#### Scenario: Flag choice starts dictation immediately
- **GIVEN** idle microphone state in Simple mode
- **WHEN** the user clicks the mic and selects the Romanian flag (or Escape closes the menu instead)
- **THEN** Escape or outside click closes without starting recognition, while choosing Romanian persists the preference and starts ro-RO recognition right away

#### Scenario: Five-second unchanged-text pause ends dictation
- **GIVEN** dictation has produced non-empty recognized text and the recognized text stays unchanged for 5 seconds
- **WHEN** the silence timer fires
- **THEN** dictation stops naturally and triggers the end-of-dictation handling with accumulated text intact across browser auto-restarts

#### Scenario: Auto-send on versus manual review
- **GIVEN** non-empty final transcript and no active answer stream
- **WHEN** dictation ends
- **THEN** with auto-send on (default) it submits with that language hint and spoken-output flag, while with auto-send off it fills the editable composer box for review

#### Scenario: Barge-in and cancellation safety
- **WHEN** the user starts new dictation while an answer is being spoken, or resets/switches threads during dictation
- **THEN** starting dictation stops speech playback immediately, and thread switch, reset, or mode switch aborts capture without sending partial text into a thread

#### Scenario: Unsupported or insecure browser context reported
- **WHEN** speech recognition is unavailable or blocked on plain HTTP without HTTPS or localhost
- **THEN** dictation does not start and a clear voice error banner explains the HTTPS/localhost or browser requirement

#### Scenario: Optional on-device recognition request
- **GIVEN** the Advanced on-device voice preference is enabled on a browser supporting local recognition
- **WHEN** a recognition session is created or the options panel checks availability
- **THEN** local-only recognition is requested on the session (without hard failure if unsupported) and pack status including a download action is reported honestly

### Requirement: Spoken narration and hands-free loop
Answers SHALL be narrated with browser speech synthesis using a matching German, English, or Romanian voice, stripped of citation markers and formatting and capped at 3000 characters, never spoken in an unmatched default voice. A Stop / Narrate again toggle SHALL control the last answer; voice-originated answers SHALL auto-play when Read answers aloud (default on) is enabled.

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

### Requirement: Step ladder and source badges
Simple mode SHALL render trace steps as numbered rows collapsed by default both during and after streaming, never forcing rows open. Rows SHALL show source badges derived from step kind, label, and detail (Corpus, Memory, Index, KAG, RAG, Agent, Tools, Judge, Web), a live Judge analyzing badge while verification runs, and verdict badges (pass, revise, fail) when recorded.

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

### Requirement: Document bucket, ratings, and favorites
Simple answers with citations SHALL show a source bucket with Relevant and All sources tabs and a persisted List/Thumbnails toggle (default thumbnails). Buckets SHALL support mutually exclusive per-user Good/Not good ratings and a named favorite bar with 5-second Undo. Not good SHALL suppress that turn's background learning and delete its saved memories, with Undo restoring them; favorites SHALL save ticked documents per user for the Favorites view.

#### Scenario: Bucket selection and editing
- **GIVEN** an answer citing 2 documents from 8 retrieved sources
- **WHEN** the bucket opens and the user switches tabs and toggles documents
- **THEN** Relevant shows the 2 cited documents, All sources shows all 8 pre-ticked from the selection with Reset to relevant available, and ticks survive tab switches

#### Scenario: Saving and removing a favorite bucket
- **GIVEN** a user names a bucket and optionally edits its description (defaulting to plain answer text)
- **WHEN** they save, update, or unstar it
- **THEN** the favorite saves only the ticked documents under that name for that user, the button switches between Save favorite and Update favorite, and each action offers a 5-second Undo toast

#### Scenario: Viewing sources and thumbnails
- **GIVEN** the bucket is in thumbnail view
- **WHEN** the user clicks a thumbnail or switches to List view and clicks a row
- **THEN** thumbnails open a full-size lightbox preview while list rows open the document preview rail, and starred saved-favorite documents carry a star marker

#### Scenario: Not good removes learned and explicit memories
- **GIVEN** an answer that explicitly saved 1 memory and auto-learned 2 more in the background
- **WHEN** the user marks Not good on its bucket
- **THEN** the turn is suppressed for background learning, the auto-learned and explicit items are deleted, and the rating changes to Not good exclusively

#### Scenario: Undo restores texts and unsuppresses turn
- **WHEN** the user clicks Undo on the Not good toast within 5 seconds
- **THEN** turn suppression is lifted, previously removed memory texts are re-created, and the prior rating state is restored

#### Scenario: Late background saves surfaced with Undo
- **WHEN** background learning finishes after the bucket is displayed on an unrated or Good bucket and new items appear
- **THEN** a Saved to memory count chip expands to show texts and a toast with Undo offers forgetting those items
