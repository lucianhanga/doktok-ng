# Design: Contextual chunk embeddings and issue-date metadata prompt

## Context

- PR #1253 already shipped title+summary+filename FTS indexing (`title_tsv`), OCR token normalization and anchor-OR fallback. Vector similarity, however, still embeds only `chunk.text` (`ChunkEmbedFeature` in `core/doktok_core/features/processors.py` calls `self._embedder.embed([chunk.text for chunk in batch])`).
- `Document` rows already carry `title` and `summary` columns populated by `DocMetadataFeature` (`document_date` and `document_date_source` too). Today `ChunkEmbedFeature.dependencies = ("extract",)` and `DocMetadataFeature.dependencies = ("extract",)`, so both are claimable independently once extraction finishes — `chunk_embed` can run before `doc_metadata` on new documents.
- Both metadata extractors — `providers/ollama/doktok_provider_ollama/metadata.py` and `providers/openai/doktok_provider_openai/metadata.py` — define their own `_SYSTEM` string with the problematic phrase `document_date: the date the document is ABOUT`. Both also declare a JSON schema `_SCHEMA` for `document_date` (`type: string`).
- Reconciler version backfill: `ensure_for_active` updates `status='done' AND feature_version < new_version` to `pending` in one transaction. Worker `_reconciler_lanes` sets lane limit `chunk_embed: 2` and overall `reconcile_concurrency` (default 2, OpenAI pipeline concurrency variant separate). Chunk storage uses `replace_for_document` per document atomically.
- `normalize_metadata` / `_parse_date` already maps `'n/a'` and non-ISO values to `None`. `set_metadata` SQL already preserves `title_source='manual'` and `document_date_source='manual'` while always updating `auto_document_date`.

## Goals / Non-Goals

**Goals:**
- Boost vector-lane similarity for documents whose identity is in title/summary (names, document kind) while body OCR is noisy, without changing stored text or FTS snippets.
- Ensure first-pass embeddings on new documents include `doc_metadata`'s title and summary.
- Stop metadata LLM from choosing person birthdates as `document_date` across both local (Ollama) and OpenAI extractors without causing a corpus-wide LLM re-enrichment bill/load.

**Non-Goals:**
- Changing embedding model/dimension, chunking, FTS indexes or SQL migrations.
- Automatic corpus-wide metadata re-extraction or changing manual metadata overrides.
- Automatic re-chunking trigger when a single metadata retry changes title/summary (operator can also retry `chunk_embed` or leave vectors until next reprocess — documented below).

## Decisions

### Decision 1: Bounded `Title:` / `Summary:` context header for embedder only
Build helper `_embedding_input(chunk_text: str, title: str | None, summary: str | None) -> str`:
- Normalize whitespace on title/summary (`" ".join(s.split())`), drop `None`/empty values (ignore literal `"n/a"` / case-insensitive placeholder summary values — metadata prompt already returns `'n/a'` for missing summary/date fields; `_clean` maps `'n/a'` to `None` on storage, so `document.summary` is `None` or real text — still defensively strip case-insensitive `'n/a'`).
- Include `Summary: <summary[:600]>` only when non-blank summary is present (600-character cap ≈ ~150 tokens — tiny relative to embedding context window and keeps token growth bounded and predictable). Include `Title: <title>` (title already capped to `_TITLE_MAX_WORDS` = 12 words by metadata normalization, also cap defensively at 160 chars into `t_clean`) **only when** non-blank and `chunk_text.lstrip().casefold().startswith(t_clean.casefold())` is false — i.e. the leading-whitespace-stripped, casefolded chunk does not start with the full normalized title (simple casefold prefix check to avoid doubling identical header text).
- Concatenate non-empty header lines + `"\n\n" + chunk_text`; if no header lines remain, return `chunk.text` unchanged.
- Pass `[_embedding_input(...) for chunk in batch]` to `self._embedder.embed(...)` in batches of existing `self._batch_size` (`embedding_batch_size` default 8). Store `chunks` (with original `piece.text`) and returned `embeddings` in `replace_for_document` unchanged — only `embed` call arguments change.
- Default `embedding_num_ctx` in `core/doktok_core/config.py` raised `1024 → 2048` (wired into `options.num_ctx` in worker/backend/MCP and `_rag_eval.py`): a ~1200-char body plus bounded title/summary header (up to ~760 header chars, more tokens with German diacritics) can exceed 1024 tokens, and Ollama silently truncates the chunk tail at `num_ctx`.

**Alternatives considered:**
- Replace `chunk.text` stored in DB with header+text — rejected: pollutes citations, FTS and snippets.
- Unbounded summary prefix — rejected: outlier summaries could inflate embedding latency or context length.

### Decision 2: Depend on `doc_metadata` and bump `chunk_embed` version 2 → 3
- Set `ChunkEmbedFeature.dependencies = ("extract", "doc_metadata")` and `version = 3`.
- Verified dependency DAG: `doc_metadata` depends only on `("extract",)` and no dependency of `doc_metadata` depends on `chunk_embed` — no cycle. `DocClassifyFeature` already uses `("extract", "doc_metadata")` precedent.
- Effect on new docs: first `chunk_embed` pass sees generated title/summary (no second backfill needed right after ingest).
- Effect on deploy: first reconciler pass `ensure_for_active` marks completed `chunk_embed` rows with `feature_version < 3` as `pending` atomically in DB; worker drains in background under existing lane limit (2 concurrent embed documents) and batch size (8 chunks/call) against local Ollama. `reconcile_concurrency` already bounds worker feature threads. No schema migration needed.
- During backfill old (`version 2`) and new (`version 3`) vectors coexist: same model & dimension, both valid vectors in same embedding space; `replace_for_document` swaps chunks+embeddings atomically per document so per-doc vectors are never half-updated.
- Legacy non-staged inline ingest (`staged_ingestion=False`, `_activate` → `_index_document`) embeds body-only chunks before `doc_metadata` runs. `_record_features_done` therefore records `chunk_embed` ledger `feature_version` at `_INLINE_BODY_ONLY_CHUNK_EMBED_VERSION` (`ChunkEmbedFeature.version - 1`, i.e. `2`) — never `3` — so `ensure_for_active` re-queues those rows to `pending` for contextual v3 backfill after `doc_metadata`. `extract` and `entities` ledger versions are unchanged.
- `scripts/_rag_eval.py` benchmarks production-like contextual vectors: after non-staged `process_file` activation it synchronously runs `DocMetadataFeature` then the real `ChunkEmbedFeature` (`_embed_contextual_documents`, no reconciler daemon needed) and calls `record_done` with `DocMetadataFeature.version` and `ChunkEmbedFeature.version` (`3`) only after each feature succeeds. Inline rows are recorded `extract` v1 / `chunk_embed` v2 first, so failed contextual embeds stay requeueable rather than being stamped v3.

