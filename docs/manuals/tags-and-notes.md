# Tags, Notes, and Manual Metadata — User Manual

This guide covers manual tags (badges, filtering, and the Tags management screen), document notes,
and the manual metadata fields that survive reprocessing. It describes what is implemented in code
today. Behavior contracts live in
[`tags-and-metadata`](../../openspec/specs/tags-and-metadata/spec.md) (and
[`favorites`](../../openspec/specs/favorites/spec.md) for per-user favorites).

## Tags vs categories vs keywords

- **Tags** are **manual, tenant-shared labels** that you create and assign yourself to group
  documents by your own criteria (for example `Steuer 2026`, `Fahrzeug`, `Wichtig`). Every user in
  the tenant sees the same tags and tag assignments. Tags are not personal/private tags in v1.
- **Categories** are assigned automatically by the document classifier (`doc_classify` feature) and
  have their own filter group on Documents and a Categories view under Insights. They are separate
  from tags.
- **Keywords / entities** are extracted automatically from the text and appear as indexed tokens and
  in the Entities tab; they are not tags.

Limits and rules:

- **At most 100 active tags per tenant.** Merged tags no longer count toward this cap.
- **At most 20 tags per document** (enforced by storage).
- **Tag name:** 1–50 characters (trimmed on save; must not be only spaces). Display names keep your
  original capitalization and emoji (emoji are allowed in the display name).
- **Description:** optional, up to 200 characters.
- **Color:** one of 10 palette tokens — `slate` (default), `gray`, `red`, `orange`, `amber`, `green`,
  `teal`, `blue`, `violet`, `pink`. Freeform hex colors are rejected. Badges render as soft-square
  neutral chips with a colored dot so contrast works in both light and dark themes.

### Duplicate and similar-name protection

Tag names are deduplicated by a normalized key: Unicode NFKC normalization, casefolding, emoji
removed, and internal whitespace collapsed and trimmed. Examples of names that map to the same key:
`Fahrzeug`, `fahrzeug`, and `🚗 Fahrzeug` (with emoji).

- **Exact duplicate** against an active tag: refused with a duplicate response pointing to the
  existing tag.
- **Similar name (near-duplicate warning):** on creation only, the server checks token-set overlap
  (Jaccard similarity ≥ 0.6, up to 3 candidates — so word-order swaps like `rome trip` vs `trip rome`
  count). It refuses with a `similar` warning listing the candidates unless you explicitly allow it.
- **Merged names can be reused:** once a tag has been merged away, its name can be used for a fresh
  active tag.

## Where tag badges appear and how to filter by them

### Tag badges across the UI

- **Document thumbnails (Documents tab and Tags page):** tags are stacked as small soft-square badges
  over the top-right of the thumbnail. Ordering puts the **most specific** tags first (tags used on
  fewer documents in the corpus come first; ties break A–Z). Small/medium thumbnails show up to **3**
  badges and a **`+N`** button that opens a popover listing all tags; large thumbnails show **all**
  tags without a cap.
- **Document list (Documents tab):** the Tags column shows up to **3** tag chips plus a `+N` hover
  marker (inline row details show up to 4). The Tags page list view shows up to 3 badges per row.
- **Document detail view:** tags appear in the tag row/fact chips area, with remove `×` buttons and a
  `+ tag` type-ahead picker for editors.

Clicking a tag badge or chip filters by that tag and **never opens the document**:

- On **Documents**, clicking a chip sets the tag filter to **just that tag** (replacing any other tag
  filter that was selected) with All matching. Use the **Tags** button dialog on Documents if you
  want to select several tags at once.

### Filtering by tags on the Documents tab

1. Click the **Tags** icon button next to **Filters** (a badge on the icon shows how many tags are
   selected).
2. In the **Tags** dialog:
   - **Match selected tags:** **All** (default; the document must have every selected tag) or **Any**
     (the document may have any one of the selected tags).
   - Type in **Filter tags…** to narrow the tag list by name (accent/case-insensitive).
   - Click tag rows to toggle them. Each row shows its color dot, name, and document count. Changes
     take effect immediately.
   - Use **Clear tags** to clear only tag selections, or **Done** to close the dialog.
