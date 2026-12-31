# Favorites Specification

## Purpose

Defines per-principal document favorites and chat answer bucket favorites, where users star and remove them, 5-second Undo behavior, per-user scoping, and race-safe preference synchronization across devices.

## Requirements

### Requirement: Unified per-principal document favorite store

Single-document favorites SHALL be stored per tenant and principal on the server, shared by Documents tiles, Document view and Favorites. The principal SHALL be the user id for named users (including user-bound tokens), the token id for standalone non-user API tokens, or the tenant id for static operator callers. Rows SHALL be unique per tenant, principal and document, idempotent to add or remove, and deleted with the document.

#### Scenario: Re-starring an already starred document is idempotent

- **GIVEN** a document already in the caller's favorites
- **WHEN** the caller favorites it again
- **THEN** exactly one favorite entry remains for that principal and document

#### Scenario: Deleting a document cleans its favorites

- **GIVEN** a document starred by a user
- **WHEN** that document is deleted from the tenant
- **THEN** the stored favorite reference is removed with the document

### Requirement: Document favorite role permissions

Authenticated callers of any role including viewer SHALL read their own favorite document ids, favorite pages and document-list favorite flags. Bulk favorite writes SHALL require at least editor role; viewer writes SHALL return 403 forbidden without changing stored favorites.

#### Scenario: Viewer reads but cannot star

- **GIVEN** an authenticated viewer
- **WHEN** the viewer fetches favorite ids and submits a bulk favorite update
- **THEN** the read succeeds and the write returns 403 leaving favorites unchanged

#### Scenario: Static token caller shares tenant principal

- **GIVEN** a static operator token caller with no named user or specific database token id
- **WHEN** it stars a document and a named user later lists their own favorites
- **THEN** the operator favorite is stored under the tenant fallback principal and is not visible in the named user's list

### Requirement: Favorite listing, ordering and bulk limits

Favorite ids and documents SHALL be ordered most recently favorited first, ties broken by document id. Document pages SHALL support offset and limit 1–1000 (default 200) returning items plus total. Bulk updates SHALL accept 1–500 ids, change only the caller's favorites for same-tenant documents and return changed count; clients SHALL send larger selections in 500-id chunks.

#### Scenario: Most recently favorited comes first

- **GIVEN** documents favorited at different times and two favorited in the same timestamp
- **WHEN** favorite ids are listed
- **THEN** newer favorites come first and timestamp ties order by document id ascending

#### Scenario: Bulk favorite ignores foreign or nonexistent documents

- **GIVEN** a bulk request naming own-tenant documents plus unknown or other-tenant ids
- **WHEN** an editor applies it
- **THEN** only existing documents of the caller's tenant are starred and updated count reflects actual row changes

#### Scenario: Over 500 favorites chunked by client

- **GIVEN** 1,200 document ids passed to the shared favorite write helper
- **WHEN** it persists them
- **THEN** three bulk requests of at most 500 ids each are sent

#### Scenario: Out-of-range page parameters rejected

- **GIVEN** a favorite document page request with limit 0 or limit 1001 or negative offset
- **WHEN** the server validates query parameters
- **THEN** the request is rejected with a 422 validation error

### Requirement: Starring from Documents tiles and bulk Favorite

Thumbnail tiles SHALL show a star toggle on laptop and a square star button on phone, and list rows SHALL mark starred titles with a filled star. Single toggles SHALL persist and show a 5-second Undo toast. In Simple mode, bulk Favorite SHALL star all selected documents unless all are already starred, then unstar all, showing progress and a 5-second Undo toast restoring prior per-document states.

#### Scenario: Tile star toggles favorite and undoes

- **GIVEN** an unstarred document tile
- **WHEN** the user clicks its star and then Undo on the toast
- **THEN** the document is starred on the server and returned to unstarred by Undo

#### Scenario: All-starred selection bulk Favorite unstars all

- **GIVEN** a selected set where every selected document is already starred
- **WHEN** the user clicks Favorite on the selection bar
- **THEN** the operation removes favorites from all selected documents and Undo re-stars them

