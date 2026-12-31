# Conversational Search Specification

## Purpose

Defines LLM-assisted Boolean document search: building and refining a visual query tree from spoken or typed German, English, or Romanian phrases, editing and undoing tree nodes locally, validating and executing safe database queries over active documents, and recording per-user search history.

## Requirements

### Requirement: Entry points, permissions, and active document scope
Conversational search SHALL be reachable at the search view URL hash, the Overview search tile, and saved-search re-run from history or quick search, and its query and refine endpoints SHALL be callable by any authenticated tenant member including viewers. Results SHALL include only active documents of the caller's tenant, and opening a result SHALL show the document detail view while keeping the search state mounted.

#### Scenario: Viewer can run searches and refinements
- **GIVEN** an authenticated user with viewer role
- **WHEN** they run a query or request an LLM refinement through the search query endpoints
- **THEN** the requests are accepted without requiring editor role and only read active documents

#### Scenario: Non-active and cross-tenant documents excluded
- **GIVEN** matching documents that are archived or otherwise not in active status, or belong to another tenant
- **WHEN** any Boolean query runs
- **THEN** those documents never appear in items or contribute to the total match count

#### Scenario: Search route and overview tile
- **WHEN** the user opens the app hash #/search or activates the Search tile on Overview
- **THEN** the conversational search view is displayed, with its starter state when no saved query is supplied

#### Scenario: Result click preserves query tree
- **GIVEN** search results and a built query tree are on screen
- **WHEN** the user clicks a result row and later closes the document detail view
- **THEN** the document detail view opens for that document and closing it reveals the unchanged query tree and results because the panel stayed mounted

### Requirement: Boolean query tree structure and allowed operators
A query SHALL consist of nested group nodes with an AND or OR combinator, an optional group-level negation flag, and children, plus rule nodes with a field, operator, and value (and second value for date ranges). Allowed fields SHALL be any text, title, summary, entity, tag, document date, and ingestion date, each restricted to its documented operator set.

#### Scenario: Allowed field and operator combinations
- **WHEN** a query contains text-field operators contains, not_contains, or regex on title, summary, any, or entity; tag operators has, contains, or not_contains on tag; or between, on, before, after on either date field
- **THEN** the query is accepted structurally (subject to value and bound checks)

#### Scenario: Disallowed operator or unknown field rejected
- **WHEN** a caller submits regex on a tag or date field, has on a text field, or an unknown field name
- **THEN** query execution returns HTTP 400 and refinement of a supplied current query returns HTTP 400

#### Scenario: Non-group root wrapped in group
- **GIVEN** a valid rule node submitted as the root of the query tree
- **WHEN** the query is normalized
- **THEN** it is wrapped inside a root AND group with a normalized unique node ID and every node has a unique ID

### Requirement: Tree size, regex, and value bounds
Validated queries SHALL allow at most nesting depth 5, 60 total nodes, 10 regex rules, regex patterns up to 160 characters on text fields only, rule values up to 200 characters, and second values up to 20 characters. Date strings SHALL be real calendar dates in YYYY-MM-DD format. Field, operator, size, and date-format checks SHALL run before blank rules are pruned, and structural bounds SHALL be checked on the pruned tree.

#### Scenario: Blank rule pruning
- **WHEN** a group contains a text rule with an empty value and a between-date rule with both bounds blank alongside active rules
- **THEN** normalization removes the blank rules, returns only active rules with trimmed values (untrimmed regex patterns preserved), and formats an empty result as a match-all star formula

#### Scenario: Bounds violations rejected
- **WHEN** a query exceeds depth 5, 60 nodes, 10 regex rules, a 160-character regex, a 200-character value, or carries an impossible date like 2026-02-30
- **THEN** validation raises a descriptive error and the query endpoint responds with HTTP 400

#### Scenario: Invalid regular expression rejected before search
- **WHEN** a query contains a regex pattern that fails regular-expression compilation in the database
- **THEN** the query endpoint returns HTTP 400 with an invalid regular expression detail and does not return partial items

### Requirement: Text, entity, tag, and date matching semantics
Text contains and not_contains SHALL match diacritic-folded case-insensitive substrings with wildcard characters escaped. Entity rules SHALL match indexed document entity values, tag has SHALL match exact normalized tag names, and any-field contains SHALL also search body text via prefix terms of up to 8 tokens. Date bounds SHALL follow strict calendar-day before/after and inclusive between semantics.

