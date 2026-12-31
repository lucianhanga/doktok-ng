-- Wave 1 (#1390): durable per-message memory feedback, server-side forget/restore journal,
-- message-linked memory payload indexes, and grounding/learning provenance on chat messages.
-- All statements are transactional and idempotent; no custom SQL functions.

CREATE TABLE IF NOT EXISTS chat_turn_feedback (
    tenant_id     text NOT NULL,
    scope_user_id text NOT NULL,
    message_id    text NOT NULL,
    thread_id     text,
    rating        text NULL CHECK (rating IS NULL OR rating IN ('good', 'bad')),
    suppressed    boolean NOT NULL DEFAULT false,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, scope_user_id, message_id)
);

CREATE TABLE IF NOT EXISTS chat_turn_memory_forgets (
    forget_token text PRIMARY KEY,
    tenant_id    text NOT NULL,
    scope_user_id text NOT NULL,
    message_id   text NOT NULL,
    turn_key     text NOT NULL,
    reason       text NOT NULL DEFAULT 'chat_not_good',
    snapshots    jsonb NOT NULL DEFAULT '[]'::jsonb,
    restored_at  timestamptz,
    restored_ids jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_turn_memory_forgets_lookup
    ON chat_turn_memory_forgets (tenant_id, scope_user_id, message_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_mem0_memories_source_msg
    ON mem0_memories (tenant_id, scope_user_id, (payload->>'source_message_id'));
CREATE INDEX IF NOT EXISTS idx_mem0_memories_turn_key
    ON mem0_memories (tenant_id, scope_user_id, (payload->>'turn_key'));

UPDATE mem0_memories
SET payload = jsonb_set(payload, '{superseded}', 'false'::jsonb, true)
WHERE NOT (payload ? 'superseded');

ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS grounded boolean;
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS learning_status text;
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS answer_origin text;