3. Active tag filters appear as removable `Tag: <name> ×` chips in the **Applied filters** row along
   with any other filters, and **Clear all** there clears everything. Tags are not part of the
   Category/Status/Health filter groups in the Filters modal.

## Tags page and tag management UI (`TagsPanel`)

Open **Tags** in the main menu (`#/tags`). On a phone, Tags is in the bottom bar's **More** sheet.
(Legacy `#/insights/tags` links redirect automatically to `#/tags`.)

Tags are stored as `active` until merged or deleted; merged tags (`status: merged`) do not appear in
tag lists or pickers and cannot be assigned to documents.

### Simple vs Advanced and phone layout

- **Laptop / tablet (non-phone):** a two-column workbench — a **Tags list rail** on the left and a
  **documents pane** on the right.
- **Phone Simple (`isPhone && simple`):** a **drill-in list**. You see a filter box (`Filter tags…`),
  a **`+ New tag`** button, and rows (`name`, `N docs`, chevron). Tapping a row drills into that tag's
  workbench with a **`‹ Tags`** back button, the tag chip and document count, description (if any),
  an **Edit** button, the document toolbar, and the documents themselves.
- **Simple on larger screens:** keeps the split rail + documents pane, but hides the sort dropdown,
  hides **Merge** and **Delete** buttons (only **Edit** is shown for a selected tag), and hides
  multi-select tag bulk management. Simple also hides per-document checkboxes for bulk unassign in
  the list view, though each row still has its own **Remove tag** button when one tag is selected.
  The UI still renders tag buttons for viewers — server role checks reject viewer mutations with
  403 and the error is shown in the panel.

### Tag rail: search, sort, and selecting tags

- **Filter/search box:** narrows the tag list by name as you type.
- **Sort dropdown (Advanced only):**
  - **Most documents** (default) — highest `document_count` first
  - **Name A–Z**
  - **Recently updated**
- Clicking a tag row toggles it in the selection. Selected tags appear as removable chips with `×`
  above the documents pane.

### Creating and editing tags

Click **`+ New tag`** (or **Edit** on a selected tag). The form has:

- **Name** (Save stays disabled until non-blank)
- **Description**
- **Color** swatch radio buttons for the 10 palette tokens (new tags default to `slate`)

On **create**:
- If an exact duplicate exists, the form shows `A tag named "…" already exists.` with no override.
- If similar tags exist, it shows `Similar tags exist: … Create anyway?` with a **Create anyway**
  button that resubmits with `allow_similar=true`.

On **edit**: saving patches name, description, and/or color. Renaming re-checks uniqueness against
other active tags (409 error if taken) and updates existing documents automatically because links
point to the tag ID. A successful create or save shows a 5-second notice toast (`Created tag “…”` or
`Saved tag “…”`).

### Inline tag editing from a document

There are two quick ways to edit tags without leaving Documents:

- **From the document detail view (`+ tag`):** a type-ahead over existing tags with checkmarks/removal
  `×` on chips. Adding a brand-new name creates it with default `slate` color; if it turns out to be a
  normalized duplicate it assigns the existing tag instead. Typing an exact existing name that is
  already assigned is not offered as a new option. (This inline creator does not pop a `Create anyway`
  prompt for `similar` names — it shows the server error text.)
- **From a document tile's Edit tags action on Documents:** opens the tag editor modal
  (`DocTagsEditor`) where you search existing tags, toggle several at once, and create new tags
  inline (new tags get a rotating palette color and automatically confirm past a `similar` warning).
  Closing or pressing Escape commits the diff in one bulk call and shows a **Tags updated** 5-second
  Undo toast that reverses just that diff.

### Merging tags (Advanced)

Merge folds one or more "loser" tags into a surviving tag:

