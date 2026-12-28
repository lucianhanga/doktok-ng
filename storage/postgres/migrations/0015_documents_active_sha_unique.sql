-- Review B4: enforce the content-hash dedup that the ingestion pipeline checks in application code.
-- Without a constraint, two files with the same sha256 ingested concurrently (ingest_concurrency>1)
-- can both pass the read-then-write check and both activate. A partial unique index makes "one
-- active document per (tenant, content hash)" a database invariant; non-active rows (failed,
-- duplicate) are exempt so reingest/retry history is unaffected.
-- Pre-index dedup: legacy concurrent ingests may already have left multiple active rows with
-- the same (tenant_id, sha256). Keep the deterministic earliest survivor (created_at, id) and
-- mark the rest duplicate pointing at that survivor so the index build cannot wedge startup.
WITH ranked AS (
    SELECT id,
           first_value(id) OVER (
               PARTITION BY tenant_id, sha256 ORDER BY created_at ASC, id ASC
           ) AS survivor_id,
           row_number() OVER (
               PARTITION BY tenant_id, sha256 ORDER BY created_at ASC, id ASC
           ) AS rn
    FROM documents
    WHERE status = 'active'
)
UPDATE documents AS d
SET status = 'duplicate', duplicate_of = ranked.survivor_id
FROM ranked
WHERE d.id = ranked.id AND ranked.rn > 1;

CREATE UNIQUE INDEX IF NOT EXISTS uq_documents_active_sha
    ON documents (tenant_id, sha256)
    WHERE status = 'active';
