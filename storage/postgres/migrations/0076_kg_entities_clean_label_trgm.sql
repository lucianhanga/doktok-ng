-- #1314: trigram index on the clean canonical label (display_name preferred over noisy OCR
-- normalized_value) so corpus name correction can match display spellings with pg_trgm / prefix.
-- Serial index build so Postgres never allocates a parallel shared-memory segment in /dev/shm.

SET LOCAL max_parallel_maintenance_workers = 0;
SET LOCAL maintenance_work_mem = '64MB';

CREATE INDEX IF NOT EXISTS idx_kg_entities_clean_label_trgm
    ON kg_entities
    USING gin (doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)) gin_trgm_ops);
