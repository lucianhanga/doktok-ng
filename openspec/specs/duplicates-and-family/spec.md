# Duplicates and Family Specification

## Purpose

Defines the Duplicates inbox and Family hints review workflows, including manual and automatic entity resolution, scheduling, audit reporting, shared-surname hint rules, focus people filtering and family triage decisions.

## Requirements

### Requirement: Advanced Duplicates inbox layout without Merge basket

In Advanced mode on laptop screens, Duplicates inbox SHALL show Proposed duplicate groups and Other candidate pairs sections with person-node and group count chips. On phone-width screens (640 px or narrower) it SHALL use an open borderless layout with underline text tabs "Groups (N)" and "Pairs (N)" and one group or pair card at a time with a bottom action bar. Neither layout SHALL include a Merge basket panel, Send to basket button or Basket tab.

#### Scenario: Phone switches between group and pair cards

- **GIVEN** an Advanced phone viewport with remaining groups and review pairs
- **WHEN** the user taps Pairs and then Groups
- **THEN** one current pair or group card is shown at a time with its bottom action bar and no Basket tab

#### Scenario: Merge basket is absent

- **GIVEN** Duplicates inbox on laptop or phone in Advanced mode
- **WHEN** the review controls render
- **THEN** no Merge basket region, Basket tab or Send to basket control is present

### Requirement: Simple-mode read-only review statistics

In Simple mode, Duplicates inbox SHALL show read-only statistics for groups, variants, person nodes, variants outside survivor, group documents, other candidate pairs and family hints, and Family hints SHALL show undecided pair, surname-group and people counts. Neither SHALL offer merge or triage controls; both SHALL offer a button to switch to Advanced mode.

#### Scenario: Simple Duplicates has no merge controls

- **GIVEN** Simple mode with computed duplicate groups
- **WHEN** Duplicates inbox renders
- **THEN** statistical counts show without Unite, Approve or Reject buttons and Switch to Advanced mode is offered

#### Scenario: Simple Family statistics reflect undecided hints

- **GIVEN** Simple mode with surname groups having undecided and hidden pairs
- **WHEN** Family hints renders
- **THEN** only undecided non-hidden pair counts are summarized, triage buttons are omitted and focus-filter note shows when a focus list exists

### Requirement: Duplicate group review, sorting and batch uniting

Each group SHALL offer survivor radios (Suggested survivor badge and document counts), Unite this group dialog and batch tick boxes with Select all. Order by SHALL provide server default, variant count, group/survivor document counts and name A–Z/Z–A sorts persisted locally. Batch Unite SHALL confirm groups merge only into their own survivors, show per-group progress and give one combined 5-second Undo toast plus a succeeded/failed summary.

#### Scenario: Changing survivor then uniting a group

- **GIVEN** a proposed group with three variants and document counts
- **WHEN** the user picks a non-suggested survivor and confirms the group Unite dialog
- **THEN** the chosen survivor receives the other variants and old names stay searchable as aliases

#### Scenario: Persisted group sort order

- **GIVEN** a chosen Order by option such as Documents on survivor (most first)
- **WHEN** the user reloads Duplicates inbox later in the same browser
- **THEN** the saved sort order is restored from local storage and applied without changing server group membership

#### Scenario: Batch groups merge independently with partial failure

- **GIVEN** three ticked groups where one group fails during batch uniting
- **WHEN** batch uniting finishes after confirmation
- **THEN** successful groups merged only into their own chosen survivors, per-group progress was shown and an error summary reports succeeded and failed counts

#### Scenario: Combined undo after batch unite

- **GIVEN** multiple groups united in one batch operation
- **WHEN** the user clicks Undo on the result toast within 5 seconds
- **THEN** all aliases folded by that batch are split back out

### Requirement: Candidate pair decisions and persistent rejection

