# Knowledge Graph Specification

## Purpose

Defines how DokTok NG builds, cleans, displays and edits its tenant-scoped cross-document entity and relation graph, including the Knowledge Graph views, relationship filtering, entity identity tools and access rules.

## Requirements

### Requirement: Tenant-scoped canonical entity identity

The system SHALL maintain canonical graph nodes isolated per tenant, with node identity derived deterministically from tenant, entity type and normalized resolution key so equivalent surface forms share one canonical node. Mentions SHALL link to the canonical node they resolved to, and reads of an entity or its neighborhood SHALL follow merge chains to the surviving canonical node.

#### Scenario: Equivalent entity surfaces share one node

- **GIVEN** two documents mentioning the same organization with different casing or punctuation
- **WHEN** both documents are processed into the graph
- **THEN** one canonical node for that tenant and type represents the entity
- **AND** both documents are reachable from that node

#### Scenario: Tenant isolation on entity reads

- **GIVEN** an entity node belonging to another tenant
- **WHEN** a caller requests that entity or its neighborhood
- **THEN** the system responds that the entity was not found

#### Scenario: Merged alias resolves to survivor

- **GIVEN** a node folded as an alias into a surviving canonical node
- **WHEN** its neighborhood is requested using the old alias identifier
- **THEN** the response is seeded with the surviving canonical node as focus

### Requirement: Person name hygiene and name-part metadata

Person nodes SHALL strip honorifics and academic titles, expand simple inverted comma/slash order into natural order, and store name parts as metadata rather than separate fragment nodes. Joint two-person phrases SHALL NOT mint one person node, single-letter OCR surname fragments SHALL NOT be stored as family names, and surfaces dominated by non-Latin script noise SHALL be excluded from person nodes.

#### Scenario: Titles and inverted order collapse to one person

- **GIVEN** person surfaces "Frau Dr. Cotirlea, Viviana" and "Viviana Cotirlea" in the same tenant
- **WHEN** canonical person nodes are built
- **THEN** both resolve to one person node in natural name order with surname Cotirlea

#### Scenario: Joint two-person label is not minted

- **GIVEN** an extracted person surface joining two names with "und" or "&"
- **WHEN** graph nodes are derived from mentions
- **THEN** no combined joint-blob person node is created

#### Scenario: One-letter OCR surname is not stored

- **GIVEN** a person parse whose candidate surname contains fewer than 2 letters
- **WHEN** person metadata is written
- **THEN** no family name is stored from that fragment

### Requirement: Graph node allowlist and orphan cleanup

Graph nodes SHALL be minted only for allowed entity types and never for keyword, date, money or document/invoice/contract identifier mention types. Reprocessing a document SHALL re-link its canonical mention links and prune canonical nodes left with zero remaining mentions, while keeping already-merged alias nodes for alias resolution.

#### Scenario: Keyword and identifier mentions are excluded from nodes

- **GIVEN** a document with extracted keyword, date, money and invoice-number mentions
- **WHEN** the graph stage runs for that document
- **THEN** none of those mention types become canonical graph nodes

#### Scenario: Reprocessing prunes an orphaned canonical node

- **GIVEN** a canonical node whose only mention came from a document later re-extracted without it
- **WHEN** reprocessing finishes
- **THEN** the zero-mention canonical node is removed

### Requirement: Postal code and place splitting

A place mention of a leading 4- or 5-digit postal code, whitespace and a letter-initial place name of at least 2 characters SHALL split into a clean place node and a postal-code node. The system SHALL connect place to code with a deterministic HAS_POSTAL_CODE edge backed by the original surface text, never by model extraction.

#### Scenario: Fused German postcode and city split cleanly

- **GIVEN** a place mention "80287 München"
- **WHEN** named-entity mentions and graph relations are processed
- **THEN** separate München and 80287 nodes exist with a place-to-code postal relation between them

#### Scenario: Non-matching digit prefix is not split

- **GIVEN** a place mention with a 6-digit leading number or a digit-initial remainder
- **WHEN** place mentions are normalized
- **THEN** the mention is not split into a postal code and place pair

### Requirement: Validated, evidence-backed relation edges

