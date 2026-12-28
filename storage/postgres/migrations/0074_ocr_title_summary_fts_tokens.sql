-- #1240: index title + summary + filename in title_tsv, and normalize OCR-glued tokens in both
-- chunk tsv and title_tsv (camelCase split before lowercasing fold, field-number dot split like
-- '2.DanielDennis' -> 'daniel' 'dennis', while keeping folded/dot-compound lexemes for compat).
-- Build GIN indexes serially to avoid /dev/shm DiskFull on populated tables (same as 0065).
SET LOCAL max_parallel_maintenance_workers = 0;
SET LOCAL maintenance_work_mem = '64MB';

CREATE OR REPLACE FUNCTION public.doktok_fts_text(input text)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
AS $$
  SELECT doktok_fold(camel) || ' ' ||
         regexp_replace(
             doktok_fold(camel),
             '([[:alnum:]])\.([[:alpha:]])',
             '\1 \2',
             'g'
         )
  FROM (
      SELECT regexp_replace($1, '([[:lower:]])([[:upper:]])', '\1 \2', 'g') AS camel
  ) s
$$;

ALTER TABLE document_chunks DROP COLUMN IF EXISTS tsv;
ALTER TABLE document_chunks
    ADD COLUMN tsv tsvector GENERATED ALWAYS AS (
        to_tsvector('simple', doktok_fts_text(text))
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON document_chunks USING gin (tsv);

ALTER TABLE documents DROP COLUMN IF EXISTS title_tsv;
ALTER TABLE documents
    ADD COLUMN title_tsv tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            doktok_fts_text(
                coalesce(title, '') || ' ' ||
                coalesce(summary, '') || ' ' ||
                coalesce(original_filename, '')
            )
        )
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_documents_title_tsv ON documents USING gin (title_tsv);
