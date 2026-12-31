# Document Library and Search Specification

## Purpose

Defines how users browse, filter, sort, paginate, and select documents, how hybrid and structured search find documents, and how previews and files are safely served.

## Requirements

### Requirement: Authentication and tenant isolation

Every document list, detail, content, file, thumbnail, notes, tags, and activity read SHALL require valid credentials and be scoped to the caller's tenant, returning 401 when unauthenticated and 404 for an identifier belonging to another tenant rather than leaking its existence.

#### Scenario: Cross-tenant document access denied

- **WHEN** a caller requests the detail or file of a document owned by a different tenant
- **THEN** the server responds with 404 and returns none of the other tenant's metadata or bytes

#### Scenario: Missing credentials rejected

- **WHEN** a request reaches the document list without an authorization token or valid session
- **THEN** the server responds with 401

### Requirement: List page envelope and default visibility

The document list SHALL return pages of 1 to 200 items (default 50) with `total` matching count, `next_cursor` (null when no more rows exist), and sidecar maps for processing summaries, entity/chunk counts and primary category, per-document tags, and the current principal's favorites. When no status filter is given, documents of all statuses SHALL be included, including `active`, `processing`, `failed`, `quarantined`, and `duplicate`.

#### Scenario: Default list includes failed and active documents

- **WHEN** a tenant has active and failed documents and requests the list with no status filter
- **THEN** both active and failed documents appear in the results and total count

#### Scenario: Missing size metadata filled from disk

- **WHEN** a listed document lacks a `size_bytes` metadata value but its source file exists on disk
- **THEN** its list response metadata reports the measured file size in bytes

### Requirement: Sort orders and keyset stability

The list SHALL support sorting by ingestion time (`acquired`, default), document date (`created`), `title`, `category`, `status`, `entities`, and `chunks`, with direction `asc` or `desc` (default `desc`) and a document-id tiebreaker in the same direction. Null sort values SHALL always appear last in both directions, and pages SHALL not skip or repeat rows when new documents are added concurrently.

#### Scenario: Missing document dates sort last

- **WHEN** documents are sorted by document date ascending or descending
- **THEN** documents without a document date appear after all documents that have a date

#### Scenario: Stable page boundary during concurrent intake

- **WHEN** new documents are activated after page 1 is fetched and the client fetches page 2 with `next_cursor`
- **THEN** page 2 continues from the last row of page 1 without re-showing page 1 rows

### Requirement: Cursor validation

List cursors SHALL encode their version, sort key, direction, value type, and anchor id, and the server SHALL reject with 400 any malformed cursor, stale version, cursor replayed under a different sort or direction, mismatched value type, or out-of-range integer value.

#### Scenario: Cursor from another sort rejected

- **WHEN** a cursor issued for title ascending is sent with sort `acquired`
- **THEN** the request fails with 400 and `invalid cursor` detail

#### Scenario: Garbage cursor returns 400 not 500

- **WHEN** a caller supplies a non-base64 or truncated cursor string
- **THEN** the response is 400 rather than a server error

### Requirement: Composable list filters

The list SHALL match repeated `status` values and repeated `category` names as OR sets within each dimension, and `title` as a literal case-insensitive substring with wildcards escaped (category names at most 500 characters). `needs_attention=true` SHALL match only documents with a failed feature. `unidentifiable=true` SHALL match only flagged documents and `unidentifiable=false` SHALL exclude flagged documents while keeping unassessed ones.

#### Scenario: Needs attention ignores pending features

- **WHEN** one document has a running feature and another has a failed feature and `needs_attention=true` is applied
- **THEN** only the document with the failed feature is returned

#### Scenario: Literal percent in title filter

- **WHEN** the title filter contains `50%`
- **THEN** only titles containing the literal substring `50%` match, not titles starting with `50` and any suffix

### Requirement: Free-text query and tag filters

The list `q` parameter (at most 500 characters) SHALL split on whitespace and require every term to match the diacritic-folded title, original filename, an entity token value, or a note body. Repeated `tag` ids SHALL be combined according to `tag_match` (`all` by default, requiring every tag, or `any` matching any tag) and compose with all other list filters.

#### Scenario: Umlaut-insensitive query matches notes and titles

- **WHEN** `q` is `Fuhrerschein` and a document title is `Deutscher Führerschein` while another document only has a matching note body
- **THEN** both documents match the folded term

#### Scenario: All tag match requires every tag

- **WHEN** two tag filters are sent with `tag_match=all`
- **THEN** only documents linked to both tags are returned

### Requirement: Token filters and autocomplete

