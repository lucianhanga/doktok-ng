# Ingestion, OCR, Library Search, Tags, and Activity — Architecture

A high-level map of how files become searchable documents and how tags, manual metadata, notes,
and audit/activity fit together. This document summarizes current code on `main`; it deliberately
links to the existing deep dives and ADRs instead of repeating them.

Companion behavior contracts (source of truth for intended current behavior):
[ingestion-ocr](../../openspec/specs/ingestion-ocr/spec.md),
[document-library-search](../../openspec/specs/document-library-search/spec.md),
[tags-and-metadata](../../openspec/specs/tags-and-metadata/spec.md), and
[activity-and-audit](../../openspec/specs/activity-and-audit/spec.md). End-user guides are in
[docs/manuals/documents-and-search.md](../manuals/documents-and-search.md) and
[docs/manuals/tags-and-notes.md](../manuals/tags-and-notes.md).

Related deep dives and ADRs (read these for the full rationale):

- [Information extraction, indexing & retrieval](search-and-extraction.md) and its
  [HTML companion](search-and-extraction.html) — detailed NLP, diacritic folding, query building,
  entity bridge, and RAG/chat search pipelines.
- [Overall architecture](doktok-ng-architecture.md) and the
  [2026-10 document-processing consistency audit](document-processing-audit-2026-10.md) (the three
  state machines: ingestion job, document row, feature ledger).
- ADRs: [0004 folder ingestion](../adr/ADR-0004-folder-ingestion-with-db-job-state.md),
  [0005 hybrid retrieval first](../adr/ADR-0005-hybrid-retrieval-first-search-milestone.md),
  [0006 local-first / no-egress](../adr/ADR-0006-local-first-no-egress-security.md),
  [0007 multi-tenancy](../adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md),
  [0009 feature reconciliation](../adr/ADR-0009-document-feature-reconciliation.md),
  [0010 PaddleOCR default](../adr/ADR-0010-paddleocr-default-ocr-engine.md),
  [0012 activation ordering](../adr/ADR-0012-referential-integrity-and-activation-ordering.md),
  [0013 document-list query contract](../adr/ADR-0013-document-list-query-contract.md),
  [0015 staged ingestion](../adr/ADR-0015-staged-ingestion-pipeline.md),
  [0017 unidentifiable marker](../adr/ADR-0017-unidentifiable-document-marker.md),
  [0019 Office via Gotenberg](../adr/ADR-0019-office-documents-via-local-gotenberg.md), and
  [0021 pluggable OCR](../adr/ADR-0021-pluggable-ocr-engines-and-device-aware-recommendation.md).

## 1. Where code lives (ports and adapters)

DokTok NG is a hexagonal modular monolith (import-linter enforced):

- **Contracts:** `contracts/doktok_contracts/` — Pydantic schemas (`Document`, `Tag`, `DocumentNote`,
  `AuditEvent`, `DocumentFeature`, `ListAnchor`, etc.) and port protocols (`DocumentRepository`,
  `FeatureRepository`, `TagRepository`, `OcrExtractor`, `AuditLogRepository`, `Retriever`, etc.).
- **Domain logic:** `core/doktok_core/` — `ingestion/` (pipeline orchestration, staged `ExtractStage`,
  layout, drop stability), `extraction/` (MIME routing, PDF OCR selection, embedded-vs-OCR judge,
  quality heuristic), `features/` (feature catalog, processors, reconciler), `security/policy.py`,
  `tags/` (normalization, palette, in-memory oracle), `search/query_ast.py` (Boolean query AST), and
  `audit/logger.py`.
- **Adapters:**
  - `storage/postgres/` — repositories, generated FTS/fold functions, migrations.
  - `storage/filesystem/` + filesystem layout in `core/.../ingestion/layout.py` — per-tenant
    directories under `{files_root}/{tenant_id}/`.
  - `modalities/files/` — text/PDF extractors, MIME detection, rasterization, rotation, and the
    searchable-PDF builder/rebuilder.
  - `providers/paddleocr/`, `providers/rapidocr/`, and `providers/ollama/` (`OllamaVisionOcr`) — the
    three OCR adapters behind `OcrExtractor`.
  - `retrieval/hybrid/` — `HybridPostgresRetriever` combining vector, FTS, KG mention, and note signals.
  - `apps/backend/doktok_api/routers/` — HTTP boundary (`ingestion.py`, `documents.py`, `tags.py`,
    `search.py`, `search_query.py`, `tokens.py`, `audit.py`, `history.py`, `settings.py`).
  - `apps/worker/` — `worker.py` (folder watcher + reconciliation loop), `composition.py` (wires
    ports, OCR pools, feature processors, reconciler lanes), `drop_bridge.py` (SMB drop share bridge).
  - `apps/ui/src/` — `DocumentsPanel.tsx`, `DocumentsFilterControls.tsx`, `DocumentDetail.tsx`,
    `DocumentPreviewModal.tsx`, `TagsPanel.tsx`, `DocTagsEditor.tsx`, `ActivityPanel.tsx`, `App.tsx`.

Every repository query is scoped by `tenant_id` (plus principal scoping for favorites and personal
history). Router-level RBAC in `main.py` applies `make_write_guard(Role.EDITOR)` to the documents,
tags, ingestion, search, and audit routers (safe methods `GET`/`HEAD`/`OPTIONS` pass for any
authenticated caller; mutating methods require editor or admin). `/api/v1/settings/**` and
`/api/v1/admin/**` require admin for all methods; global OCR settings `PUT` additionally requires
`PlatformAdmin` (host-provisioned static operator tokens only).

## 2. Intake paths and the two document state machines

### Intake sources

1. **HTTP upload** (`POST /api/v1/ingestion/upload` in `routers/ingestion.py`):
   - Per-tenant layout under `{files_root}/{tenant_id}/ingest/`. Writes to a hidden
     `.upload-<uuid>.part` file in 1 MiB chunks and publishes via an atomic hard link
     (`os.link`) to a non-colliding name (`stem-<8hex>` suffix on collision), so the worker never
     sees a half-written file and concurrent uploads never clobber each other.
   - `_safe_filename` NFC-normalizes and rejects dotfiles, `~$` lockfiles, `.part` suffixes, and
     traversal components. Per-file limit `max_request_mb` (default **40 MB**) is checked while
     writing; whole-batch body limit `max_upload_mb` (default **4,040 MB**) is enforced by middleware.
     Batch count limit `max_upload_files` defaults to **101**; exceeding it rejects the entire batch
     with 400 while individual bad/empty files are listed in `rejected`.
   - Concurrency bounded by a semaphore of **4** concurrent upload requests (5th gets **429** with
     `Retry-After: 5`). Orphan `.upload-*.part` files older than `PART_RETENTION_SECONDS` (1 hour) are
     swept at startup and every 300 s on upload traffic.
   - Records `document.uploaded` with the **human** actor (`actor_identity(tenant)`) so later
     `worker`-actor pipeline events do not erase who uploaded the file.
