# Knowledge Graph, Duplicates, and Family Hints — User Manual

The **Knowledge Graph** turns people, organizations, places, postal codes, and relations mentioned across your documents into one browsable graph. Around it sit two review workbenches: the **Duplicates inbox** for deciding when differently written names are the same entity, and **Family hints** for reviewing people who share a surname.

This manual describes what is implemented today, including Simple vs Advanced mode, phone vs laptop layouts, automatic merging rules, and family hint filtering.

OpenSpec contracts: [Knowledge Graph specification](../../openspec/specs/knowledge-graph/spec.md) and [Duplicates and Family specification](../../openspec/specs/duplicates-and-family/spec.md). For favorites and document starring, see the [Favorites manual](favorites.md).

---

## 1. Getting around

Knowledge Graph lives in the main menu at **`#/graph`** (also reachable from the phone **More** sheet or the phone bottom navigation).

It has three inner sections:

| Section | Address | Laptop tab | Phone bottom bar |
| --- | --- | --- | --- |
| **Graph view** | `#/graph` | **Graph view** | **Graph** |
| **Duplicates inbox** | `#/graph/duplicates` | **Duplicates inbox** | **Duplicates** |
| **Family hints** | `#/graph/family` | **Family hints** | **Family** |

- **Laptop** shows a compact header with underline tabs **Graph view · Duplicates inbox · Family hints**.
- **Phone** (viewport width **640 px or narrower**) does **not** stack a second tab strip. Instead, a contextual bottom bar replaces the usual bottom navigation with **Back · Graph · Duplicates · Family**.
- Old links still work by redirecting: `#/insights/graph` → `#/graph`, `#/insights/duplicates` → `#/graph/duplicates`, `#/insights/family` → `#/graph/family`.
- **Permissions:** viewers can open and read all three sections. Merging, unmerging, renaming, splitting, running resolution checks, approving/rejecting pairs, confirming/dismissing family hints, and editing the focus list all require **editor** or **admin** role on the server; write attempts by viewers are rejected with **403**.

### Simple vs Advanced mode at a glance

| Section | Simple mode | Advanced mode |
| --- | --- | --- |
| **Graph view** | Entity/relation totals, browsing, canvas/flow controls, multi-select Unite, Unmerge, Rename. Per-type stat breakdown and **Split into two…** are hidden; **Canvas view / Flow view** toggle is hidden unless already in Flow view. | Everything in Simple plus per-type counts, **Split into two…**, **Spread** slider, and full view toggles. |
| **Duplicates inbox** | Read-only statistics and a **Switch to Advanced mode** button (plus an info line if opening the page auto-united groups). No Unite, Approve, or Reject buttons. | Full review: group list, batch uniting, candidate pair Approve/Reject, LLM check option, Refresh dry-run. |
| **Family hints** | Read-only counts of undecided hints and a **Switch to Advanced mode** button. Focus-list editing and triage buttons are not shown. | Focus people box, **Rescan family hints**, and **Not family / Family / Same person** on each pair. |

---

## 2. Graph view (`#/graph`)

### Three panes on laptop, sheets on phone

On **laptop**, Graph view fills the space under a small statistics bar:

1. **Left — entity browser:**
   - **Type chips** filter the list by entity type: **All**, **P** (Person), **O** (Organization), **G** (Place), **L** (Location), **Z** (Postal code), and other types that exist in the graph. Hovering or focusing a chip announces its full name.
   - **Search entity...** searches names after a **250 ms** pause. Search is diacritic-folded on both the normalized name and manual display label, and also tolerates small typos on queries of at least 4 folded characters. Up to **100** entities load per query.
   - **Show isolated** is **off by default** (see filtering below). Rows show a colored dot, display name, and one-letter type badge.
   - Each row has a **checkbox** on the left to select it for merging, and clicking the row name focuses it on the canvas.
   - The column is **resizable**: drag the separator, use Left/Right arrow keys on it, or double-click to reset to **240 px** (allowed range **180–600 px**). Width is remembered in this browser.
2. **Center — graph canvas or flow diagram:**
   - **Stats header** above the layout shows total **entities** and **relations** (and per-type counts in Advanced). If stats fail to load, the real error is shown instead of an endless spinner.
   - Toolbar buttons when nodes are loaded: **Fit view**, **Reset graph** (clears the accumulated canvas), **Spread** slider (**1–6**, default **2**, Advanced only — pushes dense hubs apart).
   - **Full screen** (and **Exit full screen** or Esc) enlarges the center stage. **↗ New window** opens a standalone `Knowledge Graph — Explorer` window at `#/kg-window` with the current Canvas/Flow mode and focused seed; its top bar has **Open in app** (goes to `#/graph`) and **Close window**.
   - Focus chips (`Entities in the graph`) appear above the canvas for each root you added: **○** focuses/highlights the chip's root, **×** removes it.
3. **Right — Entity details:** details of the currently selected entity (below).

On **phone**, the graph is shown first with a top bar of **Entities**, **Details (N)** (enabled once something is selected), and **N selected** (when items are ticked for merge). Tapping **Entities** or **Details** opens a modal bottom sheet with **Close panel (×)**; tapping a graph card's backdrop closes it.

