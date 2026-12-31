# Tags and Metadata Specification

## Purpose

Defines tenant-shared manual tags, per-document tag assignment and notes, and manual title, location, and date overrides protected from automatic metadata overwrites.

## Requirements

### Requirement: Tag creation fields and palette validation

Creating a tag SHALL require a name of 1 to 50 characters with non-blank trimmed content, allow a description up to 200 characters, and require a palette color token (`slate` default, `gray`, `red`, `orange`, `amber`, `green`, `teal`, `blue`, `violet`, `pink`). Display names SHALL preserve original casing and emoji, with surrounding whitespace trimmed on save. Invalid colors, blank names, or over-length fields SHALL return 422.

#### Scenario: Valid tag created

- **WHEN** an editor submits name `Steuer 2026`, description `Tax filings`, and color `teal`
- **THEN** the tag is created with status `active`, color `teal`, and document count 0 and a tag-created activity row is written

#### Scenario: Freeform hex color or blank name rejected

- **WHEN** a create request supplies color `#ff0000` or a name consisting only of spaces
- **THEN** the request is rejected with 422 and no tag is created

### Requirement: Tag normalization and duplicate or similar detection

Tags SHALL be deduplicated per tenant on a normalized key computed by Unicode NFKC normalization, lowercasing/casefolding, stripping emoji, and collapsing and trimming whitespace. An exact normalized match to an active tag SHALL return 409 with code `duplicate` and the existing tag's id and name. Unless `allow_similar=true` is set, a token-set Jaccard similarity of at least 0.6 against an existing active tag SHALL return 409 with code `similar` and up to 3 candidate tags.

#### Scenario: Case and emoji variant is a duplicate

- **WHEN** an active tag `Fahrzeug` exists and a user creates `fahrzeug 🚗`
- **THEN** the server returns 409 with code `duplicate` and points to the existing tag without creating a row

#### Scenario: Word-order variant offers similar warning and override

- **WHEN** active tag `rome trip` exists and a user creates `trip rome` without `allow_similar`
- **THEN** the server returns 409 with code `similar`, and resending with `allow_similar=true` creates the new tag

#### Scenario: Name of merged tag can be reused

- **WHEN** a tag was marked `merged` and is no longer active
- **THEN** creating a new active tag with the same normalized name succeeds

### Requirement: Tenant active tag cap

Each tenant SHALL have at most 100 active tags, enforced atomically at storage time so concurrent creators cannot exceed the cap, and tag creation beyond the cap SHALL be refused with 409. Merged or deleted tags SHALL NOT count toward the active cap.

#### Scenario: 101st active tag refused

- **WHEN** a tenant already has 100 active tags and an editor creates another active tag
- **THEN** the creation is rejected with 409 and only the original 100 active tags remain

### Requirement: Active tag listing with counts and filter

Listing tags SHALL return only `active` tags sorted by name, each with its current linked `document_count`. An optional case-insensitive query string SHALL return tags whose name or normalized key contains the trimmed query as a substring.

#### Scenario: Merged tags hidden and counts updated

- **WHEN** one tag is merged into another tag that is already linked to 3 documents
- **THEN** listing tags omits the merged loser and returns the survivor with its updated document count

### Requirement: Tag rename, recolor, and description update

Updating a tag SHALL modify only provided fields on an existing active tag and return 404 for unknown or non-active tags. Renaming SHALL re-normalize the new name and return 409 with code `duplicate` if another active tag already owns that normalized key, while keeping the tag itself's current name allowed. Invalid colors or blank names SHALL return 422, and successful updates SHALL write a tag-updated activity row.

#### Scenario: Rename collides with another active tag

- **WHEN** active tags `Finance` and `Tax` exist and `Tax` is renamed to `finance`
- **THEN** the update fails with 409 code `duplicate` and both names remain unchanged

#### Scenario: Recolor and description only

- **WHEN** an editor patches only color `violet` and description `Updated note` on a tag
- **THEN** name and normalized key stay unchanged, the new color is stored, and a tag-updated activity row is recorded

### Requirement: Tag deletion with in-use protection and force

Deleting a tag SHALL be idempotent, returning 204 without an audit row when the tag id does not exist. When the tag is linked to at least one document and `force=true` is not set, deletion SHALL fail with 409 code `in_use` and include `document_count`. With `force=true` or zero links, deletion SHALL remove the tag and all its document links, writing a warning-severity deletion activity row when it was in use and info severity otherwise, with the document count in details.

#### Scenario: In-use tag requires force

- **WHEN** a tag used on 4 documents is deleted without `force=true`
- **THEN** the response is 409 code `in_use` reporting `document_count` 4 and the tag and links stay intact