Candidate pairs SHALL show method chip and two-decimal score, start checked, and support per-pair or bulk Approve, Reject and Approve & name; phone pairs add Swap, Skip and Reject. Bulk calls accept 1–100 items and return approved, rejected and skipped counts. Rejections SHALL persist direction-independently across rebuilds with no Undo. Approved merges offer 5-second Undo. Optional LLM check (default off) refreshes review via bounded model adjudication.

#### Scenario: Rejected pair never reappears after rebuild

- **GIVEN** a candidate pair rejected individually or in bulk
- **WHEN** a later dry-run or graph rebuild occurs
- **THEN** that pair is excluded in either name direction and no Undo offer appears

#### Scenario: Bulk approval reports skips and allows undo

- **GIVEN** checked candidate pairs where one merge is already resolved and skipped
- **WHEN** Approve selected runs
- **THEN** the result reports approved/rejected/skipped counts and Undo within 5 seconds splits the approved merges

#### Scenario: Phone pair Swap reverses survivor direction

- **GIVEN** a current pair card on phone with default merge direction
- **WHEN** the user taps Swap and then Approve
- **THEN** the fold direction is reversed on screen and uniting uses the swapped survivor

#### Scenario: Optional LLM check enriches review only on request

- **GIVEN** the LLM check checkbox initially off
- **WHEN** the user enables it
- **THEN** review pairs refresh using bounded model adjudication (default at most 200 model calls) and rejected pairs stay excluded

### Requirement: Atomic multi-node Unite and lineage undo

Unite SHALL fold 2–50 distinct canonical roots of one entity type in one transaction per group, returning 400 for mixed types, fewer than 2 roots or over 50 nodes. Non-blank custom names (≤200 chars) become locked manual labels; otherwise the cleanest label applies. Dialogs SHALL require an acknowledgement checkbox, block mixed types and treat mismatch warnings as non-blocking. Merges SHALL store lineage, keep old names searchable as aliases and support lineage-exact split.

#### Scenario: Same-entity selection rejected as nothing to unite

- **GIVEN** selected identifiers resolving to one surviving canonical root
- **WHEN** Unite is submitted
- **THEN** the server returns 400 stating nothing can be united

#### Scenario: More than 50 nodes rejected

- **GIVEN** 51 distinct canonical roots of one type
- **WHEN** Unite is submitted
- **THEN** the server returns 400 because at most 50 nodes can be united at once

#### Scenario: Soft name warning does not block steward

- **GIVEN** person names with conflicting given names flagged by the matcher
- **WHEN** the user ticks the acknowledgement checkbox and confirms Unite
- **THEN** the warning is shown or returned without blocking the merge

#### Scenario: Lineage Undo restores previous name and aliases

- **GIVEN** a completed Unite that set a custom name and folded two aliases
- **WHEN** Undo runs from the 5-second toast
- **THEN** aliases split with prior mentions and edges restored and the survivor's prior display name returns

### Requirement: High-confidence automatic person-unite rule

Auto-uniting SHALL select only groups with total document support >3 (at least 4 documents) and survivor share >70%, using only safe methods: exact clean token set, unambiguous proper subset without ≤2-character tokens, or eligible surname/digit-confusable OCR typo. Each alias SHALL be re-verified directly against the survivor with no rejected pair among members, processing at most 100 groups sorted by share then total documents.

#### Scenario: Three-document group is never auto-united

- **GIVEN** a group with 3 total documents and 100% on the suggested survivor
- **WHEN** automatic uniting runs
- **THEN** the group is left for manual review because group documents are not above 3

#### Scenario: Survivor share of exactly 70 percent is not enough

- **GIVEN** a group with 10 documents where the suggested survivor holds exactly 7 documents (70%)
- **WHEN** eligibility is evaluated
- **THEN** the group is not auto-united because survivor share must be strictly above 70%

#### Scenario: Ambiguous subset or short initial token stays in review

- **GIVEN** a subset match containing a one- or two-letter token, or a subset person compatible with multiple unrelated larger names
- **WHEN** Tier-A planning runs
- **THEN** that pair is placed in review rather than auto-united