### Filtering to connected entities and meaningful relations

There are **three different filters** that work together:

1. **Connected entity list (`Show isolated`):**
   - By default, the left entity list requests only **connected** canonical nodes — nodes with at least one graph edge — ordered by most connections first, then name. Standalone mentions with no relations do not clutter the list.
   - Tick **Show isolated** to include unconnected nodes (sorted by name). This choice is saved in your browser.
2. **Relationship types (`Relations (x/y)` button):**
   - Once the canvas has nodes, a **Relations (enabled/total)** button appears below the graph. Click it to open the **Relationship types** checkbox list. A **Default** link button appears whenever the set differs from the default.
   - **Six meaningful structural relations are ON by default:**
     - `EMPLOYED_BY` (works for)
     - `INSURED_BY` (insured with)
     - `BANKS_WITH` (banks with)
     - `CONTRACTS_WITH` (has contract with)
     - `RESIDES_IN` (lives in)
     - `REPRESENTED_BY` (represented by)
   - The full built-in vocabulary shown in the popover (11 types, plus any other relation types present in loaded edges) also includes `CUSTOMER_OF`, `MEMBER_OF`, `LOCATED_IN`, `HAS_POSTAL_CODE`, and `RELATED_TO`. `RELATED_TO` and `HAS_POSTAL_CODE` are never produced by the AI model — `HAS_POSTAL_CODE` comes from deterministic postcode/city splitting and `RELATED_TO` from confirmed family links.
   - Turning a relation **off** hides its edges. A node stays visible for the relation filter if it touches at least one enabled edge **or** is the current focus, the selected entity, or one of your added root chips. (Entity-type hiding below still applies on top.)
3. **Entity type filtering on the canvas:**
   - The **legend** under the graph lists only entity types currently present on the canvas. Click a legend item (e.g. Organization) to hide or show all nodes of that type **and** any edge touching a hidden type. When types are hidden, **Show all (N hidden)** restores them.
   - This is separate from the left rail's type chips, which filter the **list** you browse.

### Canvas view vs Flow view

**Canvas view** (force-directed graph):

- Click a node once to load its neighborhood (1 hop, up to **1,200** edges requested per fetch) and merge it into the canvas. Clicking a new node keeps previously loaded nodes so you can explore outward step by step.
- Double-click a node (within **300 ms**) to center and zoom in on it (`k = 2.5`). Double-click empty background to fit the whole graph.
- Hovering a node dims everything outside its immediate neighborhood and highlights its incident edges in accent blue.
- Labels are drawn collision-free at **12 px** screen size: focus/selected/hovered nodes and their direct neighbors win label space first. Rings mark **added** root nodes (offset ring) and the **selected** node (bright ring with a brief pulse when motion is allowed).
- The canvas accumulates at most **200 nodes**. Beyond that it prunes the **lowest-degree, oldest** nodes that are **not** the current focus and **not** user-added roots, drops edges left dangling, and shows: `Showing 200 of N nodes — oldest/lowest-degree pruned.`
- Dragging a node pins it where you drop it. On reduced-motion system settings, layout animation and node dragging are disabled.

**Flow view** (layered diagram):

- Columns run left to right: seed entity → relation predicate lanes → directly connected entity cards → **second hop** cards. The seed follows whichever entity you last focused.
- **2nd hop** checkbox is **on by default** (fetches 2 hops, otherwise 1 hop, with edge budget 300). At most **80** first-hop target cards and **14** second-hop cards are drawn, with a note when more exist.
- **Trace path:** choose **From** and **To** dropdowns (defaults to seed and first target) and click **Trace path** to find a shortest undirected path up to **4 hops**. A strip shows `Path (N hops):` with direction-aware arrows, path cards and edges are highlighted, and unrelated ones dim. **Clear trace** resets it. If none exists: `No path found between these entities within 4 hops.` Tracing is disabled while From equals To or empty.
- Clicking or pressing Enter/Space on an entity card makes it the new seed and updates Entity details.

### Entity details and identity tools

When an entity is selected (or you open **Details** on phone):

- **Header:** colored type badge, display name, and human type label.
- **Connections (N):**
  - **+ Merge list** / **✓ In merge list** toggles this entity in the merge selection.
  - Each neighbor shows its name (click to focus that neighbor) and its relation label(s) plus `×N` when more than one evidence occurrence backs it.
  - Neighbors of the **same entity type** have a checkbox (`Include <name> in merge`) so you can add related same-type candidates directly.
- **Documents (total):**
  - Lists documents that mention the entity **through its canonical mention links** — so documents that used a folded alias spelling still appear under the survivor.
  - Loads **50** documents initially, with **Load more** for further 50-document pages and an exact distinct total count. Click a document title to open it in Document view. Load failures show an inline error message.
