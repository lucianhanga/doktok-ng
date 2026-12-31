## MODIFIED Requirements

### Requirement: Document bucket, ratings, and favorites
Simple answers with citations SHALL show a source bucket with Relevant and All sources tabs and a persisted List/Thumbnails toggle (default thumbnails). All active finished answers in Simple and Advanced SHALL offer mutually exclusive Good/Not good ratings bound to message identity. Not good SHALL suppress that message's learning and delete its turn-saved items, with Undo restoring provenance and lifting suppression; favorites save ticked documents per user with 5s Undo.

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
- **GIVEN** a finished active assistant answer with a canonical message identity that explicitly saved 1 memory and auto-learned 2 more in the background
- **WHEN** the user marks Not good on that answer
- **THEN** that message is durably suppressed for background learning for the user, the auto-learned and turn explicit-saved items are deleted with snapshots returned, and the rating for that specific message changes to Not good exclusively

#### Scenario: Undo restores texts and unsuppresses turn
- **WHEN** the user clicks Undo on the Not good toast within 5 seconds
- **THEN** durable suppression is lifted for that message identity, previously removed memory items are restored with their original category and provenance, their new identifiers are recorded in the view state, and the prior rating state is restored

#### Scenario: Late background saves surfaced with Undo
- **WHEN** background learning finishes after the bucket or answer memory indicator is displayed on an unrated or Good turn and new items appear
- **THEN** a Saved to memory count chip expands to show texts and a toast with Undo offers forgetting those items

#### Scenario: Ratings isolated per message across shared sources
- **GIVEN** two finished active assistant answers citing the exact same set of documents with different message identities
- **WHEN** the user marks Not good on the first answer, including later reopening or remounting the thread
- **THEN** only the first answer shows Not good and its memories suppressed, while the second answer keeps its prior rating and its saved memories are never deleted on render

#### Scenario: Not good available on zero-citation and memory-only answers
- **GIVEN** non-Incognito threads with finished non-streaming non-failed current assistant answers having zero citations, memory-only answers, and answers in Simple and Advanced interface modes
- **WHEN** each answer footer renders
- **THEN** Good and Not good controls are available for every such answer, including answers with no source bucket, and ratings never appear on actively streaming or failed turns

#### Scenario: Memory-only Not good flags recalled sources without blind deletion
- **GIVEN** a finished memory-shortcut answer that recalled 2 saved memories and saved none explicitly
- **WHEN** the user marks Not good and dismisses or ignores the review prompt
- **THEN** that message is durably suppressed from future learning, the 2 recalled source memories are listed as review candidates with their texts, and neither recalled memory is deleted without confirmation

#### Scenario: User-confirmed forget deletes only chosen recalled memories
- **GIVEN** the Not good review prompt listing recalled source memories for a memory-shortcut answer
- **WHEN** the user selects 1 recalled memory and activates the confirmed forget action
- **THEN** only that selected owned memory is deleted from the user's pool, removed from the review list, and audited by identifier without text while unselected recalled memories remain intact

#### Scenario: Late memory polling bounded and shared per thread
- **GIVEN** a thread displaying several finished turns with learning enabled and no terminal learning status yet reported for a turn
- **WHEN** the interface checks for late background saves after turn completion
- **THEN** one shared poller per thread issues at most 8 checks with backoff within at most 60 seconds of turn completion, and stops immediately once terminal learning status is reported, learning is disabled or the turn is suppressed

## ADDED Requirements

### Requirement: Single memory recall reused and labeled honestly
Memory recall SHALL run at most once per non-Incognito assistant turn when recall is enabled, and that single result SHALL be reused across cascade prompts, pipeline stages, agent context and provenance events without a later recall overwriting the reported list. Memory chips SHALL label recalled items honestly as personal context rather than verified document citations, keeping Memory used count and text expansion consistent with the recalled set placed in context.

#### Scenario: Recall executed once across multi-stage turn
- **GIVEN** memory recall enabled and non-Incognito returning 2 memories for a question that escalates from Stage 2 memory context through Deep draft to Agentic
- **WHEN** the turn finishes and sources or memory events are emitted
- **THEN** the recall service is invoked at most once for the turn and the prompt memory block, persisted message memory list and provenance chips all show the same 2 recalled items

