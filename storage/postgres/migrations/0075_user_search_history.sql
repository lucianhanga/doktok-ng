-- Per-user executed search history (#1203). The user_id column holds the principal key:
-- tenant.user_id for named users, or token:<token_id> for token-scoped principals. Pure operator
-- callers without a user or token id are not recorded. Capped to the latest 200 rows per
-- (tenant_id, user_id) by the repository. "Recently viewed" reuses document_activity.

CREATE TABLE IF NOT EXISTS user_search_history (
    id            text PRIMARY KEY,
    tenant_id     text NOT NULL,
    user_id       text NOT NULL,
    query         text NOT NULL,
    filters       jsonb NOT NULL DEFAULT '{}'::jsonb,
    result_count  integer,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_user_search_history_principal_time
    ON user_search_history (tenant_id, user_id, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_user_search_history_tenant_user
    ON user_search_history (tenant_id, user_id);
