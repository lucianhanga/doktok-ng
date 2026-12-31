# Activity and Audit Specification

## Purpose

Defines the immutable activity and audit trail, actor attribution and privacy scoping, the Activity tab behavior, per-document timelines, and personal or admin search history.

## Requirements

### Requirement: Immutable tenant-scoped trail surviving document deletion

The activity store SHALL be append-only with no update or delete API, storing event id, tenant id, event type, actor, actor kind, document and job correlation ids, lifecycle phase, severity (`info`, `warning`, or `error`), human description, occurrence timestamp, and structured details. Rows SHALL snapshot the document filename and title and carry no hard foreign-key dependency on the document so activity rows remain queryable after the document is deleted.

#### Scenario: Activity survives document deletion

- **WHEN** a document is deleted and an admin later queries activity filtered by that document id
- **THEN** prior activity rows and the `document.deleted` row are returned with their snapshotted filename and title

#### Scenario: Cross-tenant events never returned

- **WHEN** a caller from one tenant queries the activity feed without filters
- **THEN** only events recorded under that caller's tenant id are returned

### Requirement: Non-blocking audit writes and idempotent event ids

Recording an activity event SHALL never break or roll back the user action or ingestion pipeline it describes: repository write failures SHALL be logged and swallowed. Callers supplying a deterministic event id SHALL rely on insert-if-absent semantics so retries with the same id create at most one row.

#### Scenario: Activity database write failure does not fail upload

- **WHEN** a user uploads a valid file and recording the upload activity row raises a database exception
- **THEN** the upload still returns its accepted file list and the failure is logged as a warning

#### Scenario: Same deterministic id inserted once

- **WHEN** two events with the same tenant and explicit event id are recorded
- **THEN** only the first row is stored and the second insert is ignored without error

### Requirement: Human, worker, and system actor attribution

Interactive user actions SHALL record actor kind `user` and actor equal to the authenticated user id (or tenant id for an operator token without a user id), while background pipeline and feature events SHALL use actor kind `worker` and actor `worker`. Uploads SHALL record a `document.uploaded` activity row attributed to the human uploader in addition to any worker-emitted intake events.

#### Scenario: User rename attributed to session user

- **WHEN** user U renames a document
- **THEN** the `document.renamed` row records actor U and actor kind `user` with old and new titles in details

#### Scenario: Upload records human uploader

- **WHEN** user U uploads a PDF through the web upload endpoint
- **THEN** a `document.uploaded` row exists with actor U, actor kind `user`, and the published filename, regardless of later worker events

### Requirement: View and download access deduplication window

Opening a document's detail aggregate SHALL log `document.viewed` and downloading with attachment disposition SHALL log `document.downloaded`, each using a deterministic id bucketed into 5-second windows so repeated opens or downloads of the same document within the same window collapse to one row. Inline file previews SHALL NOT log `document.downloaded`, and nonexistent document detail requests SHALL log nothing.

#### Scenario: Two downloads in same five-second window log once

- **WHEN** a caller downloads the same document with attachment disposition twice within the same 5-second bucket
- **THEN** exactly one `document.downloaded` row is recorded for that bucket

#### Scenario: Inline file fetch logs no download

- **WHEN** a caller fetches a document file with default inline disposition for preview
- **THEN** no `document.downloaded` row is created for that fetch

### Requirement: Metadata, note, and tag changes audited on actual changes

Title rename or reset SHALL write `document.renamed` with old and new title. Metadata overrides SHALL write `document.metadata_updated` with changed field values and reset flags only when something changed. Adding or deleting a note SHALL write `document.note_added` or `document.note_deleted`, the latter carrying a full body snapshot. Single tag assign or unassign SHALL write `document.tagged` or `document.untagged` only on an actual change.

#### Scenario: No-op metadata patch writes no audit row

- **WHEN** a metadata update request touches no fields
- **THEN** no `document.metadata_updated` activity row is written

