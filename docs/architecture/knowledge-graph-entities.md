# Knowledge-graph entities: model and particular cases

How DokTok NG turns per-document mentions into a cross-document entity graph, how entities are
resolved and united, and how the graph is queried and presented. This is a reference for anyone
touching the KG code — read it before changing entity identity, merges, or relation edges.

Core code:
- Domain: `core/doktok_core/knowledge_graph/` (`resolve.py`, `person_name.py`, `person_match.py`,
  `entity_resolution.py`, `resolver.py`, `adjudication.py`, `retrieval.py`).
- Feature processors: `core/doktok_core/features/processors.py` (`EntityGraphFeature` /
  `RelationExtractFeature` re-derivation).
- Storage: `storage/postgres/...` (adapters + migrations `0033`, `0034`, `0035`, `0041`, `0044`,
  `0050`, `0051`, `0062`) and `core/doktok_core/knowledge_graph/inmemory.py`.
- API: `apps/backend/doktok_api/routers/entities.py`.
- UI: `apps/ui/src/InsightsPanel.tsx`, `KnowledgeGraphPanel.tsx`, `KgFlowView.tsx`,
  `KgWindowStandalone.tsx`, `KgDuplicatesPanel.tsx`, `UniteEntitiesModal.tsx`.

Everything is **tenant-scoped**: node ids embed the tenant, and every query filters by `tenant_id`.

## The shape

- **`document_entities`** — raw mentions, one row per occurrence in a document (produced by NER +
  rule extractors). Never merged; this is the evidence layer.
- **`kg_entities`** — canonical cross-document nodes. One node per distinct normalized entity.
- **`kg_entity_mentions`** — links each mention to the canonical node it resolved to (provenance).
- **`kg_edges`** / **`kg_edge_provenance`** — directed relation triples between nodes, each backed
  by verbatim evidence.
- **`kg_entity_aliases`** — surface forms folded to a canonical node (written on merges/unites and
  by the older alias-folding tier) so future mentions and query linking resolve to the survivor.
- **`kg_entity_merge_log` / `kg_merge_lineage`** — audit of every merge/split and the exact
  before-merge state snapshot needed to undo a single merge cleanly (migration `0062`).

The `EntityGraphFeature` re-derives nodes + mention links from a document's `document_entities`
idempotently; `RelationExtractFeature` derives the edges. Both are versioned features, so the
reconciler can re-run them for backfill.

## Particular cases

### 1. A person is ONE node; name parts are attributes, never nodes (#531, #968)

"Lucian Cosmin Hanga" is a single `PERSON` node. Its given/middle/family parts are parsed (via
`nameparser`, not probablepeople — see `knowledge_graph/name_parts.py`) and stored on
`KgEntity.metadata` as `{given_name, middle_names[], family_name, name_parse_confidence}`. We do
**not** create token nodes for name fragments: a "Hanga" surname node would become a hub that
pollutes merge-adjudication neighbourhoods and destroys per-person identity. Low-confidence parses
(single token, digits, no surname) store nothing rather than a wrong surname.

Since #968 (`knowledge_graph/person_name.py`, `clean_person_name`), PERSON surfaces are cleaned
deterministically (no LLM, no DB) at write time, in the resolver, and for edge endpoints:
- Strips titles/honorifics (`frau`, `herr`, `herrn`, `mrs`, `mr`, `ms`, `dr`, `prof`, `doamna`,
  `domnul`, plus glued trailing `mrs` such as `vivianamrs`) and academic degrees (`ing`, `mag`,
  `dipl`, ...) when enough name words remain; keeps nobility particles (`von`, `de`, `van`, ...).
- Expands single comma/slash inversion (`"cotirlea, viviana"` -> `"viviana cotirlea"`) and replaces
  punctuation separators with spaces (hyphenated name parts stay joined as words but split for the
  sort key).
- Produces three aligned values: `node_value` (clean natural-order name), `sort_key` (sorted unique
  sub-tokens used for identity and aliases) and `display_name` with middle names in parentheses
  (e.g. `Viviana (Cornelia) Cotirlea`).
- **Joint two-person blobs** (`"X und Y"`, `"X u. Y"`, `"X & Y"`, `"X si Y"`) are flagged
  `is_joint=True` and skipped by the graph processors so a fake single person is never minted. The
  individual person mentions in the document still link to their own nodes.