#### Scenario: Memory chip expansion matches recalled set and labels context
- **GIVEN** a turn that recalled 2 memories and explicitly saved 1
- **WHEN** Advanced mode renders its memory chips and the user clicks one
- **THEN** Memory used (2) and Saved to memory (1) expand to those exact recalled and saved memory texts with a link to the memory management view, and the panel identifies recalled items as personal context rather than cited document evidence

#### Scenario: Recall disabled or empty yields no memory chip
- **GIVEN** memory recall toggle off or recall returning zero memories
- **WHEN** the turn completes
- **THEN** no Memory used chip is rendered and prompt context contains no recalled memory block while explicit saves for the turn still display under Saved to memory

### Requirement: Rolling summary included in prompt context
When a conversation rolling summary exists, its text (up to 4,000 characters) SHALL be included in model prompt context alongside recent verbatim turns and SHALL never be dropped by recent-turn list slicing or per-turn truncation. Total formatted history context SHALL stay within a bounded character budget of at most 16,000 characters, with per-turn character limits applied only to verbatim turns.

#### Scenario: Summary survives recent-turn slicing
- **GIVEN** compacted thread history consisting of a summary system turn and 8 recent verbatim messages
- **WHEN** prompt history is formatted for pipelines taking 4 to 6 verbatim turns
- **THEN** the summary text appears in the prompt context before the recent turns alongside the most recent verbatim turns and is never sliced off by the turn-count limit

#### Scenario: Summary length budget bounded
- **GIVEN** a stored summary of 6,000 characters and 8 long verbatim messages
- **WHEN** history context is formatted for a prompt
- **THEN** the included summary portion is at most 4,000 characters and total formatted history output does not exceed 16,000 characters

#### Scenario: Summary included across pipeline prompts
- **GIVEN** a saved thread with a persisted rolling summary covering older turns
- **WHEN** Quick, Deep, Simple cascade, Agentic or document aggregate follow-up prompts are built
- **THEN** each history-aware prompt includes the rolling summary rather than only recent turns

### Requirement: Rolling summary background fold and retry reuse
Summary fold model calls SHALL disable reasoning and use the lightweight quick model purpose, and folds SHALL run off the critical answer path so folding never delays the first answer stream event. Retries or non-persisting contexts SHALL read the stored summary without invoking a fold model call, and failed folds SHALL keep the prior summary and watermark while leaving unsummarized turns available verbatim.

#### Scenario: Background fold off answer critical path
- **GIVEN** a thread whose history exceeds the 8-message recent window with new unsummarized overflow
- **WHEN** a new turn answers and background summary maintenance runs
- **THEN** the first answer event is emitted without waiting for any fold model call and background fold invokes the quick model purpose with reasoning disabled and advances the watermark only after persisting the new summary

#### Scenario: Retry reads stored summary without fold call
- **GIVEN** a persisted rolling summary with a watermark covering earlier turns and summary persistence disabled for retry
- **WHEN** a manual retry or non-persisting context preparation runs
- **THEN** the stored summary is included in prompt context, zero fold model calls are made, and the stored summary and watermark are unchanged

#### Scenario: Failed fold preserves prior summary and overflow
- **GIVEN** a background fold model call raising an error or returning blank text
- **WHEN** summary maintenance finishes for that attempt
- **THEN** prior summary and watermark remain unchanged and subsequent context preparation keeps unsummarized turns from the old watermark onward verbatim instead of dropping them

### Requirement: Thread auto-title off critical path
First-turn thread title summarization SHALL run asynchronously off the answer critical path on the lightweight quick model purpose rather than before the first stream event. Generated titles SHALL be 3 to 6 words cleaned to at most 60 characters, never overwrite a manually renamed title, and leave the existing truncated-question fallback title when generation fails or returns blank text.

#### Scenario: First stream event precedes title model call
- **GIVEN** a brand-new saved thread on its first question
- **WHEN** the chat turn starts streaming
- **THEN** the first answer step or token event is emitted before the title generation call completes, and title generation runs on the quick model purpose

#### Scenario: Manual rename during pending title kept
- **GIVEN** a first-turn title generation pending in the background and the user manually renaming the thread meanwhile
- **WHEN** the generated title arrives and is applied
- **THEN** the manual title is preserved because automatic titles only update threads still marked with automatic title origin

