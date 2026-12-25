-- KAG-3 (#970): per-merge lineage snapshots so split_entity can restore mentions and edges that
-- were moved (and merged with duplicate edges) onto the canonical node, instead of leaving them
-- stranded on the canonical after clearing canonical_id.
-- One row per reversible 'merge' merge_log entry (merge_log_id FK to kg_entity_merge_log.id is NOT
-- enforced on purpose so log pruning never blocks a merge; consumed/deleted on split).
-- Additive + idempotent. Rollback: DROP TABLE IF EXISTS kg_merge_lineage;

CREATE TABLE IF NOT EXISTS kg_merge_lineage (
    merge_log_id text PRIMARY KEY,
    tenant_id    text NOT NULL,
    canonical_id text NOT NULL,
    alias_id     text NOT NULL,
    lineage      jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_kg_merge_lineage_tenant_alias
    ON kg_merge_lineage (tenant_id, alias_id, canonical_id);