- **Identity actions:**
  - **Unmerge** — shows inline confirmation `Undo the merge on this entity?` with **Yes, unmerge** and **Cancel**. This reverses a prior merge of an **already-merged alias** back into its own canonical node using the saved merge snapshot (mentions, edges, provenance, and alias keys restored) and logs it in Activity. On a node that is *not* a merged alias, the server answers not found and an error is displayed under Identity.
  - **Rename...** — opens **New display name for this entity** with **Save** and **Cancel**. Rename changes only the visible label, never the entity id, mentions, or edges, and locks the name so later re-ingestion does not overwrite it. Saving an **empty/blank** name clears the override and shows the normalized value again.
  - **Split into two...** (Advanced only) — decomposes one fused node into two linked nodes. If the normalized value ends in a number (e.g. `Muenchen 222`), it pre-fills Part A = text before the number, Part B = the number, Part B type **Postal code**, and edge `HAS_POSTAL_CODE`; otherwise Part A = full value, Part B type = source type, and edge `RELATED_TO`. You can edit **Part A**, **Part B value**, **Part B type**, and the edge predicate, then click **Split**.
    - Rules: both parts must be non-blank and different; Part A must keep the source entity type. Part A absorbs the fused node's mentions and edges, the fused node folds into Part A, and Part A is linked to Part B with the original mention documents as evidence. **Cancel** closes the form.

### Uniting duplicates directly from Graph view — and what happened to Merge basket

The old **Merge basket** panel is **removed**: there is no basket sidebar on laptop, no **Basket** tab on phone, and no **Send to basket** button. Instead, selection happens inline with a temporary bar:

1. Tick **checkboxes** in the entity browser (you can change type or search filters between ticks — previously ticked entities stay selected), or use **+ Merge list** and same-type neighbor checkboxes in details.
2. A bottom bar (**Selected entities to merge**) shows **N selected**, **Clear** (empties selection), and **Unite N into one**.
   - Unite stays disabled for fewer than 2 entities or if types are mixed. Mixed selections show: `Mixed types only — select just one type (e.g. G for places, Z for postal codes).`
3. Clicking **Unite N into one** opens the shared **Unite selected entities** dialog:
   - Radio cards for every candidate showing label, type, normalized value, and document count where known. Pick which record **survives**.
   - **New node name** field pre-filled with the survivor's label (follows your survivor switch until you edit it). You can type any display name.
   - A status box:
     - mixed types: `Different entity types selected (...)` and **Unite into one stays disabled**;
     - person names with clearly different given names: a `Possible different people: ...` warning — this is **advice, not a block**;
     - otherwise: `All selected names look compatible.`
   - Required acknowledgement checkbox: **I checked that these records belong to the same real-world entity**.
   - Click **Unite into one**.
4. Server rules and result:
   - **2 to 50** distinct nodes of **one entity type**, all in your tenant, processed in **one transaction** for that unite. Prior merge chains resolve to surviving roots first; selecting only one distinct root or mixed types returns **400**.
   - The other nodes fold into the survivor as **aliases**: their old names remain searchable and future mentions of those names resolve to the survivor. A custom display name is kept verbatim and protected from automatic renaming.
   - Soft mismatch warnings from the server are returned alongside the result.
   - In Graph view, merged-away nodes and their edges are removed from the canvas, the survivor label updates and reloads, and a **5-second Undo toast** appears (pauses on hover):
     - **Undo** splits each folded alias back out using merge lineage and, if a custom name was set, restores the survivor's previous display name.
   - Note: Unmerge in details reverses the specific merge that folded that alias; it does not tear down unrelated later merges.

---

## 3. Duplicates inbox (`#/graph/duplicates`)

Duplicates inbox works on **canonical person nodes**. Two other entity types do not appear as person groups: organizations with identical normalized keys are folded separately by the automatic pass (see below), and candidate pair review inside Duplicates inbox comes from the person-resolution dry-run.

### Simple mode: read-only statistics

Simple mode shows **Duplicate statistics** only:

- **Remaining proposed duplicate groups** (big number) with `N variants · M person nodes`.
- **Variants outside suggested survivor**.
- **Documents touching groups**.
- **Other candidate pairs**.
- **Family hint groups · pairs**.
- An explanatory line that reviewing and merging is in Advanced mode, and a **Switch to Advanced mode** button. If opening the page auto-united qualifying groups, an info box reports how many groups and variants were auto-united.

There are **no** merge, approve, or reject controls in Simple mode. (Opening Duplicates still lets the automatic pass run on the server — the Simple screen simply does not expose review buttons.)

### Advanced laptop layout: two sections, no Basket

Header chips show **person nodes** and **proposed groups**. Header controls:

- **LLM check on uncertain pairs** checkbox — **off by default**. Turning it on also runs a model-adjudicated preview for uncertain review pairs and merges that review list into the page. Model adjudication is only available to **editor+** callers and falls back to deterministic suggestions when no adjudicator is configured or allowed.
- **Refresh dry-run** button — despite the label, this runs the **auto-unite pass** first (same as opening the tab) and then reloads remaining groups and pairs. If auto-unite is busy or unavailable, it falls back to a pure read-only preview so you still get the list.

**Section 1 — Proposed duplicate groups (N)**