1. Select one tag and click **Merge** next to Edit/Delete, or select **2 or more tags** in the left
   rail (Advanced) and click **Merge** in the rail bulk bar (alongside **Delete** and **Clear**).
2. In the dialog, pick the **Surviving tag** from the dropdown. Candidates are ordered by token
   similarity to the first selected tag, and close word-overlap matches are marked **`(similar)`**.
3. Click **Merge**.

Result:
- Every document carrying a loser tag gets the surviving tag (documents that had both do not get
  duplicates), and the loser's document links are removed.
- Each loser tag is marked `merged` with a pointer to the survivor and disappears from active lists
  and pickers.
- A **merge activity event** (`tag.merged`) is recorded with the loser/survivor names and how many
  documents were moved.
- The UI shows a `Tags merged` notice toast. **Merge has no Undo toast** — to undo you would have to
  recreate the old tag and re-assign documents manually. (Self-merge is rejected.)

### Deleting tags and 5-second Undo

- **Delete** is available in Advanced (on a single selected tag, or on 2+ selected tags in the rail
  bulk bar). Simple mode does not show Delete on the Tags page.
- For a **single tag**, the UI checks usage: if it is unused it deletes on **Delete**; if it is in use
  the server first returns 409 `in_use` and the dialog shows `Used on N documents — they lose the tag.`
  and changes the button to **Delete anyway** (`force=true`).
- For **multiple tags**, the dialog warns how many document-tag links are affected and deletes with
  `force=true` for each selected tag. Deleting a tag removes its links from all documents but never
  deletes the documents.
- After deletion you get a **5-second Undo toast** (`Deleted tag “…”`, pauses on hover):
  - Undo recreates a tag with the same name, color, and description and bulk-assigns it back to the
    snapshotted documents. (It is a new tag ID; links are restored, the original tag ID is not.)
  - If a deleted tag was on more than **10,000 documents**, Undo is disabled and the toast says
    `(Undo unavailable: >10k docs)`.
- Deleting an already-deleted tag ID is idempotent on the server (204). Deletion audit events record
  severity `warning` when the tag was in use and `info` otherwise, plus the document count.

### Browsing and assigning documents on the Tags page

Once one or more tags are selected (or drilled into on phone Simple):

- **Combine tags** (shown when ≥2 tags are selected): **Any (OR)** or **All (AND)**. Note the Tags
  page defaults to **Any (OR)** for multi-tag browsing (unlike the Documents Tags dialog which
  defaults to All/AND).
- **View toggle:** **List** or **Thumbnails**, with **S / M / L** thumbnail size buttons in thumbnail
  view. In thumbnails, clicking a tag stack on a tile switches the Tags page selection to that single
  tag (with match mode All).
- **Open in Documents** jumps to the Documents tab with this tag selection and match mode pre-applied
  as a clean preset (unrelated text/search/category filters are cleared).
- **`+ Assign docs`** opens a picker dialog:
  - Type in **Search by title or filename…** (200 ms debounce) — shows up to **40** matching documents
    sorted by title A–Z.
  - Check the documents to receive the selected tag(s); checked boxes stay checked as you change the
    search text. Click **Assign** (updates are sent in batches of up to 500 per request).
  - A notice confirms `Assigned tag(s) to N document(s)`.
- **Document rows (List view):** thumbnail button and title (both open the document detail view),
  original filename and document date (if set), up to 3 tag badges, and **Remove tag** when exactly
  one tag is selected.
- **Removing tags from documents:**
  - **Remove tag** on a row removes that tag from that one document and offers a **5-second Undo**
    toast (`Removed tag from document`).
  - In **Advanced list view** with a single tag selected, each row also has a checkbox; check several
    and click **Remove from tag** in the `N docs checked` bar to remove it from all checked documents
    in one bulk request, with a **5-second Undo** toast that re-assigns it to those documents.
- **Load more:** pages are fetched sorted by newest import first (**30** at a time in List view, **24**
  in Thumbnails view). When more exist, a button shows `Load more (loaded of total)`. Tag assignments
  do not change document IDs or favorites.

