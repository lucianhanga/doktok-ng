-- Indexed user notes (#1155) and manual vehicle entity support (#1156, enum-only text values).
-- Serial GIN build inside the migration transaction (Docker /dev/shm safety, mirrors 0065).
SET LOCAL max_parallel_maintenance_workers = 0;
SET LOCAL maintenance_work_mem = '64MB';

CREATE EXTENSION IF NOT EXISTS pg_trgm;

ALTER TABLE document_notes
    ADD COLUMN IF NOT EXISTS body_tsv tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            doktok_fold(body) || ' ' ||
            regexp_replace(
                regexp_replace(doktok_fold(body), '([a-z])([0-9])', '\1 \2', 'g'),
                '([0-9])([a-z])', '\1 \2', 'g'
            )
        )
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_document_notes_tsv ON document_notes USING gin (body_tsv);

ALTER TABLE document_notes
    ADD COLUMN IF NOT EXISTS body_compact text GENERATED ALWAYS AS (
        regexp_replace(doktok_fold(body), '[^a-z0-9]+', '', 'g')
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_document_notes_compact_trgm
    ON document_notes USING gin (body_compact gin_trgm_ops);

ALTER TABLE document_notes ADD COLUMN IF NOT EXISTS embedding vector(1024);
