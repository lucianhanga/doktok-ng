-- #1208: allow reusing a merged (or deprecated) tag's name for a fresh active tag.
--
-- 0059 put full-table uniqueness on (tenant_id, normalized) and on the owner/scope tuple, while
-- find_by_normalized and all tag pickers only consider status='active'. A merged loser kept its
-- normalized name forever, so re-creating or renaming to that name hit an unhandled 500.
-- Restrict both unique indexes to active rows: the active subset is always a subset of the full
-- set, so this cannot fail on pre-existing data. Loser rows, their merge log and assignments stay
-- intact on the loser id. Only active rows are mutually unique per (tenant, normalized) and per
-- owner scope (the forward personal-tag seam).

ALTER TABLE tags DROP CONSTRAINT IF EXISTS tags_tenant_id_normalized_key;

DROP INDEX IF EXISTS idx_tags_owner_scope;
CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_owner_scope
    ON tags (tenant_id, scope, COALESCE(owner_user_id, ''), normalized)
    WHERE status = 'active';

CREATE UNIQUE INDEX IF NOT EXISTS uq_tags_tenant_active_normalized
    ON tags (tenant_id, normalized)
    WHERE status = 'active';