2. **Folder / SMB drop** (`worker.py` watching `ingest/`, plus `drop_bridge.py` bridging the Samba
   `/drop` share into `ingest/` and `/drop/enhanced` into `ingest.enhanced/`). The bridge enforces
   extension/size guards, stability window, free-space headroom, and `O_NOFOLLOW` regular-file copies;
   the pipeline still performs its own content-MIME decision. See
   [drop-folder-scanner.md](../operations/drop-folder-scanner.md) for bridge runbook details.

### Three related states (do not conflate them)

1. **Ingestion job** (`ingestion_jobs`, `JobStatus`): `queued` → `detecting` / `hashing` (and
   `normalizing` / `extracting` / `activating` on the inline path) → terminal `active`, `failed`,
   `quarantined`, or `duplicate`. In staged mode the job reaches `active` as soon as *intake* finishes
   (it means "intake complete, ledger owns extraction now", not necessarily that extraction is done).
2. **Document row** (`documents.status`, `DocumentStatus`): `processing`, `active`, `failed`,
   `quarantined`, `duplicate`.
3. **Feature ledger rows** (`document_features.status`, `FeatureStatus`): `pending`, `running`,
   `done`, `failed`, each with `attempts`, `max_attempts` (default 3), `feature_version`,
   `next_attempt_at`, and lease timestamps.

**Flag defaults (worth knowing):** `Settings.staged_ingestion` is `False` in `config.py` (and the
inline `_activate` path is the fallback), but `docker-compose.prod.yml` sets
`DOKTOK_STAGED_INGESTION: ${DOKTOK_STAGED_INGESTION:-true}`, so production runs the staged path.

### Intake gates (shared by inline and staged paths)

`process_file` in `core/doktok_core/ingestion/pipeline.py` runs the cheap coupled prefix inline:

1. Claim a stable file from `ingest/` into `in.process/{job_id}/` and create the job row.
2. SHA-256 hash + libmagic MIME detection (content-based, not extension).
3. Deduplication: `find_active_by_sha256` (and the partial unique index on active `sha256` at
   activation, `uq_documents_active_sha`). A content match records a `duplicate` document row with
   `duplicate_of` pointing at the winner and moves the copy to `duplicates/` — no second extraction.
4. Security policy (`DefaultSecurityPolicy`): size above `max_file_mb` (default **200 MB**) → `REJECT`
   (`too_large`); dangerous MIMEs (executables, shared libraries, ZIP/TAR/GZIP/7z/RAR/JAR) →
   `QUARANTINE`; allowlist = `text/plain`, `text/markdown`, `application/pdf`, PNG/JPEG/TIFF/WebP, and
   OOXML DOCX/XLSX/PPTX → `ALLOW`; anything else → `REJECT` (`unsupported_type`). Note the SMB bridge
   passes a wider filename-extension list (`.doc`, `.odt`, `.csv`, `.rtf`, …) into `ingest/` — those
   extra extensions still fail `unsupported_type` unless their MIME is added to the pipeline policy.
5. On allow: **staged** path calls `_create_processing_document` (creates a `processing` document row
   with `metadata.staged_source` and `size_bytes`, seeds the stage ledger with `extract` v1 plus the
   catalog features, and marks the job `active`). **Inline** path runs `_activate` immediately.
   Security reject/quarantine happens *before* staging and relocates the file to `docs.failed/` or the
   quarantine area with a terminal tombstone document row and activity entry.

### Staged extraction (`ExtractStage`) and atomic activation

`ExtractStage` (`core/doktok_core/ingestion/extract_stage.py`, name `extract`, version 1, no
dependencies) is driven by the reconciler:

- Skips unless the document is still `processing`; resolves `staged_source` (recovering from a
  previously written `docs.active/<id>/original.*` if an older crash interrupted cleanup).
- Calls `extract_document` and detects language (`detect_language`).
- Builds artifacts into an isolated per-attempt directory `.building-<id>-<token>` inside
  `docs.active/`, never writing straight into a live folder.
- Publishes under a per-document cross-process file lock (`flock`): re-checks fencing
  (`status == processing` and `metadata.staged_source` unchanged so a concurrent rotate/re-ingest wins),
  renames any prior `docs.active/<id>` to a `.backup-` folder, renames build → live, and calls
  `document_repo.activate(...)`.
- `activate` flips `processing → active` and records `extract` done (or `activate` + ledger write in
  the repo transaction). Only then are gated downstream stages (`chunk_embed` etc.) claimable.
  Failures or activation races roll back the directory swap; concurrent duplicate SHA-256 on a fresh
  intake deletes the duplicate processing row, whereas on an **in-place** re-extract it marks the
  document `failed` with `duplicate_active_sha` rather than deleting the user's original row.
- Deterministic `RenderLimitExceededError` and missing staged source (`FileNotFoundError`) fail the
  document **immediately** via `document_repo.fail(...)` (sets `documents.status='failed'`,
  `error_code`/`error_message` metadata, and closes its feature rows at `max_attempts`).
  Other exceptions propagate to the reconciler for retry.

**Drift from ADR-0015 text:** ADR-0015 assumed `processing` rows are hidden from the library. Current
`_doc_filter_sql` applies `status = ANY(...)` only when a status filter is passed, and the UI default
`statuses: []` means Documents lists `processing` (and `failed`, `quarantined`, `duplicate`) alongside
`active` rows with their status/health badges.

### Reconciler (`FeatureReconciler`) and feature catalog

`core/doktok_core/features/reconciler.py` + `storage/postgres` feature repository:

- Claims rows safely across multiple worker processes with `FOR UPDATE SKIP LOCKED` and SQL
  dependency gating: a row is claimable only when `status` is claimable (`pending` with attempts left,
  or `failed` past `next_attempt_at` backoff and below `max_attempts`, or lease-expired `running`) and
  **every prerequisite has a `done` row** on the same document.
- Leases default to **1,800 s** with a background heartbeat thread renewing during execution; stale
  lease reclamation requeues crashed worker runs, and fenced `mark_done`/`mark_failed` calls compare
  `expected_attempts` so a stale attempt cannot overwrite a newer run.
