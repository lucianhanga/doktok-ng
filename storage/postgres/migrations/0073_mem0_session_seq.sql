-- #1209: monotonic insertion ordinal for Mem0 session context messages.
--
-- session_save inserts uuid4 ids with DEFAULT now() created_at, so rows in one batch share a
-- transaction timestamp and session_last's ORDER BY created_at DESC, id DESC tie-broke on random
-- UUID hex strings (scrambling dialogue order and picking the wrong last-N window). bigserial
-- assigns strictly increasing sequence values in insert order and backfills existing rows.

ALTER TABLE mem0_session_messages ADD COLUMN IF NOT EXISTS seq bigserial;

CREATE INDEX IF NOT EXISTS idx_mem0_session_messages_seq
    ON mem0_session_messages (tenant_id, session_scope, seq DESC);