#### Scenario: Title failure keeps question fallback
- **GIVEN** a brand-new thread seeded with a truncated-question fallback title
- **WHEN** background title generation raises or returns blank text
- **THEN** the thread retains its fallback title and chat completion is unaffected

### Requirement: Shared per-turn aggregate judge budget
All inner candidate-verification model calls used by document aggregate shortcut executions, including relaxation retry passes, and by document query tool calls in the same chat turn SHALL draw from one shared per-turn judge budget capped at the configured maximum (default 12 calls). Consumption SHALL be atomic and never reset per pass or tool call; exhausted budgets SHALL disclose partial or unverified scope rather than exceeding the cap.

#### Scenario: Relaxation passes share single budget
- **GIVEN** a semantic aggregate plan whose initial execution and two relaxation retries all invoke candidate verification with configured cap 5
- **WHEN** the shortcut runs all needed passes within one turn
- **THEN** total inner verification model calls across all passes combined never exceed 5 and later passes receive remaining budget rather than a fresh budget

#### Scenario: Shortcut and agent query tools share turn budget
- **GIVEN** a turn where a shortcut attempt already consumed part of the shared judge budget before falling through and Agentic later calls the document query tool
- **WHEN** the document query tool verifies semantic candidates
- **THEN** combined inner verification calls across shortcut and all tool invocations in that turn never exceed the single configured budget cap

#### Scenario: Exhausted budget reports unverified scope
- **GIVEN** zero remaining shared judge budget and 40 semantic candidate documents not yet checked
- **WHEN** the aggregate result and answer basis are produced
- **THEN** no additional judge model call is made and the output discloses the unverified or unchecked candidate count rather than claiming full verification

### Requirement: Model-planned count scope requirement
Model-planned document count shortcut plans SHALL be rejected to normal retrieval unless they carry a non-empty validated document kind, entity, tag or category, or bounded date scope. Generic words meaning documents or files alone SHALL NOT satisfy this requirement or trigger a whole-corpus count basis label for a non-kind question.

#### Scenario: Scope-less count plan rejected before SQL count
- **GIVEN** a model-generated count plan with only generic document or file wording and no specific kind, entity, tag, category or date bounds
- **WHEN** the aggregate shortcut validates the plan before executing SQL
- **THEN** the shortcut returns no answer and issues no corpus-wide count query, and chat continues to normal retrieval or agent tools

#### Scenario: Bounded scope count plan executes
- **GIVEN** a validated count plan carrying a specific document kind, entity or bounded date range
- **WHEN** the shortcut executes
- **THEN** exact SQL count runs over active tenant documents in that scope and the answer basis names that scope

### Requirement: Ellipsis aggregate follow-up gate resolution
Short aggregate follow-up questions that omit the count, list or extremum trigger wording, such as changing only time period or person, SHALL be resolved against prior-turn aggregate context before the keyword pre-gate can reject them. Non-aggregate false-positive patterns SHALL still be rejected before any planning model call.

#### Scenario: Ellipsis time follow-up reaches planner
- **GIVEN** a prior user turn asking an exact count or list of invoices and a saved thread with that recent context
- **WHEN** the user asks a short follow-up such as and last year? with no count noun in the follow-up itself
- **THEN** the aggregate pre-gate does not reject it solely for lacking trigger wording and the plan runs with prior document-kind scope carried in context and the new year date bounds

#### Scenario: Non-aggregate question still blocked without model call
- **GIVEN** a prior aggregate turn in the thread
- **WHEN** the user asks how much they spent, how many pages a single invoice has, or when the last installment is due
- **THEN** the false-positive guard rejects the shortcut without a planning model call and routes to normal chat handling

### Requirement: Deterministic extremum before semantic verification
Specific-kind first, last, oldest, newest or top-N extremum questions without a non-structured semantic condition or genuine ambiguity SHALL use exact SQL ordering and pagination first without auto-injecting a semantic criterion or invoking candidate-judge verification. Tier-B verification SHALL run only when a non-structured filter condition or kind ambiguity is actually present.