Automated edges SHALL use allowed relation types and subject/object type pairs, non-empty evidence and document-grounded endpoints, with a deterministic id per directed triple and no self-loops. Model extraction SHALL NOT emit HAS_POSTAL_CODE or RELATED_TO. EMPLOYED_BY SHALL require explicit employment evidence without patient cues: customer evidence reclassifies to CUSTOMER_OF and unsupported evidence is dropped.

#### Scenario: Patient letterhead proximity is not employment

- **GIVEN** an EMPLOYED_BY claim whose evidence is medical practice letterhead context with no explicit employment statement
- **WHEN** relation claims are validated
- **THEN** the employment edge is not written

#### Scenario: Customer evidence reclassifies employment

- **GIVEN** an EMPLOYED_BY claim supported by explicit customer wording and no employment cue
- **WHEN** relation claims are validated
- **THEN** the relation is stored as CUSTOMER_OF instead of EMPLOYED_BY

#### Scenario: Model related-to and self-loops are rejected

- **GIVEN** model-extracted RELATED_TO claims or edges whose source and target resolve to the same node
- **WHEN** edges are added
- **THEN** neither type of edge is stored

#### Scenario: Type-pair mismatch is dropped

- **GIVEN** a model triple whose subject and object types are not an allowed pair for its predicate
- **WHEN** relation claims are validated
- **THEN** that triple is dropped and no edge is written for it

### Requirement: Display-name overrides and automatic labels

Renaming an entity SHALL change only its display label, preserving identity and edges, and manual names SHALL be protected from automatic label refreshes. Automatic person labels SHALL consider only labels matching the canonical clean token set, preferring natural word order and frequency. A blank rename SHALL clear the display override and fall back to the normalized value.

#### Scenario: Manual rename survives re-ingestion

- **GIVEN** a person node renamed manually to a chosen display name
- **WHEN** a new document mentioning that person is processed
- **THEN** the manually chosen display name remains unchanged

#### Scenario: OCR typo cannot win automatic label vote

- **GIVEN** a canonical person whose normalized name differs in clean tokens from a frequent OCR-misspelled mention
- **WHEN** automatic display labels are recomputed
- **THEN** the misspelled label is not selected over an eligible canonical-spelling label

#### Scenario: Blank rename clears label override

- **GIVEN** an entity with a manual display-name override
- **WHEN** a rename with blank text is submitted
- **THEN** the override is cleared and the normalized value is displayed again

### Requirement: Knowledge Graph routes and responsive layout

Graph view SHALL live at `#/graph`, Duplicates inbox at `#/graph/duplicates` and Family hints at `#/graph/family`, with legacy `#/insights/graph`, `#/insights/duplicates` and `#/insights/family` links redirected. Laptop SHALL show inline header tabs and three panes; phone SHALL omit inner tabs, show Back, Graph, Duplicates and Family in a bottom bar, and open Entities and Details as modal sheets.

#### Scenario: Direct deep link selects inner section

- **GIVEN** the app is opened directly at `#/graph/family`
- **WHEN** the Knowledge Graph section renders
- **THEN** Family hints is the active inner section

#### Scenario: Legacy Insights hash redirects

- **GIVEN** a user navigates to `#/insights/duplicates`
- **WHEN** legacy hash normalization runs
- **THEN** the URL hash becomes `#/graph/duplicates` and Duplicates inbox opens

#### Scenario: Phone bottom navigation switches sections

- **GIVEN** a phone-width viewport on Graph view
- **WHEN** the user taps Duplicates in the contextual bottom bar
- **THEN** navigation goes to `#/graph/duplicates` and Duplicates opens without a stacked inner tab strip

#### Scenario: Resizable entity column bounds and persistence

- **GIVEN** a laptop user resizing the left entity browser column
- **WHEN** the user drags the separator or uses keyboard arrows
- **THEN** width is clamped to 180–600 px and saved locally, defaulting to 240 px and resetting to 240 px on double-click

### Requirement: Connected-entity default and meaningful relation filters

The entity browser SHALL list connected entities by default with a persisted Show isolated toggle and name search debounced 250 ms. Default canvas relations SHALL be EMPLOYED_BY, INSURED_BY, BANKS_WITH, CONTRACTS_WITH, RESIDES_IN and REPRESENTED_BY; disabled edges are hidden while enabled-edge endpoints and focus, selected or root anchors stay visible. Type filters SHALL hide toggled types and incident edges, and Default SHALL reset relation choices.