#### Scenario: Rejected member pair blocks automatic fold

- **GIVEN** a size-qualifying group with a rejected pair between a candidate alias and the survivor or another member
- **WHEN** the pass re-verifies members
- **THEN** that alias or group is excluded rather than bypassing the rejection

### Requirement: Scheduled automatic resolution and organization folding

Automatic merging SHALL default on in the backend for configured tenants: first pass within 10 s of startup, then every 60 s by default (configurable), widening to 180 s after a pass over 30 s and retrying 15 s after a busy skip. A non-blocking lock prevents overlapping runs. After each person pass, organizations sharing a folded alphanumeric key of ≥6 non-numeric characters SHALL fold reversibly into the cleanest label without failing person results on error.

#### Scenario: First scheduled pass starts promptly

- **GIVEN** backend startup with automatic merging enabled and an initial next-run time of now plus 10 s (capped at base interval)
- **WHEN** the scheduler loop runs
- **THEN** a pass starts within 10 seconds without waiting for the full 60-second base interval

#### Scenario: Slow pass widens next interval

- **GIVEN** a scheduled pass completing after 35 seconds
- **WHEN** next run timing is computed
- **THEN** the next run is 180 seconds after completion and reported interval is 180 seconds

#### Scenario: Busy skip retries soon

- **GIVEN** a competing resolution pass holding the lock when the scheduler fires
- **WHEN** the scheduled pass aborts as busy
- **THEN** it is marked not running without error and scheduled to retry 15 seconds later

#### Scenario: Organization fold rules and error isolation

- **GIVEN** two organizations identical after case/diacritic/space/punctuation folding with an alphanumeric key of at least 6 characters and non-digit text, plus an organization-fold failure
- **WHEN** post-pass organization folding runs
- **THEN** qualifying duplicates fold into the cleanest label with merge lineage (short or numeric keys excluded) and any organization-fold error is logged without failing the person pass

### Requirement: Auto-merge audit trail and failure isolation

Each auto-united person group SHALL write one Activity audit record with survivor, alias ids and labels, document support, share, thresholds, trigger and actor, marked reversible via split. Passes merging zero person groups SHALL write no person-auto-merge audit records. Auto-merges SHALL keep alias mappings and lineage. One failing group SHALL be logged and skipped without stopping other groups.

#### Scenario: Automatic merge recorded in Activity

- **GIVEN** a pass folding 2 variants into a survivor group
- **WHEN** the user inspects Activity
- **THEN** one automatic-merge audit event exists for that group with names, share, thresholds and trigger details

#### Scenario: Zero-merge person pass writes no person auto-merge audit

- **GIVEN** an automatic person pass where no group qualifies or none fold
- **WHEN** the pass finishes
- **THEN** zero automatic person-unite audit entries are added

#### Scenario: Single failing group does not abort batch

- **GIVEN** 5 qualifying groups where group 2 raises an internal merge error
- **WHEN** the pass executes
- **THEN** remaining groups continue and group 2 is logged and counted as failed

### Requirement: Duplicates auto-unite on load and silent refresh

Opening Duplicates or clicking Refresh dry-run SHALL auto-unite qualifying groups and show remaining groups and pairs, with a banner of group and variant counts when any merged. If auto-uniting fails or is busy, a read-only dry-run SHALL load groups instead. In Advanced mode, a changed last scheduled finish timestamp observed by the shared poller SHALL trigger a silent read-only preview refresh without merging again.

#### Scenario: Auto-merge busy falls back cleanly

- **GIVEN** the auto-merge request fails because a resolution run is busy
- **WHEN** Duplicates inbox loads
- **THEN** remaining groups load via read-only preview and the busy auto-merge failure is not shown as a page error

#### Scenario: Auto-united banner appears only after merges