#### Scenario: Specific kind extremum runs SQL without judge calls
- **GIVEN** a question asking for the newest invoice or first specific-kind document with a concrete document kind and no extra topic criterion
- **WHEN** the document aggregate shortcut runs
- **THEN** SQL ordering and limit return the matching active document with citations and grounded result and the inner judge model call count for candidate verification is zero

#### Scenario: Non-structured condition still uses bounded verification
- **GIVEN** an extremum request containing an additional non-structured semantic condition that SQL kind matching alone cannot verify
- **WHEN** the shortcut executes
- **THEN** candidate verification runs only within remaining shared per-turn judge budget and any unverified candidate scope is disclosed

### Requirement: Entity-specific zero count returns exact zero
Validated document count shortcut questions matching zero documents, including counts filtered by a specific entity together with kind or date scope, SHALL return a grounded exact count of zero with explicit entity and scope basis text rather than falling back to retrieval prose guesses. Non-count zero-result relaxation with disclosed notes SHALL remain unchanged.

#### Scenario: Entity-filtered count returns grounded zero
- **GIVEN** active documents of a kind exist in the tenant but none match the validated entity and date scope of a count plan
- **WHEN** the count shortcut executes with total count 0
- **THEN** the answer reports exact count 0 with grounded=true and explicit entity and scope basis text and no retrieval compose model call runs

#### Scenario: Zero-result list keeps relax and disclose
- **GIVEN** a list plan whose date bounds yield zero matching documents
- **WHEN** the shortcut runs its bounded relaxation passes
- **THEN** it relaxes date and then narrowing filters at most as specified, adds an explicit relaxation note when relaxed items are found, and never fabricates a non-empty list

### Requirement: Group-count full-set grouping and citations
SQL group-count shortcut answers SHALL compute group counts by database grouping over all matching rows rather than a bounded in-memory row sample. Group counts SHALL NOT be truncated by a hidden row cap, any display limit on listed groups SHALL be explicitly disclosed, and non-empty answers SHALL include real member-document citations from the groups with accurate basis text.

#### Scenario: Group counts cover more than 2000 rows
- **GIVEN** 2,500 active documents matching a group-by-person or group-by-category query
- **WHEN** non-semantic group-count executes
- **THEN** group counts are computed by database grouping across all 2,500 matches and the header total reflects the full matching count rather than a 2,000-row sample

#### Scenario: Non-empty groups cite real member documents
- **GIVEN** non-empty group counts for 3 groups with matching member documents
- **WHEN** the group-count answer and citations are formatted
- **THEN** citations reference real member source documents drawn from the listed groups with at least one representative citation per listed group within the citation cap, and basis text states the full-match scope and multi-group membership caveat when documents can belong to several groups

#### Scenario: Group display limit disclosed when capped
- **GIVEN** more groups than a configured group display limit
- **WHEN** only the top groups are listed in the answer text
- **THEN** an explicit basis or assumption note states how many groups are shown out of the total group count

### Requirement: Money sum explicit direction required
Money aggregation shortcut sums and counts SHALL resolve and validate one explicit flow direction before executing. Spending, payment or expense questions without explicit opposite direction SHALL default to debit and income or money-received questions to credit; plans whose direction remains unresolved SHALL be rejected to normal retrieval rather than mixing debits and credits into one total.

#### Scenario: Spend question with null planner direction uses debit
- **GIVEN** a spending or expense money question whose parsed plan has null direction
- **WHEN** direction defaulting and scope gate run
- **THEN** direction is debit and the answer labels the total as spend debit with only debit records summed

#### Scenario: Income question with null planner direction uses credit
- **GIVEN** an income or money-received question whose parsed plan has null direction
- **WHEN** direction defaulting and scope gate run
- **THEN** direction is credit and only credit inflow records are summed

#### Scenario: Unresolved neutral direction rejected
- **GIVEN** a money plan whose direction is null and whose question does not identify spending or income direction
- **WHEN** the scope gate evaluates the plan
- **THEN** the plan is rejected without executing a directionless sum over both debits and credits

### Requirement: Money aggregate statement timeout
Money aggregation candidate discovery, snippet queries and record aggregate sum or materialization queries SHALL execute under the configured statement timeout (default 15 seconds), including repository-level aggregate queries. Any statement timeout SHALL abort the shortcut without returning partial sums and fall back to normal retrieval.

