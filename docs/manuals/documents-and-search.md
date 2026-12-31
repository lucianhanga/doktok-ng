# Documents and Search — User Manual

How to browse, filter, select, inspect, and maintain documents in DokTok NG. The detailed rules
are also specified in the OpenSpec contracts for
[`document-library-search`](../../openspec/specs/document-library-search/spec.md),
[`ingestion-ocr`](../../openspec/specs/ingestion-ocr/spec.md), and
[`activity-and-audit`](../../openspec/specs/activity-and-audit/spec.md).

## Getting around

- **Laptop / desktop:** click **Documents** in the top menu, or open `#/documents`. Direct links
  such as `#/documents?doc=<document-id>` open a specific document's detail view.
- **Phone:** **Documents** is one of the three main bottom-nav buttons (next to **Overview** and
  **Chat**). Other sections, including **Tags** and **Activity**, are in **More**.
- **Simple vs Advanced:** the header mode toggle switches between **Simple** (minimal primary
  controls) and **Advanced** (full columns, reprocessing tools, tile field choices). Your mode and
  Documents preferences are remembered on the device. URLs with explicit filter parameters take
  precedence over saved preferences, so shared/bookmarked filter links reproduce the same view.
- **Deep-link presets:** Overview tiles and categories can send you straight to a pre-filtered
  Documents view (for example `Needs attention` or a specific category).

## Getting documents into the library

You can drop files onto the upload area on the **Overview** tab, or drag files anywhere onto the
browser window — a full-screen drop overlay appears and routes the files to the same uploader.

Upload limits (defaults, configurable by an operator):

- **At most 101 files per batch.** More than that refuses the whole batch so you can split it up.
- **At most 40 MB per file** at the upload endpoint, enforced while streaming (an upload batch
  body cap of 4,040 MB also applies).
- Hidden dotfiles, Office `~$` lockfiles, `.part` files, and empty files are rejected individually;
  the rest of your batch still uploads. If a filename already exists in the intake folder, the new
  upload is given a unique suffix and never overwrites the existing file.
- At most **4 upload batches** are written at once; a fifth simultaneous batch gets HTTP 429 with a
  retry-after hint and can be retried after a few seconds.
- After upload, a background worker checks content type and size (default pipeline limit **200 MB**
  and **500 pages** per PDF), deduplicates by content hash, runs text extraction or OCR, and then
  runs enrichment features. Dangerous types such as archives and executables are quarantined rather
  than processed. Network scanners can also deliver files through the LAN SMB drop share (see
  [drop-folder-scanner.md](../operations/drop-folder-scanner.md)).

**Roles:** viewers can browse, search, preview, and download. Uploading, editing tags/notes/metadata,
re-ingesting, rotating, reprocessing, and deleting require the **editor** or **admin** role (the
server returns 403 for viewer write attempts).

## List view vs Thumbnails view

The default view is **Thumbnails**, newest imported first. Switch views:

- **Advanced desktop:** the **List / Thumbnails** tabs above the toolbar. In List view you also get
  column show/hide and column reorder controls and `Select all loaded` options.
- **Simple (any device):** the **Layout** icon button opens the view band with three choices:
  - **List view** (list icon)
  - **2 per row** (grid icon) — two thumbnail cards per row
  - **1 per row** (rows icon) — one wide card per row
- **Advanced phone / touch layout:** the **Layout** button opens the same List / 2 per row / 1 per row
  segmented control, plus tile field checkboxes.

The 1-or-2-per-row choice is stored separately under `doktok.docs.phonePerRow` (default **2**) and is
used by Simple thumbnails and phone thumbnails. On desktop Advanced thumbnails, column count instead
follows the **S / M / L** thumbnail size selector and window width; an optional **Fields** popover
lets you toggle **Summary**, **Authored date** (document date), **Acquired date** (import time), and
**Filename** on tiles.

### What each view shows