#### Scenario: Force delete unlinks and audits as warning

- **WHEN** an editor deletes that tag with `force=true`
- **THEN** the tag and its 4 document links are removed and a warning-severity tag-deleted activity row records 4 documents

### Requirement: Tag merge into surviving tag

Merging tag A into survivor tag B SHALL require both to exist with `active` status in the same tenant (404 otherwise) and SHALL reject merging a tag into itself with 422. Merge SHALL link all documents carrying A to B (deduplicated for documents already carrying B), remove A's document links, mark A as `merged` with a pointer to B, hide A from active tag lists, and record a tag-merged activity row with the number of affected documents and method `manual`.

#### Scenario: Overlapping links deduplicated

- **WHEN** tag A is on documents 1 and 2, survivor B is on document 2, and A is merged into B
- **THEN** documents 1 and 2 each carry B exactly once, A has no remaining links, A is marked `merged`, and the activity details record 2 moved documents

#### Scenario: Self merge and missing survivor rejected

- **WHEN** merge is requested with identical source and survivor ids, or with a nonexistent survivor id
- **THEN** self-merge returns 422 and a missing survivor returns 404, leaving links unchanged

### Requirement: Single-document tag assignment idempotency

Assigning or removing a single tag SHALL require editor or admin role and an existing document and active tag (404 otherwise). Both SHALL be idempotent: non-changes return 204 with no activity row, while real changes write `document.tagged` or `document.untagged`. Listing document tags SHALL return them sorted by name to any tenant reader, and storage SHALL enforce at most 20 tag links per document.

#### Scenario: Duplicate assignment writes no second audit row

- **WHEN** an editor assigns tag T to document D twice in a row
- **THEN** both calls succeed with 204, T is linked once, and exactly one per-document tag-assigned activity row exists

#### Scenario: Inactive or unknown tag cannot be assigned

- **WHEN** a caller tries to assign a tag whose status is `merged` or a random tag id
- **THEN** the server responds with 404 and the document's tags are unchanged

#### Scenario: Twenty-first tag link rejected by storage

- **WHEN** a document already carries 20 tags and a new tag link insert is attempted
- **THEN** storage rejects the insert atomically rather than allowing 21 tags on the document

### Requirement: Bulk tag assignment and removal

Bulk tag updates SHALL accept 1 to 500 document ids (422 otherwise) and add/remove tag sets, requiring editor or admin role. All tag ids SHALL be validated before any link change so an unknown tag fails the whole call with 404 and changes nothing. Unknown document ids SHALL be skipped, add/remove SHALL use idempotent set semantics, and at most one summary `document.tagged` and one summary `document.untagged` activity row SHALL be written per call.

#### Scenario: Unknown tag id prevents partial update

- **WHEN** a bulk request lists one valid tag id and one nonexistent tag id in `add`
- **THEN** the request fails with 404 and none of the valid tags are added to any document

#### Scenario: Stale document ids skipped with summary audit

- **WHEN** a bulk add targets 3 document ids of which 2 still exist, adding tag T
- **THEN** both existing documents gain T, the response reports `updated` 2, and one summary tag-assigned activity row lists the affected document count

### Requirement: Immutable document notes with best-effort embeddings

Notes SHALL be immutable entries storing author id, author email, creation time, and a 1 to 2,000-character body with non-blank trimmed content (stored trimmed). Listing notes SHALL return them newest first to any tenant reader (404 for unknown documents). Adding a note SHALL require editor or admin role, reject blank bodies with 422, save even when embedding generation fails, and write a `document.note_added` activity row.

#### Scenario: Note saved when embedding provider fails

- **WHEN** an editor adds a valid note and the embedding provider raises an error
- **THEN** the note is persisted and listed newest first and a note-added activity row is written

#### Scenario: Whitespace-only note rejected

- **WHEN** a caller submits a note body of spaces and newlines
- **THEN** the server returns 422 and saves no note

### Requirement: Note deletion restricted to author or admin

A note SHALL be deletable only by its own author or an admin-role caller, with other callers receiving 403. Deleting a nonexistent note or a note belonging to another document SHALL return 404. A successful deletion SHALL remove the note, return 204, and record a `document.note_deleted` activity row containing the note author's email and a full snapshot of the deleted note body so the audit trail outlives the note.

#### Scenario: Non-author non-admin cannot delete

- **WHEN** a different non-admin editor tries to delete someone else's note
- **THEN** the request fails with 403 and the note remains

#### Scenario: Deleted note body preserved in activity