#### Scenario: Slow aggregate query times out safely
- **GIVEN** a money aggregate or materialization query exceeding the configured statement timeout
- **WHEN** the money shortcut executes against the database
- **THEN** the query is cancelled by the statement timeout and the shortcut returns no partial total, falling back cleanly to normal retrieval

#### Scenario: Timeout applied to repository aggregate path
- **GIVEN** the record repository aggregate method executing its sum, sample and materialization queries
- **WHEN** called from the chat money shortcut
- **THEN** all aggregate statements run inside the configured statement timeout scope rather than outside any timeout guard

### Requirement: Money candidate screening scope honesty
Money topic-candidate verification SHALL screen all discovered candidate documents up to the candidate cap and within the shared per-turn verification budget, eliminating any unscreened middle band such as 101 to 300 documents. When full verification cannot complete within cap or budget, the shortcut SHALL return no answer; traces and basis text SHALL report actual verified and total candidate counts and never label unscreened candidates verified.

#### Scenario: More than 100 candidates all verified before summing
- **GIVEN** 180 topic-candidate documents within the candidate cap and enough shared verification budget for all batches
- **WHEN** the topic money shortcut runs
- **THEN** all 180 candidates go through verification batches and trace and scope basis state exact verified candidate count out of 180 total rather than skipping candidates above 100

#### Scenario: Insufficient verification budget fails closed
- **GIVEN** 180 topic-candidate documents and a shared turn verification budget too small to check all batches
- **WHEN** verification exhausts its budget before checking every candidate
- **THEN** the shortcut returns no answer and chat falls back safely instead of summing partially verified or unscreened candidates as verified

#### Scenario: Merchant-only plan labeled accurately
- **GIVEN** a money plan narrowed by merchant or date without topical candidate screening
- **WHEN** trace steps and scope basis are rendered
- **THEN** text states merchant or date narrowing without topical candidate verification and never claims those documents were verified candidates

### Requirement: Agentic fail-closed judge verdict
Agentic answers SHALL be marked grounded=true only when the judge returns a parseable verdict of pass with explicit affirmative grounding within remaining model budget and turn deadline. Judge exceptions, timeouts, unparseable responses or missing verdict fields SHALL yield grounded=false with an unverified indication, never citation-presence fallback. At most one transient judge retry is allowed within remaining wall time and model budget.

#### Scenario: Judge exception yields ungrounded despite citation
- **GIVEN** an Agentic non-refusal draft containing a valid in-range citation marker and a judge model that raises an error or times out on every allowed attempt
- **WHEN** judge verification finishes without a pass verdict
- **THEN** the final done event reports grounded=false and the answer is indicated as unverified rather than grounded

#### Scenario: Malformed judge JSON fails closed
- **WHEN** the judge returns non-JSON prose, a list, or a JSON object without a pass verdict and explicit true grounding boolean
- **THEN** the result is grounded=false and no citation-presence fallback marks it grounded

#### Scenario: Single transient retry within budget
- **GIVEN** a judge that raises a transient connection error on its first call and returns a valid pass verdict with true grounding on the second call
- **WHEN** remaining model budget and wall time cover one retry
- **THEN** exactly one retry runs, both judge model calls count toward the cumulative model-request budget, and grounded=true is allowed

#### Scenario: Judge call bounded by remaining wall time
- **GIVEN** a turn whose remaining wall budget before its absolute deadline is less than the judge model's default response latency
- **WHEN** judge verification starts
- **THEN** judge execution is bounded by remaining wall time and ends as ungrounded on timeout rather than waiting an unbounded duration in a background thread

### Requirement: Agentic cumulative budgets and deadline
Agentic runs SHALL compute one absolute wall deadline at run start shared by all agent passes and the judge call, passing only remaining wall seconds to each run. One cumulative model-request budget and one cumulative tool-call budget SHALL apply across initial run, revisions and judge calls, counting partial model requests consumed before usage-limit or error aborts; defaults stay 4 tool rounds with at least 12 tool calls, 12 model calls and 90 seconds.

#### Scenario: Revision timeout uses remaining wall time
- **GIVEN** an Agentic budget of 90 wall seconds and first pass plus judge finishing at elapsed 50 seconds
- **WHEN** one bounded revision runs
- **THEN** revision timeout is set from the remaining 40 seconds to the absolute deadline rather than a fresh 90-second timeout