Token filters SHALL allow at most 20 non-blank tokens (400 above 20), combined by `token_match` (`all` default, `any` optional) with optional entity-type filter on folded exact values. Suggestions SHALL rank exact and prefix matches before substring, alias, and fuzzy matches (fuzzy at folded length 4 or more), restrict candidates to documents carrying all selected tokens, exclude already-selected tokens, and support `limit` 1 to 50 (default 10).

#### Scenario: Token limit exceeded

- **WHEN** a list request supplies 21 non-blank token filters
- **THEN** the server responds with 400 reporting `at most 20 tokens`

#### Scenario: Suggestions narrow by selected tokens and exclude selected

- **WHEN** a suggestion query for `fuh` is sent with one already-selected token `invoice`
- **THEN** returned suggestions exclude `invoice` in any case/diacritic form and are drawn only from documents that carry `invoice`

### Requirement: Hybrid retrieval channels and fusion

Hybrid search SHALL require `q` of 1 to 500 characters and `limit` 1 to 50 (default 10), fusing vector similarity, folded full-text rank with title/summary/filename bonus, and a soft entity-mention bridge via reciprocal rank fusion (constant 60). Full-text indexes SHALL include split camelCase and dot/digit-joined tokens, use an anchor-OR fallback below `min(3, limit)` strict hits, and cap results at 2 hits per document.

#### Scenario: Title match found when body chunks do not match

- **WHEN** a query's words match a document's title or summary but no individual body chunk matches all of them
- **THEN** full-text candidates can still come from the document's title/summary index entry rather than excluding the document

#### Scenario: Result diversity cap

- **WHEN** hybrid search returns up to `limit` hits for a query where one document has many matching chunks
- **THEN** at most 2 returned hits belong to the same document

### Requirement: Search filters and note lanes

Hybrid search SHALL apply optional `date_from` and `date_to` bounds inclusively against document date, and apply a `category` filter only when a category with that case-insensitive name actually exists for the tenant (an unknown category name SHALL be ignored rather than excluding the whole corpus). Indexed user notes SHALL be searched through full-text and vector lanes and can surface additional matching documents not already in the base hits.

#### Scenario: Hallucinated category filter ignored

- **WHEN** hybrid search is called with a category name that does not exist in the tenant
- **THEN** results are not filtered to zero by that category and date filters still apply

#### Scenario: Date range restricts document dates

- **WHEN** `date_from` and `date_to` are supplied
- **THEN** returned hits come from documents whose document date falls within the inclusive range

### Requirement: Search history recording privacy and resilience

Hybrid search SHALL record executed non-blank queries of at most 300 characters to the caller's search history by default only when a user or token principal exists, and SHALL skip recording when `record=false` or `incognito=true` is passed. Only category and date filter keys with string values up to 200 characters SHALL be persisted, and any history storage failure SHALL be logged while still returning search results normally.

#### Scenario: Incognito search not recorded

- **WHEN** a named user runs a search with `incognito=true`
- **THEN** hits are returned and no search history row is written for that query

#### Scenario: History store outage does not break search

- **WHEN** the search history repository raises an error during recording
- **THEN** the search endpoint still returns its result list to the caller

### Requirement: Boolean structured query execution

Structured Boolean queries SHALL support fields `any`, `title`, `summary`, `entity`, `tag`, `document_date`, and `ingestion_date` with allowed operators, enforcing nesting depth at most 5, at most 60 nodes, at most 10 regex rules (160 chars each), and text values at most 200 characters, returning 400 on violations. Execution SHALL return only `active` tenant documents with `total` and `elapsed_ms` and apply `before`/`after` strictly and `between` inclusively on calendar days.

#### Scenario: Non-active documents excluded from structured search

- **WHEN** a Boolean title rule matches text on both an active and a failed document
- **THEN** only the active document appears in `items` and `total` counts only active matches

#### Scenario: Invalid operator on tag field rejected

- **WHEN** a structured query applies the `regex` operator to `document_date` or names an unknown field
- **THEN** the endpoint returns 400 without executing SQL

### Requirement: LLM search refinement safe fallback

Refinement SHALL accept an utterance of 1 to 500 non-blank characters (400 otherwise) plus an optional current query tree and language hint (`en`, `de`, or `ro`), and SHALL always preserve a valid current query on failure. Any model exception, timeout, non-JSON reply, or invalid returned query tree SHALL return HTTP 200 with the unchanged current tree, `no_change=true`, and a fallback summary; pure acknowledgements or filler SHALL also produce `no_change=true`.

#### Scenario: Model failure keeps previous query

- **WHEN** the configured model raises an exception or returns prose instead of a JSON query tree during refinement
- **THEN** the response is HTTP 200 with `no_change=true`, the exact prior AST unchanged, and the fallback summary message