#### Scenario: Case and diacritic insensitive substring
- **GIVEN** a document title containing German umlauts or Romanian diacritics
- **WHEN** a title contains rule uses an unaccented folded spelling or different case
- **THEN** the folded substring match finds the document and literal percent or underscore characters in the value match literally

#### Scenario: Any-field searches multiple lanes
- **WHEN** an any-field contains rule is evaluated
- **THEN** a document matches when its title, summary, or an indexed entity contains the value or its chunk body matches the folded prefix-term text query of at most 8 alphanumeric tokens

#### Scenario: Tag exact versus substring
- **WHEN** a tag has rule and a tag contains rule run with overlapping tag names
- **THEN** has matches only the exact normalized tag name while contains matches folded tag-name substrings and not_contains excludes documents having a matching tag substring

#### Scenario: Date inclusivity and open bounds
- **GIVEN** documents with known dates and one document with no document date
- **WHEN** a before or after date rule runs
- **THEN** before matches strictly earlier dates and after strictly later calendar dates, between includes its non-blank bounds (a blank bound leaves that side open), and a blank document date never satisfies a positive date rule

#### Scenario: Ingestion date day boundaries and fallback timestamp
- **GIVEN** a document whose ingestion timestamp is in the afternoon of a day or missing so its creation timestamp is used
- **WHEN** an ingestion-date on, before, or after rule runs
- **THEN** matching uses the ingestion timestamp (falling back to creation time) with on covering the whole calendar day, before strictly prior to that day start, and after from the next day start

### Requirement: Query execution limits, ordering, and timeout
Query execution SHALL compile values as bound parameters (never string-concatenated into SQL), apply a 5-second statement timeout, clamp page limit to 1–100 (default 30) and offset to 0–10,000, and order results by document date descending with undated documents last then creation date descending. Responses SHALL include total match count, elapsed milliseconds, and per-item tags, entities, and positive match-field badges.

#### Scenario: Timeout returns friendly 400
- **WHEN** a search query exceeds the 5-second statement timeout
- **THEN** the endpoint returns HTTP 400 explaining the query timed out and suggesting simpler conditions

#### Scenario: Stable ordering and total count
- **GIVEN** 75 matching active documents and a request with default limit and offset
- **WHEN** results return
- **THEN** at most 30 items are returned ordered by document date (descending, nulls last) then creation date descending, total reports 75, and offset requests beyond position 10,000 are clamped

#### Scenario: Match badges only from positive branches
- **GIVEN** results matching both positive rules and NOT or not_contains branches
- **WHEN** matched-field badges are computed for each item
- **THEN** badges among title, summary, entity, tag, and date reflect only positive non-negated rule matches, with up to 25 entities and name-sorted tags attached to each row

### Requirement: LLM query refinement contract
The refine endpoint SHALL accept a non-blank utterance of 1–500 characters, optional current query (defaulting to an empty group), an optional en/de/ro language hint, and recent history (last 4 non-blank utterances up to 300 characters each, context-only). It SHALL ask the tenant's understand model to apply only the requested delta preserving existing nodes and IDs, returning a validated tree and summary up to 100 characters.

#### Scenario: Incremental exclusions preserve prior filters
- **GIVEN** a current tree requiring title contains Lucian
- **WHEN** the user refines with "but does not contain daniel or viviana" in English
- **THEN** the model is instructed to add a negated group for daniel or viviana while keeping the Lucian rule and existing node IDs, and the server returns the normalized result with no_change false when changed

#### Scenario: Field inheritance and language mapping
- **WHEN** a follow-up without a field name immediately continues a text exclusion such as title contains Lucian, or names fields in German or Romanian
- **THEN** the prompt instructs the model to inherit the nearest text field for the short follow-up and map German and Romanian field/operator words to the allowed schema fields

#### Scenario: Filler acknowledgements cause no change
- **GIVEN** the model returns a valid AST identical to the current tree or claims no_change true (as instructed for acknowledgements like ok, ja, or mhm)
- **WHEN** the refine endpoint processes the reply
- **THEN** it returns the unchanged normalized current tree with no_change=true and a summary (defaulting to "No change — nothing to add")