## Document tags in the document detail view

In the document view's tag row (editor/admin only for edits):

- Assigned tags show with their color dot and an `×` remove button. Removing optimistically updates
  the UI and reverts with an error message if the server call fails. Re-assigning an already-assigned
  tag or unassigning a tag that is not assigned is an idempotent no-op and writes no extra audit row.
- **`+ tag`** opens a type-ahead input (`Add tag…`) listing unassigned tags matching your text, with a
  create-new option when the typed text isn't already an assigned or existing tag name.

Tag assignments survive rotate and re-ingest/re-OCR because those operations re-extract under the
same document ID.

## Document notes

Notes live in the **Notes** tab of the document view (labelled `Notes (N)`), on both laptop and phone,
and are readable by **all roles** in the tenant.

- **Add a note (editor/admin only):** type in `Add a note about this document…` and click **Add note**.
  - Maximum **2,000 characters**; must contain non-whitespace text (stored trimmed).
  - Shows `Adding…` while saving, clears on success, or shows an error message on failure.
  - The author recorded is your session user (author email + local timestamp shown on the note); an
    operator token without a named user records the console/tenant identity.
- **Immutable:** there is no edit button for an existing note. To correct a note, add a new note (or
  delete and rewrite it if you are the author or an admin).
- **Who can delete:** only the note's **author** or an **admin** sees the **Delete** button. Clicking it
  deletes immediately without a confirmation prompt. The server checks the rule again and returns
  403 to other users or 404 if the note does not belong to this document. Every deletion is written
  to the audit/activity trail with the **full text snapshot** of the deleted note and who deleted it.
- **Searchable:** notes are full-text and trigram indexed immediately and embedded best-effort for
  semantic search (a note is still saved and full-text searchable if embeddings fail). Notes match
  in the Documents search box and in hybrid search / chat note lanes — handy for corrected license
  plates, OCR mistakes, or personal reference codes.
- Notes have their own audit events (`document.note_added`, `document.note_deleted`), appear in the
  document's Activity timeline under **Edits**, and are removed automatically when the document is
  deleted.

## Manual metadata fields: exactly what you can edit

Only **Title**, **Location**, and **Document Date** are manual metadata fields today. They share the
same protection mechanism: a manual value carries a `manual` source flag that automatic metadata
extraction will not overwrite during feature reprocessing, rotation, or re-ingest. (Automatic
extraction still saves its own latest candidate value in the background so you can return to it.)

### Summary of editable fields

| Field | Control | Length / format | Reset behavior |
| --- | --- | --- | --- |
| **Title** | Inline rename input next to the title | 1–200 characters, non-blank after trimming | `reset to auto` sets source back to auto but keeps the current title text until the metadata feature next runs |
| **Location** | Pencil button → text input (`Add location…`) | Up to 200 characters; stored trimmed; blank becomes empty/null | `reset to auto` restores the latest auto-extracted location (or current value if none) and sets source to `auto` |
| **Document Date** | Pencil button → date input (`YYYY-MM-DD`) | ISO calendar date | `reset to auto` restores the latest auto-extracted date (or current value if none) and sets source to `auto` |

- **Where they appear:**
  - **Laptop:** **Info** tab (the default tab) — Location and Document Date are the first two rows of
    the metadata ledger, above Category, Size, Pages, Source file, Type, Ingested, and Indexed. Title
    editing is in the header block.
  - **Phone:** in the summary block **above the tab bar** (always visible regardless of which phone
    tab you are on), with title editing at the top.
- **Inline edit controls (Location / Document Date):** **Save** (or Enter) commits; **Cancel** (or
  Escape) closes the editor without saving; **Clear** saves an empty value as a manual override. While
  saving, buttons disable and show `Saving…`. Validation or server errors appear directly under the
  field and the editor stays open.
