-- #911: close leftover pending/running feature rows on documents that are already failed or
-- quarantined so legacy rows never sit pending forever or get reported inconsistently.
-- attempts is set to max_attempts so these rows are never retried; running twice is a no-op.
UPDATE document_features f
SET status = 'failed',
    attempts = f.max_attempts,
    next_attempt_at = NULL,
    last_error = COALESCE(f.last_error, 'document failed before this feature completed'),
    updated_at = now()
FROM documents d
WHERE d.tenant_id = f.tenant_id
  AND d.id = f.document_id
  AND d.status IN ('failed', 'quarantined')
  AND f.status IN ('pending', 'running');