- Retry backoff is exponential from `backoff_base_seconds = 30` (`30 * 2**(attempts-1)` seconds).
  At `max_attempts` (default **3**), `next_attempt_at` becomes NULL and transitive dependent rows are
  marked `failed` with `upstream_failed:<feature>` so downstream badges never sit pending forever.
- **Concurrency lanes** (`_reconciler_lanes` in `apps/worker/.../composition.py`): rather than one flat
  pool, each non-grouped stage has a WIP cap — `extract` = OCR concurrency, `thumbnail` = 1,
  `chunk_embed` = 2, `entity_graph` = 1 (serialized to avoid KG upsert lock deadlocks) — while six
  LLM/embedding-adjacent features (`entities`, `ner`, `relations`, `doc_metadata`, `doc_classify`,
  `structured_records`) share an `llm` group budget (`reconcile_concurrency` default 2 on local Ollama,
  or `llm_max_concurrency` / OpenAI pipeline concurrency when remote OpenAI egress is allowed).
- `FEATURE_CATALOG` (`core/doktok_core/features/catalog.py`) exposes **9 reprocessable features** to
  the UI dropdown and `/features/catalog`:
  `chunk_embed` (RAG index, v3 — runs after `doc_metadata`), `entities` (Entities & keywords), `ner` (People & orgs),
  `entity_graph`, `relations` (Relation graph), `doc_metadata` (Metadata), `doc_classify`
  (Categories), `structured_records`, and `thumbnail`.
  Two `FEATURE_GROUPS` drive auto-chain reprocessing:
  - `entities` group badges = (`entities`, `ner`), reprocess set = (`entities`, `ner`,
    `entity_graph`, `relations`).
  - `knowledge_graph` group badges = (`entity_graph`, `relations`), reprocess set =
    (`entity_graph`, `relations`) — and the group reprocess endpoint also resets **failed** upstream
    prerequisites outside the group so dependents are claimable.
  `extract` is deliberately not in the feature dropdown; re-running it is **Re-ingest**
  (`queue_document_reextract`), which stages a fresh copy into `in.process`, calls
  `prepare_reextract_with_features`, and resets `extract` + all catalog feature rows. Re-ingest and
  rotate require `staged_ingestion=True` (409 otherwise) and refuse while any feature row is `running`
  (409). Delete removes DB rows via FK cascades, purges orphaned KG nodes/edges, writes the deletion
  activity row with filename/title snapshots, and removes the storage directory last (so a filesystem
  failure never leaves a DB row pointing at missing files).

## 3. Extraction, OCR, and searchable PDFs