#### Scenario: Utterance length limits enforced
- **WHEN** refine is called with a whitespace-only utterance or text longer than 500 characters
- **THEN** the server returns HTTP 400 without calling the model

### Requirement: Fail-safe refinement fallback and UI reversion
Any model exception, timeout, non-JSON reply, missing tree object, or tree failing validation in refinement SHALL return HTTP 200 with the unchanged normalized current tree, no_change=true, and the summary "Couldn't apply refinement — kept previous query". In the UI, if a newly LLM-applied tree fails execution with HTTP 400 (for example an invalid regex), the previous tree SHALL be restored and results left unchanged.

#### Scenario: Model failure never corrupts current query
- **GIVEN** the caller has a valid current tree with filters
- **WHEN** the model times out, replies with prose instead of JSON, or returns an AST exceeding bounds
- **THEN** the endpoint responds 200 with the exact unchanged tree and fallback summary and never returns a 500 for model errors

#### Scenario: Invalid LLM regex reverts UI tree
- **GIVEN** the model returned a structurally valid tree containing a regex pattern that execution rejects with HTTP 400
- **WHEN** the UI applies that refined tree and the query call fails
- **THEN** the UI restores the previous tree, sets status badge Reverted with text "Previous query kept", shows a notice naming the invalid-regex error, and keeps the prior result list

#### Scenario: HTTP failure of refine endpoint handled in UI
- **WHEN** the refine request itself returns an error status (such as an overlong utterance rejected with 400) or network failure
- **THEN** the UI stops refining, keeps the current tree and results unchanged, and shows a Refine failed status with the error message

### Requirement: UI voice and text refinement composer
The search view SHALL place the refinement composer above the query tree with a text box (Enter or arrow button applies via LLM) and a microphone button with language badge and a dropdown offering English, German, and Romanian flags. Spoken phrases SHALL auto-apply after a 1.2-second pause without recognized-text change or when mic stop is clicked, and recognition in the search composer SHALL NOT auto-restart after browser end events.

#### Scenario: Flag dropdown starts voice immediately
- **WHEN** the user opens the voice language dropdown and picks one of the three flags
- **THEN** that language is saved as the shared voice language preference and dictation starts immediately in that language, with recognition set to stop rather than auto-restart on browser session end

#### Scenario: One-point-two-second pause applies utterance
- **GIVEN** dictation is listening and recognized text is non-empty
- **WHEN** recognized text remains unchanged for 1.2 seconds (or the user clicks the mic to stop)
- **THEN** the final transcript is sent to LLM refinement with that voice language hint and a thin burndown bar indicates countdown while listening

#### Scenario: Typing during dictation switches to manual text
- **WHEN** the user types into the composer input while listening
- **THEN** voice capture is aborted without submitting, the typed text replaces the live transcript, and pressing Enter submits the typed text for refinement

#### Scenario: Unsupported browser and empty speech feedback
- **WHEN** speech recognition is unavailable in the browser, or dictation ends with an empty transcript and no error
- **THEN** unsupported browsers show a notice advising Chrome over HTTPS/localhost or typing, and empty transcripts show a Nothing heard status without calling the model

### Requirement: Local chip and group editing without LLM
Users SHALL be able to click a rule value to edit it inline (date rules show date inputs, with both bounds saved for between rules), toggle any group's AND/OR combinator via its badge or connectors, toggle group negation via the NOT badge, and remove a rule or group via its × button. All local edits SHALL re-run the search immediately without an LLM call and without recording new search history.

#### Scenario: Inline value edit commits and cancels
- **GIVEN** a rule chip in the query tree
- **WHEN** the user clicks its value, types a new value, and presses Enter or blurs out (versus pressing Escape)
- **THEN** Enter or blur saves the changed value (both bounds for between) and refetches immediately with a Local edit status, while Escape closes editing without changing the tree or refetching

#### Scenario: Connector and NOT toggles
- **WHEN** the user clicks an AND/OR connector between child nodes, the group's combinator badge, or the NOT badge
- **THEN** the combinator or group negation toggles in place, the formula bar updates immediately, and results refetch with 0 model calls

#### Scenario: Local edit cancels pending LLM work and stale responses
- **GIVEN** an LLM refinement request or query request is in flight
- **WHEN** the user makes a local edit, removes a node, or resets
- **THEN** in-flight controllers are aborted and sequence guards discard late responses so stale results cannot overwrite the local state