- **`manual` badge and `reset to auto`:** shown whenever a field's source is `manual` (the tooltip
  explains *Manually set — reprocessing keeps this value*). `reset to auto` is available to editors
  and admins. If an editor sends conflicting API fields (both a value and `reset_*: true` for the same
  field), the server rejects the request with 422; from the UI the buttons are separate so this does
  not occur.
- **Audit:** each save or reset writes a metadata-updated (or title-renamed) activity row recording
  old/new values (or reset flags). If you save nothing new / send an empty patch, no metadata-updated
  audit row is written.
- **Document Date is not import date:** the UI marks Document date with a `⚠` explanation: *Document
  date is extracted from the document's content and may be inaccurate — it is not the system ingest
  time.* Use **Ingested** in the ledger or the **Acquired** sort order when you mean when the file
  entered DokTok. Automatic extraction now targets the document's **issue date** (e.g. licence
  field `4a` / Ausstellungsdatum) rather than a birthdate, but models can still occasionally pick
  the wrong date on messy OCR — correct it manually if needed (see #1240 note below).
- **Other read-only metadata and enrichment you can view:**
  - **Summary** and **fact chips** (categories with the primary category first, `Dated …`, location,
    entity counts).
  - **Entities tab:** named entities (persons, orgs, places, etc.) with frequency badges plus keyword
    tokens, with a text filter and a button to load the full entity list beyond the top 12 preview.
  - **Records tab** (when structured records exist): per-currency totals, low-confidence review
    filter, and paginated line items.
  - **Text tab:** full extracted text; **Processing telemetry** on Info shows extraction method
    (`pdf_text`, `ocr`, `pdf_mixed`, `text`, `markdown`), OCR confidence when available, chunk count,
    normalization source (for Office-to-PDF conversions), and per-feature status with Retry buttons
    for editors.

## Permissions at a glance

| Action | Viewer | Editor | Admin |
| --- | --- | --- | --- |
| View tags, filter by tags, read notes | Yes | Yes | Yes |
| Create / rename / recolor / delete / merge tags via API | No (403) | Yes | Yes |
| Assign / unassign tags to documents | No (403) | Yes | Yes |
| Add a note | No | Yes | Yes |
| Delete a note | No | Own notes only | Any note |
| Rename title / edit Location or Document Date | No | Yes | Yes |

Note: the Tags management page itself renders create/edit/delete buttons without hiding them for
viewers; viewers clicking them get a server 403 error message in the UI. In the document view and
Documents reprocess controls, viewer-only restrictions are also reflected in the buttons shown or
disabled.

## Known gaps / roadmap links

- **[#551](https://github.com/lucianhanga/doktok-ng/issues/551) — Suggestion-only auto-tagging (BACKLOG, not implemented).**
  Tags are 100% manual. There is no embedding-kNN neighbor tag suggestion, no metadata rule
  auto-tagging, and no human-confirm suggestion queue today. Do not expect automatic tag suggestions
  anywhere in the UI.
- **[#1103](https://github.com/lucianhanga/doktok-ng/issues/1103) — Epic: Tags (partially implemented, still open).**
  Tags now has its own main-menu entry on laptop and phone (`#/tags`, with `#/insights/tags` redirected
  there) and the management workbench described above (create/edit/merge/delete with Undo, assign
  dialog, tag-filtered document browsing, Simple vs Advanced and phone drill-in). Still open under
  the epic: the further user-driven tag-management rework (layout/workflow refinements) and legacy
  paperless-ngx tag export integration (#1272).
- **[#1240](https://github.com/lucianhanga/doktok-ng/issues/1240) — Metadata date rule rollout.**
  Both metadata providers now instruct **issue date, never birthdate** (`'n/a'` if no issue date is
  found) without bumping metadata version (deploy does **not** auto-rewrite old dates). To fix an
  older misdated document: set **Document Date** manually (manual values survive reprocessing) or
  run single-feature metadata retry when its date source is `auto`.

## Further reading

- [Documents and Search user manual](documents-and-search.md)
- [Ingestion, OCR, search, tags, and activity architecture](../architecture/ingestion-ocr-and-library.md)