These are the high-confidence Tier-A clusters **left over** after automatic uniting (for example groups with 3 documents or less, or survivor share of 70% or less, or unsafe/ambiguous subset matches). Subtitle says *nothing changes until you click Unite* for the groups displayed here.

- **Order by** dropdown (remembered locally in this browser):
  - Default (server order)
  - Variants (most first) / Variants (fewest first)
  - Documents in group (most first)
  - Documents on survivor (most first)
  - Name (A–Z) / Name (Z–A)
- Each group card shows a **tick box**, title, `N variants · <method labels>` (Token match, Subset, OCR typo, OCR near, Fuzzy), and **Unite this group** (opens the shared Unite dialog with that whole group and your chosen survivor).
- Inside the group, each variant is a **survivor radio row** showing label, **Suggested survivor** badge for the suggested root, `N docs`, and the raw normalized value. Changing the radio changes which node survives; it does **not** merge by itself.
- **Batch bar:** **Select all groups** checkbox, status text (`N group(s) ticked — each merges into its own survivor` or hint text), and **Unite selected groups (N)**.
  - Clicking batch Unite opens a confirmation dialog explicitly stating: *Each group merges into its own chosen survivor. Groups do NOT merge with each other.*
  - Confirming runs the groups one after another with button text `Uniting group i of N…`.
  - Afterwards groups reload, tick boxes clear, and **one combined 5-second Undo toast** covers all aliases folded by the batch. If some groups fail, an error line reports `X group(s) succeeded, Y failed` with the first couple of reasons.

**Section 2 — Other candidate pairs (N)**

Fuzzy or ambiguous person pairs that need a human decision — never auto-merged by the background person pass.

- Pairs show a checkbox (all **pre-checked** after a normal load/refresh), direction `alias → canonical`, match-method chip and score (two decimals, e.g. `0.85`), plus per-row **Approve**, **Approve & name…** and bulk buttons:
  - **Approve selected (N)** — merges checked pairs via bulk approve (up to 100 items per call). On success shows a **5-second Undo** toast for the approved merges and notes any skipped items. Per-row **Approve** unites immediately with the cleanest plain label (no dialog) and offers the same Undo.
  - **Approve & name…** — appears per row, and also at the top when **exactly 1** pair is checked. Opens the Unite dialog so you can pick direction and name before merging.
  - **Reject selected (N)** — rejects checked pairs. A rejection is stored for the **direction-independent normalized pair of names** and is **never suggested again**, in either direction, even after a graph rebuild. The status line confirms: `Rejected N pair(s)... Rejected pairs will not be suggested again.` **Rejections have no Undo toast** (only merges do).

### Phone Advanced layout (Option B): Groups and Pairs tabs

On screens **640 px or narrower**, Advanced Duplicates uses an open, borderless layout:

- Top context line `Knowledge Graph › Duplicates inbox`, then underline tabs **Groups (N)** and **Pairs (N)**. **There is no Basket tab.**
- Any auto-unite from the load shows `Auto-united N group(s) (M variants) · logged in Activity`.
- **Groups tab** — one group card at a time:
  - `Group i of N` and a **Rename** / **Done** toggle. Rename reveals a **New node name** input for the name to give the united node.
  - Current name in large text (when not editing), match methods and `N documents in group`.
  - **Variants — choose survivor** radio list: each row shows variant name (`· suggested` marker for the suggested survivor) and `N docs (P%)` share of group documents. Note: *Old names remain searchable as aliases.*
  - Bottom action bar: **Skip ›** (moves to next group in the deck, disabled when only one group remains) and **Unite N into one** (unites the whole current group into the chosen survivor with the displayed name, directly without a second modal). The name must be non-blank.
- **Pairs tab** — one candidate pair card at a time:
  - `Pair i of N` and **Swap** (`Swap merge direction`) to flip which side survives.
  - Shows `<folded label> folds into <survivor label>`, **Match method**, and **Score**.
  - **Rename & merge…** opens the full Unite dialog for that pair (choose survivor, edit name, tick acknowledgement).
  - Bottom action bar: **Skip ›** (next pair, disabled at ≤1 pair), **Reject** (persistent rejection, same rule as laptop), and **Approve** (unites immediately in the shown direction).
- Merges on phone also show the **5-second Undo toast**; Undo splits the folded aliases and restores the prior survivor name where applicable.

### Automatic duplicate resolution: exact rules

Automatic person uniting is designed to touch only very high-confidence groups. **Both** thresholds must be strictly exceeded:

1. **Group document support > 3 — i.e. at least 4 documents** across the whole group (suggested survivor documents + alias documents summed). It is **not** `>5`. For example, a survivor with 3 documents and an alias with 1 document gives 4 total (75% on survivor) and can qualify; 3 total documents can never qualify.
2. **Survivor share > 70% (strictly greater)** of group documents on the suggested survivor. Exactly 70.0% (e.g. 7 of 10) does **not** qualify; 3/4 = 75% does.
3. **Safe Tier-A match methods only:** all cluster methods must be exact clean token-set matches, unambiguous proper token subsets without any token of 2 characters or fewer (smaller side at least 2 tokens, not ambiguous between incompatible larger names), or qualifying OCR-typo matches (score 0.82 branch, one differing token pair of length ≥4 that is either a digit/letter OCR confusion or in the surname position — given-name typos like *alexandru/alexandra* stay in review). `ocr_near`, trigram fuzzy, and near-similar pairs are **never** auto-united.
4. **Per-alias defense-in-depth check and rejections:**
   - Every candidate alias is re-checked directly against the survivor before folding (not just through transitive cluster links).
   - If **any** pair among the survivor and folded aliases is on your rejected-pair list, the group does **not** bypass that rejection: unsafe/rejected aliases are excluded and a group with internal rejected links is skipped. Planning also prevents a chain of merges from bridging two components that contain a rejected pair.
5. **Batch cap and survivor name:** at most **100** groups per pass, ordered by **highest survivor share**, then **most group documents**, then canonical id. Uniting picks the cleanest person display label (penalizing titles, initials/dots, digits, and overly long glued tokens) and folds aliases in atomic chunks of at most 49 via the normal lineage-recording path.

One group failing to merge is logged and counted as failed while the rest of the pass continues.

### Automatic organization folding

Right after each backend scheduled/untracked person auto-merge pass, a separate pass folds **obvious organization duplicates**:

- Two canonical organization nodes qualify when their text — lowercased, `ß`→`ss`, diacritics stripped, spaces and punctuation removed — produces the **same alphanumeric key of at least 6 characters that is not purely digits**. Short abbreviations and numeric codes never merge on this rule.
- Survivor choice: cleanest readable label first, then shorter normalized value, then stable id.
- Each fold uses the normal reversible merge (lineage saved, undoable via split/Unmerge), up to **200** pairs per run. If organization folding errors, the person auto-merge result is still kept and the error is only logged. Organization folds write merge lineage and server logs; unlike person auto-unites they do **not** create per-group automatic-merge Activity entries.

### Timers, environment settings, and concurrency

Automatic merging runs **inside the backend API process** (a daemon scheduler thread, enabled by default — not a separate worker job). It iterates the tenants configured in backend tenant tokens, one due tenant at a time:

| Setting / constant | Default | Meaning |
| --- | --- | --- |
| `DOKTOK_KG_AUTO_MERGE` (`kg_auto_merge`) | `true` | Master switch for scheduled background auto-merge. When off, the scheduler thread does not start. |
| `DOKTOK_KG_AUTO_MERGE_INTERVAL_SECONDS` | `60` | Base interval in seconds between passes after a normal run. |
| First run after startup | ≤ **10 s** | Initial next-run time is set to now + `min(10 s, base interval)`. |
| Slow-pass backoff | **180 s (3 min)** | If a pass takes **more than 30 s**, the next interval becomes 180 s; otherwise it returns to the base interval (60 s by default). |
| Busy skip retry | **15 s** | If a pass is skipped because another resolution pass holds the lock, it is retried 15 s later without recording an error. |
| Scheduler tick / run cap | **1 s** loop tick, **100** groups | Loop wakes every 1 s to check due tenants; manual auto-merge endpoint accepts thresholds within safe bounds and `max_groups_per_run` 1–200 (default 100). |

- **No overlapping runs:** a non-blocking process lock guards resolution. Manual auto-merge, dry-run preview, or full resolution requests that collide with an active run return **409 Conflict** (`an entity resolution run is already in progress`). Background passes skipped as busy simply reschedule.
- A separate worker flag `DOKTOK_KG_ALIAS_FOLD` exists for prefix alias folding and is **disabled by default** (and non-person only when enabled); it is separate from automatic person duplicate uniting.

### Audit / Activity history and Undo

- Every merged **person group** from an automatic pass writes **one Activity audit entry** (`entity.auto_merged`) with a readable description (`Auto-united N variants into "..." (X docs > 3; Y% survivor > 70%)`) and structured details: survivor id/label, previous display name, alias ids and labels, document support, survivor share, thresholds used, trigger (`schedule` vs `duplicates_inbox`), actor (`kg-auto-merge-worker` for scheduled runs or your user identity for manual triggers), and that it is reversible via split. A pass that merges **zero** person groups writes **zero** such audit entries.
- Manual unites write an `entity.merged` Activity entry naming the survivor and folded names; splits/unmerges and undos write `entity.split` entries; family confirmations, dismissals, focus list additions/removals, and pair rejections also write their own audit events. Open the main **Activity** menu item to browse them.
- Merges are **reversible by lineage**: split restores the exact mentions, edges, provenance rows, and alias keys that belonged to that merge, so an Undo does not rip apart later unrelated merges. Alias surface forms remain searchable.

### The progress line on Duplicates and Overview — exact behavior

There is **one thin 2 px line at the bottom border of the app header**, and it is deliberately scoped:

- **Shown only** while you are on **Knowledge Graph → Duplicates inbox** (`#/graph/duplicates`) **and no document is open** on top of it.
- **Not shown on Overview** (Overview has no auto-merge top progress bar), Graph view, Family hints, or inside the body of Duplicates inbox itself. There is no separate in-panel progress bar in Duplicates.
- **Appearance:** a **dim amber** hairline anchored at the right edge. As time passes toward the next scheduled auto-merge call, it **shrinks right-to-left from full to empty** across the current interval (60 s normally, 180 s after a slow pass).
- **Numbers live in the hover tooltip / keyboard-focus label** (and screen-reader `aria-valuenow` percent):
  - Counting down: `Next auto-merge in Ns · interval 1 min` (or `interval 3 min` after a slow pass).
  - While a pass is running: `Auto-merge running now · next countdown after finish · interval ...`.
  - If disabled or no next run scheduled: zero width and `Automatic merge paused or disabled`.
  - Before status first loads: `Checking auto-merge schedule…`.
- **Polling:** a single shared poller fetches schedule status every **2 seconds** while at least one subscriber exists (immediately handing cached state to new subscribers). Transient poll failures keep the last known line state instead of flashing errors.
- **Automatic refresh after a background pass:** in **Advanced mode** with Duplicates inbox open, when a poll sees a changed *last scheduled finish* timestamp, the panel silently reloads groups using a **read-only dry-run** (so it never triggers a second merge on top of the background one). Your current survivor choices and tick boxes are kept for groups and pairs that still exist.

### Automatic vs one-time KG hygiene cleanup (`kg_hygiene`)

Two things get mixed up easily:

- **Automatic and UI-visible:** normal ingestion processors already apply title/name cleaning, PLZ splitting, employment-evidence checks, model predicate exclusions (`RELATED_TO`, `HAS_POSTAL_CODE`), and self-loop blocking. Scheduled backend auto-merge handles high-confidence person groups and obvious organization folds. The UI offers Unmerge, Rename, Split into two, batch group/pair decisions, and family triage.
- **CLI-only one-time cleanup (no UI button, no HTTP endpoint):** `doktok_api.kg_hygiene` is a command-line cleanup/backfill tool run by an operator inside the backend container. It is **dry-run by default** (prints planned counts, writes nothing). Only `--apply` writes changes: organization folds first, person auto display labels and name-part metadata next (in batches of 500, never overwriting manual names or adopting different-token OCR spellings), and finally historical edge cleanup (deleting old self-loops and non-`manual_family` `RELATED_TO` noise, and keeping/reclassifying/dropping `EMPLOYED_BY` edges by their stored evidence). It can be scoped with `--tenant <id>`. See the architecture document for exact operator commands.

---

## 4. Family hints (`#/graph/family`)

Family hints answer a different question from duplicates: **two different people who share a surname**, and might be related — versus **one person written two ways**, which belongs in Unite.

Hints are **weak `? Hint` suggestions, never facts**:

- Built at read time from **canonical** (unmerged) **person** nodes whose parsed surname (`family_name`, at least 2 letters and only stored on multi-word person names) is shared by **at least 2 people**, grouped case-insensitively.
- A shared surname **never** creates a merge suggestion by itself, never links people automatically, and never creates a surname node.
- Pairs already **confirmed as family** (a manual family link) or marked **Not family** (dismissed) are excluded from the review list, and surname groups where *every* pair is resolved are omitted. Automatic/model edges never hide a family hint.

### Simple mode: read-only Family statistics

Simple mode shows **Family hints** with the note `Shared-surname hints — a weak signal, not a fact.` and three numbers:

- **Undecided pairs** (excludes hidden and non-focus pairs),
- **Surname groups with hints**,
- **People involved**.

If a focus list is set, a line says `Filtered to N focus person/people.` Below that is a note that confirming or dismissing is in Advanced mode and a **Switch to Advanced mode** button. There are **no** triage buttons and **no** focus-list editor in Simple mode.

### Advanced mode: Focus people box

The **Focus people** card (`N listed`) limits hints to people you care about — useful on big family corpora where one surname matches dozens of strangers.

- Help text: *Only show hints related to these people — close spellings and partial names match too. Empty list shows all shared-surname hints.*
- **Scope: per tenant, shared across users in the same tenant** — unlike document favorites and chat buckets, which are per user. Anyone in the tenant sees the same focus list; only **editor+** users can add or remove entries.
- **Entries are chips**, sorted by label, each with a **×** remove button (`Remove <label> from focus list`):
  - **Linked chip** (picked from the graph): tooltip *Linked knowledge-graph person*; stores the person's entity id.
  - **Text pattern chip** (typed directly): tooltip *Name / partial-name pattern*; stores only the text label.
- **Adding:**
  - Type up to **120 characters** in `Name, partial name or surname…` and click **Add** or press **Enter** to add as free text.
  - While you type (after a **200 ms** pause), DokTok suggests matching graph **person** nodes (`Pick from knowledge graph to track exact person:`), fetching up to **6** candidates and hiding ones already in the list by id or identical label. Clicking a suggestion adds it **linked to that exact person**.
  - Validation: blank/whitespace labels return **400**, linking a non-person node returns **400**, unknown entity id returns **404**, unknown focus id on removal returns **404**. Adding a label or linked target already present updates the existing entry rather than duplicating it (case-insensitive label uniqueness per tenant).