#### Scenario: Partial requests on usage limit counted
- **GIVEN** an agent pass that makes 5 model requests and then raises a usage-limit or provider exception before returning a final run result
- **WHEN** cumulative model usage is updated for budget decisions
- **THEN** those 5 requests are added to requests used so later revisions and judge calls cannot exceed the 12-model-call default limit

#### Scenario: Tool call budget not reset per pass
- **GIVEN** a cumulative tool-call limit of 12 and a first pass that executes 10 tool calls
- **WHEN** a revision pass executes further tool calls
- **THEN** no more than 2 additional non-cached tool executions are permitted before the tool budget is exhausted

### Requirement: Agentic failed revision output safety
Each Agentic revision pass SHALL clear prior draft text before running. When a revision aborts, fails, times out or returns no replacement draft, the turn SHALL emit only a localized safe refusal or localized unverified notice marked grounded=false, never re-emitting the prior rejected draft as the answer. Final answer tokens SHALL still be emitted once after tools, judge and any allowed revision.

#### Scenario: Failed revision never emits rejected draft
- **GIVEN** a rejected first-pass draft and a revision pass that raises an exception or hits usage limit mid-run
- **WHEN** the agentic stream completes after the failed revision
- **THEN** concatenated emitted answer tokens are a localized refusal or unverified notice and never contain the rejected prior draft, and done reports grounded=false with exactly one metrics and one done event

#### Scenario: Empty revision output never falls back to prior draft
- **GIVEN** a revision pass whose run finishes with empty output text
- **WHEN** final answer selection runs
- **THEN** final emitted text is the localized refusal or unverified notice with grounded=false rather than the earlier draft

### Requirement: Tool refusal results excluded from support
Tool results refusing execution on scope, permission, safety or policy grounds SHALL carry non-ok status, be traced as failed or refused steps rather than successful results, and SHALL NOT be added to tool fact lists or numeric or factual support flags. The refusal summary SHALL still reach the agent as explanatory data.

#### Scenario: Unbounded transaction refusal marked non-ok
- **GIVEN** an aggregate transactions tool call without merchant and without a bounded date range of at most 366 days
- **WHEN** the tool refuses the global sum
- **THEN** the tool result reports non-ok status, its refusal data flag is preserved, and the agentic tool trace step records non-ok or failed status instead of done success

#### Scenario: Refusal output never counts as evidence
- **GIVEN** an Agentic draft and judge prompt corpus built from a turn whose only numeric or scope tool output was a refusal message
- **WHEN** tool facts and support presence are computed
- **THEN** the refused output is absent from tool facts and support flags and citation or fact-presence support is false unless other valid evidence exists

### Requirement: Agentic numeric claim evidence basis
Agentic numeric claims SHALL be verified against structured SQL tool totals carrying operation, values or currency and scope, or against verbatim evidence quotes from current-turn tool outputs; citation marker presence alone SHALL NOT satisfy numeric verification. Missing or unsupported numeric evidence SHALL flip pass to revise within model budget and before 80 percent of wall budget, otherwise keeping grounded=false.

#### Scenario: Missing quote and citation alone force revision
- **GIVEN** an Agentic draft stating a specific number with a valid citation and a judge verdict of pass with grounded=true but an absent or unverifiable evidence quote and no matching structured tool total
- **WHEN** the numeric evidence check runs with remaining model budget and elapsed time below 80 percent of wall budget
- **THEN** verdict flips to revise and one bounded revision is attempted rather than accepting citation presence as numeric support

#### Scenario: Structured total or verbatim quote verifies amount
- **GIVEN** an Agentic numeric draft whose stated total, currency and scope match a structured total from a SQL tool or appear verbatim in a supporting quote from current-turn sources
- **WHEN** numeric evidence check and judge pass are evaluated
- **THEN** numeric evidence check passes without forcing an unnecessary revision

#### Scenario: Unverified numeric answer stays ungrounded when budget exhausted
- **GIVEN** a numeric draft whose claim still lacks structured or verbatim support and no model budget or wall window remains for revision
- **WHEN** final grounding flag is computed
- **THEN** final answer is marked grounded=false even when valid citation indices are present