- **WHEN** an admin deletes a note authored by another user with body `Correct plate: K-AB 1234`
- **THEN** the note is gone and the note-deleted activity details contain that exact body string

### Requirement: Manual title rename and reset to automatic

Renaming a document title SHALL require a 1 to 200-character string with non-blank trimmed content (stored trimmed; 422 otherwise) and set manual source so automatic metadata generation never overwrites it. Resetting SHALL restore automatic source while keeping the current title until the next metadata run. Both SHALL require editor or admin role and write a `document.renamed` activity row.

#### Scenario: Manual title survives metadata reprocessing

- **WHEN** a user renames a title to `Lease agreement 2026` and the metadata feature runs again later
- **THEN** the title remains `Lease agreement 2026` with manual source until reset

#### Scenario: Whitespace-only title rejected

- **WHEN** a rename request supplies only whitespace inside the 200-character limit
- **THEN** the response is 422 and the prior title and source are unchanged

### Requirement: Manual Location and Document Date overrides

Only `location` (up to 200 characters, stored trimmed with blank becoming null) and `document_date` (ISO calendar date) SHALL support manual overrides with per-field `manual` or `auto` source flags, and manual values SHALL NOT be overwritten by metadata reprocessing. Reset SHALL restore the latest auto value (or current value if none) and set `auto` source; combining a value with its reset flag SHALL return 422.

#### Scenario: Manual values protected during reprocessing

- **WHEN** an editor sets location `München` and a document date and metadata reprocessing extracts different candidates
- **THEN** the document keeps the manual location and date with `manual` source flags while storing auto candidates separately

#### Scenario: Conflicting value and reset rejected

- **WHEN** a metadata patch sets `location` and `reset_location=true` in the same body
- **THEN** the server responds with 422 and neither field is changed

#### Scenario: Reset restores auto candidate and audits changes

- **WHEN** an editor resets a manually overridden location for which an auto-extracted value `Berlin` exists
- **THEN** location becomes `Berlin` with source `auto` and a metadata-updated activity row records the old and new values

#### Scenario: Omitted fields untouched and no-op unlogged

- **WHEN** a metadata patch updates only `document_date` and leaves `location` omitted, followed by an empty patch `{}`
- **THEN** the first patch leaves location and its source unchanged and the empty patch writes no metadata-updated activity row

### Requirement: Automatic document date selects issue date and never birthdate
Automatic metadata extraction (across every supported metadata LLM provider) SHALL define `document_date` as the document's own issue, publication or letter date (for ID cards and driving licences the issue date such as field `4a`/`Ausstellungsdatum`, never a person's date of birth such as field `3`, `Geburtsdatum` or `geboren am`), and SHALL return `'n/a'` (stored as no date) rather than a birthdate or guessed date when no issue/document date is determinable.

#### Scenario: ID card with both birthdate and issue date
- **GIVEN** a driving licence containing field `3` birthdate `17.04.08` and field `4a` issue date `08.01.26`
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** the stored automatic document date is `2026-01-08` rather than `2008-04-17`

#### Scenario: Letter with its letter date
- **GIVEN** a letter whose text states its writing date and references an unrelated personal birthday in the body
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** `document_date` is the letter date rather than the personal birthday

#### Scenario: Only birthdate present and no issue date
- **GIVEN** a document excerpt that contains a person's birthdate but no issue, letter or publication date
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** extraction returns `'n/a'` and normalization stores no document date (`null`) rather than the birthdate

### Requirement: Non-forced prompt rollout and targeted retry safety
Changing the metadata extraction prompt SHALL NOT change the metadata feature's version number or automatically reset existing documents' metadata to pending on deploy. Corrections to existing auto dates SHALL occur only through explicit per-document metadata retry or manual edit, and explicit retry SHALL leave manual date overrides untouched.

#### Scenario: Deploy triggers no corpus metadata re-run
- **GIVEN** existing documents with completed automatic metadata extraction
- **WHEN** the backend and worker deploy the updated metadata prompt
- **THEN** previously completed metadata feature rows keep their version and completion status and are not re-queued

#### Scenario: Explicit retry recomputes auto date under new rule
- **GIVEN** an ID-card document whose automatic date source is `auto` and currently holds a birthdate from an earlier extraction
- **WHEN** a user with editor or admin role triggers single-feature metadata retry and the model returns the issue date
- **THEN** the document's automatic document date is updated to the returned issue date

#### Scenario: Manual date override survives explicit retry
- **GIVEN** a document whose date source is `manual`
- **WHEN** a user triggers single-feature metadata retry
- **THEN** the manual document date remains unchanged while the latest auto candidate is stored separately for reset-to-auto