- **List view (Simple):** a selection checkbox, **Document** (title link, favorite star, failed-file
  info block when failed), **Category**, **Document date** (with an info note that this date comes
  from the document's content and is not the ingest time), and **Status** (health label).
- **List view (Advanced):** richer columns including processing badges, source file/type, entity and
  chunk counts, status, and a **Tags** column with clickable tag chips (up to 3 chips plus a `+N`
  overflow marker whose tooltip lists the hidden names). Rows can also be expanded for inline
  details (which show up to 4 tag chips).
- **Thumbnails:** a first-page WebP preview (a file-type glyph like `PDF` or `IMG` is shown until the
  thumbnail feature has rendered one, or if the preview fails to load), title, status dot/badge,
  favorite star, feature badges, tag stack, and — in Advanced — quick actions such as Edit tags and
  reprocess, plus optional summary and date/filename fields.

## Search box, token autocomplete, and chips

The **Search documents** box searches **title, original filename, extracted entity/keyword tokens,
and note text** — it is a metadata/token filter for the library list, not the full-body semantic
search (for body-wide semantic search use the Search page or the quick-search palette). Typing is
case- and diacritic-insensitive (`fuhrerschein` matches `Führerschein`), and text queries commit
after a short debounce (300 ms). Multiple words must all appear somewhere across those fields.

### Token suggestions dropdown

When you type a prefix, a token dropdown queries the indexed-token suggestion service after about
180 ms:

- Shows up to **8 suggestions** at a time, each with its **matching document count** (for example
  `12 matching documents`).
- Ranks exact and prefix matches first, then substring and known synonym/alias forms (such as
  `ue` spellings like `Fuehrerschein`), and fuzzy matches for prefixes of 4 or more folded characters
  to catch small typos.
- **Narrows suggestions by already-selected tokens** and never suggests a token already chosen.

Keyboard controls:

- **Arrow Up / Down** (or Home / End while open) moves the highlight.
- **Enter** adds the highlighted suggestion as a token chip and clears the typed text so you can add
  another token.
- **Escape** closes the dropdown without changing filters.
- **Backspace** on an empty input removes the last token chip.

### Token chips and applied-filter chips

Selected tokens appear as chips inside the search input box (`token ×`). You can remove a token by
clicking its `×` or pressing Backspace when the input is empty. Removing the last token resets token
matching back to All (AND). Below the controls, an **Applied filters** row lists removable chips for
the text search (`Search: …`), each status, each category, each tag (`Tag: …`), **Needs attention**,
and **Unidentifiable**, with a **Clear all** link that resets them together. Token filters use All
(AND) semantics by default (a document must carry every token chip); the backend also supports OR
(`any`) matching and up to 20 tokens per request.

## Filters button and filter modal (Simple vs Advanced)

The **Tags** button (tag icon) and **Filters** button (funnel icon) are separate on purpose: tags are
managed and filtered through their own dialog and are not part of filter groups.

- **Filters button:** shows a count badge of active non-tag filter chips when filters are applied.
  On Simple and Advanced phone bars it is an icon button; on Advanced desktop it is labelled
  `⚙ Filters`.

### Filter modal in Simple

The modal header shows `Filters` and a **Simple** mode label. It contains three category-style
sections called filter groups:

1. **Category** — a `Filter categories…` search box plus checkboxes with each active category's
   document count. Selecting several categories matches documents in **any** of the selected
   categories (OR).
2. **Status** — checkboxes for `active`, `processing`, `failed`, `quarantined`, and `duplicate`
   (labelled Active, Processing, Failed, Quarantined, Duplicate). Leave all unchecked to see all
   statuses (the default list includes active and failed documents and any in-flight ones).
3. **Health** — two independent checkboxes:
   - **Needs attention** — documents with at least one **failed** processing feature (documents that
     are merely queued or running do not count).
   - **Unidentifiable** — documents flagged as having meaningless content despite extraction
     succeeding (see [ADR-0017](../adr/ADR-0017-unidentifiable-document-marker.md)).

Use **⚙ Groups** in the modal header to customize Simple:

- Check or uncheck which of the three groups appear in Simple, and use **↑ / ↓** to reorder them.
- **Reset defaults** restores the default order (Category, Status, Health) with all three visible.
- **Advanced always shows all groups** in your saved order and ignores Simple visibility toggles.
- Your group configuration is saved locally on the device.

Modal footer:

- **Clear all** clears draft non-tag filters inside the modal (tag selections are kept).
- **Cancel** (or `×`, or Escape) discards unapplied draft changes and returns focus to Filters.
- **Show N documents** shows the live count of matching documents for your draft choices; clicking
  it applies the filters and closes the modal. (Button text is `Show … documents` while counting.)

### Filter modal in Advanced

The modal header shows `Advanced` and there is no Groups customize button: all three groups
(Category, Status, Health) are always rendered. The same draft count, Cancel, and Clear all rules
apply. Sorting and tag filtering remain on the main toolbar rather than inside the modal.

## Tags button on the Documents tab

Clicking the **Tags** icon button opens the tag filter dialog (with a count badge showing how many
tags are selected):

- **Match selected tags:** choose **All** (default — document must have every selected tag) or
  **Any** (document can have any of them).
- **Filter tags…** search box narrows the list as you type (accent-insensitive).
- Each tag row shows a colored dot, the tag name, its document count, and a checkmark when selected.
  Clicking a row toggles it immediately (no Apply button needed).
- Footer has **Clear tags** (removes tag selections only) and **Done** (closes the dialog).

Selected tags also appear as `Tag: <name> ×` chips in Applied filters, and selecting a tag from a
document card's or list row's tag chip replaces the tag filter with just that one tag so you can
drill into it quickly.

## Sorting and paging

The **Sort** dropdown (Advanced) or **Sort** band/chips (Simple) offers eight orders:

- Newest imported (default) / Oldest imported — by when the file entered the system
- Title A–Z / Title Z–A
- Document date, newest / Document date, oldest — by the document's own content date
- Category A–Z / Category Z–A

Documents with no document date or category value sort last in both directions. Paging uses a
cursor rather than numbered pages: changing pages is stable even while new files arrive in the
background. The list loads pages of 50 and offers more via **Load more** (Simple/mobile load-more
or paging controls) and keeps polling for fresh status updates; if a background refresh fails, your
current rows stay on screen with a non-destructive retry banner. The panel also updates its URL hash
with `replaceState` so filter/sort links can be shared and Back/Forward restores filter URLs.

## Selection and bulk actions

Tick individual row/card checkboxes (Shift-click for range selection in list rows). Once at least one
document is selected, a bulk toolbar appears. Filters and list refreshes prune stale manual
selections so you never act on a hidden document by accident.

### Selecting all matching documents

- When all loaded documents are selected and more match the filters, an offer banner appears:
  **Select all N matching**.
- Selecting all matching fetches the full matching ID set from the server (same filters as the
  list), capped at **10,000** IDs. Above 10,000 it selects the first 10,000 and explicitly tells you
  `Selected the first 10,000 of … — too many to select all.` — it never pretends partial is all.
- In Simple, **Select all on this page** selects only the currently loaded page; **Unselect** clears.

### Simple selection banner

In Simple mode the selection toolbar offers management actions:

- **Tag** — opens the bulk tag dialog to **Add tags** or **Remove tags** using checkboxes, then
  applies in one request. Tag updates and favorite updates show a **5-second Undo toast**.
- **Favorite** — if all selected documents are already favorited, removes them from favorites;
  otherwise favorites them all. Favorites are personal to your user (or API token principal), not
  shared across all users.
- **Delete** — asks for confirmation (`Delete N document(s)? This cannot be undone.`) and then
  permanently deletes the selected documents, their derived data, and their stored folders.
- **Download** — downloads the selected documents **that are currently loaded on screen** (one
  request after another with a short gap; if you selected across pages and only some are loaded, a
  notice tells you only loaded ones were downloaded).
- Links: **Select all on this page**, **Select all N matching** (or the truncated-selection status),
  and **Unselect**.

### Advanced bulk toolbar (and phone bulk dock)

Advanced selection offers processing and destructive maintenance tools:

- **Tags…** — same add/remove tag dialog (Advanced desktop; also on the phone Advanced dock).
- **Reprocess feature…** dropdown + **Reprocess** — re-runs selected catalog features or groups:
  - Catalog features: **RAG index** (chunking + embeddings), **Entities & keywords**, **People & orgs**
    (NER), **Entity graph**, **Relation graph**, **Metadata** (title, date, location, summary),
    **Categories**, **Structured records**, and **Thumbnail**.
  - Group options chain related stages together so dependent data rebuilds automatically:
    - **Entities** group re-runs Entities & keywords and People & orgs and also resets the entity
      graph and relation graph so they rebuild in dependency order.
    - **Knowledge graph** group re-runs entity graph and relation graph (and resets failed upstream
      prerequisites outside the group so dependents do not stay stuck).
  - Failing features/groups in the selection are marked `needs attention (count)` in the dropdown; if
    exactly one feature is failing across the selection it is pre-selected for one-click reprocess.
- **Reingest selected** — after a confirmation prompt, re-extracts each selected document from its
  stored original under the **same document ID** (tags, notes, favorites, and links are preserved).
- **Delete selected** — confirmation prompt, then irreversible deletion.
- **Clear** — clears the selection.

For long selections, per-document reprocess/re-ingest/delete fan out from the browser with at most
**6 requests in flight** at once and show a `label: done/total…` progress count. When a bulk action
finishes, the selection is cleared; if some items failed, a **Retry failed (N)** button re-runs only
the failed document IDs without losing your active filters.

Other ways to trigger reprocessing:

- Click an individual feature or group badge on a card or in the Processing column (editor/admin
  only) to re-queue just that feature or group for that document.
- **Reprocess all** (Advanced Tools band on phone, or reprocess-all control): re-queues a chosen
  catalog feature or group for the tenant's active and processing documents.
- **Failed document reprocess button in the list:** failed documents have a direct Reprocess action
  in the Document cell. Normally it confirms and re-ingests from the preserved original. If the error
  code is `source_missing` (original lost on the server), it instead opens a file picker so you can
  upload a replacement file; once accepted, the old lost-source failed entry is deleted.

## Thumbnails, tags, and feature badges on cards

- **Tag badges** are soft-square neutral chips with a colored dot (theme-aware palette tokens). On
  thumbnails they are stacked at the top-right: **Small and Medium** sizes show up to **3** badges —
  ordered by specificity (tags used on fewer corpus documents come first, then A–Z) — plus a **`+N`**
  button that opens a popover with all tags. **Large** thumbnails show **all** tags without a `+N`
  cap. Clicking a tag badge filters by that tag and never opens the document.
- **Feature badges** summarize pipeline stages as short chips with compact labels (`text` for
  extraction, `rag` for semantic index, `meta` for metadata, `tags` for categories, `ents` for
  entities/keywords, `names` for people/orgs NER, `recs` for records, `graph` and `rel` for the
  knowledge/relation graphs, `thumb` for thumbnail), with ✓ done, running, and ✗ failed states.
  Entities + People/orgs roll up into one **Entities** group badge and Entity graph + Relation graph
  roll up into **Knowledge graph**, collapsing to the worst status inside the group; clicking a group
  chip reprocesses the group. Thumbnails cap visible feature chips by tile size (**S: 3, M: 4, L: 5**),
  collapsing extras into `+N` with an overflow popover. A thin stage meter / `Not processed yet`
  indicator summarizes progress on cards.

## Failed documents: size and failure info

When a document has status `failed`, both list and thumbnail layouts show a failure info block:

- **Facts line:** formatted file size (for example `1.4 MB`, or `size unknown` if the server cannot
  determine it; the list endpoint also fills missing size from the file on disk), page count when
  known and greater than 0, and primary category if present.
- **Human-readable reason:** codes map to labels such as `File too large`, `Unsupported file type`,
  `Too many pages`, `Render limit exceeded`, `Source file missing`, `Needs OCR`, `Indexing failed`,
  `Processing error`, or `Processing failed` when no code is set. Hovering the reason shows the full
  server error message if present.
- If a summary was generated, it appears underneath.

To find failed documents quickly, open **Filters** and tick **Status → Failed**. Failed documents
remain in the library list and are not silently discarded.

## Opening the document view

Click a document's **title** (list) or thumbnail/title (cards) to open the document view. The
underlying panel stays mounted (hidden) while you read, so your filters, scroll position, and chat
state survive and return intact when you close the detail view; the browser/system **Back** action
closes the detail or preview layer first instead of switching tabs.

The detail view has two layouts:

- **Laptop:** a page stage/canvas with pager and zoom plus an inspector panel with tabs:
  **Info** (default), **Text** (extracted text, with full text loaded on demand; the detail card
  initially carries a 4,000-character excerpt), **Entities** (named entities and keyword tokens with
  counts and a filter box), **Records** (only when structured records exist — per-currency totals,
  low-confidence filter, and paginated rows), **Activity**, and **Notes**.
- **Phone:** summary, **Document date** and **Location**, tags, and status/fact chips sit directly
  above the tab bar; tabs are **Content** (default), **Entities**, **Records** (if any), **Notes**,
  **Activity**, and **More** (Advanced only), with a fixed bottom bar offering **Preview**,
  **Open ↗**, and **⋯ More actions**. A back link (`← Back to documents`) returns to the list.

The header area also shows title rename controls (for editors), favorite star, status pill, and
warnings/banners (failed document banner, partial-feature failure banners, low-confidence notices).

## Preview, searchable PDF text layer, rotation, and re-OCR

### Previewing and downloading

- **Preview** (and **Expand ⤢** on the inline preview) opens the preview modal:
  - PDFs and Office documents converted to PDF render with **pdf.js** on a canvas plus a selectable
    **text layer** (no browser PDF plugin iframe). Zoom ranges from **60% to 250%** in 15% steps.
  - A **Text regions** toggle shows the OCR line boxes overlay so you can click OCR lines; the modal
    always opens in Document view.
  - If the normalized PDF fails to load it retries once with the original file, and if the PDF still
    cannot load it falls back to rendered page images.
  - Images (PNG, JPEG, WebP) preview directly; plain text and Markdown show their text. Other formats
    preview through their normalized PDF when one exists.
- **Open ↗** opens the file in a new browser tab; **Download** saves it. For scanned PDFs that have a
  normalized searchable PDF (`normalized/searchable.pdf` — original page images plus an invisible
  OCR text layer), Open and Download use that **searchable PDF variant** so the PDF text layer is
  preserved outside the app too. For born-digital or mixed PDFs (where some pages kept embedded text
  and others used OCR), the original PDF is the system document.
- Quarantined files or active web content (HTML/SVG/JS/XML) are always forced to download as
  attachments rather than rendered inline on the app's origin.
- **Mixed PDF note:** a mixed PDF's OCR text is searchable in DokTok's own index and Text tab, but the
  saved `normalized/` copy is the original PDF (only fully OCR'd PDFs get the overlaid searchable PDF
  text layer).

### Rotate right and Re-OCR

For documents of an OCR-eligible kind (PDF or image) by editor/admin callers:

- **Rotate right ↻** (Advanced Info buttons, or under **⋯ More actions** on phone and Simple)
  asks `Rotate 90° clockwise and re-process this document?` then rotates the source and re-ingests it
  in place. PDFs get a lossless page rotation flag (no re-rendering quality loss); images are rotated
  and re-encoded. The server API also accepts 180° and 270°. Rotation keeps the same document ID, so
  tags, notes, and favorites survive, but is refused (409) while features are currently running.
- Rotation safety limits: source file up to **64 MiB**, PDF up to **2,000 pages**, image up to
  **16,000,000 pixels**. Simultaneous rotations/re-ingests are limited to 2 at a time (20 per minute
  per tenant per action); excess requests get 429 with a retry-after hint.
- **Re-OCR** re-runs extraction/OCR from the original; **Re-OCR enhanced** exists in the menus and
  warns it is slower — see the known bug below about what it actually runs today.

## Editable fields and notes in the document view

Editable fields appear for editor/admin users (`canWrite`); viewers see `viewer (read-only)` and no
edit buttons, and server guards enforce the same rule.

### Title

Use the inline rename control next to the title (1–200 characters, non-blank). A manually renamed
title shows a **manual** badge and is **never overwritten** by automatic metadata generation on
reprocessing. Clicking **reset to auto** switches the title back to automatic mode but keeps the
current text on screen until the metadata feature runs again and derives a fresh title.

### Location and Document Date

The **only** manual metadata fields are **Location** and **Document Date** (along with **Title**
above); both appear in the Document date / Location rows (Info tab on laptop, directly above the
tabs on phone):

- Click the **pencil** icon (`Edit location` or `Edit document date`) to edit inline: Location is a
  text box (server limit 200 characters), Document Date is a calendar **date input** (`YYYY-MM-DD`).
  Press Enter or **Save** to save, **Escape** or **Cancel** to abandon, and **Clear** to save an empty
  value (which is still a manual override of empty/null — use `reset to auto` to go back to the
  extracted value).
- Each field tracks its own source. A manual value shows a **`manual`** badge (tooltip: *Manually set
  — reprocessing keeps this value*) and survives metadata re-runs, Re-OCR, and Re-ingest. Automatic
  extraction still records its candidate value separately in the background.
- **`reset to auto`** (shown next to manual values for editors) restores the latest auto-extracted
  value for that field (falling back to the current value if no auto value exists) and marks the
  field `auto` again.
- Other fields in the Info ledger are **read-only**: Category, Size, Pages, Source file, Type, Ingested
  (date), and Indexed status, plus Summary and category/date/location/entity fact chips.

### Notes

Open **Notes** (`Notes (N)` count badge) in the document view:

- Notes are **user-written, timestamped, immutable entries** (they cannot be edited after saving),
  listed **newest first** with author email and local timestamp.
- Editors and admins get a text box (`Add a note about this document…`, up to **2,000 characters**
  after trimming) and **Add note**. Anyone in the tenant can read notes.
- **Delete** appears next to a note only for **its author or an admin**. Clicking it deletes the note
  immediately (no confirmation dialog). The server records the deletion in the audit log together
  with a full copy of the deleted note text, so the history survives the note.
- Notes are **indexed for retrieval**: both the Documents search box and hybrid search/chat search
  note text, so adding plate numbers, corrected spellings, or project keywords makes the document
  easier to find. Saving a note still succeeds if the embedding model is temporarily unavailable
  (text search still indexes it).
- Notes are kept through rotate and re-ingest, and are deleted with the document itself.

## Activity visibility

There are three places to see activity:

1. **Document → Activity tab** (visible to every role on both laptop and phone): a merged timeline of
   this document's audit events and chat citations. Filter chips at the top are **All**, **Processing**
   (intake, extraction, enrichment), **Access** (views, downloads, opens), **Edits** (title, location/
   date, notes, tags, rotate, re-ingest), and **Chat · AI** (when chat answers cited this document).
   Each item shows what happened, when, and by whom, and metadata changes are rendered as readable
   `old → new` text. List endpoints return category counts alongside the filtered page (default page
   size 50). **Chat citation privacy:** non-admin users see only citations from their **own** chat
   threads; admins see their own plus unowned threads. Adding or deleting a note or editing location/
   date/tags refreshes this timeline. (The compact `recent_activity` block on the detail aggregate
   returns the last 10 audit events for the document.)
2. **Main menu → Activity tab (`#/activity`)** — the tenant-wide feed (see below).
3. **Tags / history views** — personal **History** (`#/history`, linked from Overview or search) shows
   your own searches, recently viewed documents, and recent chats.

### Tenant-wide Activity tab (`#/activity`)

What exists today (verified in code):

- **One shared layout for all users — there is currently no Simple/Advanced split on the Activity
  tab.** It has Refresh and Reset buttons.
- **Columns:** Severity (`ℹ Info`, `⚠ Warning`, `✖ Error`), When, Document (clickable to open the
  document card when a document id is present), Phase, Event (badge with the event type), and
  Description. Rows expand to show description, raw event type, phase, actor and actor kind, record
  kind/id, document and job ids, and a collapsible raw JSON detail block.
- **Filters (applied to loaded rows on the client):** text search (`Filter activity...`), Severity
  (All / Info / Warning / Error), and Phase dropdown (phases discovered in the loaded events). Text,
  severity, and phase choices persist in local storage. **Reset** clears those filters and any actor
  filter, restores `#/activity`, and resets saved column sorting/sizing/visibility.
- **Live refresh & paging:** loads pages of **100** events (auto-refresh every **5 seconds** re-fetches
  the full loaded window in batches of up to 500 per request and deduplicates by id so your place is
  kept). While more rows may exist, **Load 100 more** appends older entries. If background refresh or
  load-more fails, existing rows stay visible and an inline error/retry message appears. Sorting and
  column widths are provided by the data table.
- **User filter and deep links:** admins see a **User** dropdown of tenant users (populated from the
  admin user list, which non-admins never fetch) and can filter by user or follow
  `#/activity?actor=<user-id>` links. Selecting a user puts `?actor=` into the URL and reloads from
  offset 0. A non-admin who follows an `actor` link sees a removable `User: <id> ×` chip instead of
  the dropdown.
- **Server-side privacy scoping:** the activity API returns at most 500 rows per request (default 100),
  newest first, and is always tenant-scoped. **Admins** see all event types (logins, settings, user
  administration, tags, system/backup events, and document events). **Non-admins (both viewers and
  editors)** see only events starting with `document.`, `feature.`, or `entity.` — this restriction
  still applies when filtering by another actor, so other users' login IPs/emails and admin actions
  are not exposed. Tag creation/rename/delete events use a `tag.` prefix and therefore show up for
  admins in the global feed, while per-document `document.tagged` / `document.untagged` events are
  visible to non-admins too. Per-document activity rows are kept after the document is deleted
  (filename/title are snapshotted on each row), and `document.viewed` / `document.downloaded` entries
  collapse repeats within a 5-second bucket into one entry.
- Audit rows are append-only and there is no UI to edit or delete them, and a failure writing an
  audit row never breaks the underlying user action or ingestion.

## Personal search history (related)

Hybrid searches (`record=true` by default, up to 300 characters) are saved per user or API-token
principal unless you pass incognito mode; the **Quick search palette** (`Ctrl/Cmd+K` or `/` outside
inputs) searches documents without recording (`record: false`), and Boolean conversational search
records only when explicitly requested and not in incognito. You can delete individual search
entries or clear your own search history in History; admins can view and clear per-user search
history from **Admin → Users** (every admin purge is itself audited, and admins still never see chat
message bodies or memory text through history).

## Known gaps / roadmap links

These are open GitHub issues — none of them should be treated as working today beyond what is
described above:

- **[#1248](https://github.com/lucianhanga/doktok-ng/issues/1248) — Re-OCR enhanced and `ingest.enhanced/` silently use standard OCR in staged mode (open bug).**
  Production runs staged ingestion (`DOKTOK_STAGED_INGESTION=true` by default in production compose).
  In this mode the API accepts `profile=enhanced` and logs `Re-ingested by user (enhanced profile)`,
  and the UI confirm dialog promises higher DPI, heavier models, orientation/unwarp — but the worker's
  extraction stage always calls standard OCR. Whole-document **Rotate right** and **standard Re-OCR /
  Re-ingest** do work; do not rely on Enhanced re-OCR for hard scans until this is fixed.
- **[#286](https://github.com/lucianhanga/doktok-ng/issues/286) — Page rotation + Enhanced re-OCR epic (partially implemented).**
  Slice 1 (whole-document lossless PDF rotate + 90° UI button + re-ingest) is shipped. The Enhanced
  re-OCR worker profile (PP-OCRv6 medium models, 300 DPI, 4-way orientation vote, unwarping) and
  opt-in automatic orientation detection for sideways scans on the normal path are not effective
  in staged ingestion today (see #1248). Rotation is whole-document, not per-page.
- **[#473](https://github.com/lucianhanga/doktok-ng/issues/473) — Layout-aware OCR + vision-LLM review pass (backlog).**
  Current OCR is line/block PP-OCR models (or `glm-ocr` via Ollama if selected) plus an embedded-vs-OCR
  text judge. Complex tables, multi-column reading order, and line-broken words are still OCR
  limitations; a layout engine and targeted vision-LLM review are not implemented.
- **[#1240](https://github.com/lucianhanga/doktok-ng/issues/1240) — Retrieval title/summary FTS and OCR-glued names (partially fixed, still open).**
  On this branch the FTS index now covers title + summary + filename, is matched in the full-text
  `WHERE` clause, splits camelCase and dot/digit-joined tokens such as `2.DanielDennis`, and falls back
  to anchor-OR terms on sparse strict matches. Still open: contextual/summary chunk re-embeddings
  (chunk vectors embed chunk body text only, not the LLM summary) and the metadata birthdate-vs-issue-date
  prompt rule; also note the current document-list search box searches title/filename/entities/notes,
  not full body text or summary text directly (summary is covered in hybrid search's title index).
- **[#1037](https://github.com/lucianhanga/doktok-ng/issues/1037) — Activity tab Simple vs Advanced and phone layout (open UI rework).**
  Activity still uses one shared table layout rather than the Round 4 stage-queue/pipeline-aligned
  Simple vs Advanced design with per-item timers and the reworked phone layout.
- **[#1103](https://github.com/lucianhanga/doktok-ng/issues/1103) — Tags epic (main menu shipped; management rework open).**
  Tags already has its own main-menu route (`#/tags`), though the broader tag-management UX rework
  tracked by the epic is still open (see [tags-and-notes.md](tags-and-notes.md)).
- **[#551](https://github.com/lucianhanga/doktok-ng/issues/551) — Auto-tagging suggestions (backlog, not implemented).**
  Tags are entirely manual today; no embedding-neighbor or rule-based tag suggestions exist.

## Further reading

- [Tags, notes, and manual metadata manual](tags-and-notes.md)
- [Ingestion, OCR, search, tags, and activity architecture](../architecture/ingestion-ocr-and-library.md)
- [Search and extraction deep dive](../architecture/search-and-extraction.md) ([HTML version](../architecture/search-and-extraction.html))
- [Documents List manual responsive & accessibility test matrix](../operations/documents-list-manual-matrix.md)
