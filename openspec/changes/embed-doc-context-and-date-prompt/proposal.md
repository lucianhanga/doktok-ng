# Proposal: Embed document context in chunk vectors and fix document-date prompt semantics

GitHub: #1240 (remaining items 3 and 4 only — items 1 and 2 already shipped in PR #1253)

## Why

Two specific gaps left from #1240 still cause avoidable misses and wrong "latest document" answers:

1. Chunk embeddings embed **only the raw body chunk text**. A document whose title and summary clearly match a question (e.g. a driving licence titled with the holder's full name while OCR body has `2.DanielDennis` glued tokens) has weak vector similarity on body-only chunks. Adding bounded title/summary context to the embedder input (contextual embeddings) aligns semantic vectors with document identity without changing stored/displayed chunk text.
2. Both metadata extractor prompts (`pipeline` purpose, Ollama and OpenAI providers) currently instruct `document_date: the date the document is ABOUT` — which steers ID cards (a document *about a person*, full of birthdates) to pick the holder's **birthdate** (`3` / `geboren am`) instead of the **issue date** (`4a` / `Ausstellungsdatum`). That pollutes date filters, date range search and "latest document" answers.

## What Changes

- Embed each chunk with a short, bounded context header built from the document's **title and summary** (when non-blank and not duplicating chunk opening text) before the chunk body; keep stored chunk `text`, `tsv` and display snippets unchanged.
- Run metadata extraction before chunk embedding for newly ingested documents so first-pass vectors include the generated title/summary (via feature dependency ordering, no cycles).
- Bump the chunk-embedding feature version (2 → 3) so the existing background feature reconciler re-embeds completed corpus documents progressively with bounded concurrency — no synchronous backfill on HTTP/startup, no model/dimension change.
- Update both the Ollama and OpenAI metadata system prompts (and schema field description where supported) so `document_date` means the document's **own issue/document date** (`4a`/`Ausstellungsdatum`, letter/invoice date), **never a person's birthdate**, returning `'n/a'` rather than guessing when no issue date exists.
- **Do NOT bump `doc_metadata` version** — avoid a full-corpus LLM re-enrichment on deploy. Existing wrong dates are corrected via the existing single-document metadata retry (auto fields only; manual overrides stay protected) or the existing manual Document Date edit.

## Capabilities

### New Capabilities
- None

### Modified Capabilities
- `document-library-search`: Contextual vector embeddings built from bounded document title/summary context plus background version-based re-embedding behavior.
- `tags-and-metadata`: Automatic `document_date` extraction semantics (issue/document date, never birthdate, `'n/a'` fallback) and targeted non-forced backfill behavior.

## Impact

- Backend/worker Python feature logic (`ChunkEmbedFeature` input construction & dependencies/version; Ollama and OpenAI metadata prompts/schema descriptions). No UI changes, no SQL migrations, no API contract changes.
- Background compute: after deploy and worker restart, reconciler marks previously completed chunk-embedding rows pending (`feature_version < 3`) and drains them in background (up to the existing embed lane limit and reconciler thread pool against local Ollama embeddings). Old and new vectors share the same embedding model and dimension, so search stays live and valid throughout the backfill.
- Non-staged inline & eval consistency: legacy non-staged inline ingest embeds body-only before `doc_metadata`, so it records `chunk_embed` ledger v2 (re-queued by the v3 backfill) rather than stamping body-only vectors as v3. `scripts/_rag_eval.py` runs `doc_metadata` + contextual `ChunkEmbedFeature` synchronously and records honest `chunk_embed` v3. Default `embedding_num_ctx` (`DOKTOK_EMBEDDING_NUM_CTX`) rises from 1024 to 2048 so the context header plus chunk body is not tail-truncated by Ollama (still far below the 32k model max; ~0.3–0.5 GB KV-cache impact class is unchanged for a ~0.7 GB embedder).
- Tests: unit tests for embedder input vs stored text/dependencies/version, inline v2 ledger vs contextual v3 recording, eval contextual helper, `embedding_num_ctx` default/option passthrough, and both provider prompts; real-Postgres retrieval regression tests on an isolated scratch Postgres container; manual verification on the previously misdated ID-card document.

## Out of scope

- Re-opening items 1 and 2 from #1240 (title/summary FTS `WHERE`, OCR token normalization and anchor-OR fallback — already on main).
- Full-corpus metadata re-extraction, `doc_metadata` version bump, or automatic retroactive rewriting of existing dates without a targeted retry or manual edit.
- Changing the embedding model, vector dimension, chunk size, or reranker.

## Production rollout (user executes, never agent)

1. Rebuild and restart worker (and backend unchanged or included): `docker compose -f docker-compose.prod.yml up -d --no-deps --build worker` (backend picks up only prompt string changes on retry requests, so include `backend` if targeted metadata retry will be run immediately from UI: `up -d --no-deps --build backend worker`).
2. Monitor background re-embedding progress via feature status / reconciler logs and Ollama load; do not run bulk metadata re-extraction.
3. For the specific ID-card document (`document_date_source = 'auto'`), run single-feature metadata retry on `doc_metadata` (or set the correct issue date manually via Document view). Manual overrides are protected either way.
