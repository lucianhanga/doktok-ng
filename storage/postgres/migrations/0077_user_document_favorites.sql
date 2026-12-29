-- Per-user document favorites (#1317). The user_id column holds the principal key produced by
-- dependencies.memory_principal(): tenant.user_id for named users, token:<token_id> for DB tokens,
-- tenant_id for static operator callers. Cascade delete keeps favorites clean when a document is removed.

CREATE TABLE IF NOT EXISTS user_document_favorites (
    tenant_id   text NOT NULL,
    user_id     text NOT NULL,
    document_id text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id, document_id)
);

CREATE INDEX IF NOT EXISTS idx_user_document_favorites_principal
    ON user_document_favorites (tenant_id, user_id, created_at DESC);