#### Scenario: Note deletion snapshots text

- **WHEN** a note with body `Check warranty` is deleted
- **THEN** the `document.note_deleted` details contain `body` equal to `Check warranty` plus note id and author email

### Requirement: Lifecycle, feature, and tag-administration events audited

Intake, activation, quarantine, failure, duplicate, rotation, re-ingest, and first deletion SHALL write their event types with default severity (`warning` for quarantine, `error` for failure); repeated delete of a missing document SHALL write no new row. Tag administration and settings changes SHALL write user-attributed events. Feature completion and failure SHALL write worker events, and manual feature retries SHALL write `feature.retried` as a user event.

#### Scenario: Repeated delete is idempotent without extra audit

- **WHEN** a caller deletes a document and then immediately calls delete again with the same document id
- **THEN** both calls report deleted and exactly one `document.deleted` row exists

#### Scenario: Feature retry records user action

- **WHEN** an editor retries a failed non-extract feature on an active document and the reset succeeds
- **THEN** a `feature.retried` row with actor kind `user` and the feature name in details is written

### Requirement: Activity feed pagination and role-based visibility

The activity list endpoint SHALL support `limit` 1 to 500 (default 100), `offset` at least 0, optional `document_id`, and optional `actor` of 1 to 128 characters (422 outside bounds), returning events newest first. Admin-role callers SHALL see all event types, whereas non-admin callers (viewer and editor roles) SHALL see only events starting with `document.`, `feature.`, or `entity.` even when an `actor` filter is supplied.

#### Scenario: Editor cannot see authentication or admin events

- **WHEN** an editor queries the activity feed and the tenant has login, settings, tag-administration, and document events
- **THEN** login, settings, and tag-administration events are excluded while document and feature events are returned

#### Scenario: Actor filter does not widen non-admin visibility

- **WHEN** a non-admin caller queries activity with `actor` set to another user id
- **THEN** only that actor's events with the allowed document, feature, or entity prefixes are returned

### Requirement: Activity tab single layout, filters, and refresh

The Activity tab SHALL render one layout with no Simple/Advanced split, with expandable rows for severity, time, document, phase, event, and description. Text, severity (All, Info, Warning, Error), and phase filters SHALL filter loaded rows and persist search, severity, and phase locally; Reset SHALL clear filters, actor, and table layout. The feed SHALL refresh every 5 seconds and manually over the loaded window, deduplicate by id, and keep old rows with a notice on failure.

#### Scenario: Background refresh failure keeps loaded rows

- **WHEN** activity rows are already displayed and an automatic 5-second refresh request fails
- **THEN** the previously loaded rows stay mounted and a refresh-failed status message is shown

#### Scenario: Filters persist across reload

- **WHEN** a user selects severity `warning` and phase `intake` and reloads the page
- **THEN** those severity and phase filters are restored from local storage

### Requirement: Activity tab actor deep link, row links, and paging

The Activity tab SHALL apply an `actor` URL query parameter as a server-side actor filter from offset 0 and show the admin-fetched User dropdown only to admins; non-admins arriving on an `actor` link SHALL see only a clearable user chip and never fetch the user list. Rows with a document id SHALL offer a link that opens the document card, and a load-more control SHALL fetch further 100-row pages while more may exist with deduplication and error retry.

#### Scenario: Non-admin deep link does not fetch user list

- **WHEN** a non-admin user opens the Activity tab with `?actor=user-123`
- **THEN** no admin user-list request is sent, a clearable `User: user-123` chip is shown, and clearing it removes the actor filter and restores `#/activity`

#### Scenario: Admin selects user from dropdown

- **WHEN** an admin chooses a user in the User dropdown
- **THEN** the URL updates to carry that `actor` id and the feed reloads that user's allowed events from offset 0

#### Scenario: Load more appends deduplicated page