- **Removing:** click **×** on a chip. If removal fails, the chip list reloads from the server and an error shows.
- **What happens immediately after Add or Remove:** DokTok refetches family suggestions filtered by the new list and clears any locally remembered optimistic "dismissed" or "confirmed" rows so old screen state cannot keep obsolete hints hidden or shown.

### How focus names match candidates

All matching is deterministic — **no AI call** — and matches if a hint pair touches **at least one** focus entry:

- **Text entries:**
  - Lowercase and fold diacritics (`ß`→`ss`, single-character accent folding such as `ü`→`u`, `ä`→`a`, `ö`→`o`), strip punctuation separators, and drop common titles/honorifics (`frau`, `herr`, `herrn`, `dr`, `med`, `prof`, `mr`, `mrs`, `ms`, `dipl`, `ing`, `mag`, `dent`, `jur`, etc.).
  - **Exact or partial (subset) match:** all focus tokens must be present among candidate tokens, **or** every focus token is covered by a distinct candidate token. A candidate name that is a subset of the focus label is also accepted only if the candidate has **at least 2 tokens** (so a single surname in focus like `"Hanga"` does match `"Lucian Hanga"` via focus-subset, while tiny reverse fragments do not slip through).
  - **Initials:** a **1-character token in the focus entry** prefix-matches a longer candidate token (so focus `"K Aigner"` matches `"Kirsten Aigner"`). The reverse never happens: full focus name `"Magdalena"` does **not** match candidate initial `"M"`.
  - **Small spelling variants (OCR typos):** only for tokens of **at least 6 characters** — edit distance **at most 1** for 6-character tokens (e.g. `Cotirlea` vs `Cortirlea` is 2 letters difference, so it does not pass here; `Cotirlea` vs `Cotirleia` differs by 1 and does) and **at most 2** for tokens of **7 characters or more**. Shorter names like `Hanga` vs `Hanna` (5 letters) must match by exact token rules instead.
- **Linked entries (from graph suggestions):** match **only that exact linked person identity** (following merge resolution to the surviving canonical node). They **never** fall back to fuzzy label matching against a different node, so an entry linked to one person cannot drift onto a namesake.

When the focus list is **non-empty**, the server marks the allowed pairs on each group (`focus_pairs`) and drops groups with none. Hints that no longer match a changed focus list **disappear from both the rendered cards and Simple-mode counts** right away. Stored **Not family** dismissals are *not* deleted by filtering — they stay saved and simply stay hidden if that pair ever becomes relevant again. When the focus list is **empty**, all undecided surname hints are returned.

### Possible family cards and the three decisions

Under **Possible family** (`? Hint` pill) you see a caveat: *People who share a surname. A weak hint, not a fact — a shared surname is not a family. Not family hides the hint; Family links them; Same person merges them into one node.*

- Cards are grouped by surname (`N people`), with pair rows sorted by display name. Up to **4 pairs** show per card; larger cards show **Show all N pairs** / **Show fewer**.
- If nothing is left to review (or all hints are filtered out), the panel shows `No shared surnames — no family hints to review.`

Each pair has three buttons (disabled only while a Family confirm on that pair is in flight):

1. **Not family** (left, red style):
   - Hides the row **immediately** on screen and saves a direction-independent pair dismissal on the server (repeating it is harmless). The pair will not be offered again, even after graph changes.
   - Asserts **nothing** in the graph (no edge is created) and shows **no Undo toast**. (If the background save request fails, the row stays hidden locally until a refresh or Rescan reloads server state.)
2. **Family** (middle, accent style; shows `Confirming...` while saving):
   - Confirms a human family link: creates one symmetric `RELATED_TO` edge with manual-family provenance between the two canonical person nodes (direction A→B or B→A maps to the same edge, so confirming is idempotent) and records a family-relation Activity entry.
   - Never touches entity identity or merges them. Confirming rejects linking an entity to itself (**400**), unknown nodes (**404**), or non-person nodes (**400**).
   - On success the row shows **`✓ Related — confirmed`** and a focused **View in graph** button. Clicking **View in graph** switches to **Graph view** (`#/graph`) seeded with the first person of the pair. After the next server refresh (or Rescan), confirmed pairs are already excluded server-side.
   - If confirm fails, an inline error appears on that row and the buttons stay usable.
3. **Same person** (right):
   - Opens the shared **Unite selected entities** dialog for the two people, pre-selecting the longer label as suggested survivor (you can switch survivor and edit **New node name** freely). As with any Unite, you must tick **I checked that these records belong to the same real-world entity**; name-mismatch warnings are advisory.
   - Confirming **merges one person node into the other** — it does **not** add a family `RELATED_TO` edge. Old names stay searchable as aliases.
   - The panel immediately removes the merged-away node from its groups (and drops groups left with fewer than 2 members), then refetches fresh groups from the server. If that refetch fails, the optimistic removal stays in place and **Rescan family hints** can retry it.
   - A **5-second Undo toast** (`United into "<name>" (N merged).`, with a countdown drain bar and pause on hover) offers **Undo**:
     - Undo splits every folded alias back out (skipping any already split), restores the survivor's previous display name (best effort), closes the toast, and refetches hints.