Concatenated single-token names (`cotirleaviviana`, `vivianacotirlea`) and OCR typos are NOT guessed
by `clean_person_name` — they are handled by the KAG-2 OCR-aware match cascade (see #5).

### 2. Node identity is the cleaned resolution key, not the surface form (#508, #968)

`canonical_entity_id(tenant, type, value)` = `uuid5(tenant | type | entity_resolution_key(type, value))`
(`\x1f`-separated parts so delimiters cannot collide). `entity_resolution_key` is:
- **PERSON:** `clean_person_name(value).sort_key` — so `"frau viviana cotirlea"`,
  `"cotirlea, viviana mrs"`, and `"viviana cotirlea"` all resolve to ONE node id at write time.
  Falls back to `normalize_entity_name` only if cleaning yields no key.
- **Non-PERSON:** `normalize_entity_name(value)` — casefold, strip punctuation, sort tokens (#508),
  so `"BMW Group"` and `"Group BMW"` collapse while casing/punctuation variants never fork.

Legacy variant nodes minted before #968 still exist until cleaned up: they are collapsed by the
Duplicates inbox / resolution merges or pruned once orphaned and edge-free (#8). Reads through
`kg.get_entity` follow `canonical_id` chains to the surviving canonical node.

### 3. The id IS the uniqueness guarantee — not `normalized_value` (#514)

`kg_entities` originally had `UNIQUE (tenant_id, entity_type, normalized_value)` on the *unsorted*
surface form. Once identity moved to the sorted key (#508), that constraint fought the id: on a
reprocess a mention got a new sorted-key id while an old node still held the same
`normalized_value`, and the insert violated the stale unique constraint. Migration `0050` **drops**
it — the primary key (the id) is authoritative. Two nodes may briefly share a `normalized_value`
during an old→new transition; the reprocess's orphan prune collapses the stale one (see #8).

### 4. Metadata and automatic `display_name` refresh on upsert — manual names are locked (#531, #968)

`upsert_entities` merges `metadata` (`existing || new`) and refreshes `display_name` from the clean
person display form **unless** `metadata.display_name_auto` is `"false"`. Setting a manual name —
via `POST /{entity_id}/rename` or via a custom `display_name` on Unite — writes
`metadata.display_name_auto = False`, so later re-ingestion never overwrites a human-chosen label.
Passing a blank/empty value to `rename` clears `display_name` to `NULL` (so `entityDisplayName`
falls back to `normalized_value`) — note it still writes `display_name_auto=False`. `canonical_id`,
`normalized_value` and `id` are never changed by upsert; identity never mutates.

### 5. Merges are never silent: suggestions, OCR-aware cascade, and explicit tiered resolution (#969, #970)

Mentions that do not collapse to one node id (OCR typos, abbreviations, concatenated names, legacy
pre-#968 variants) are surfaced as **merge suggestions** or **proposed duplicate groups**. Nothing
merges in the background on its own: every merge is either an explicit human click in the UI or an
explicitly invoked resolution run, and all are audited and reversible (#6).

`PersonOcrCascade` (`person_match.py`, KAG-2 #969) scores canonical PERSON pairs deterministically
on clean/segmented token sets and unified `KgMergeSuggestion` lists:
- `token_set` (**1.00**): identical clean token sets after segmentation (segments concatenated
  tokens like `vivianacotirlea` against the tenant's own person-token vocabulary).
- `token_subset` (**0.85**): proper subset with ≥ 2 tokens on the smaller side (e.g. `Viviana
  Cotirlea` inside `Viviana Cornelia Cotirlea`).
- `ocr_typo` (**0.82**): exactly ONE differing token pair with weighted OCR-aware edit distance
  ≤ 1.0 (`l/i/1` and `o/0` confusions cost 0.5, `rn→m` costs 1.0, transposition 0.8). A differing
  first character requires ≥ 2 other exact shared tokens so `Gruber` / `Huber` never pair on one
  given name.
- `ocr_near` (**0.66**, plus `fuzzy_trgm` above threshold): Tier-B review/adjudication signal
  only, **never** a Tier-A auto-merge (e.g. `vornolia` ~ `cornelia` with surname anchor).

Hard conflict vetoes apply before matching stages: bare/surname-only nodes never match non-twins;
numeral-only differences are rejected; pairs differing in two frequent tenant given names
(`Viviana` vs `Magdalena`, `Lucian` vs `Daniel`) are vetoed regardless of shared surname; > 2
unmatched tokens per side or extra given+surname pairs belonging to another person veto the pair.

The tiered planner/runner (`resolver.py`, KAG-3 #970) exposes two explicit entry points:
- **`POST /api/v1/entities/resolution/preview`** — pure dry-run (no writes) returning `clusters`
  (proposed Tier-A groups), `review` (uncertain candidate pairs), counts, and per-cluster document
  support. With `use_llm=true` it also runs optional LLM adjudication on Tier-B pairs (bounded by
  `max_llm_calls`). This powers the Duplicates inbox dry-run.
- **`POST /api/v1/entities/resolution/run`** — applies the full planned run:
  - **Tier A** (no LLM): `token_set`, `ocr_typo`, and `token_subset` ONLY when unambiguous (exactly
    one superset target among canonical persons). Explicitly rejected pairs are never merged.
  - **Tier B**: `ocr_near`, `fuzzy_trgm` and ambiguous subsets require LLM `same=True` with
    confidence ≥ **0.90**, otherwise stay in `review`.
  - **Survivorship**: cleanest name (fewest junk/digit tokens) → most attested (distinct document
    count, then edge count) → most complete token set → stable id tie-break. Manual Unite is a
    separate path where the human picks the survivor.
  - Runs take a non-blocking per-process lock (overlapping runs return **409 `kg_resolution_busy`**),
    write lineage-backed merges and an `entity.merged` audit event, and are undoable via split.

Rejected suggestions are persisted (`kg_merge_rejection`, #530) and never re-proposed.
`POST /api/v1/entities/merge-suggestions/bulk` applies bulk `approve` / `reject` decisions to
candidate pairs (returning `{approved, rejected, skipped}` and writing an audit event).

### 6. Merges are reversible: canonical vs alias, lineage-backed split, and multi-node Unite (#508, #973, #970)

A confirmed merge sets the alias node's `canonical_id` to the survivor, re-points its mentions and
edges (`merge_entities` / `unite_entities`), folds duplicate edges between the two (re-pointing
provenance and recomputing `evidence_count`), re-points self-loop edges from the merge, and records
alias keys in `kg_entity_aliases` so re-ingestion resolves old surface forms to the survivor. A node
is **canonical** when `canonical_id IS NULL` (or equals its own id). Reads (`get_entity`,
`neighborhood`, `/path-between`) follow `canonical_id` to the canonical root.

- **Lineage-backed undo (`kg_merge_lineage`, migration `0062`).** Each merge captures a snapshot of
  the state it is about to move: its `mention_ids`, its original `edges` (endpoints, predicate,
  provenance row ids), direct `child_node_ids` already merged into the alias, `prior_alias_keys`,
  and the alias's `own_alias_keys`. `POST /{alias_id}/split` (`split_entity`) runs in one transaction
  under a per-tenant advisory lock: promotes the alias back to `canonical_id = NULL`, restores
  those exact mentions to the alias, re-creates its original edges and moves their provenance rows
  back (recomputing `evidence_count` and dropping zero-evidence survivors), re-attaches child
  aliases that belonged under this alias, restores chain alias keys, deletes only this merge's own
  alias rows and lineage row, and logs an `entity.split` audit record. Splitting aliases from an
  Undo toast therefore reverses **only that merge**, without tearing down later independent work.
- **Legacy alias-folding tier** (`kg_entity_aliases` migration `0035`) and `resolve_canonical_node_id`
  also key on `entity_resolution_key` (consulting legacy raw-value keys as fallback) so mention
  links and edge endpoints always agree on the canonical node.
- **Atomic multi-node Unite (`POST /api/v1/entities/unite`, KAG-5 #973).**
  - Body: `{canonical_id, alias_ids[], display_name?}`.
  - Ids are resolved through prior merge chains to surviving roots first; an already-merged alias
    therefore just folds its surviving root (making successive rounds of uniting after new
    documents are ingested safe — see also `resolve_canonical_node_id` / `get_entity` chain walk).
  - Validation: all nodes must exist in the tenant and share ONE `entity_type` (otherwise **400**),
    the selection must resolve to ≥ 2 distinct roots (otherwise **400**), and at most **50** nodes
    may be united in one call (**400** above that).
  - Execution: `kg.unite_entities` runs in **one Postgres transaction**, optionally sets the custom
    `display_name` (locking `display_name_auto=False`), records per-merge lineage rows, and returns
    `{canonical, merged_count, skipped, warnings}`.
  - `warnings` come from `unite_warnings`: **soft** warnings (never hard blocks) for PERSON pairs
    the auto-cascade would not merge on its own (conflicting given names, surname differences,
    surname-only partials). The UI mirrors these in the Unite modal so a human steward can still
    override after reviewing.

### 7. Postal code + city are SEPARATE nodes joined by an edge (#528)

A fused mention like "80287 München" is split into a `GPE`/place node ("München") and a
`POSTAL_CODE` node ("80287") linked by a deterministic `HAS_POSTAL_CODE` edge — not one blob node.
`HAS_POSTAL_CODE` is in `DETERMINISTIC_PREDICATES`: the extractor never offers it to the model and
the relation circuit-breaker drops any model-produced claim of it, so it is 100% precision by
construction.

### 8. Reprocess self-heals: orphan pruning + convergence

Re-extraction can strip a node's last mention (e.g. the PLZ split replaces a fused mention with a
city + code pair). `upsert_entities` never deletes, so after re-pointing this document's mentions,
`prune_orphan_entities` deletes tenant-wide canonical nodes with zero remaining mentions (alias
nodes are intentionally zero-mention and are kept). This is also how the #514 old→new id transition
converges: once every document's mentions move to the sorted-key canonical, the stale old-id node
is pruned.

### 9. Relation edges: deterministic id, evidence-backed, with a manual tier

An edge id is `canonical_edge_id(tenant, src, predicate, dst)` — deterministic per directed triple.
Each edge carries `evidence_count`, recomputed from `kg_edge_provenance` rows (verbatim source
spans). Extraction edges cite the document/chunk they came from. **Manual** edges (the Split
decomposition via `POST /{entity_id}/decompose`, and family confirms — #10) use a `"manual"`
provenance sentinel (there is no FK from provenance to `documents`), so a human-asserted edge is
still evidence-backed with `evidence_count` ≥ 1.

Manual document vehicle links (`#1156`, `POST /api/v1/documents/{id}/kg-links`, curated `OWNS`/`USES`
from `PERSON` to `VEHICLE`) are deliberately separate from the LLM predicate vocabulary in
`predicates.py`. They persist `VEHICLE` nodes + plate alias variants (`source='manual'`,
`confidence=1.0`) in `kg_entity_aliases`, edge `metadata={"source": "manual", "manual_origin": "doc_link"}`
and `kg_edge_provenance` rows citing the **real `document_id`** so `DefaultGraphRetriever` cites that
document. Each link also writes manual `document_entities` rows (`metadata.origin='manual'`) and
`kg_entity_mentions` rows. Re-ingestion/reprocess replacements (`delete_for_document`,
`delete_for_document_types`, `replace_mentions_for_document`, `replace_edges_for_document`) preserve
`origin='manual'` mentions, provenance and manual edges; explicit document delete (`purge_document`)
removes links attached to the deleted document, and `DELETE .../kg-links/{link_id}` removes only that
document's link evidence (deleting the shared edge row only once no provenance remains).

### 10. "Possible family (shared surname)" is a HINT, never a fact (#532, #608, #609)

Two `PERSON` nodes sharing a parsed `family_name` are surfaced as a *possible family* group
(`list_shared_surname_groups`, grouped case-insensitively, singleton surnames excluded). This is a
weak hint — common surnames create false links, real families often differ — and it is walled off
from the identity machinery:

- **No `Surname`/`Family` node, no `shares_surname` predicate, no soft rows.** It is a read-time
  grouping over `metadata->>'family_name'`, nothing more.
- **It never influences entity MERGE.** Sharing a surname does not make two people the same node,
  nor a merge candidate.
- **Three explicit triage actions (#1146).** Each hint row offers **Not family** (dismiss),
  **Family** (confirm), and **Same person** (opens the shared Unite modal → `POST /unite`).
  Confirming creates a `manual`-provenance `RELATED_TO` edge (`POST /family-suggestions/confirm`,
  #532). Dismissing records a persisted "not family" (`POST /family-suggestions/dismiss` →
  `kg_family_dismissal`, #609). Both keys are the two ids sorted and joined by `|`
  (`family_pair_key`), so they are direction-independent. **Same person** instead folds one
  node into the other (`POST /unite`, never a `RELATED_TO` edge), with a 5s Undo toast
  (`/split` + `/rename`).
- **Focus person list (#1148).** The Family tab keeps a persistent, tenant-scoped list of
  **focus people** (`kg_family_focus`, CRUD at `GET`/`POST /family-focus` and
  `DELETE /family-focus/{id}`). Entries are either linked KG `PERSON` nodes (`entity_id` set —
  resolved through `get_entity` so tracking survives merges) or free-text names / partial names.
  While the list is non-empty, `GET /family-suggestions` returns only undecided pairs touching at
  least one focus person (`focus_pairs` on each group restricts rendering and Simple-mode stats);
  an empty focus list returns all shared-surname hints. Cross-referencing (`core/.../family_focus.py`)
  is deterministic: diacritic/umlaut folding, title stripping, token-subset partial names and
  initials, focus-side initials only, and bounded Levenshtein spelling variants for tokens >=6 chars (distance 1 for 6, 2 for 7+). Migration
  `0066` cleared the pre-focus `kg_family_dismissal` rows once on upgrade.
- **Manual Rescan after merges (#1146).** Merging duplicates elsewhere collapses some hints
  (nodes merged into one disappear from canonical-only groups). The **Rescan family hints**
  button re-fetches `GET /family-suggestions` (which applies the current focus list server-side)
  and drops local optimistic hidden/confirmed state so the server's `hidden_pairs` / `focus_pairs`
  drive the list. Completing or undoing a Same-person merge from the panel also refreshes automatically.
- **The panel converges to empty.** A pair already linked by a `manual_family` `RELATED_TO` edge
  or dismissed is returned in the group's `hidden_pairs` and not offered again; a group whose
  every pair is resolved is omitted entirely.

### 11. What is NOT a node

Types in `_EXCLUDED_NODE_TYPES` (`CUSTOM_TOKEN`, `DATE`, `MONEY`, `DOCUMENT_ID`, `INVOICE_ID`,
`CONTRACT_ID`) are mentions/tokens but never promoted to KG nodes — they have no cross-document
identity worth resolving (or are search keywords). `KG_NODE_TYPES` is the allowlist the
`EntityGraphFeature` actually nodes.

### 12. Query-time KAG linking, neighborhood budgets, and path finding (#971, #989, #991)

- **Cached entity-linking dictionary (`retrieval.py`, `KGLinkingDictionary`, #971).** Chat/KAG graph
  retrieval links question terms to canonical nodes deterministically — no LLM call. Surfaces are
  matched order-insensitively via sorted sub-token windows (plus phrase containment for very long
  names); PERSON nodes also expose an unambiguous `(given, family)` surface so `"Viviana Cotirlea"`
  links `"Viviana (Cornelia) Cotirlea"` as long as no other canonical person shares that given+family
  pair. Dictionaries are cached per repository instance by `(tenant_id, epoch, min_chars)` and
  reused across requests: any node/alias write, merge, unite or split bumps `kg_repo._kg_epoch`
  (invalidating stale entries immediately), with a 60s TTL and bounded per-tenant cache size as
  backstops. `DefaultGraphRetriever` links question entities and traverses: when ≥ 2 entities are
  linked it first tries `path_between(seeds[0], seeds[1], max_hops=max_path_hops)` (default 2 hops),
  falling back to the seeds' bounded neighborhood (`hops=1`, `edge_limit=64` defaults) when no path
  is found; otherwise it uses the neighborhood directly. It assembles `GraphRetrieval` containing
  chunk-grounded `SearchHit`s and relationship triples from edge provenance so citations and
  refusal guarantees stay intact. Retrieval is gated by `looks_relational` / seed linking so
  non-relational questions simply get no graph path rather than forced graph context.
- **Neighborhood star priority and canonical seeding (#989).**
  `GET /api/v1/entities/{entity_id}/neighborhood` (`hops` 1–3 default 1, `edge_limit` default
  **250**, max 2000) first resolves `focus = kg.get_entity(tenant, entity_id)` (following
  `canonical_id`) and seeds traversal with `focus.id` — so querying a merged alias id returns the
  survivor's neighborhood, not empty results. Star edges touching the seed rank **before**
  neighbor-to-neighbor cross edges (then by descending `evidence_count` and id), and `edge_limit`
  truncates from the end of that ordered list — so a hub's direct neighbors are never crowded out
  by cross edges among neighbors. The UI's graph view requests `edge_limit=300`. `get_kg_neighborhood`
  returns `{focus, nodes, edges}`; `nodes` includes all endpoint ids of returned edges (and `focus`).
- **Shortest path (`path_between` + `GET /api/v1/entities/path-between`, #991).**
  - Query params: `src_id`, `dst_id` (required, min length 1), `max_hops` (1–6, default 4). Either
    id may be an alias — both are canonicalized via `get_entity` (404 if either does not exist).
  - Response: `{found, src_id, dst_id, max_hops, path_node_ids, edges, nodes}`. `path_node_ids` is
    the ordered undirected node chain from `src` to `dst` (computed by BFS over the returned edges,
    since storage may return edges in arbitrary order). If `src.id == dst.id`, returns `found=true`,
    `path_node_ids=[src.id]`, empty `edges` and `nodes=[src]`. When no path exists within `max_hops`,
    `found=false` with empty `path_node_ids`/`edges`/`nodes`.
  - Postgres `path_between` uses **bounded level-by-level BFS** (`repositories.py`): each hop runs
    one indexed edge query touching the current frontier (`LIMIT 20000`), expands neighbors via a
    global `visited` set with predecessor/edge pointers, and stops at the first level reaching
    `dst`. It then walks `came_from` back from `dst` to produce an ordered edge list and loads its
    provenance. This replaced the old `UNION ALL` recursive CTE, which enumerated *all* simple paths
    up to `max_hops` before `ORDER BY depth LIMIT 1` and could explode combinatorially around hubs.
    Both Postgres and InMemory `path_between` return `[]` when `src == dst`.

## User-facing workflows (UI)

### Where merge and graph tools live

Everything lives under **`Insights → Knowledge Graph`** (`#/insights/graph`), which has two inner
tabs: **`Graph view`** and **`Duplicates inbox`**. The old standalone `Duplicates` sidebar tab and
duplicate merge panels were removed so there is **one** primary place to review and execute merges;
`#/insights/duplicates` remains a legacy deep link that opens Knowledge Graph with `Duplicates inbox`
selected.

### Graph view (three panes: `KnowledgeGraphPanel.tsx` + `KgFlowView.tsx`)

- **Left entity rail (browser + direct unite):**
  - Entity-type filter chips (`All`, `P`, `O`, `G`, ...), debounced search box, and entity rows with
    colored type dot, label, and type badge. Each row's tooltip (`title`) shows the full label.
  - The column width is **resizable** via the drag separator (`role="separator"`, aria-label
    `Resize entity column width`), keyboard left/right arrows, or double-click to reset to 240px
    (clamped to 180–600px, persisted as `kg-entity-rail-width-px`).
  - **Checkboxes per row** select entities directly; a bottom bar (`Selected entities to merge`)
    shows the count, warns on mixed entity types, and offers **Unite N into one** (disabled unless
    at least 2 same-type entities are selected) opening the shared Unite modal, plus an Undo toast
    after uniting.
- **Center stage toolbar (always visible, also inside fullscreen):**
  - **`Canvas view` / `Flow view`** segmented toggle (`role="group"`, `aria-label` `Graph
    presentation mode`); persisted in `kg-presentation-mode` unless in the standalone window.
  - Canvas-only controls (when nodes exist): `Fit view` (`zoomToFit`), `Reset graph` (clears graph,
    refs, pins and Spread), and `Spread` slider (1–6, default **2**, scales repulsion and link
    distance). Focus-root chips below the toolbar show user-added anchors (red dot = root ring).
  - **`Full screen`** button: calls native `requestFullscreen()` on `.kg-canvas-area` (and
    `exitFullscreen()` to leave, label `Exit full screen`). Because the toolbar lives *inside*
    `.kg-canvas-area`, mode switching, Flow tracing and Full screen controls all remain interactive
    in fullscreen; `fullscreenchange` syncs button state including `Esc`.
  - **`New window`** button (hidden in the pop-out itself): synchronously opens same-origin
    `about:blank`, copies `doktok.session.token` / `doktok.session.user` into its `sessionStorage`,
    then navigates to `#/kg-window?mode=<canvas|flow>&seed=<currentFocusId>` and focuses it. Copying
    sessionStorage synchronously works even with implicit `noopener` on `_blank`.
- **`Canvas view` (decluttered force graph):**
  - Nodes are clean colored circles (`typeColor`) with a small constant-size type badge chip on the
    top-right rim — no giant letter inside the node. A red offset ring marks added root chips; a
    white/ink ring + one-shot ripple marks the selected node.
  - Labels are **collision-free**, planned once per frame in `onRenderFramePre` in priority order:
    hovered/selected/focus anchors → 1-hop neighbors of hover/selected → root chips → degree-ranked
    labels for the LOD tier (`tierFor` with hysteresis; budgets 0 / 22 / 40 / 80 by tier). Each label
    tries right, left, above, below and is skipped if it would overlap another placed label or
    another node's circle. Font size is constant on screen (`12px / globalScale`).
  - **Spotlight**: hovering dims non-neighbors (`0.15` alpha) and unrelated links; incident edges
    for the hovered node (or selected node when nothing is hovered) are colored accent blue and
    thickened. Up to 8 collision-checked predicate pills are drawn on incident edges (avoiding
    other predicate boxes, planned node labels and non-endpoint node circles).
  - Graph accumulates neighborhoods up to `MAX_NODES = 200`; above that it prunes lowest-degree,
    oldest non-root/non-focus nodes and shows a `Showing 200 of N` banner. Clicking a node loads and
    merges its neighborhood; double-clicking centers/zooms to it (`k ≈ 2.5`); double-clicking
    background fits the view.
- **`Flow view` (layered flow + path trace):**
  - Fetches its seed's neighborhood (`hops=2, edge_limit=300` by default; `hops=1` when `2nd hop` is
    unticked). Seed follows the currently focused entity from the left rail or canvas, and clicking
    a card makes that card the new seed (`loadNeighborhood`) and refreshes the right detail rail.
  - Four columns: `SEED ENTITY` (x=120) → `RELATION` pill lanes (x=345, predicate names, no repeated
    edge labels) → `CONNECTED ENTITY` cards (x=635) → `SECOND HOP` cards (x=905). Cards are rounded
    rectangles with a colored type stripe, truncated name + type subtitle, full name in `<title>`,
    and keyboard Enter/Space activation. Targets are grouped by predicate lane and unique; up to 80
    target cards and 14 second-hop cards are drawn (with a note if more exist) and the wrapper
    scrolls vertically. Predicate pills are placed at the mean Y of their targets and nudged apart
    to never overlap. Zoom buttons scale SVG width (`−`, percentage reset, `+`) inside an
    `overflow:auto` wrapper.
  - **Trace path**: `Path start` (`From`) and `Path end` (`To`) dropdowns over all loaded entities,
    `Trace path` button (disabled while loading or when `From == To`) calling
    `/path-between?max_hops=4`. When found: shows a `Traced path` strip with hop count and the
    direction-aware chain (`— PRED →` vs `← PRED —`), highlights matching path cards and incident
    edges in accent, and dims unrelated cards to `0.22` opacity and unrelated edges to `0.09`.
    `Clear trace` removes highlighting. When not found: inline notice `No path found between these
    entities within 4 hops.`
- **Right detail rail:** entity badge/name/type, **Relations** (predicate + other entity, click to
  focus), **Documents** (resolved via `kg_entity_mentions` so alias documents appear on the merged
  survivor; clickable when `onOpenDocument` is provided), and **Identity** actions:
  - `Unmerge` — inline confirm `Undo the merge on this entity?` → `POST /{id}/split`.
  - `Rename...` — edits `display_name` (`POST /{id}/rename`), keeping id and edges unchanged.
  - `Split into two...` — decomposes a fused entity into two nodes linked by a chosen predicate
    (`POST /{id}/decompose`, pre-filled by peeling a trailing number off the surface).

### Standalone window (`#/kg-window` — `KgWindowStandalone.tsx`)

`App` detects `#/kg-window` via hash (initial load and `hashchange`) and renders
`KgWindowStandalone` **inside `AuthGate`** (so login is still required when enabled, and
`main.tsx`'s `loadSession()` + `installAuthFetch()` already ran). The shell has a slim top bar
(`Knowledge Graph — Explorer`, `Open in app` link to `#/insights/graph` which switches back to the
normal app shell via `hashchange`, and `Close window` calling `window.close()`), and a full-height
body rendering `<KnowledgeGraphPanel standalone initialMode={mode} initialSeedId={seed} />`. In
`standalone` mode the stats header and `New window` button are hidden, and the 3-column layout
fills the viewport (min 420px, scrolling vertically on short screens).

### Duplicates inbox (`KgDuplicatesPanel.tsx`)

Opened via `Insights → Knowledge Graph → Duplicates inbox`. Uses a dry-run preview on load and on
`Refresh dry-run` (`POST /resolution/preview`, never writes) plus a persistent **custom-name Unite**.

- Header chips show person node count and proposed group count; checkbox **`LLM check on uncertain
  pairs`** (`useLlm`, default off) re-runs the dry-run with optional LLM adjudication of Tier-B pairs.
- **Proposed duplicate groups** (Tier-A clusters from the dry-run):
  - **`Order by`** dropdown (persisted as `kg-duplicates-group-sort`): Default (server order),
    Variants (most first / fewest first), Documents in group (most first), Documents on survivor
    (most first), Name (A–Z), Name (Z–A).
  - **Batch selection:** checkboxes on each group plus `Select all groups` and
    **`Unite selected groups (N)`**. The confirmation dialog explicitly notes *each group merges
    into its own chosen survivor — groups do NOT merge with each other*. Each group executes its
    own `POST /unite` (using per-group survivor pick `groupPicks` or the cluster's canonical target),
    progress text updates live, and one combined Undo toast covers all folded aliases.
  - **Per group:** choose a survivor (`groupPicks`), add/remove members in the custom-name Unite, or Unite
    the group immediately via `/unite`.
- **custom-name Unite** (right column): manually add any entities (with a search box), see soft mismatch
  warnings (`manualUniteWarning` mirrors the backend's differing-person checks), pick survivor and
  custom name in the shared modal, and Unite them.
- **Uncertain candidate pairs (`review` from dry-run + merge suggestions):** checkboxes per pair and
  `Select all`, with `Approve selected (N)`, `Reject selected (N)` (persisted rejection, never
  re-proposed) via `POST /merge-suggestions/bulk`, and **`Approve & name…`** per pair or bulk for a
  custom display name.
- **Shared Unite modal (`UniteEntitiesModal.tsx`)** is used by **every** merge path (group Unite,
  custom-name Unite, `Approve & name…`, and left-rail Unite in Graph view): radio choice of which record
  survives, an editable name field pre-filled with the survivor's clean name (customizable freely),
  and a PERSON mismatch warning banner. Calls `POST /unite` with `display_name`.
- **Undo toast:** after uniting (single, basket, batch groups) or bulk-approving, a toast (45s
  auto-hide window) offers **Undo**, which calls `POST /{alias_id}/split` for each folded alias and
  relies on lineage-backed `split_entity` to restore exact mentions, edges and alias mappings.

## KG entity API reference (under `/api/v1/entities`, tenant-scoped, bearer token)

| Method & path | Purpose |
| --- | --- |
| `GET /nodes` | Browse canonical KG nodes (`type`, `q`, `limit`, `offset`); used by left rail & basket |
| `GET /stats` | Node and edge counts (`KgStats`) |
| `GET /merge-suggestions` | Raw candidate merge pairs (`KgMergeSuggestion[]`) |
| `POST /merge-suggestions/reject` | Persistently reject a pair (never re-proposed) |
| `POST /merge-suggestions/bulk` | Bulk `approve` / `reject` decisions (`{approved, rejected, skipped}`) |
| `POST /resolution/preview` | Dry-run Tier-A clusters + review pairs (optional `use_llm` for Tier-B) |
| `POST /resolution/run` | Apply full planner (Tier A + gated Tier B; lineage-backed; 409 if busy) |
| `POST /unite` | Atomically unite 2–50 same-type nodes into `canonical_id` with optional `display_name` |
| `GET /{entity_id}` | Fetch entity (resolves `canonical_id` chains to canonical root) |
| `GET /{entity_id}/neighborhood` | Canonical-seeded neighborhood (`hops`, `edge_limit` default 250, star-first) |
| `GET /{entity_id}/documents` | Documents mentioning the entity or its merged aliases (via mentions, paged) |
| `GET /path-between` | Shortest path (`src_id`, `dst_id`, `max_hops` 1–6 default 4) — static route before `/{entity_id}` |
| `POST /{canonical_id}/merge` | Merge a single `alias_id` into `canonical_id` (legacy single-pair API) |
| `POST /{alias_id}/split` | Undo a merge of `alias_id` via lineage-backed `split_entity` |
| `POST /{entity_id}/decompose` | Split a fused entity into two parts joined by a predicate edge |
| `POST /{entity_id}/rename` | Set or clear `display_name` override (`display_name_auto=False` on set) |
| `GET /family-suggestions` + `/confirm`, `/dismiss` | Shared-surname hint review queue (never merge inputs); focus-list filtered when focus list non-empty |
| `GET`/`POST /family-focus`, `DELETE /family-focus/{id}` | Tenant focus-person list for family hints (#1148) |

## Invariants to preserve

- Identity is a pure function of `(tenant, type, entity_resolution_key)`. For PERSON the key is the
  cleaned, title-stripped sort key (`person_name.py`); do not key on the raw surface form, do not
  re-introduce a uniqueness constraint on `normalized_value`, and never mint nodes for joint
  two-person blobs (`is_joint`).
- **Nothing merges silently in the background.** Merges happen only via explicit human action
  (Unite, bulk approve, single merge) or an explicitly invoked `/resolution/run`, and Tier-B
  candidates never auto-merge without LLM approval at confidence ≥ 0.90 (or human approval).
- **Every merge records lineage** (`kg_merge_lineage`) and folds aliases so it stays undoable via
  `split_entity` and survives re-ingestion via `kg_entity_aliases`.
- Manual `display_name` choices (`display_name_auto=False`) are never overwritten by automatic
  re-ingestion refreshes. Unite stays same-type, ≤ 50 nodes, atomic per group on Postgres.
- Reads and traversals canonicalize first (`get_entity` → `focus.id`), rank star edges before cross
  edges under bounded `edge_limit`, and `path_between` stays bounded BFS (no exponential simple-path
  enumeration CTEs).
- Name parts and shared-surname hints are attributes/read-time groupings — never nodes, never
  predicates, never MERGE inputs.
- Manual and extracted edges are both evidence-backed; keep `evidence_count` derived from
  provenance rows.

## Step A KG hygiene (#1128, items 2–4)

- **Person display names & `family_name`:** auto `display_name` candidates must match canonical `normalized_value`'s clean token `sort_key`
  exactly (#1142 — OCR spelling typos like `Cortirlea` can never compete); ranked by natural word order
  then frequency votes. Name parts (`family_name` etc.) always derive from canonical `normalized_value` order. `display_name_auto=false` (manual rename) is preserved permanently.
  OCR letter-spaced runs (`H a n g a` → `Hanga`) collapse before name parsing; 1-letter surnames are
  never stored in `metadata.family_name` (fixes fake `'A'` surname groups from spaced OCR).
- **Edge rules:**
  - Self-loops are never inserted (`add_edges` guard) and edges *between two entities being merged*
    are dropped during `_repoint_edges` instead of collapsing into self-loops.
  - Model extractors no longer offer or accept `RELATED_TO` (`MODEL_EXCLUDED_PREDICATES`); only manual
    family confirmations write `RELATED_TO` (`metadata.source='manual_family'`). Only manual family
    links (or explicit dismissals) hide surname-hint pairs — automatic `RELATED_TO` no longer stands
    in for family.
  - `EMPLOYED_BY` model claims require explicit employment evidence (`employment_evidence_verdict`):
    explicit customer evidence re-classifies to `CUSTOMER_OF`; patient-letterhead proximity or
    unsupported snippets are dropped. `HAS_POSTAL_CODE` and `RELATED_TO` are excluded from model prompts.
  - Obvious ORG duplicates (identical diacritic-folded alphanumeric key ignoring spaces/punctuation,
    ≥6 non-digit chars) fold automatically via `auto_org_exact` after each scheduled auto-merge pass
    using reversible `merge_entities` lineage.
- **Graph UI defaults:** left entity list loads `connected_only=true` (degree > 0, sorted by degree)
  with a **Show isolated** toggle; canvas relation filter defaults to meaningful structural predicates
  (`EMPLOYED_BY`, `INSURED_BY`, `BANKS_WITH`, `CONTRACTS_WITH`, `RESIDES_IN`, `REPRESENTED_BY`) and every
  relation can be toggled on/off from the `Relations` popover.

### One-time cleanup / backfill for existing graphs

Runs inside the backend container (`DOKTOK_DATABASE_URL` already set there); **dry-run is default**:

```bash
docker exec doktok-prod-backend python -m doktok_api.kg_hygiene           # dry-run: counts only
docker exec doktok-prod-backend python -m doktok_api.kg_hygiene --apply   # apply cleanup
```

Order: ORG folds first, then person labels, then edge cleanup — idempotent on re-run. No feature
version was bumped (`relations` stays version 1), so no corpus-wide LLM re-extraction is triggered.
