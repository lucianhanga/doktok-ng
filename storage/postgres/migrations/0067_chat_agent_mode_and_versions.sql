ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS agent_mode text;
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS previous_answers jsonb NOT NULL DEFAULT '[]'::jsonb;
