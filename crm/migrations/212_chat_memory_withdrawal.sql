-- Keep raw chat for display and audit while withdrawing it from memory.
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS memory_withdrawn_at TIMESTAMPTZ;