### Requirement: RAG prose grounded flag requires citations
Retrieval-augmented prose answers in Quick, Deep and Simple cascade drafts SHALL be marked grounded=true only when non-empty, non-refusal, passing deterministic grounding gates and containing at least one in-range citation marker to a document passage. Fluent prose with zero valid cited passages SHALL be marked grounded=false. Exact SQL shortcut results and the labeled memory-only basis keep their own non-citation grounding rules.

#### Scenario: Quick uncited prose marked ungrounded
- **GIVEN** Quick retrieval returns passages and compose produces a fluent non-refusal answer containing no citation markers
- **WHEN** the done and sources events are emitted
- **THEN** done reports grounded=false and sources never mark uncited retrieved passages as cited

#### Scenario: Deep out-of-range citations marked ungrounded
- **GIVEN** Deep packed 5 passages and compose returns prose citing only marker [99]
- **WHEN** grounding is computed
- **THEN** grounded is false because no in-range cited passage supports the text

#### Scenario: Cited Quick or Deep prose passing gates grounded
- **GIVEN** Quick or Deep compose returns non-refusal prose citing [2] within packed hits and passing deterministic gates
- **WHEN** done and sources events are emitted
- **THEN** grounded=true and source index 2 is marked cited

#### Scenario: Non-citation direct bases keep basis rules
- **GIVEN** an exact SQL count answer with no matching rows and a memory-only shortcut answer with recalled memories
- **WHEN** their completion grounding flags are reported
- **THEN** the exact SQL answer keeps grounded=true with its exact query basis and the memory-only answer keeps its explicit memory-only basis while never entering auto-learning

### Requirement: Self-check marker required for early pass
Auto-cascade Fast and Deep draft early-completion checks SHALL require an explicit self-check yes verdict marker together with passed deterministic gates. A missing or malformed marker SHALL be treated as needing further verification or escalation rather than passing on length and non-refusal text, and marker syntax SHALL be stripped from emitted clean text.

#### Scenario: Long draft without marker escalates
- **GIVEN** a Fast draft of 80 non-refusal characters with citations but no self-check sufficiency marker in model output
- **WHEN** early-pass evaluation runs at Stage 5
- **THEN** the draft is not accepted as self-check passed by length alone and the cascade continues verification or escalation instead of emitting an early grounded done

#### Scenario: Malformed marker never leaks or auto-passes
- **WHEN** a draft ends with a malformed marker token such as [[SUFFICIENT:maybe]]
- **THEN** the token is removed or stripped from clean visible text, the draft is not treated as an explicit yes pass and escalation or further verification proceeds

#### Scenario: Explicit yes marker plus gates passes early
- **GIVEN** a Fast draft with explicit self-check yes marker, valid citations and all deterministic gates passing
- **WHEN** the cascade evaluates Stage 5
- **THEN** the clean answer without marker text is emitted as grounded and later stages are skipped

### Requirement: Non-agent fallback gating and citation flags
When Agentic is unavailable and the Simple cascade emits a fallback from its last retrieval draft, fallback grounded SHALL come from passed deterministic grounding gates with at least one valid cited passage rather than answer length. Source lists SHALL use consulted-source listing with cited flags true only for citation numbers actually present. Emitting best draft or localized refusal with one final done event is preserved.

#### Scenario: Fallback length alone not grounded
- **GIVEN** stages 5 and 6 insufficient, no Agentic runner available, and a non-refusal fallback draft of 120 characters with zero citation markers
- **WHEN** the fallback sources, metrics and done events are emitted
- **THEN** done reports grounded=false and emitted sources are never all marked cited on the basis of retrieval presence alone

#### Scenario: Fallback cited flags match markers
- **GIVEN** a non-agent fallback answer text citing [2] from 4 retrieved candidate passages where gates pass for cited passage 2
- **WHEN** sources are emitted in consulted listing mode
- **THEN** source index 2 has cited flag true, consulted sources 1, 3 and 4 have cited flag false, and exactly one done event is emitted

