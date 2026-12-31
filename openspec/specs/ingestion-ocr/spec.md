# Ingestion and OCR Specification

## Purpose

Defines how files enter the document pipeline, pass security and deduplication gates, are extracted with embedded text or OCR, and become viewable, searchable library documents.

## Requirements

### Requirement: Upload batch and per-file limits

The upload endpoint SHALL reject the whole batch with 400 when more than 101 files are sent, enforce a default 40 MB cap per file while streaming, and enforce a default 4,040 MB total upload body cap. Each file SHALL be streamed to a hidden temporary file and aborted and removed as soon as its size cap is crossed.

#### Scenario: Batch exceeds maximum file count

- **WHEN** a caller uploads 102 files in one request
- **THEN** the request fails with 400 and no files are written to intake

#### Scenario: Mixed accepted and rejected files

- **WHEN** a batch contains one 1 MB PDF, one file larger than 40 MB, and one empty file
- **THEN** the oversized and empty files are listed as rejected with reasons and only the PDF is accepted into intake

### Requirement: Upload filename hygiene and non-clobbering publication

Uploaded filenames SHALL be reduced to a safe basename and rejected when blank, `.`, `..`, hidden dot-prefixed names, `~$` lockfiles, `.part` suffixes, or path separators. Accepted files SHALL be published without overwriting an existing file, using a short unique suffix on name collision, and temporary partial files left behind by aborted uploads SHALL never be claimed by the worker.

#### Scenario: Unsafe filenames rejected individually

- **WHEN** an upload contains files named `.hidden.pdf`, `~$lock.docx`, `notes.pdf.part`, and `ok.pdf`
- **THEN** only `ok.pdf` is accepted and the other three are returned as rejected with invalid filename reasons

#### Scenario: Name collision with existing intake file

- **WHEN** a user uploads `invoice.pdf` while `invoice.pdf` already exists in the intake folder
- **THEN** a new uniquely suffixed filename is published and the existing file is left unchanged

### Requirement: Upload concurrency bound

Upload writes SHALL be limited to 4 concurrent multipart batches in the server process, and further upload requests SHALL fail with 429 carrying a `Retry-After: 5` response header rather than queueing unbounded disk writes.

#### Scenario: Fifth concurrent upload refused

- **WHEN** 4 upload batches are still being written and a fifth upload starts
- **THEN** the fifth request receives 429 with `Retry-After: 5` and existing uploads continue

### Requirement: Content-based security policy

The pipeline SHALL detect file type by content rather than filename extension and allow plain text, Markdown, PDF, PNG, JPEG, TIFF, and WebP images, and DOCX, XLSX, and PPTX Office files. Dangerous MIME types such as executables, shared libraries, ZIP, TAR, GZIP, 7z, RAR, and Java archives SHALL be quarantined, and unsupported types or files above the configured size limit (default 200 MB) SHALL fail without becoming active.

#### Scenario: Archive quarantined

- **WHEN** a dropped file has ZIP or executable content with a `.pdf` filename extension
- **THEN** the job becomes `quarantined` and the document is recorded `quarantined` with a warning activity entry rather than extracted

#### Scenario: Oversized or unsupported file rejected

- **WHEN** a dropped file exceeds 200 MB or has a non-allowed MIME type outside the dangerous set
- **THEN** it is recorded `failed` with error code `too_large` or `unsupported_type` and never marked `active`

### Requirement: Content deduplication per tenant

Ingestion SHALL hash each candidate file and compare its SHA-256 digest against existing active documents of the same tenant, recording a content match as `duplicate` linked to the winning document and relocating it out of intake instead of extracting a second copy.

#### Scenario: Exact re-drop of an active document

- **WHEN** a file identical in content to an already active document is dropped into intake
- **THEN** a terminal `duplicate` record pointing to the original document is created and the original active document is unchanged

### Requirement: Staged processing lifecycle and activation

When staged ingestion is enabled (the production compose default), intake SHALL create a `processing` document with a staged source path and seed its stage ledger with extraction plus catalog feature stages, without running OCR on the intake thread. The extraction stage SHALL write canonical text, per-page metadata, and system document artifacts in an isolated build location and atomically publish them when flipping the document to `active`.

#### Scenario: Document becomes active after extraction

- **WHEN** the extraction stage completes successfully for a `processing` document
- **THEN** the document status becomes `active`, canonical artifacts exist under the document directory, and dependent feature stages become eligible to run

#### Scenario: Dependent stages wait for prerequisites

- **WHEN** a downstream feature stage has not yet satisfied all of its prerequisite stages with a `done` state
- **THEN** the background reconciler does not claim that downstream stage

### Requirement: Stage retries and terminal failures

Failed stage executions SHALL be retried by the background reconciler with exponential backoff starting at 30 seconds up to the stage attempt cap (default 3 attempts), and expired worker leases SHALL be reclaimed by other workers. Deterministic render-limit violations and missing staged sources SHALL fail the document immediately as `failed` without retry and mark its remaining feature rows non-retryably closed.

#### Scenario: Transient extraction error retries

- **WHEN** extraction raises a non-deterministic exception on attempt 1 of a document
- **THEN** its extraction ledger row is marked `failed` with a scheduled backoff retry and the document is not permanently failed yet

#### Scenario: Render memory limit fails immediately

- **WHEN** page rasterization raises a render-limit-exceeded error that cannot succeed on retry
- **THEN** the document immediately becomes `failed` with `render_limit_exceeded` and its pending or running feature rows are closed at maximum attempts

#### Scenario: Exhausted root stage closes dependents

- **WHEN** a root feature stage exhausts its maximum attempts with failures
- **THEN** still-pending transitive dependent feature rows are marked `failed` with an upstream-failure reason instead of staying pending forever