#### Scenario: Isolated entities hidden until enabled

- **GIVEN** canonical entities with no graph relations
- **WHEN** the entity browser loads with default settings
- **THEN** isolated entities are omitted and enabling Show isolated includes them and persists locally

#### Scenario: Enabling extra relation shows its endpoints

- **GIVEN** loaded edges of a relation type disabled by the default filter
- **WHEN** the user enables that type in the Relations popover
- **THEN** edges of that type appear with their endpoints unless an endpoint type is hidden

#### Scenario: Reset restores default relation set

- **GIVEN** enabled relations changed from the default six
- **WHEN** the user clicks Default in the relation filter
- **THEN** exactly the six default relation types are enabled again

#### Scenario: Legend type toggle hides nodes and edges

- **GIVEN** a canvas with visible person and organization nodes and edges between them
- **WHEN** the user clicks the Organization legend item to hide organizations
- **THEN** organization nodes and their incident edges are hidden and a Show all reset appears

### Requirement: Canvas, Flow, path tracing and pop-out exploration

Canvas view SHALL cap exploration at 200 nodes by pruning lowest-degree then oldest non-root, non-focus nodes with a notice. Flow view SHALL show seed, relation lanes and connected cards with an optional second hop on by default, at most 80 target and 14 second-hop cards. Trace path SHALL find a shortest path between two distinct endpoints within 4 hops or report none. Fullscreen and `#/kg-window` pop-out SHALL be supported.

#### Scenario: Graph cap prunes non-anchor nodes

- **GIVEN** loaded canvas nodes exceeding 200 including user-added roots
- **WHEN** a neighborhood merge enforces the cap
- **THEN** 200 nodes remain, no root or new focus is evicted, and a showing-count notice appears

#### Scenario: Path within four hops is traced

- **GIVEN** two distinct loaded entities connected within 4 hops
- **WHEN** the user selects them as From and To and clicks Trace path
- **THEN** the ordered hop chain is displayed and matching cards and edges are highlighted

#### Scenario: No path within hop limit

- **GIVEN** two selected entities with no path within 4 hops
- **WHEN** Trace path completes
- **THEN** a message reports that no path was found within 4 hops

#### Scenario: Standalone window omits app-only chrome

- **GIVEN** a user clicks New window from the graph toolbar
- **WHEN** the standalone window opens at `#/kg-window`
- **THEN** it renders inside authentication with the current presentation mode, seed and full-height graph without the stats header or New window button

### Requirement: Entity details and mention-backed documents

Entity details SHALL show label, type, Connections with relation labels and evidence counts, and Documents resolved via canonical mentions including folded alias surfaces with exact total count and paging. Clicking a connection or document SHALL focus that entity or open that document. Same-type neighbors SHALL offer adding the neighbor to the merge selection.

#### Scenario: Folded alias documents appear on survivor

- **GIVEN** documents linked only to a node merged into a survivor
- **WHEN** the survivor's details panel loads Documents
- **THEN** those documents appear in the survivor's document list and total count

#### Scenario: Connection predicate summary and focus

- **GIVEN** a connection supported by two provenance occurrences of one relation
- **WHEN** details render
- **THEN** the connection shows the relation label and evidence multiplier and clicking it focuses the neighbor

#### Scenario: Load more pages entity documents

- **GIVEN** an entity whose document total exceeds the first loaded page
- **WHEN** the user clicks Load more
- **THEN** the next page of documents is appended and the exact total count remains available

### Requirement: Unmerge and Split into two identity tools

Details SHALL provide an Unmerge action with inline confirmation that reverses a prior merge of that alias via saved lineage, returning not found if the node is not a merged alias. In Advanced mode, Split into two SHALL split a fused node into Part A (source type, absorbing its documents and edges) and Part B (chosen type) linked by a chosen relation, requiring distinct non-blank parts.

#### Scenario: Unmerge restores a merged alias

- **GIVEN** a selected node previously merged into another canonical node
- **WHEN** the user confirms Undo the merge
- **THEN** the alias becomes canonical with prior mentions and edges restored and an audit entry written

#### Scenario: Unmerge rejects a non-alias node

- **GIVEN** a selected node that is not a merged alias
- **WHEN** Unmerge is confirmed
- **THEN** the operation fails with an entity-not-found error shown in the details panel