### Requirement: Measured unit amounts verified in cited text
The deterministic draft gate SHALL verify decimal or fractional amounts accompanied by units or currency in drafts citing document passages, such as 29.47 kg or 199,99 €, against cited passage text after normalizing decimal comma versus point and thousands separators. Values MUST match exactly or within half of the last displayed unit, and unmatched amounts fail the gate and block grounded=true.

#### Scenario: Comma decimal and currency match
- **GIVEN** a draft stating 199,99 € with citation [1] where cited passage 1 contains 199.99 € or 199,99 €
- **WHEN** deterministic cited-evidence gate runs
- **THEN** the unit amount check passes

#### Scenario: Thousands and decimal separator equivalence
- **GIVEN** a draft stating 1.234,56 kg where cited passage contains 1,234.56 kg
- **WHEN** numbers are normalized for comparison
- **THEN** both parse to the same numeric value and the amount gate passes

#### Scenario: Unsupported unit amount fails gate despite citation
- **GIVEN** a draft stating 29.47 kg with citation [1] and self-check yes marker where cited passage 1 contains 39.47 kg and not 29.47
- **WHEN** the deterministic draft gate checks cited passages
- **THEN** the gate returns a failure reason and the draft cannot finish with grounded=true

#### Scenario: Rounding within half last digit accepted
- **GIVEN** a cited passage containing 12.34 kg and draft stating 12.3 kg with citation to that passage
- **WHEN** rounding tolerance is evaluated at one displayed decimal place
- **THEN** the rounded value within 0.05 units of the source passes while 12.5 kg fails

### Requirement: Supportive-only citation instruction and flags
Answer composition prompts SHALL instruct models to cite only passages that directly support a statement rather than citing every excerpt mentioning a fact, and never to cite memories. Cited flags on source records SHALL be true exactly for valid in-range citation numbers present in final answer text and false for unreferenced consulted hits.

#### Scenario: Prompt instructs selective support citations
- **WHEN** the shared answer prompt is built for any pipeline
- **THEN** it instructs citing only sources supporting each statement and does not instruct citing all excerpts that mention a fact

#### Scenario: Cited flags exact for single and grouped markers
- **GIVEN** 5 packed hits and final answer text citing [2] and [4, 5] plus an out-of-range marker [99]
- **WHEN** consulted source records are generated
- **THEN** cited flags are true for indices 2, 4 and 5 only and false for indices 1 and 3, with no citation record created for 99

### Requirement: Graph provenance budget and labels
Graph-provenance supplement hits added to packed context SHALL carry resolved document title and original filename metadata and SHALL be added only into unused slots of the pipeline passage limit rather than inflating context beyond that limit. Excerpt formatting keeps its per-hit character cap and graph triple citation references point only to included passages.

#### Scenario: Full packed list not inflated by graph hits
- **GIVEN** a pipeline passage limit of 10 with 10 packed hits and 3 graph triples from documents outside those hits
- **WHEN** graph provenance supplementation runs
- **THEN** packed hit count remains 10, no 11th or later hit is appended, and graph lines without a packed passage index render without a dangling citation number

#### Scenario: Supplement hits within free slots carry titles
- **GIVEN** a passage limit of 10 with 8 packed hits and graph triples from 3 other documents with known titles and filenames
- **WHEN** graph provenance hits are appended and context formatted
- **THEN** at most 2 supplement hits are added up to limit 10 and each carries non-empty document title and original filename in context source headers

### Requirement: User notes labeled as user context in prompts
User-authored document notes retrieved into answer context SHALL be explicitly labeled as user notes associated with their parent document, showing parent title or filename and stating they are not verbatim document text. They SHALL never be formatted under a plain document excerpt header indistinguishable from OCR text, and parent document citation mapping is preserved.

#### Scenario: User note formatted with authorship label
- **GIVEN** a retrieved indexed user note on document report.pdf with note body text
- **WHEN** the prompt context block is formatted
- **THEN** that entry header or notes block identifies it as a user-authored note on report.pdf and explicitly states it is not verbatim document text

#### Scenario: Mixed document and note sources distinct
- **GIVEN** packed context containing 2 OCR document excerpts and 1 user note on one of those documents
- **WHEN** context and citation mapping are built
- **THEN** OCR excerpts keep document excerpt labels while the note is labeled user-authored with its parent document reference, and any citation marker for the note resolves to the parent document identifier