#### Scenario: Mixed selection bulk Favorite stars all then Undo restores mix

- **GIVEN** a selection mixing starred and unstarred documents
- **WHEN** the user clicks Favorite and then Undo within 5 seconds
- **THEN** all become starred first and Undo restores originally starred ones starred and others unstarred

#### Scenario: Failed tile write shows notice

- **GIVEN** a single-tile favorite request rejected by the server
- **WHEN** the failure returns
- **THEN** a Favorite update failed notice is shown and favorite state is not marked updated

### Requirement: Document view star and shared client cache sync

Document view SHALL show an outline star when unstarred and filled when starred. Toggling SHALL update star and shared cache immediately, persist via bulk writes and, on failure, revert both with an error message. The client id cache SHALL be keyed by tenant and user, expire after 15 seconds and notify subscribers; Favorites SHALL reload favorite documents on change events.

#### Scenario: Starring in Document view notifies subscribers

- **GIVEN** another component subscribed to document-favorite changes
- **WHEN** the user clicks the Document view star to add a favorite
- **THEN** the star fills immediately, the server write runs and subscribers receive the updated favorite set

#### Scenario: Failed Document view star rolls back

- **GIVEN** a currently unstarred document
- **WHEN** the user clicks its star and the server write fails
- **THEN** star and shared cache revert to unstarred and an error message is displayed

#### Scenario: Cache expiry and principal switch refetch

- **GIVEN** a populated favorite-id cache younger than 15 seconds versus older than 15 seconds or a switched user
- **WHEN** favorite ids are requested without forcing refresh
- **THEN** the fresh cache is reused without a request, while stale cache or changed principal fetches from the server for the current principal

### Requirement: Favorites page sections and responsive layouts

Favorites at `#/favorites` SHALL show a header count and a Documents thumbnail-card section (thumbnail, title and original filename, click to open) for starred documents plus the chat-bucket favorites section. Buckets SHALL use master-detail with Thumbnails/List view on laptop and collapsible feed groups Today, Yesterday, This week and Earlier on phone with a full bucket view. The Documents section loads up to 500 newest starred documents and renders only when non-empty.

#### Scenario: Both kinds of favorites appear on one page

- **GIVEN** a user with two individually starred documents and one saved chat bucket
- **WHEN** Favorites loads successfully
- **THEN** the Documents section shows two cards and the bucket section lists the chat bucket and the header count sums them

#### Scenario: Only individual document favorites exist

- **GIVEN** starred documents but zero saved chat buckets
- **WHEN** Favorites finishes loading
- **THEN** the Documents section renders without showing the global No favorites to show empty placeholder

### Requirement: Favorites filtering, sorting and empty/error states

Filter favorites SHALL filter document cards by title or filename and buckets by title or contained document title. Sort options Newest first, Name A–Z and Most documents SHALL order buckets only. The global empty state SHALL show only when both filtered lists are empty with documents neither loading nor in error. A document-load failure with empty results SHALL show an error and Retry that refetches.

#### Scenario: Filter narrows both sections

- **GIVEN** a starred document and a bucket both matching the search term
- **WHEN** the user enters that term in Filter favorites
- **THEN** both the document card and the bucket remain visible and non-matching entries are hidden

#### Scenario: Retry after document favorites load failure

- **GIVEN** the favorite documents request failed with no documents loaded
- **WHEN** the error alert renders
- **THEN** it offers Retry and clicking Retry fetches favorite documents again

#### Scenario: Expand all applies to buckets in Advanced mode

- **GIVEN** Advanced Favorites with chat buckets present
- **WHEN** the user clicks Expand all and later Collapse all
- **THEN** all bucket rows expand and then collapse on phone feed controls

### Requirement: Removing individual favorites from Favorites with Undo

Clicking the filled star on a Favorites document card SHALL remove it from the grid immediately and persist unfavoriting. After server success, a 5-second Undo toast SHALL re-star it on Undo; on failure, the prior card list SHALL be restored with an error toast. Removing a favorite SHALL never delete the document.