### Requirement: Extraction routing across formats

Plain text and Markdown SHALL be read directly. DOCX, XLSX, and PPTX files SHALL be converted to PDF first and run through the PDF path. For PDFs, pages without embedded text SHALL be OCR'd at the configured DPI (default 200); pages with image coverage at or above 80% and embedded text quality below 0.5 SHALL also be OCR'd and the embedded versus OCR text compared so the better candidate is kept.

#### Scenario: Born-digital PDF uses embedded text

- **WHEN** every page of a PDF has clean embedded text below the scan image-coverage threshold
- **THEN** extraction method is `pdf_text` with no OCR pages and the original PDF is the canonical system document

#### Scenario: Mixed scan and digital PDF

- **WHEN** some PDF pages keep embedded text and others choose OCR text
- **THEN** extraction method is `pdf_mixed`, both text sources appear in page order, and the original PDF remains the canonical system document

### Requirement: Searchable PDF text layer for OCR documents

Fully OCR-processed PDFs where all pages select OCR text, and standalone OCR'd images, SHALL produce a normalized searchable PDF that overlays an invisible text layer on the page images so viewers can select and search text. Extracted text SHALL have NUL bytes removed before storage and indexing.

#### Scenario: Scanned PDF gets selectable text layer

- **WHEN** a scanned PDF has OCR selected on every page and a PDF builder is configured
- **THEN** the stored system document is the searchable PDF carrying an overlaid text layer and page OCR line geometry is saved for overlays

#### Scenario: Direct image downscaled and wrapped

- **WHEN** a standalone image larger than 12,000,000 pixels is ingested
- **THEN** it is downscaled to fit the 12,000,000-pixel budget before OCR and packaged with its OCR text into a searchable PDF

### Requirement: Pluggable OCR engines and live concurrency

The worker SHALL support `paddleocr` (default), `rapidocr`, and `glm-ocr` engines behind one OCR interface, using a pool of OCR processes sized by the configured concurrency (default 4, valid range 1 to 32). A persisted OCR concurrency change SHALL be live-reloaded by the worker between intake scans without a restart, whereas an OCR engine change SHALL take effect only on the next worker restart.

#### Scenario: Concurrency edit applies live

- **WHEN** an operator saves a new OCR concurrency between 1 and 32 through the OCR settings endpoint
- **THEN** the worker picks up the new pool parallelism between ingest scans without a worker restart

#### Scenario: Engine change deferred to restart

- **WHEN** the saved OCR engine differs from the engine the running worker was started with
- **THEN** the running worker keeps using its existing OCR engine until restarted

### Requirement: OCR settings permissions and recommendation

Reading OCR settings and the device-aware OCR recommendation SHALL require an admin role, and updating OCR settings SHALL require a platform-admin host token (session logins and database-issued API tokens receive 403 even for admins). OCR concurrency values outside 1 to 32 or unknown engine names SHALL be rejected with 422. The recommendation SHALL be advisory only and never apply changes automatically.

#### Scenario: Session admin cannot update global OCR settings

- **WHEN** a logged-in tenant admin with a session token sends an OCR settings update
- **THEN** the server responds with 403 and the stored OCR settings are unchanged

#### Scenario: Device recommendation returned without side effects

- **WHEN** an admin requests the OCR recommendation on an Intel CPU host without a GPU
- **THEN** the response recommends `rapidocr` with a core- and memory-bounded concurrency between 1 and 6, and the saved settings are not modified

### Requirement: In-place re-ingest preserves identity

Re-ingest SHALL stage a fresh copy of the stored original under a new work directory and reset extraction plus catalog feature rows so a worker re-extracts into the same document id, preserving its notes, tags, favorites, and links. Re-ingest SHALL be refused with 409 if staged ingestion is disabled or any feature row is currently running, and with 404 if the document or its original file no longer exists.

#### Scenario: Re-ingest keeps notes and tags

- **WHEN** an editor re-ingests a document that has notes and assigned tags
- **THEN** the response reports `queued` with the same document id and the document keeps its notes and tags across re-extraction

#### Scenario: Concurrent processing blocks re-ingest

- **WHEN** a document has a feature currently running and re-ingest is requested
- **THEN** the request fails with 409 and the running work is not reset

### Requirement: Whole-document rotation bounds and reprocessing

Rotation SHALL accept only 90, 180, or 270 degrees clockwise (other values rejected with 422), applying a lossless page rotation flag for PDFs and rotating and re-encoding image pixels for images. Rotation SHALL reject sources above 64 MiB with 413, PDFs above 2,000 pages with 422, and images above 16,000,000 pixels with 422, and on success queue in-place re-extraction under the same document id and record a rotation activity event.

#### Scenario: Unsupported angle rejected

- **WHEN** rotation is requested with `degrees=45`
- **THEN** the request fails with 422 and the stored original is untouched

#### Scenario: Rotate uprights document and queues OCR

- **WHEN** an editor rotates a 3-page PDF by 90 degrees and no features are running
- **THEN** the PDF page rotations are updated without re-rasterization, the same document id is queued for re-extraction, and a rotation event recording 90 degrees is written

### Requirement: Heavy-action rate and memory guards

In-place re-ingest and rotation API executions SHALL be limited to 20 requests per minute per tenant per action and at most 2 concurrently executing guarded operations, returning 429 with a `Retry-After` header when the rate or concurrency budget is exceeded.

#### Scenario: Too many re-ingest requests in one minute

- **WHEN** a tenant exceeds 20 guarded re-ingest executions within a minute
- **THEN** further requests receive 429 with a `Retry-After` header until the window allows more
