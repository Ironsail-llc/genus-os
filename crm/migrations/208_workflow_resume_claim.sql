-- Keep the original workflow start while recording the last approval pickup.
ALTER TABLE workflow_runs
    ADD COLUMN IF NOT EXISTS resume_claimed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS resume_dispatched BOOLEAN NOT NULL DEFAULT FALSE;