#### Scenario: Local edit rejection shows notice without reverting
- **WHEN** a manually edited value creates an invalid query rejected with HTTP 400
- **THEN** the error notice is displayed and the manually edited tree remains visible for further correction (unlike automatic reversion of LLM-applied trees)

### Requirement: Removal undo, AI undo, glow, and reset
Removing a condition or group SHALL open a 5-second toast with Undo that re-inserts the removed node at its original position and refetches locally. An Undo last AI change button SHALL restore prior trees from a stack of up to 10 AI states without model calls. Newly changed LLM nodes SHALL glow for 1.5 seconds, and Reset SHALL clear query, results, undo stacks, and voice state back to the starter view without running a query.

#### Scenario: Remove with Undo restores position
- **GIVEN** a group containing three rules
- **WHEN** the user removes the middle rule and clicks Undo on the 5-second toast
- **THEN** the rule is removed immediately with refetch, and Undo re-inserts that exact rule at its former index and refetches again with 0 model calls

#### Scenario: Root group removal clears all conditions
- **WHEN** the user clicks the remove button on the root group
- **THEN** the tree is replaced with an empty root group and all conditions are cleared with an Undo option

#### Scenario: AI undo stack bounded to ten steps
- **GIVEN** more than 10 successful LLM-applied refinements have changed the tree
- **WHEN** the user repeatedly clicks Undo last AI change
- **THEN** at most 10 prior trees are restored one step at a time (each locally refetched and not recorded to history), and the button is disabled once the stack is empty

#### Scenario: Reset returns to starter state
- **WHEN** the user clicks Reset while results or a refinement are active
- **THEN** pending refine/query requests and dictation are aborted, the tree becomes an empty root group, results and totals clear, AI undo and utterance context stacks clear, and the starter preset view is shown

### Requirement: Starter presets, formula bar, and recent searches
Before the first run with an empty rule set, the view SHALL show starter preset cards (two in Simple mode and three in Advanced including the entity-regex preset) and up to 6 recent search chips loaded best-effort from the caller's history. A formula bar SHALL always display the live Boolean formula (or star when no active conditions), and Advanced mode SHALL additionally show a collapsible raw JSON tree panel.

#### Scenario: Preset runs locally and records history
- **WHEN** the user clicks a starter preset card
- **THEN** its predefined tree replaces the current tree, executes immediately with record=true and no model call, and displays Preset status

#### Scenario: Recent boolean-query chip restores exact AST
- **GIVEN** a recent history item carrying saved Boolean query filters
- **WHEN** the user clicks its chip (or re-runs it from History or Quick Search)
- **THEN** the exact saved tree is restored and executed without an LLM call and without recording a new history entry

#### Scenario: Legacy plain-text recent chip becomes text rule
- **WHEN** a clicked recent search item has no saved Boolean tree filters
- **THEN** its query text (truncated to 200 characters) becomes a single any-field contains rule and runs via local edit without recording

### Requirement: Search history recording and result presentation
Results SHALL record to the caller's search history only when record is true, Incognito is false, the caller has a personal history principal (user ID or token ID, never static operator tokens), and the normalized formula is non-empty and not match-all. Stored history SHALL keep the formula (up to 300 characters), the normalized tree, and result count, and history write failures SHALL never fail the search.

#### Scenario: LLM-applied runs recorded, local edits not recorded
- **GIVEN** a named user refining a query with LLM and then toggling a group locally
- **WHEN** each execution completes
- **THEN** the LLM-applied change is recorded (formula truncated to 300 characters with the saved tree for exact re-run), whereas the local toggle and subsequent Undo or Reset do not add history entries

#### Scenario: Incognito or operator-token requests skip recording
- **WHEN** a query request passes incognito=true or belongs to a caller without a user or token ID
- **THEN** no history row is recorded even if record=true, and search results still return normally

#### Scenario: Result rows and empty state adapt to mode
- **GIVEN** executed results in Simple versus Advanced mode
- **WHEN** the results section renders
- **THEN** it shows total matching count, fetch time in milliseconds, and the returned page of rows (title/filename, dates, tag chips, and highlighted positive text terms of at least 2 characters); Advanced rows also show summary and matched-field badges, and zero results show a hint plus a Remove last condition button when conditions exist
