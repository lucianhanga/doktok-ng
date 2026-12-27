-- Phase 1 (#1086): umlaut/diacritic-insensitive FTS (incl. title & filename) and fuzzy entity search.
-- Postgres contrib unaccent() is STABLE, so it cannot appear in GENERATED columns or index
-- expressions. This IMMUTABLE SQL fold function mirrors Python fold_search_text exactly and is
-- safe for generated columns and GIN trigram / btree pattern indexes.

-- Build serially inside this migration's transaction: on populated tables (50k+ chunks) Postgres
-- parallel GIN index creation allocates a ~265 MB dynamic shared-memory segment in /dev/shm, which
-- exceeds Docker's default 64 MB /dev/shm and fails with DiskFull on resize. SET LOCAL scopes these
-- settings to the migration transaction only (no global/Postgres config change).
SET LOCAL max_parallel_maintenance_workers = 0;
SET LOCAL maintenance_work_mem = '64MB';

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

CREATE OR REPLACE FUNCTION public.doktok_fold(input text)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
AS $$
  SELECT translate(replace(lower($1), 'ß', 'ss'), 'äàáâãåöòóôõøüùúûéèêëíìîïñçýÿășşțţ', 'aaaaaaoooooouuuueeeeiiiincyyasstt')
$$;

-- Rebuild chunk tsv on diacritic-folded text (plus dot-split copy so 'lucian.cosmin' also indexes
-- 'lucian' and 'cosmin' — OCR cards often omit spaces after numbering dots). 'simple' config stays
-- language-agnostic for DE/EN/RO (#0014 rationale). Dropping tsv also drops its old GIN index.
ALTER TABLE document_chunks DROP COLUMN IF EXISTS tsv;
ALTER TABLE document_chunks
    ADD COLUMN tsv tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            doktok_fold(text) || ' ' ||
            regexp_replace(doktok_fold(text), '([[:alpha:]])\.([[:alpha:]])', '\1 \2', 'g')
        )
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON document_chunks USING gin (tsv);

-- Document title + filename tsvector (weight applied at query time via title_tsv rank bonus).
ALTER TABLE documents ADD COLUMN IF NOT EXISTS title_tsv tsvector GENERATED ALWAYS AS (
    to_tsvector(
        'simple',
        doktok_fold(coalesce(title, '') || ' ' || coalesce(original_filename, '')) || ' ' ||
        regexp_replace(
            doktok_fold(coalesce(title, '') || ' ' || coalesce(original_filename, '')),
            '([[:alpha:]])\.([[:alpha:]])', '\1 \2', 'g'
        )
    )
) STORED;
CREATE INDEX IF NOT EXISTS idx_documents_title_tsv ON documents USING gin (title_tsv);

-- Trigram fuzzy + btree prefix indexes on folded entity/token values (pg_trgm similarity() uses GIN).
CREATE INDEX IF NOT EXISTS idx_doc_entities_fold_trgm
    ON document_entities USING gin (doktok_fold(normalized_value) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_doc_entities_fold_btree
    ON document_entities (doktok_fold(normalized_value) text_pattern_ops);
CREATE INDEX IF NOT EXISTS idx_kg_entities_fold_trgm
    ON kg_entities USING gin (doktok_fold(normalized_value) gin_trgm_ops);