#### Scenario: Remove favorite and undo in Favorites

- **GIVEN** a card in the Favorites Documents grid
- **WHEN** the user clicks its star and then Undo within 5 seconds
- **THEN** removal is sent to the server and Undo re-favorites the document on the server so refresh shows it again

#### Scenario: Remove failure restores card

- **GIVEN** a card removed optimistically from the grid
- **WHEN** the server removal fails
- **THEN** the previous document list is restored and a removal error message is shown

### Requirement: Saving chat answer buckets as favorites

Simple chat document buckets SHALL offer a name input, Save favorite (N) / Update favorite (N), Description editor and Unstar. Advanced chat SHALL offer "☆ Favorite" opening a selector with Cited, Default, All and None picks, Name, previewable Description and "★ Save favorite (N)" disabled at zero kept ids. Defaults SHALL be cited sources or else the top 3 sources. Saves SHALL show 5-second Undo restoring the prior bucket or removing a new one.

#### Scenario: Default source selection follows citations

- **GIVEN** an answer citing 2 of 5 source documents by flag or answer marker
- **WHEN** favorite editing opens
- **THEN** exactly those 2 cited documents are selected by default

#### Scenario: Top three sources chosen when none cited

- **GIVEN** an answer with 5 sources and no explicit citations
- **WHEN** defaults are computed
- **THEN** the first 3 sources are preselected

#### Scenario: Clean generated title from question

- **GIVEN** a long question starting with a polite request or interrogative and containing filler words or a trailing clause
- **WHEN** the default bucket name is generated deterministically
- **THEN** the name uses up to 7 meaningful topic words within 56 characters plus ellipsis when cut, or "Saved answer documents" if nothing remains

#### Scenario: Zero selection disables Save and Undo removes new bucket

- **GIVEN** a selector with all documents deselected or a newly saved favorite
- **WHEN** selection is zero or the user saves a new favorite then clicks Undo within 5 seconds
- **THEN** Save is disabled at zero and Undo removes the newly created bucket

### Requirement: Chat bucket identity, naming and Good rating

Buckets SHALL be keyed by sorted full source-document ids, so resaving for the same source set updates that bucket in place, preserving creation time and Good flag while replacing kept ids, title and description. Blank chat titles fall back to the key and blank renames are ignored. Good and Not good SHALL be mutually exclusive, with Good toggleable in Advanced Favorites. Descriptions SHALL save trimmed text and clear on blank.

#### Scenario: Resaving same source set preserves bucket identity

- **GIVEN** a saved bucket with a creation timestamp and Good rating
- **WHEN** it is saved again with a smaller kept subset and new description
- **THEN** one bucket remains under the same key and creation time, keeps Good and stores the new kept ids and description

#### Scenario: Good and Not good mutually exclusive

- **GIVEN** a bucket marked Not good in chat or marked Good in Favorites
- **WHEN** the opposite rating is chosen
- **THEN** the new rating clears the other flag and the favorite's Good flag matches Good status

#### Scenario: Description clamp toggle and clear

- **GIVEN** a description longer than the clamp threshold
- **WHEN** the user toggles Show full answer / Show less or saves a blank edit
- **THEN** full text expands and collapses and saving blank removes the stored description

### Requirement: Adding and removing documents inside buckets

In Advanced bucket detail and full bucket view, removing a document from a bucket SHALL offer 5-second Undo restoring the prior list. "+ Add docs" SHALL search active documents (250 ms debounce, 24 per page, newest created first, Escape closes) and add only non-duplicate ids with 5-second Undo removing only added ids. Bucket removal SHALL never change the document's star or delete it. Simple mode and phone feed rows SHALL NOT show remove buttons.

#### Scenario: Add non-duplicate documents and undo

- **GIVEN** a bucket with A and picker selection A and B
- **WHEN** the user confirms adding and clicks Undo
- **THEN** only B is appended and Undo removes only B

#### Scenario: Remove document from bucket keeps individual star

