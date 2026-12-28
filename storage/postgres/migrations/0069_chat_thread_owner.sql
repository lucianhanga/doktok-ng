-- Per-user chat thread ownership (#1139). Nullable for legacy pre-existing threads:
-- legacy NULL rows remain readable to admins and user-less operator tokens only.

ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS user_id text NULL;

CREATE INDEX IF NOT EXISTS idx_chat_threads_tenant_user_updated
    ON chat_threads (tenant_id, user_id, updated_at DESC);
