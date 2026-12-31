-- A durable per-conversation generation for replies in progress. A message
-- may be pruned after withdrawal, so counting the remaining markers cannot
-- prove what a running turn was allowed to read.
ALTER TABLE chat_sessions
    ADD COLUMN IF NOT EXISTS memory_revision BIGINT NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION advance_chat_memory_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE chat_sessions SET memory_revision = memory_revision + 1 WHERE id = NEW.session_id;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS chat_memory_revision ON chat_messages;
CREATE TRIGGER chat_memory_revision
    AFTER UPDATE OF memory_withdrawn_at ON chat_messages
    FOR EACH ROW
    WHEN (OLD.memory_withdrawn_at IS NULL AND NEW.memory_withdrawn_at IS NOT NULL)
    EXECUTE FUNCTION advance_chat_memory_revision();

-- Before this migration, a withdrawal could already exist without a generation.
UPDATE chat_sessions AS s SET memory_revision = 1
WHERE s.memory_revision = 0
  AND EXISTS (SELECT 1 FROM chat_messages m
              WHERE m.session_id = s.id AND m.memory_withdrawn_at IS NOT NULL);
