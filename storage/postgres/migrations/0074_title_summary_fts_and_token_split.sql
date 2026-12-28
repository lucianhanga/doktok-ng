-- A1 + A2 (#1240): searchable title + summary + filename, and chunk tsvector normalization for
-- OCR-glued field labels (digit-dot-letter like '1.Hanga' and camelCase like 'DanielDennis').
-- Builds indexes serially so Postgres never allocates a parallel shared-memory segment in /dev/shm
-- (Docker's default 64 MB /dev/shm causes DiskFull on populated corpora).

SET LOCAL max_parallel_maintenance_workers = 0;
SET LOCAL maintenance_work_mem = '64MB';

-- Indexes both the original folded text (keeps tokens like '1.hanga') and a split copy where
-- camelCase boundaries (before folding lowercases) and dot-separated field labels are spaced out.
CREATE OR REPLACE FUNCTION public.doktok_search_tsv(input text)
RETURNS tsvector
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
  SELECT to_tsvector(
    'simple',
    doktok_fold(coalesce($1, '')) || ' ' ||
    regexp_replace(
      regexp_replace(
        doktok_fold(regexp_replace(coalesce($1, ''), '([a-zäöü])([A-ZÄÖÜ])', '\1 \2', 'g')),
        '([[:alpha:]])\.([[:alpha:]])', '\1 \2', 'g'
      ),
      '([0-9])\.([[:alpha:]])', '\1 \2', 'g'
    )
  )
$$;

DROP INDEX IF EXISTS idx_chunks_tsv;
ALTER TABLE document_chunks DROP COLUMN IF EXISTS tsv;
ALTER TABLE document_chunks
    ADD COLUMN tsv tsvector GENERATED ALWAYS AS (public.doktok_search_tsv(text)) STORED;
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON document_chunks USING gin (tsv);

-- title_tsv now covers LLM-written summary as well as title + filename so clean LLM-written names
-- also match document-level FTS WHERE (weight is applied at query time).
DROP INDEX IF EXISTS idx_documents_title_tsv;
ALTER TABLE documents DROP COLUMN IF EXISTS title_tsv;
ALTER TABLE documents
    ADD COLUMN title_tsv tsvector GENERATED ALWAYS AS (
        public.doktok_search_tsv(
            coalesce(title, '') || ' ' || coalesce(summary, '') || ' ' || coalesce(original_filename, '')
        )
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_documents_title_tsv ON documents USING gin (title_tsv);