#### Scenario: Fused entity decomposed with provenance edge

- **GIVEN** distinct non-blank Part A and Part B values and a relation entered by an Advanced user
- **WHEN** Split into two is confirmed
- **THEN** Part A keeps source type and absorbs mentions/edges and links to Part B with original documents as provenance

#### Scenario: Part A type mismatch rejected

- **GIVEN** a decompose request whose Part A entity type differs from the fused node's type
- **WHEN** decomposition is submitted
- **THEN** the server returns 400 and no decomposition is applied

### Requirement: Browser multi-select Unite with undo

Users SHALL build a merge selection via browser checkboxes, Merge list toggle or same-type neighbor checkboxes. The bar SHALL warn on mixed types and enable Unite only for at least 2 same-type entities, opening the shared Unite dialog. On success, folded aliases SHALL leave the canvas, focus moves to the survivor, and a 5-second Undo toast splits folded aliases and restores the prior name.

#### Scenario: Mixed entity types disable Unite

- **GIVEN** a merge selection containing both a person and an organization
- **WHEN** the selection bar renders
- **THEN** a mixed-type warning appears and the Unite button is disabled

#### Scenario: Undo after browser Unite

- **GIVEN** three same-type entities united from the browser with a custom name
- **WHEN** the user clicks Undo within the 5-second toast window
- **THEN** each folded alias is split back out and the survivor's previous display name is restored

#### Scenario: Clear resets browser selection

- **GIVEN** several entities ticked across list filters
- **WHEN** the user clicks Clear on the selection bar
- **THEN** the merge selection is emptied and the selection bar disappears

### Requirement: Editor role required for graph mutations

Any authenticated role including viewer SHALL read graph nodes, stats, neighborhoods, documents, paths, hints, focus entries and schedule status. Graph and resolution writes (Unite, merge, split, rename, decompose, resolution runs, pair or family or focus decisions) SHALL require editor or higher and return 403 to viewers. Merge suggestions SHALL be deterministic unless adjudication is explicitly requested by an editor or higher caller.

#### Scenario: Viewer reads graph but cannot unite

- **GIVEN** an authenticated viewer
- **WHEN** the viewer reads a neighborhood and then attempts to unite two entities
- **THEN** the read succeeds and the unite returns 403

#### Scenario: Viewer listing suggestions never triggers model adjudication

- **GIVEN** a viewer requesting merge suggestions with adjudication requested
- **WHEN** suggestions are computed
- **THEN** deterministic suggestions are returned without model calls or verdict writes

#### Scenario: Busy resolution returns conflict

- **GIVEN** a resolution pass holding the process-wide run lock
- **WHEN** another resolution preview, run or auto-merge request arrives
- **THEN** the request returns 409 conflict indicating an entity resolution run is already in progress

#### Scenario: Rejected pairs excluded before adjudication

- **GIVEN** previously rejected merge pairs and a model adjudicator available to an editor
- **WHEN** merge suggestions are listed with adjudication enabled
- **THEN** rejected pairs are removed before any model call and one-hop suggestions point to final canonical roots

### Requirement: Duplicates auto-merge countdown hairline

A shared poller SHALL fetch auto-merge status every 2 seconds while subscribed. Only while Duplicates inbox is visible with no document open, the bottom edge of the app header SHALL show a dim amber hairline burning from full to empty right-to-left across the current interval (denominator at least 5 s), with details only in tooltip and accessible label. It SHALL NOT appear on Overview or inside the Duplicates body.

#### Scenario: Countdown burns down right-to-left

- **GIVEN** automatic merging is enabled and the next run is 30 seconds away in a 60-second interval
- **WHEN** the header hairline renders on Duplicates inbox
- **THEN** about half the line remains and its tooltip and label report the seconds until the next auto-merge and the interval

#### Scenario: Running, disabled and transient-error states

- **GIVEN** an auto-merge pass running now, later automatic merging disabled, and a transient status poll error
- **WHEN** the hairline computes its state
- **THEN** running shows the running tooltip, disabled shows zero width with a paused/disabled tooltip, and poll errors keep the last known state

#### Scenario: Hairline absent elsewhere

- **GIVEN** the user navigates to Overview, Graph view or Family hints, or opens a document over Duplicates
- **WHEN** the app header renders
- **THEN** the auto-merge hairline is not rendered