#### Scenario: Blank or oversized utterance rejected

- **WHEN** a refinement request sends only whitespace or more than 500 characters
- **THEN** the endpoint responds with 400

### Requirement: Write permissions and bulk selection contracts

Document mutations (delete, rename, metadata update, notes add, tag assign, re-ingest, rotate, feature retry or reprocess, and bulk tag or favorite updates) SHALL require editor or admin role and return 403 for viewers, while reads pass for any authenticated caller. Bulk tag and favorite endpoints SHALL accept 1 to 500 document ids (422 otherwise). Reprocess-all endpoints SHALL reject unknown features or groups with 404 and target only active or processing documents.

#### Scenario: Viewer denied document deletion and bulk tags

- **WHEN** a viewer-role caller attempts to delete a document or post a bulk tag change
- **THEN** each response is 403 and the document and its tags are unchanged

#### Scenario: Bulk endpoint id list too large

- **WHEN** a bulk tag or bulk favorite request supplies 501 document ids
- **THEN** the server responds with 422 and updates nothing

### Requirement: Safe file delivery and preview caching

The file endpoint SHALL serve `original` by default or `normalized` with fallback to original bytes when missing. Quarantined files and HTML, SVG, JavaScript, or XML content SHALL be forced to attachment `application/octet-stream` with sandbox policy and no-sniff headers. Attachment downloads and detail opens SHALL log activity deduplicated per 5-second window. Per-page thumbnails SHALL be limited to page numbers 1 to 100 and served only once generated.

#### Scenario: Quarantined file forced to download

- **WHEN** a caller requests inline preview of a quarantined or HTML document
- **THEN** the response uses attachment disposition, octet-stream type, sandbox policy, and nosniff rather than rendering inline

#### Scenario: Repeated detail opens within five seconds log once

- **WHEN** a client fetches the same document's detail aggregate twice within one 5-second bucket
- **THEN** at most one `document.viewed` activity row is created for that window

### Requirement: Contextual vector embeddings with unchanged stored text
The chunk-embedding feature SHALL pass each chunk to the embedding provider together with a bounded context header containing the document's non-blank title and summary (omitting blank values and not repeating a title the chunk already starts with, with summary header length capped). Stored chunk text, full-text index content and display snippets SHALL remain the unmodified chunk body only.

#### Scenario: Title and summary included in embedding input only
- **GIVEN** an extracted document with a non-blank title and summary and body chunks of its own text
- **WHEN** chunk embeddings are computed for the document
- **THEN** every embedding input sent to the embedding provider contains the title and summary context followed by that chunk's body text
- **AND** the stored chunk text and full-text index remain exactly the unmodified chunk body

#### Scenario: Blank metadata omits empty header lines
- **GIVEN** a document whose summary is blank or not yet available but whose title is non-blank
- **WHEN** chunk embeddings are computed
- **THEN** the embedding input includes the title context and chunk body without an empty summary line

#### Scenario: Context header is bounded
- **GIVEN** a document with an unusually long summary above the configured context-header cap
- **WHEN** its chunks are embedded
- **THEN** the summary portion of the embedding header is truncated to the cap before concatenating the chunk body

### Requirement: Metadata-ordered initial embedding and background version backfill
The system SHALL run initial chunk embedding for a new document only after automatic metadata extraction has completed, and on a chunk-embedding version upgrade SHALL re-queue previously completed documents for background re-embedding under existing concurrency limits without blocking HTTP requests or triggering metadata re-extraction.

#### Scenario: New document embeds after metadata is available
- **GIVEN** a newly ingested document in the staged pipeline
- **WHEN** the feature reconciler schedules feature runs
- **THEN** chunk embedding is only claimable after both text extraction and metadata extraction have completed, so first-pass vectors carry title and summary context

#### Scenario: Deploy backfills embeddings in background
- **GIVEN** active documents whose completed chunk embeddings have an older feature version
- **WHEN** the worker starts with the higher chunk-embedding version
- **THEN** those completed rows are marked pending and re-embedded in background batches within existing lane and thread concurrency limits
- **AND** document metadata extraction is not re-run for those backfilled documents and search requests continue returning hits during backfill

#### Scenario: Non-staged inline body-only vectors stay eligible for contextual backfill
- **GIVEN** legacy non-staged ingestion that embeds body-only chunks inline before `doc_metadata` runs
- **WHEN** inline feature ledger rows are recorded at activation
- **THEN** `chunk_embed` is recorded done at the prior pre-contextual feature version rather than the contextual version
- **AND** the next reconciler pass re-queues it for contextual re-embedding after metadata extraction
