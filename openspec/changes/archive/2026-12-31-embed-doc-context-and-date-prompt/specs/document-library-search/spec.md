## ADDED Requirements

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