- **WHEN** the initial 100 events are loaded and the user clicks load 100 more
- **THEN** events at offset 100 are appended with any already-present ids deduplicated and a document label click opens that document

### Requirement: Per-document merged activity timeline

The per-document activity endpoint SHALL merge document audit events with chat citation items, deduplicate by id, sort newest first by timestamp then id, and accept `category` of `all` (default), `processing`, `access`, `edits`, or `chat` with `limit` 1 to 200 (default 50) and `offset` at least 0. The response SHALL include category-filtered `items`, `total` for that category, and `counts` for all five categories over the full merged set. Unknown documents SHALL return 404.

#### Scenario: Category filter keeps full category counts

- **WHEN** a document has 4 access events and 6 processing events and the client requests `category=access&limit=10`
- **THEN** `items` and `total` contain only the 4 access events while `counts` reports access 4, processing 6, and all 10

#### Scenario: Access and edit categorization

- **WHEN** a document has view and rename events plus tag and note events
- **THEN** view events fall into `access` and rename, tag, and note events fall into `edits`

### Requirement: Per-document chat citation visibility scoping

Chat citation items in a document's activity timeline SHALL include only assistant-message citations marked cited (uncited context items excluded) and be scoped by thread ownership: a named non-admin user SHALL see only citations from their own threads, and a named admin SHALL see citations from their own threads plus unowned threads. Citation snippets and details SHALL be bounded in size.

#### Scenario: Non-admin cannot see another user's chat citations

- **WHEN** user B's private chat cites document D and user A opens D's chat activity category
- **THEN** user B's citation item is not present in user A's results

#### Scenario: Admin does not see other users private thread citations

- **WHEN** admin M requests the activity of document D cited only in another user's owned thread
- **THEN** that other user's thread citation is excluded unless it is unowned or owned by admin M

### Requirement: Own history requires named user and principal isolation

Own search and activity history endpoints SHALL require an authenticated named user (`user_id` present), returning 403 for tenant-only tokens, and SHALL scope every query by tenant and principal. Results SHALL contain only the caller's searches, recently viewed document metadata, and thread metadata with message counts, never chat bodies or memory text. Deleting another user's or a missing search entry SHALL return 404.

#### Scenario: Tenant-only token denied own history

- **WHEN** a caller authenticates with a static tenant token that carries no user id and requests own history
- **THEN** the endpoint responds with 403

#### Scenario: User cannot delete another user's search

- **WHEN** user A calls delete on a search history id belonging to user B in the same tenant
- **THEN** the response is 404 and user B's entry remains intact

### Requirement: Search history deletion, clearing, and restore bounds

Own search history deletion SHALL return `deleted` 1 for an existing owned entry and clearing SHALL return the number of deleted entries. Restore SHALL accept 1 to 250 items whose query strings are non-blank and at most 300 characters after trimming and whose filters serialize to at most 4,000 characters, returning 422 on invalid items and `restored` equal to the item count on success.

#### Scenario: Oversized restore batch rejected

- **WHEN** a restore request submits 251 items
- **THEN** the request fails with 422 and no items are restored

### Requirement: Admin per-user history oversight and purge auditing

Admin per-user history endpoints SHALL require admin role for every method including reads (403 otherwise) and return 404 for unknown users in the tenant, returning only search entries, viewed-document metadata, and thread metadata and counts (never message bodies). Admin clears or single-item deletions SHALL write a `user.history_cleared` event with phase `admin`, `target_user_id`, and `deleted_count` (`1` for single delete); a 404 single-item delete SHALL write none.

#### Scenario: Non-admin cannot read another user's history

- **WHEN** an editor requests the admin per-user history endpoint for another user
- **THEN** the server responds with 403 and returns no history entries

#### Scenario: Admin purge audited with deleted count

- **WHEN** an admin clears 12 search entries belonging to user T
- **THEN** 12 entries are removed for T and a `user.history_cleared` audit row records `target_user_id` T and `deleted_count` 12