- **GIVEN** an individually starred document also in a bucket
- **WHEN** the user removes it from the bucket in Advanced detail
- **THEN** only the bucket document list changes and its standalone favorite remains

#### Scenario: Simple detail omits document removal buttons

- **GIVEN** Simple Favorites showing a selected bucket with documents
- **WHEN** the bucket body renders
- **THEN** thumbnails or list rows have Open actions without remove-from-bucket × buttons

### Requirement: Removing chat buckets with 5-second Undo

Removing a bucket favorite from Favorites, phone row, full bucket page or chat SHALL remove only that bucket and show a 5-second Undo toast, leaving documents and individual stars untouched. Undo from Favorites SHALL restore the exact snapshot at its original index with original creation time, Good flag, title, description and document ids.

#### Scenario: Remove bucket and restore exact snapshot

- **GIVEN** a bucket at a known index with title, description and Good flag
- **WHEN** the user removes it from Favorites and clicks Undo within 5 seconds
- **THEN** the identical snapshot is reinserted at its prior index if not already present and individual stars are unchanged

### Requirement: Per-principal bucket scoping and migration

Bucket favorites and ratings SHALL be scoped by tenant and principal in browser storage and server preferences so two users on one browser never overwrite each other. One-time per-principal migration SHALL merge missing v2 keys without overwriting current keys behind a per-principal flag. Tenant v1 legacy favorites SHALL merge only for operator callers with no v2 state. Malformed or duplicate entries SHALL be dropped on read and open tabs notified on storage changes.

#### Scenario: Two users on shared browser isolated

- **GIVEN** user A and user B using the same browser in one tenant
- **WHEN** user A saves a bucket and user B opens Favorites
- **THEN** user B reads user B's own principal-scoped key and server subject, never user A's local cache

#### Scenario: Legacy v2 migration runs once per principal

- **GIVEN** per-user v2 favorites and no migration flag for this principal
- **WHEN** current favorites are first read
- **THEN** missing v2 keys merge with current-store keys winning conflicts, and the flag is set only for this principal

#### Scenario: Cross-tab storage event updates subscribers

- **GIVEN** the same user open in two browser tabs
- **WHEN** a bucket preference write triggers a browser storage event in another tab
- **THEN** subscribed bucket listeners in that tab are notified and reload current favorites

### Requirement: Race-safe preference sync and hydration protection

Bucket edits SHALL update browser cache immediately and batch server writes after 500 ms idle, enabled only after initial hydration succeeds. Hydration SHALL skip pending or in-flight keys and pre-hydration writes SHALL not push. Forced flushes SHALL serialize overlapping uploads and re-queue failed batches behind newer edits. Opening Favorites SHALL flush before pulling server state. Sync failure keeps local state; oversized batches return 400.

#### Scenario: Local pending edit survives concurrent hydration

- **GIVEN** a pending local edit when hydration fetches older server values
- **WHEN** hydration applies server entries
- **THEN** pending and in-flight keys are skipped and the local edit is uploaded afterwards

#### Scenario: Overlapping flushes serialize and failure re-queues

- **GIVEN** an in-flight upload when a second flush is requested or when an upload rejects
- **WHEN** forced flush runs
- **THEN** concurrent flushes chain sequentially without overlapping requests and failed batches return to pending without losing newer edits

#### Scenario: Opening Favorites flushes before hydrating

- **GIVEN** queued local bucket edits not yet uploaded
- **WHEN** Favorites mounts and refreshes from the server
- **THEN** pending edits are uploaded first, server preferences fetched next and bucket subscribers notified

#### Scenario: Preference validation limits

- **GIVEN** preference updates exceeding 50 keys per request, 256 KB batch size, 64 KB per value, 300 total keys, 120-character keys, nesting depth 8 or starting keys with double underscore
- **WHEN** a caller submits such a preference write
- **THEN** the server rejects it with 400 and local cache remains available

#### Scenario: Hydration failure leaves server sync disabled

- **GIVEN** initial preference hydration failing or timing out during app startup
- **WHEN** the app continues with local browser state
- **THEN** local preferences work but automatic server pushes are not enabled
