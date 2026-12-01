-- Migration 195: index memory_facts.superseded_by for recall's supersession walk.
--
-- Recall walks back from the facts it returns to the facts they replaced
-- (robothor/memory/facts.py _superseded_predecessors), so that a conversation
-- row restating a replaced value can be left out of a context holding the
-- fact that replaced it. Each step looks facts up by superseded_by; without an
-- index every search would scan memory_facts. Only superseded facts carry the
-- column, so the index is partial.

CREATE INDEX IF NOT EXISTS idx_memory_facts_superseded_by
    ON memory_facts (tenant_id, superseded_by)
    WHERE superseded_by IS NOT NULL;