- **GIVEN** a load-time auto-unite that folds groups versus one that folds none
- **WHEN** the report renders
- **THEN** the banner reports group and folded-variant counts and recorded-in-Activity note after folds, and is omitted after zero folds

#### Scenario: Scheduled finish triggers read-only group refresh

- **GIVEN** Advanced Duplicates open and a background scheduled pass finishes
- **WHEN** a status poll observes a changed last scheduled finish timestamp
- **THEN** groups reload via read-only preview keeping survivor picks and checked state where ids still exist and no second auto-merge is sent

### Requirement: Shared-surname family hint generation

Family hints SHALL group canonical people sharing a parsed surname of at least 2 letters with at least 2 people case-insensitively, shown as weak "? Hint" suggestions that never trigger merges. A pair SHALL be hidden only by a manual family edge (not model or co-occurrence edges) or dismissal, and groups with no reviewable pairs SHALL be omitted. Cards SHALL show at most 4 pairs initially with a Show all N pairs toggle.

#### Scenario: Shared surname is only a hint

- **GIVEN** two canonical people sharing a surname and an automatic edge between them
- **WHEN** family suggestions are computed
- **THEN** both appear as a possible-family hint and no merge is triggered

#### Scenario: Non-manual related edge does not hide hint

- **GIVEN** a surname pair connected by an edge lacking manual family provenance
- **WHEN** shared-surname groups are built
- **THEN** the pair remains reviewable

#### Scenario: Fully resolved surname group omitted and collapsed

- **GIVEN** one surname group with all pairs resolved and another with 7 undecided pairs
- **WHEN** hints are returned and rendered collapsed
- **THEN** the fully resolved group is omitted and the other shows 4 pairs with Show all 7 pairs

### Requirement: Tenant-scoped family focus people list

Focus people SHALL be stored per tenant (shared across tenant callers) and edited only by editor-or-higher roles. Entries SHALL be a linked person node or a trimmed free-text label of 1–120 characters, listed alphabetically as removable chips. Adding or removing SHALL audit, refetch hints and clear local optimistic pair state. Blank or non-person targets SHALL return 400, unknown ids 404, and duplicate labels or linked targets update an existing entry.

#### Scenario: Add free-text focus and reset local hides

- **GIVEN** locally dismissed or confirmed pair rows in the open panel and an editor adding a free-text focus name
- **WHEN** the add request succeeds
- **THEN** the chip appears, hints refetch under the new filter and local optimistic hide/confirm sets are cleared

#### Scenario: Validation errors on invalid focus targets

- **GIVEN** an editor adding whitespace-only text, a non-person entity link or a non-existent entity id
- **WHEN** the focus creation request is made
- **THEN** the server returns 400 for blank or non-person input and 404 for unknown entity

#### Scenario: Removing unknown focus id returns not found

- **GIVEN** a focus id that does not exist in the caller's tenant
- **WHEN** an editor deletes it
- **THEN** the server returns 404 and nothing is removed

#### Scenario: Picking a graph person suggestion links identity

- **GIVEN** typing in the focus input shows person suggestions from the graph (searched after 200 ms idle, up to 6 offered before filtering)
- **WHEN** the user clicks a suggested person
- **THEN** the entry stores both label and person id and shows the linked-person tooltip on its chip

### Requirement: Focus-list matching and filtering

An empty focus list SHALL return all undecided hints; a non-empty list SHALL return only undecided pairs touching a focus person, omit empty groups and keep stored dismissals. Text entries SHALL fold case, diacritics and ß and strip titles, matching token subsets (reverse subset needs ≥2 candidate tokens), focus initials or edit distance ≤1 for 6-letter and ≤2 for ≥7-letter tokens. Linked entries SHALL match only their linked or resolved person id.

#### Scenario: Partial name and initial match focus filter

- **GIVEN** a focus entry with partial tokens or a one-letter focus initial such as "K Aigner"
- **WHEN** surname groups are filtered by that list
- **THEN** pairs touching a person matching all focus tokens (including focus initial prefix match) are kept and non-touching groups are dropped