Deep NLP and indexing details are in [search-and-extraction.md §1](search-and-extraction.md#1-from-file-upload-to-searchable-information);
here is the routing summary from `core/doktok_core/extraction/service.py`.

- **Text & Markdown** (`text/plain`, `text/markdown`): direct text read (`text` / `markdown`).
- **Office OOXML** (`.docx`, `.xlsx`, `.pptx` MIMEs): converted to PDF by `GotenbergNormalizer`
  (local Gotenberg service; see [ADR-0019](../adr/ADR-0019-office-documents-via-local-gotenberg.md)).
  The resulting PDF goes through the PDF path; its converted PDF (or its searchable PDF if fully
  OCR'd) is stored as the canonical normalized system document. `normalized_from_mime` is saved in
  document metadata so the UI can show the Office → PDF conversion step. If no normalizer is wired,
  Office files fail `needs_ocr`.
- **PDFs:**
  - `pdf_extractor.extract_pages` pulls embedded text. Enforces `max_pages` (default **500**) before
    rasterization.
  - A page with blank embedded text must be OCR'd. A page with image coverage ≥ `ocr_image_coverage`
    (default **0.8**) is a scan candidate: if `ocr_min_text_quality` (default **0.5**) > 0 and its
    embedded text quality score clears 0.5 it is kept; otherwise it is OCR'd and
    `choose_text(embedded, ocr_text, chat_model)` (LLM judge when available, heuristic otherwise)
    picks the better text per page.
  - Pages are rendered at `ocr_dpi` (default **200 DPI**) in bounded windows of
    `max(4, ocr_concurrency * 4)` pages so multi-GB scans do not hold all PNGs in RAM, OCR'd in
    parallel across a thread pool (`min(ocr_concurrency, pages)`), and decided sequentially.
  - Extraction method label is `pdf_text` (no OCR chosen), `ocr` (all pages OCR-chosen), or
    `pdf_mixed` (mix).
- **Direct images** (`image/*`): downscaled to at most `MAX_DIRECT_IMAGE_PIXELS` (12,000,000 px) before
  OCR; OCR'd once and wrapped into a searchable PDF with their line boxes.

### Resource and safety bounds

- Page rasterization clamps to **50 MP** per page (`MAX_PAGE_PIXELS`), caps render-window PNG bytes at
  **256 MB** (`MAX_WINDOW_PNG_BYTES`, halving windows on overflow), and refuses to drop effective DPI
  below **25** (`RenderLimitExceededError`).
- OCR adapters cap their own input: RapidOCR caps input at **12 MP** before decode and sets detector
  `limit_type='max'` / `limit_side_len=2000` (preventing 50 MP scans from OOMing OpenVINO child
  processes), recycles pool children every **40** tasks to bound native heap fragmentation, and
  applies a **600 s** per-page future timeout so a wedged child fails the page instead of hanging the
  reconciler.
- NUL (`\x00`) bytes are stripped from extracted page text in `ExtractionResult.__post_init__` so
  Postgres text and chunk/entity indexing never fail on 0x00.

### Canonical artifacts and the searchable text layer

`write_document_artifacts` (`core/doktok_core/documents/artifacts.py`) always writes into
`docs.active/{document_id}/`:

- `original.<ext>` — verbatim source bytes (extension chosen from detected MIME, not user input).
- `manifest.json` — hashes, MIME, detector, page count, language, `system_document`, artifact map.
- `content.md` — canonical Markdown/plain text (PDFs formatted as `## Page N` sections).
- `content.json` — per-page text plus OCR geometry (`bbox` lines, `width_px`, `height_px`, `render_dpi`)
  for pages where OCR text was chosen (used by the UI's Text regions overlay).
- `pages/page-NNNN.json` — per-page text and method.
- `normalized/`:
  - `normalized/searchable.pdf` when `normalized_pdf` was produced — i.e. **all** PDF pages chose OCR
    (`extraction_method == 'ocr'`) and a builder is configured, or for a standalone OCR'd image. The
    builder (`SearchablePdfBuilder`) builds a "sandwich" PDF reusing original PDF page streams (keeping
    JPEG compression) and overlays invisible OCR text from line boxes, so text selection and search
    work in pdf.js and external PDF readers.
  - `normalized/original.<ext>` otherwise — a verbatim copy of the source. In particular, **mixed
    PDFs (`pdf_mixed`) keep the original PDF** rather than an overlaid searchable PDF; their recovered
    OCR text lives in `content.md`, `content.json`, and search indexes.
- `thumbnails/thumb.webp` (first-page preview) and `thumbnails/page-NNNN.webp` (per-page WebP capped at
  `PAGE_THUMBNAILS_MAX = 100`) are produced by the `thumbnail` feature.

The detail endpoint serves `system_document` for `variant=normalized` and transparently falls back to
the original file when missing (`_resolve_file`). Unsafe-to-render-inline types and quarantined
documents are forced to `application/octet-stream` attachment downloads with sandbox CSP and `nosniff`.

### OCR engines, settings, and device recommendation

Three engines implement `OcrExtractor` (`OCR_ENGINES` in schemas):

- `paddleocr` (default): PP-OCRv5 mobile det+rec in a pool of `ocr_concurrency` independent predictor
  processes (ADR-0010). On Intel N95/Alder Lake-N CPUs PaddlePaddle oneDNN/PIR crashes — operators set
  `DOKTOK_OCR_ENABLE_MKLDNN=false` as an interim workaround.
- `rapidocr` (`providers/rapidocr/`): same PP-OCR models exported to ONNX, run via ONNXRuntime or
  OpenVINO (`ocr_rapid_backend`, default `onnxruntime`), avoiding the Paddle oneDNN crash. Process pool
  mirrors Paddle's.
- `glm-ocr` (`OllamaVisionOcr` via Ollama): vision-language model fallback.

Settings resolution (`composition.py`): DB OCR settings win over env `DOKTOK_OCR_ENGINE` /
`ocr_concurrency`. `OcrSettings.ocr_concurrency` is **1–32** (default 4) and the worker live-reloads
concurrency between ingest scans (resizing the pool without restart); an **engine change applies only
on next worker restart**.

Permissions & UI note:
- `GET /api/v1/settings/ocr` and `GET /api/v1/settings/ocr/recommendation` require admin (the whole
  settings router is behind `require_admin`).
- `PUT /api/v1/settings/ocr` requires `PlatformAdmin` (host static tokens only; session JWTs and DB
  API tokens get 403 even with admin role). Consequently the Admin → Model Stack UI currently shows
  the OCR engine, parallelism, and recommendation as a **read-only** sheet.
- `recommend_ocr` (`core/doktok_core/settings/ocr_recommend.py`) is advisory only: GPU present →
  `rapidocr` at `min(cores, 8)`; Intel CPU → `rapidocr` (reason recommends OpenVINO backend); other
  CPU → `rapidocr`. Non-GPU concurrency is `min(cores - 1, floor(total_ram_gb / 3), 6)` (minimum 1).
- **Drift from ADR-0021 text:** ADR-0021 lists the RapidOCR adapter and live Settings DB engine field
  as "planned". In current code the RapidOCR adapter, `OcrSettings.engine`, the `PUT /settings/ocr`
  endpoint, and the worker composition branch are all **implemented** (though engine changes still
  need a worker restart, and platform-admin gating on `PUT` means normal admins only view them in UI).

## 4. Hybrid search, FTS, vectors, RRF, reranking, and folding

Full NLP/query-building detail and worked examples live in
[search-and-extraction.md](search-and-extraction.md) (especially §2.1–§2.8 and §3). The key
architectural distinction is that **"search" means three different things in this codebase**:

### A. Library list filtering (`GET /api/v1/documents`)

Contract ADR: [ADR-0013](../adr/ADR-0013-document-list-query-contract.md); SQL builder
`_doc_filter_sql` in `repositories.py`.

- **Keyset pagination** (not offset): opaque base64 cursor tagged `v2|<sort>|<dir>|<value>|id` that
  encodes its sort, direction, value type tag (`t`, `d`, `i`, `s`, `n`), and last row's id. `_decode_cursor`
  verifies version, sort, direction, value tag, non-empty doc id, and int64 bounds — returning **400**
  on any mismatch or malformed token. SQL uses `(expr, id) < (cur_val, cur_id)` (or the three-branch
  NULLS LAST form for nullable sorts `created`, `title`, `category`, `entities`, `chunks`). Limit 1–200
  (default 50); returns `total` and `next_cursor`.
- **Sorts:** `DocumentSort` supports `acquired` (ingestion `created_at`, default `desc`), `created`
  (`document_date`), `title`, `category`, `status`, `entities`, `chunks`. The UI order dropdown exposes
  8 combinations across the first four keys; NULLs always last with `d.id` tiebreaker in matching direction.
- **Filters compose with AND across dimensions, OR within a dimension for repeated values:**
  `status` (repeated), `category` (repeated exact active category names — OR), `title` (case-insensitive
  literal substring, `%`/`_` escaped by `_like_contains`), `needs_attention` (EXISTS a `failed`
  feature row, not running/pending), `unidentifiable` (`true` only flagged; `false` `IS NOT TRUE` so
  unassessed stays), `tag` + `tag_match` (`all` counts distinct matching tags == count, `any` EXISTS).
- **`q` (max 500 chars):** whitespace-split terms AND-ed together; each term must match
  `doktok_fold(title)` OR `doktok_fold(original_filename)` OR an entity's folded `normalized_value` OR
  a note (`body_tsv @@ tsquery`, folded `LIKE`, or `body_compact` LIKE for ≥2 alnum characters). So `q`
  is metadata/entity/note search, **not** body-chunk full-text search.
- **Token filters:** up to **20** non-blank tokens (400 above 20), matched on `doktok_fold(normalized_value)`
  exact values with optional `token_type`; `token_match=all` counts distinct folded matches equal to
  token count, `any` uses EXISTS.
- **List envelope sidecars:** one batched query per concern (feature done/failed counts for processing
  summary, entity/chunk counts, primary category, tags per doc sorted by name, current principal's
  favorites), plus `size_bytes` filled from stored metadata or disk stat. `/documents/ids` reuses the
  exact same WHERE builder with a **10,000** ID cap and `truncated` flag for select-all-matching.
- **Preview/UI responsiveness:** Documents list polls (4 s poll for statuses/selection pruning) and
  keeps prior rows mounted on transient refresh failure; bulk reprocess/re-ingest/delete run from the
  browser with `BULK_CONCURRENCY = 6` parallel requests and a `Retry failed (N)` bar on partial failure.

### B. Token autocomplete (`GET /api/v1/tokens/suggest`)

`suggest_tokens` searches indexed entity/token values (`document_entities`), not the general corpus:

- Folds the prefix with `fold_search_text` (and `alias_token_folds` from `DOC_TERM_GROUPS` — used
  **only** here, not in retrieval ranking). Matches folded prefix, folded substring, alias folds, and
  trigram similarity for folded length ≥ 4 (`pg_trgm` GIN index on `doktok_fold(normalized_value)`).
- Scores tiers (exact / alias / prefix / substring / trigram similarity weighted) plus a mild document
  frequency term and shorter-length preference, sorted by score desc, document count desc, value asc.
- Selected `token[]` values narrow candidates via a CTE requiring documents to carry **all** selected
  tokens and exclude already-selected folded tokens. API limit 1–50 (default 10); the Documents
  combobox displays the top 8.

### C. Hybrid retrieval (`GET /api/v1/search`, `HybridPostgresRetriever` in `retrieval/hybrid`)

Deep detail: [search-and-extraction.md §2.5–§2.8](search-and-extraction.md#25-cover-density-length-normalized-ranking--title-weighting--and-co-occurrence).

- **Channels:**
  1. **Vector:** query embedding cosine distance (`<=>`) over chunk embeddings (pgvector HNSW index),
     candidate pool `max(limit*4, 20)` rows. Chunks are embedded by
     `ChunkEmbedFeature` (`chunk_embed` v3, after `doc_metadata`): the embedder receives a bounded
     context header (`Title:` ≤160 chars, `Summary:` ≤600 chars, omitting blank/`n/a` values and not
     repeating a title the chunk already starts with) followed by the chunk body, while **stored
     chunk text and `tsv` remain the unmodified body**. Version 3 re-queues completed embeddings for
     bounded background backfill (lane limit 2, batch size `embedding_batch_size` default 8) without
     re-running metadata extraction (#1240).
  2. **Lexical FTS (`simple` config):** `c.tsv` on chunk text plus `d.title_tsv` (covering title +
     summary + original filename). `_fts_rank_select` uses cover-density `ts_rank_cd(..., 34)`
     (length normalization `2` + rank compression `32`) with a strong title-match bonus and an
     AND-query co-occurrence boost. Both `c.tsv` and `d.title_tsv` are matched in the SQL `WHERE` clause
     (so a pure title/summary match is not filtered out when chunks lack the terms). The FTS candidate
     list caps at **2 chunks per document** (`_FTS_MAX_PER_DOC`) so title hits cannot flood top-K, and
     if strict matching returns fewer than `min(3, limit)` rows (`_RELAXED_FALLBACK_MIN`) it runs a
     bounded anchor-OR tsquery fallback.
  3. **Entity-mention bridge (KG):** links query tokens to canonical KG seeds (PERSON/ORG/GPE/LOCATION,
     aliases, hygiene-filtered surfaces) and adds a best-chunk-or-page-1 candidate from top mention
     documents as a third RRF channel with soft weight **< 1** (`mention_weight` ~0.6–0.7 by entry
     point) — a soft ranking signal, never a hard filter. Seed lookups are cached 20 s in-process.
  4. **Corpus-learned spell correction (additive):** rare/absent query words (`document_entities`
     distinct doc count < 3) look up `pg_trgm` candidates on folded tokens (threshold 0.45) and accept
     frequent spellings via a noisy-channel edit-distance score; accepted variants are OR-ed in so
     recall only widens. Cached 30 s per word; never drops original words and never breaks search on
     error.
  5. **User notes lanes:** `document_notes` are queried by folded/alnum-split `body_tsv`, `body_compact`
     (for plate-like strings), and note embedding cosine (in vector mode), yielding `note:<id>` hits
     prefixed `Note: `; up to 3 documents not already in base hits can be brought to the front without
     crowding out existing hits. Note SQL failures are isolated from base search.
- **Fusion and diversification:** vector, FTS, and mention rankings fuse by **Reciprocal Rank Fusion**
  with `_RRF_K = 60` (`score = sum(weight / (60 + rank))`), carrying `vector_score` and `text_score`
  provenance. `search` returns hits capped at **2 per document** (`_cap_hits_per_doc(..., 2)`) with a
  ~240-character normalized snippet and `document_date`.
- **Category filter self-validation:** `QueryFilters.category` adds an `EXISTS` clause wrapped in
  `NOT EXISTS (SELECT 1 FROM categories WHERE name ILIKE ...)` so an inferred/hallucinated category
  name not in the tenant is ignored instead of zeroing all results. `date_from` / `date_to` compare
  inclusively on `document_date`.
- **Search scope nuance:** chunk-based vector/FTS SQL filters by `c.tenant_id` (and `c.embedding IS NOT
  NULL` on vector side) rather than explicitly re-checking `d.status = 'active'`; because chunks are
  produced post-activation by `chunk_embed` (and cleared/rebuilt on in-place re-extract), only indexed
  content appears. The Boolean AST compiler in `storage/postgres/.../search_query.py`, by contrast,
  explicitly enforces `d.status = 'active'`.
- **Where reranking actually runs:** `HybridPostgresRetriever` and `/api/v1/search` do **RRF fusion,
  not cross-encoder reranking**. Reranking happens downstream in the RAG/chat answer pipeline
  (`core/doktok_core/rag/answerer.py`): `reranker.rerank(question, candidates, top_k=...)` (local Qwen3
  cross-encoder provider in `providers/reranker/`, or configured alternative) plus optional
  `rerank_min_relevance` filtering and CRAG-lite weak-evidence retry. See
  [search-and-extraction.md §2.8 and §3](search-and-extraction.md#28-vector--lexical-hybrid-fusion-and-reranking)
  for chat quick/deep/auto-cascade flows.

### Diacritic folding, umlaut variants, and OCR-glued token splitting

- **Why folding is custom:** Postgres `unaccent()` is `STABLE`, which cannot be used inside
  `GENERATED ALWAYS` columns or index expressions. Migration `0065_umlaut_fold_fts_and_trigram.sql`
  creates `doktok_fold(text)` as `IMMUTABLE`, `STRICT`, `PARALLEL SAFE` SQL: lowercase, `replace(...,
  'ß', 'ss')`, then single-character `translate(...)` over the German umlauts plus `àáâãå, òóôõø, ùúû,
  éèêë, íìîï, ñ, ç, ýÿ, ă, șş, țţ` to their ASCII base letters.
- **Python ↔ SQL parity:** `core/doktok_core/search_fold.py` (`fold_search_text`) applies the exact
  same `.lower().replace("ß", "ss").translate(...)` map so query strings and indexed text fold
  identically without depending on database collation extensions.
- **Why `'simple'` FTS config:** migration `0014_fts_simple_config.sql` switched chunk `tsv` from
  `'english'` to `'simple'` (no stemming, lowercases and normalizes) because the corpus is primarily
  German and multilingual (`Rechnung` vs `Rechnungen` stemming failed under English rules).
- **Umlaut query conventions:** German users and corpora mix three spellings — `führerschein`,
  `fuhrerschein`, and `fuehrerschein`. Beyond folding (`ü → u`), `search_fold.py` generates `ue` forms
  (`umlaut_ue_form`: `ä→ae, ö→oe, ü→ue`) and expands `ae/oe/ue → u/a/o` (`ue_to_u_form`) **only inside
  safe OR variant groups** (so expanding `ue` never corrupts an unrelated token globally).
- **OCR-glued token splitting (migration `0074_title_summary_fts_and_token_split.sql`):**
  `doktok_search_tsv(input text)` (used by both chunk `tsv` and `documents.title_tsv`) indexes the
  original folded string **and** a split copy produced by:
  1. inserting spaces at camelCase boundaries before folding (`([a-zäöü])([A-ZÄÖÜ])` → `'1' '2'`, so
     `DanielDennis` → `Daniel Dennis` then `daniel dennis`), and
  2. spacing letter-dot-letter (`lucian.cosmin` → `lucian cosmin`) and digit-dot-letter (`2.DanielDennis`
     → `2. Daniel Dennis` after step 1, so `daniel` and `dennis` exist as standalone lexemes while the
     original `2.danielDennis` token is also preserved in the first concatenation).
  This directly addresses card field labels like `2.DanielDennis` or `1.Hanga` losing `daniel` to a
  dotted numeric token. Notes (`0068_indexed_notes_and_vehicle_links.sql`) use a similar fold plus
  letter↔digit splitting in `body_tsv` (good for license plates like `K-AB1234`) and a non-alphanumeric
  stripped `body_compact` trigram column for compact matches.

### Boolean AST search and LLM refinement (`/api/v1/search/query` and `/refine`)

Added for Conversational Search (`core/doktok_core/search/query_ast.py`,
`routers/search_query.py`, `storage/postgres/.../search_query.py`):

- Typed group nodes (`and`/`or`, optional `not`) and rule nodes on `any`, `title`, `summary`, `entity`,
  `tag` (`has`, `contains`, `not_contains`), and date fields (`between`, `on`, `before` strict, `after`
  strict; `document_date` and `ingestion_date` — ingestion date uses `COALESCE(ingested_at, created_at)`
  on whole-day bounds). `between` bounds are inclusive and either side may be open.
- Structural limits (`query_ast.py`): depth ≤ **5**, ≤ **60** total nodes, ≤ **10** regex rules, regex
  ≤ **160** chars, rule `value` ≤ **200** chars, `value2` ≤ **20** chars, strict `YYYY-MM-DD` calendar
  dates. Invalid ASTs raise `ValueError` → HTTP **400**; SQL is compiled with bound parameters, never
  string-interpolated user text. Execution always filters `d.status = 'active'` and tenant.
- `/search/query` records history **only** when `record=true` and `incognito=false` (stores the
  formatted formula truncated to 300 chars plus `{"kind": "boolean_query", "ast": ...}` so History
  re-run restores the tree). `history_principal` scopes by `user_id` or `token:<token_id>`.
- `/search/refine` converts incremental user utterances (≤ **500** non-blank chars; optional language
  hint `en`/`de`/`ro` and up to 4 recent utterances of context) through the tenant's configured quick
  understand model into a **delta** on `current_ast` (preserving unchanged node ids, folding
  acknowledgements like "ok"/"genau" into `no_change=true`). The server validates the returned AST with
  `normalize_ast` and checks for structural equality. **Any** exception, timeout, non-JSON output, or
  invalid AST returns HTTP **200** with the **unchanged current AST**, `no_change=true`, and
  `"Couldn't apply refinement — kept previous query"` — refinement can never corrupt a query or 500.

### Search history (`user_search_history`, migration `0075`)

- `user_search_history` stores `(tenant_id, user_id)` where `user_id` is the **principal key**
  (`history_principal`: `tenant.user_id` for users, `token:<token_id>` for identified API tokens,
  or `None` → not recorded at all for pure operator tokens).
- `/api/v1/search` records non-blank queries ≤ **300** chars by default (`record=true`, suppressed by
  `incognito=true`), sanitizes stored filters to only `category`, `date_from`, `date_to` (strings ≤ 200
  chars), and swallows/logs any history repository failure so search never fails on history. Recording
  also respects a cap of the **latest 200 rows per (tenant, principal)** in the repository.
- `/api/v1/me/history` (`history.py`) requires `require_user` (named user `user_id` — tenant-only static
  tokens get **403**) and returns searches, recent viewed documents (derived from `document.viewed`
  activity), and recent thread metadata + message counts (never message bodies or memory text),
  scoped by `(tenant_id, principal)`. Own delete/clear/restore endpoints (`restore` 1–250 items, query
  ≤ 300 chars, filters JSON ≤ 4,000 chars) are strictly principal-isolated. Admin per-user endpoints
  use `AdminUser` (`require_admin` on every method including GET), validate the target user exists in
  the tenant (404 otherwise), and audit purges as `user.history_cleared` with `deleted_count`.

## 5. Tags storage, notes, favorites, and manual metadata

### Tags schema and invariants (migrations `0059`, `0072`)

Tables: `tags` and `document_tags`.

- `tags` columns: `id`, `tenant_id`, `name` (display, emoji allowed), `normalized` (NFKC + casefold +
  emoji stripped + whitespace collapsed/trimmed by `normalize_tag_name` in `core/doktok_core/tags/normalize.py`),
  `description` (default `''`), `color` (palette token, default `slate` — never hex so themes map colors
  with accessible contrast), `status` (`active` default; `merged` and `deprecated` also in model),
  `merged_into` (survivor id), `scope` (`tenant` default; `user` reserved) and `owner_user_id` (reserved
  personal-tag seam — v1 ships tenant scope only), `created_at`, `updated_at`.
- Uniqueness: migration `0059` originally used full-table `UNIQUE(tenant_id, normalized)`; migration
  `0072_tags_active_unique.sql` replaced it with **partial unique indexes `WHERE status = 'active'`**
  (`uq_tags_tenant_active_normalized` and `idx_tags_owner_scope`), so a merged loser's normalized name
  can be reused for a new active tag while the loser row stays for history.
- Cap triggers (both use per-tenant or per-document `pg_advisory_xact_lock` to be race-safe under
  concurrent requests):
  - `enforce_tag_cap` (`BEFORE INSERT`): rejects the 101st active tag per tenant (raises a check
    violation which `routers/tags.py` maps to **409**).
  - `enforce_document_tag_cap`: rejects the 21st tag link on a document (database-level rejection).
  - `document_tags` composite PK `(tenant_id, document_id, tag_id)` plus FKs `ON DELETE CASCADE` to
    `documents` and `tags` means document deletion and tag deletion clean up links automatically.
- Similarity (`find_similar`): token-set Jaccard over normalized space-separated words, threshold
  **0.6**, top **3** suggestions (`InMemoryTagRepository` and Postgres repo agree on contract).
- API semantics (`routers/tags.py` and document tag endpoints in `routers/documents.py`):
  - Create checks exact normalized duplicate among active (`409 code=duplicate` with `existing`),
    then `find_similar` unless `allow_similar=true` (`409 code=similar`), then color in `TAG_PALETTE`
    (10 tokens) and length bounds (name 1–50, description ≤ 200 — Pydantic/schema validation → 422).
  - Rename (`PATCH`) re-checks normalized uniqueness excluding itself (`409 duplicate`); it does not
    run the near-miss check. Non-active tags 404 on patch/assign.
  - Delete is idempotent (missing tag → 204, no audit row); in-use without `force=true` → 409
    `code=in_use` + `document_count`; with force or unused → `delete_tag` cascades links and writes a
    `tag.deleted` event with severity `warning` if in use else `info`.
  - Merge (`POST /{tag_id}/merge`) runs in one transaction: counts distinct loser documents (`moved`),
    `INSERT ... SELECT` loser links onto survivor `ON CONFLICT DO NOTHING` (dedups docs that had both),
    deletes loser links, marks loser `status='merged'` and `merged_into=survivor`, and commits. Then a
    `tag.merged` activity row is written with `method: "manual"` and `documents_moved: moved`.
  - Assignment is idempotent at both API and DB layers: `assign_document_tag` checks `list_for_document`
    first and skips link + audit when already linked; `link` uses `ON CONFLICT DO NOTHING`. Bulk
    (`POST /documents/tags:bulk`, max **500** ids per call) validates all `add`/`remove` tag ids first
    (404 on any unknown tag before touching links), skips stale doc ids, applies set add/remove, and
    writes one summary `document.tagged` and/or `document.untagged` row (not N per-doc rows).

### Notes storage (`document_notes`, migrations `0058` and `0068`)

- Immutable rows: `id`, `tenant_id`, `document_id` (FK `ON DELETE CASCADE`), `author_id`,
  `author_email`, `body`, `created_at` — there is intentionally no `updated_at` or update endpoint.
- Indexes: `(tenant_id, document_id, created_at DESC)` for newest-first listing.
- Retrieval columns (`0068`): generated `body_tsv` (`to_tsvector('simple', doktok_fold(body) + split
  letter-digit transitions)`), generated `body_compact` (folded, non-alphanumeric stripped, with GIN
  trigram index), and `embedding vector(1024)` for best-effort semantic note matching.
- Creation in router embeds `[body]` in a try/except — on embedder failure `vec=None` is passed and the
  note still saves. Deletion checks `note.author_id == tenant.user_id` or `Role.ADMIN` (else 403; missing
  note or mismatched document id → 404) and logs `document.note_deleted` with `body`, `note_author`,
  and `note_id` in details.

### Favorites (`user_document_favorites`, migration `0077`)

Composite PK `(tenant_id, user_id, document_id)` where `user_id` holds the principal key from
`memory_principal()` (`user_id` for users, `token:<token_id>` for non-static DB tokens, `tenant_id`
for static operator callers) with FK `ON DELETE CASCADE` on document. Bulk endpoint
`POST /documents/favorites:bulk` updates 1–500 ids per call and the list response embeds the caller's
favorites for the page. Full contracts are in the sibling OpenSpec `favorites` spec.

### Manual metadata sources (`0057`, `0070`)

`documents` carries source flags `title_source` (`0057`) and `document_date_source` /
`location_source` (`0070`), plus shadow columns `auto_document_date` and `auto_location`.
`PostgresDocumentRepository.set_metadata` (called by `DocMetadataFeature`) uses conditional `CASE`
expressions: manual columns are left untouched while `auto_document_date` and `auto_location` always
record the latest extracted candidate. `set_metadata_overrides` implements both manual set (including
blank location → null with `manual` source) and reset (`COALESCE(auto_*, current)` + source `'auto'`),
matching the router's 422 conflict check for value+reset in the same patch.

## 6. Activity, audit, and per-document timelines

### Storage model (`audit_events` legacy, `document_activity` current)

- Migration `0004` created append-only `audit_events`. Migration `0025_document_activity.sql` created
  `document_activity` (richer M8 model), backfilled legacy rows with derived phase/severity/description,
  and left `audit_events` intact for rollback; **current writes go to `document_activity`**.
- Columns: `id` (PK), `tenant_id`, `document_id` (**plain correlation column, deliberately no FK**),
  `job_id`, `doc_filename` and `doc_title` (identity snapshots — populated at write time or looked up
  from `documents` at insert via `COALESCE`), `phase` (e.g. `intake`, `index`, `enrich`, `user`, `view`,
  `delete`, `admin`, `auth`, `system`, `chat`), `event_type`, `severity` (`info`/`warning`/`error`),
  `record_kind` and `record_id` (feature/metadata/etc.), `actor` and `actor_kind` (`user`/`worker`/`system`),
  `description`, `occurred_at`, and `detail` JSONB (exposed to API clients as `metadata`).
- Indexes on `(tenant_id, occurred_at DESC, id DESC)`, `(tenant_id, document_id, occurred_at DESC, id DESC)`,
  and a partial index `WHERE severity <> 'info'` for needs-attention/error views. Queries order newest
  first by `occurred_at DESC, id DESC`.
- **Why no FK on `document_id`:** deleting a document cascades `document_tags`, `document_notes`,
  chunks, features, records, etc., but audit rows must survive. Because `document_id` has no FK and
  filename/title are snapshotted, post-delete audit queries still return the document's history and
  the `document.deleted` row itself.

### Recording rules (`core/doktok_core/audit/logger.py` and repo `record`)

- `record_activity(...)` builds an `AuditEvent` (default `phase`, `severity`, and human `description`
  from `_EVENT_DEFAULTS` keyed by `AuditEventType`, overridable per call), and **catches and logs all
  exceptions** — audit storage failure never fails ingestion or a user request.
- Repo `record` inserts `ON CONFLICT (id) DO NOTHING`: callers that pass a deterministic `event_id` get
  idempotency. `routers/documents.py` uses this for:
  - `document.viewed` on `GET /{document_id}/detail` with id `view-<tenant>-<doc>-<bucket>` where
    `bucket = int(now_ts) // 5` (5-second window — collapses React StrictMode double-mount fetches).
  - `document.downloaded` on `GET /{document_id}/file` **only** when `disposition=attachment` (inline
    previews are not logged as downloads) with the same 5-second bucket pattern.
- **Actors & principals (three distinct helpers — keep straight):**
  - `actor_identity(tenant)` (audit): `tenant.user_id` if a named user is authenticated, else
    `tenant.tenant_id` (console/operator identity). Worker events bypass this and pass `actor="worker"`,
    `actor_kind="worker"` explicitly. Auth endpoints also call `sanitize_audit_text` on IP/email/ids to
    strip control characters and cap lengths before logging auth events.
  - `history_principal(tenant)` (search history): `user_id` or `token:<token_id>` or `None` (skip).
  - `memory_principal(tenant)` (favorites and long-term memory): `user_id`, else `token:<token_id>` for
    non-static DB tokens, else `tenant_id` fallback.
- Lifecycle coverage: pipeline `_audit` records `document.received`, `document.identified`,
  `document.duplicate`, `document.activated`, `document.quarantined`, `document.failed`; reconciler
  records `feature.completed` and `feature.failed` (severity `error` on failure, details bounded) and
  router feature retry records `feature.retried` (`actor_kind="user"`). Settings changes write
  `settings.changed`; tag CRUD/merge write `tag.created`/`updated`/`deleted`/`merged`.

### Global activity API and role-based visibility (`routers/audit.py`)

`GET /api/v1/audit` is read-only and tenant-scoped with `limit` 1–500 (default 100) and `offset`:

- Resolves `resolve_caller_role(request, tenant)` (named users get registry role with fail-closed
  viewer fallback; user-less DB tokens use their stored `token_role`; static host tokens default admin).
- Admin (`role_at_least(role, Role.ADMIN)`): `event_type_prefixes=None` → sees auth (`auth.*` which can
  carry login emails and client IPs in `detail`), user/admin (`user.*`, `admin`), settings, tag
  administration (`tag.*`), system/backup, chat, and document/feature events.
- Non-admin (both **viewer** and **editor**): restricted to prefixes
  `("document.", "feature.", "entity.")` — **including when `actor` filter is passed** (#633/#1205
  hardening). Because tag administration events are `tag.*`, non-admins do not see them in the global
  feed, while `document.tagged`/`document.untagged` do pass the prefix filter.

### Activity tab UI and per-document merged timeline

- **Global Activity tab** (`ActivityPanel.tsx`, mounted by `App.tsx` at `#/activity`): currently takes
  **no `mode` prop** — there is one shared table layout for Simple and Advanced users (the Simple/Advanced
  split and stage-queue rework in #1037 is unimplemented). Fetches pages of 100 (chunked at ≤500 per
  request for the refresh window), polls every 5 s over the loaded window, dedups by `id`, filters
  severity/phase/text client-side on loaded rows, persists `search`/`severity`/`phase` in localStorage
  key `doktok.activity.filters` (table state under `doktok.activity.table`), and supports `#/activity?actor=`
  deep links (fetches admin users only when `isAdmin`).

- **Per-document timeline** (`routers/documents.py` `get_document_activity` +
  `apps/backend/doktok_api/document_activity.py`):
  - Loads up to 1,000 audit events for `(tenant_id, document_id)` plus up to 1,000 explicit chat citation
    items from assistant messages' `citations` JSONB (`COALESCE(cited, true) <> 'false'` only — context
    items explicitly marked `cited=false` are excluded).
  - **Chat citation scoping** (`_CHAT_CITATIONS_SQL` scope): for a named non-admin user adds
    `AND t.user_id = <user_id>` (only their own threads); for a named admin adds
    `AND (t.user_id = <user_id> OR t.user_id IS NULL)` (own + unowned threads); when `user_id` is None
    (operator token with no user id) no thread-owner scope clause is added. Details and snippets are
    bounded (`bound_details`, strings capped at 500 chars, depth ≤ 4, ≤ 50 keys/items) and exclude raw
    prompt internals. Chat citation items carry `id = chat-<message_id>-<doc_id>`,
    `category = "chat"`, `event_type = "chat.citation"`, and thread title/id summary.
  - `categorize_event` maps audit events into `access` (`document.viewed`, `document.downloaded`,
    `document.opened`, `document.view*`/`access*`), `edits` (rename, metadata update, note add/delete,
    tag/untag, rotate, re-ingest, `entity.merged`/`entity.united`, `document.kg_link*`), `chat` (`chat.*`,
    `document.cited*`), and default `processing` (everything else, including intake, feature, and
    system events for that doc).
  - `build_document_activity_page` merges audit items + chat items into a dict by id (dedup), sorts by
    `(timestamp, id)` descending, computes `counts` for all five categories over the **full** merged
    list, then filters by `category` and slices `[offset:offset+limit]` (`total` = count of filtered
    category, `counts` = global per-category counts). The UI timeline (`DocumentActivityTimeline.tsx`)
    renders filter chips with these counts, humanized labels, `metadataChangesText` for `old → new`
    changes, and a refresh nonce bumped after notes/tags/metadata mutations.

### Security & privacy cross-checks

- Tenant scoping (`tenant_id`) on every table and query; personal data additionally scoped by principal.
- `document.viewed` / `document.downloaded` rows survive document deletion and expose no file content.
- Non-admins cannot read `auth.*` (client IPs/login emails), `user.*` administration, or `tag.*`
  administration through the global audit feed or by passing someone else's `actor` filter.
- Admin user-history endpoints expose only search strings/filters, viewed document titles/filenames,
  and thread titles/counts — never chat message bodies or memory entries — and are admin-gated even
  for GETs. Admin purges of a user's history are themselves recorded with the admin's actor identity.
- Raw file delivery never renders active web MIME types or quarantined docs inline on the UI origin
  (`attachment` + octet-stream + `Content-Security-Policy: sandbox` + `X-Content-Type-Options: nosniff`).