### Rescan family hints — when and why to click it

Merging duplicates in **Duplicates inbox** or **Graph view** changes the graph elsewhere. Family hint groups are computed from **current canonical** person nodes, so merges collapse surname groups and pair lists, but an already-open Family tab does **not** automatically watch other tabs for merges.

- Click **Rescan family hints** (in the Possible family header; shows **Rescanning…** and is disabled while loading or rescanning) to:
  1. Refetch fresh suggestions from the server, which already excludes merged-away nodes, dismissed pairs, confirmed-family pairs, and pairs outside your current focus list.
  2. Clear local optimistic hidden/confirmed sets and any inline error from earlier clicks so server truth drives the screen.
  3. Show a status line: `Rescanned from current graph — N pair(s) to review.` (or the error message if the fetch failed, after which the button is enabled again for retry).
- Completing **or undoing** a **Same person** merge inside the Family panel also refetches automatically, as does adding/removing focus people. Manual **Rescan** is the recovery button when you merged elsewhere or an automatic refresh failed.

---

## 5. Known limitations, open tickets, and related notes

- **Simple-mode auto-unite banner wording:** after Simple Duplicates auto-unites groups, its green/info banner currently says `rule: >5 docs, >70% on survivor` and omits the Activity note. That text is a stale label: the enforced server rule is **more than 3 documents (at least 4)** and **strictly over 70%** survivor share, and automatic person merges **are** logged in Activity (and shown as `4 or more documents in group and >70%` in the Advanced banner).
- **Focus list vs favorites scoping:** the Family focus list is **tenant-wide** (all users in the tenant share it). Do not use it to store private per-user watchlists.
- **Viewer experience:** viewer role can read graph and review pages, but action buttons are not all hidden in the UI — pressing one triggers a server write that fails with **403**, surfaced as an inline error or rolled-back state.
- **Group fetch caps:** Family hints requests **100** surname groups per fetch and has no group pager, so groups beyond that server-filtered page wait until earlier ones are resolved or focus narrows the list. Duplicates proposed clusters come from the resolution planner without a 100-group page cap (candidate pair proposals inside the planner are capped at 25,000). The bulk pair-decision endpoint accepts at most **100** items per call — if more than 100 candidate pairs are checked at once, Approve/Reject returns a validation error (422) shown on screen, so narrow the batch first.

### Open GitHub issues relevant to this area

These are **open** issues — do not treat their unchecked items as shipped. (The specific KG and favorites review bugs from #1206/#1207/#1211/#1226/#1227 are already **closed**, even where parent epic #1195 still shows unchecked boxes.)

- **[#848](https://github.com/lucianhanga/doktok-ng/issues/848) — Responsive UI / PWA epic (open umbrella):** still has unchecked items for Knowledge Graph small-viewport fit/control collapsing and the per-view Story 5.3 rework pass. Much of phone Graph sheets and Duplicates Option B has already shipped; remaining epic scope is tracked there.
- **[#1032](https://github.com/lucianhanga/doktok-ng/issues/1032) — Tab-by-tab UI/UX optimization epic (open umbrella):** item 3 (Insights / Knowledge Graph / Duplicates UI pass) and cross-cutting phone shell items are still unchecked; treat concrete UI changes as needing a child issue first.
- **[#1175](https://github.com/lucianhanga/doktok-ng/issues/1175) — `no_egress` offline enforcement leftovers (open):** item 3 covers explicit worker GLiNER offline weight flags (`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`) so local NER model loading cannot attempt network downloads when weights are pre-baked.
- **[#1335](https://github.com/lucianhanga/doktok-ng/issues/1335) and [#1336](https://github.com/lucianhanga/doktok-ng/issues/1336) — Document / money near-duplicates (open):** SimHash near-duplicate *document* fingerprinting and money-amount data-quality/chair-duplicate cleanup are **not** entity-graph person duplicates and are **not** shown in this Duplicates inbox today.
- **[#769](https://github.com/lucianhanga/doktok-ng/issues/769) — Native mobile client epic (open):** its M4 Insights plan currently omits knowledge graph on native phones. Phone **web** browser layouts described in this manual are implemented and separate from the native React Native app.

## Further reading

- [Architecture: Knowledge Graph, duplicates, and favorites](../architecture/knowledge-graph-duplicates-and-favorites.md)
- [Knowledge-graph entities: model and particular cases](../architecture/knowledge-graph-entities.md) — deep reference on node identity, merges, and KAG linking (some UI route/basket/background-merge passages predate current screens; this manual reflects current UI).
- [Favorites manual](favorites.md)
- [Documents and Search manual](documents-and-search.md) — Simple selection banner, bulk tools, and document list star markers.
- [Chat and Voice manual](chat-and-voice.md) — source document buckets and ratings in chat.