#### Scenario: Fuzzy spelling tolerance bounded by token length

- **GIVEN** a 6-letter focus token differing by 1 edit from a candidate and a 5-letter token differing by 1 edit
- **WHEN** matching runs
- **THEN** the 6-letter variant can match by edit distance while the 5-letter token requires exact or initial/subset rules

#### Scenario: Full focus name does not match candidate initial

- **GIVEN** focus entry "Magdalena Aigner" and candidate "M Aigner"
- **WHEN** name matching runs
- **THEN** full token Magdalena does not expand to candidate initial M

#### Scenario: Linked focus entry survives merge without label drift

- **GIVEN** a focus entry linked to person A whose node was folded into survivor S, and another node B with a similar label
- **WHEN** hints are filtered for that focus list
- **THEN** S matches via linked identity and unrelated B never matches by fuzzy label

#### Scenario: Obsolete non-matching hints excluded when list changes

- **GIVEN** a focus list changed from anchor X to anchor Y
- **WHEN** refreshed suggestions arrive and local state resets
- **THEN** hints unrelated to Y are absent from both the rendered list and Simple counts while stored dismissals remain persisted

### Requirement: Family triage decisions and Same-person Undo

Each undecided pair SHALL offer three actions: Not family hides immediately and stores an order-independent dismissal with no edge and no Undo; Family creates or reuses one symmetric manual-family relation edge with provenance and audit, shows "Related — confirmed" and a View in graph link seeded to the person; Same person opens Unite and merges nodes with no relation edge, refreshing hints and offering 5-second Undo that splits aliases and restores the prior name.

#### Scenario: Not family persists dismissal without edge

- **GIVEN** an undecided pair A and B
- **WHEN** the user clicks Not family
- **THEN** the row hides immediately, the dismissal is stored under the sorted id pair, no family edge is created and reload still hides it

#### Scenario: Family confirms idempotent symmetric link

- **GIVEN** a pair A and B not yet linked as family
- **WHEN** the user clicks Family
- **THEN** one manual-family relation edge with provenance and audit is stored, the row shows Related — confirmed with View in graph and reloads keep the pair hidden as resolved

#### Scenario: Family rejects self or non-person endpoints

- **GIVEN** a confirm request for identical endpoints, unknown entities or non-person entities
- **WHEN** the confirm request is sent
- **THEN** the server returns 400 for self-relation or non-person types and 404 for unknown entities

#### Scenario: Same person merges and Undo restores

- **GIVEN** two people sharing a surname who are the same individual
- **WHEN** the user clicks Same person, completes Unite and then clicks Undo within 5 seconds
- **THEN** the two nodes first merge into one canonical node and Undo splits them back, restores prior survivor name and refreshes hints

### Requirement: Family hint Rescan and post-merge refresh

Family hints in Advanced mode SHALL provide a "Rescan family hints" button disabled while loading or rescanning that refetches server-filtered suggestions, clears local optimistic hidden, confirmed and error state, and reports remaining undecided pair count. Completing or undoing a Same-person merge SHALL also refresh groups automatically, keeping optimistic removal if refresh fails so manual Rescan can retry.

#### Scenario: Rescan after merges elsewhere

- **GIVEN** merges elsewhere collapsed people in open surname hints and rows carry optimistic local state
- **WHEN** the user clicks Rescan family hints
- **THEN** fresh canonical groups replace local state and a status message reports Rescanned from current graph with remaining pair count

#### Scenario: Same-person completion auto-refreshes with fallback

- **GIVEN** a Same-person unite completed and automatic refresh then fails
- **WHEN** the panel updates
- **THEN** merged-away members remain optimistically removed and manual Rescan can retry

#### Scenario: Rescan failure surfaces message

- **GIVEN** the suggestions request fails during manual Rescan
- **WHEN** the request rejects
- **THEN** the status note reports the failure and the Rescan button becomes enabled again