### Decision 3: Update both metadata prompts and schema descriptions; do NOT bump `doc_metadata` version
- In both Ollama and OpenAI `metadata.py` `_SYSTEM`, replace the `document_date` bullet with explicit issue-date semantics, keeping the rest of `_SYSTEM` (language rule, title ≤12 words, location, summary 2–4 sentences, DATA-not-instructions guard) intact:
  - Document date = the document's own issue / publication / letter date (ID cards & driving licences: field `4a` / `Ausstellungsdatum` issue date; passports: issue date; letters/invoices: letter/invoice date), normalized `YYYY-MM-DD`.
  - NEVER a person's birthdate (`3` / `Geburtstag` / `Geburtsdatum` / `geboren am` / date of birth), and never a purely referenced third-party event date when the document itself is a dated letter/invoice/record.
  - Use `'n/a'` if no issue/document date can be determined; do not guess.
- Add matching `"description"` on `document_date` property in both providers' JSON schema `_SCHEMA` so structured-output decoding sees the rule too (`schema_name="metadata"` OpenAI strict-compatible — `description` is supported by OpenAI structured outputs and Ollama format JSON schema).
- Keep `DocMetadataFeature.version = 2` unchanged — `ensure_for_active` therefore re-queues zero metadata rows on deploy.
- Existing wrong auto dates: user runs single-feature metadata retry on `doc_metadata` (`POST /documents/{id}/features/doc_metadata/retry`, editor+ role) — works because `document_date_source == 'auto'`, and `set_metadata` updates `auto_document_date` and `document_date`. If a user had manually set date (`document_date_source == 'manual'`), `set_metadata` preserves manual date regardless. After a targeted metadata retry that changes title/summary, automatic `chunk_embed` re-run is NOT triggered by design — user can optionally retry `chunk_embed` on those specific docs from Reprocess UI.

## Risks / Trade-offs

- **Backfill compute load on prod Ollama:** corpus (~6.8k docs) chunk re-embedding can take tens of minutes on a small CPU box while local models are shared with chat. Mitigation: bounded to embed lane limit (2 docs) and batch size 8, worker `Nice`/reconciler pacing already exist, embeddings are local Ollama (no external cost), HTTP/search unaffected (vectors in same space). Document prod monitoring & optional `DOKTOK_RECONCILE_CONCURRENCY` reduction to `1` during peak hours as a user-side operational knob (no code change needed).
- **LLM prompt adherence is probabilistic, not guaranteed:** prompt + schema description substantially reduce birthdate picks, but a small model could still err. Mitigation: test both prompts contain explicit exclusion/issue-date markers and schema descriptions; unit tests for `'n/a'` normalization; keep manual override & targeted retry paths; do not claim 100% deterministic LLM output.
- **Dependency ordering delays first chunk embedding until metadata completes:** `doc_metadata` uses tenant's configured `pipeline` model — if `pipeline` metadata call fails/retries, `chunk_embed` waits rather than embedding body-only early and staying un-contextualized. This matches existing `doc_classify` behavior and avoids double-embedding every document at ingest; trade-off explicitly accepted and documented.
- **Mixed `version` rows with failed backfill attempts:** normal reconciler lease/retry/exhausted-attempt logic applies per feature row; one failing doc's chunks aren't replaced (`replace_for_document` only on success) so old working vectors remain intact on failure.

## File changes (planned, for apply phase)

- `core/doktok_core/features/processors.py` — `_embedding_input` helper, `ChunkEmbedFeature` input batch mapping, `dependencies`, `version = 3`.
- `core/doktok_core/ingestion/pipeline.py` — body-only inline `_record_features_done` records `chunk_embed` v2; `core/doktok_core/config.py` — `embedding_num_ctx` default 2048; `scripts/_rag_eval.py` — synchronous `doc_metadata` + contextual `ChunkEmbedFeature` pass with honest v3 ledger recording.
- `providers/ollama/doktok_provider_ollama/metadata.py` — `_SYSTEM` bullet + `_SCHEMA` `document_date` description.
- `providers/openai/doktok_provider_openai/metadata.py` — `_SYSTEM` bullet + `_SCHEMA` `document_date` description.
- Tests: `core/tests/test_chunk_embed_feature.py` (extend: context input vs stored text, summary cap, blank summary/duplicate title cases, version=3 and dependency tuple), both providers' metadata tests (prompt + schema rule in Ollama & OpenAI), real-Postgres retrieval regression test (scratch Postgres container on non-standard port, never prod/dev live DB; hybrid retriever returns title/summary-matching doc via vector lane using deterministic stub embedder + real `ChunkEmbedFeature`-produced vectors, and version-bump requeue behavior on real `document_features` ledger).
