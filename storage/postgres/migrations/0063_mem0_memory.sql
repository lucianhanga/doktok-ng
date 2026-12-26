-- ADR-0027: Mem0 long-term memory in PostgreSQL (vectors + metadata + FTS + revision history +
-- session context) and per-answer recalled memory sources on chat messages.
-- The legacy chat_memories table (0037) is intentionally kept for safe rollback; new writes go here.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Dimensionless vector column: supports any active embedding model's dimension. Similarity queries
-- guard on vector_dims equality and compute exact cosine over a user's memories (small per user),
-- avoiding both dimension lock-in and approximate-index recall loss on tiny scopes.
CREATE TABLE IF NOT EXISTS mem0_memories (
    id            text PRIMARY KEY,
    tenant_id     text NOT NULL,
    scope_user_id text NOT NULL,
    embedding     vector,
    payload       jsonb NOT NULL DEFAULT '{}'::jsonb,
    fts           tsvector GENERATED ALWAYS AS (
                      to_tsvector('simple'::regconfig, coalesce(payload->>'data', ''))
                  ) STORED
);

CREATE INDEX IF NOT EXISTS idx_mem0_memories_scope
    ON mem0_memories (tenant_id, scope_user_id);
CREATE INDEX IF NOT EXISTS idx_mem0_memories_fts
    ON mem0_memories USING gin (fts);

CREATE TABLE IF NOT EXISTS mem0_memory_history (
    id          text PRIMARY KEY,
    tenant_id   text NOT NULL,
    memory_id   text NOT NULL,
    old_memory  text,
    new_memory  text,
    event       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    is_deleted  integer NOT NULL DEFAULT 0,
    actor_id    text,
    role        text
);

CREATE INDEX IF NOT EXISTS idx_mem0_memory_history_mid
    ON mem0_memory_history (tenant_id, memory_id, created_at);

CREATE TABLE IF NOT EXISTS mem0_session_messages (
    id            text PRIMARY KEY,
    tenant_id     text NOT NULL,
    session_scope text NOT NULL,
    role          text NOT NULL,
    content       text NOT NULL,
    name          text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_mem0_session_messages_scope
    ON mem0_session_messages (tenant_id, session_scope, created_at DESC);

ALTER TABLE chat_messages
    ADD COLUMN IF NOT EXISTS memories jsonb NOT NULL DEFAULT '[]'::jsonb;
