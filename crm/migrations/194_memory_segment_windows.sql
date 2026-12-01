-- Migration 194: memory_segment_windows -- conversation recalled by exchange.
--
-- A segment (migration 187) embeds up to ~4,000 characters of conversation as
-- one vector, so a detail deep in a long answer is diluted in it. A window is
-- one exchange (a user turn and the assistant's reply), and a long exchange
-- is split into small overlapping windows (robothor/memory/turn_windows.py).
-- Recall searches, scores and returns windows; the reranker reads the whole
-- window text, and that text is the row returned.
--
-- Visibility is the segment's, by construction: a window has no scope and no
-- tenant of its own. Every read joins its segment and applies the segment's
-- tenant and reader rule to the segment's columns. segment_id is the segment
-- that holds the window's exchange's first turn, so a window never outlives
-- the oldest turn it copies: it is deleted with that segment (ON DELETE
-- CASCADE), and so with its conversation and by the segment retention sweep.
-- With no tenant_id, a workload move re-tenants the segment and its windows
-- follow it, as chat_messages follow chat_sessions. Row security reaches a
-- window through its segment: under a tenant, only windows whose segment that
-- tenant's policy shows are visible.
--
-- conversation_seq: the window's position among its conversation's windows
--   (0, 1, 2 ...), so two windows of one conversation are neighbours when
--   their positions differ by one.
-- exchange_ref: the chat_messages.id of the exchange's first turn;
--   exchange_part the window's number within its exchange.
-- start_ref / end_ref: the first and last turn the window's text covers.
-- start_char / end_char: where its body lies in the exchange's text (the
--   turns, one per line, labelled as in a segment); prefix_chars the opening
--   line a continuation window repeats before it.
-- speakers: the roles whose words the window holds.
--
-- Idempotent: every statement can run twice.

CREATE TABLE IF NOT EXISTS memory_segment_windows (
    id BIGSERIAL PRIMARY KEY,
    segment_id BIGINT NOT NULL REFERENCES memory_segments(id) ON DELETE CASCADE,
    conversation_seq INTEGER NOT NULL CHECK (conversation_seq >= 0),
    exchange_ref BIGINT NOT NULL,
    exchange_part SMALLINT NOT NULL DEFAULT 0 CHECK (exchange_part >= 0),
    start_ref BIGINT NOT NULL,
    end_ref BIGINT NOT NULL,
    start_char INTEGER NOT NULL,
    end_char INTEGER NOT NULL,
    prefix_chars INTEGER NOT NULL DEFAULT 0 CHECK (prefix_chars >= 0),
    speakers TEXT[] NOT NULL,
    started_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    text TEXT NOT NULL,
    embedding vector(1024),
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (start_ref <= end_ref),
    CHECK (0 <= start_char AND start_char < end_char),
    UNIQUE (segment_id, exchange_ref, exchange_part)
);

CREATE INDEX IF NOT EXISTS idx_memory_segment_windows_tsv
    ON memory_segment_windows USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_memory_segment_windows_embedding ON memory_segment_windows
    USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=200);
-- The join to the segment, and the cascade from it.
CREATE INDEX IF NOT EXISTS idx_memory_segment_windows_segment
    ON memory_segment_windows (segment_id);

ALTER TABLE memory_segment_windows ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_segment_windows FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON memory_segment_windows;
-- The segment subquery is itself under memory_segments' tenant policy.
CREATE POLICY tenant_isolation ON memory_segment_windows
    USING (EXISTS (SELECT 1 FROM memory_segments s WHERE s.id = segment_id))
    WITH CHECK (EXISTS (SELECT 1 FROM memory_segments s WHERE s.id = segment_id));

-- Rollback:
--   DROP TABLE IF EXISTS memory_segment_windows;
