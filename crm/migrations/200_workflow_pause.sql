-- Migration 200: pausing a workflow -- the events it keeps, and who may do it.
--
-- workflow_waiting_events: while a workflow is paused, every event that would
-- start it is kept here, one row each, and removed once the workflow is resumed
-- and the event is back in its backlog (robothor/engine/workflow_waiting.py).
-- The backlog itself is a Redis stream with a size limit; a pause has none.
--
--   source  the stream and the entry the event was read as. An event read twice
--           (the engine stopped before it acknowledged it) is kept once.
--   fields  the event as the backlog entry it becomes: ASCII JSON in TEXT,
--           because a payload may hold a NUL and JSONB refuses one.
--
-- pause_workflow, resume_workflow and reschedule_workflow change what the
-- instance runs, so in a chat they are the owner's and the admins' only: denied
-- to 'user' and 'member', and to 'service', which is what an agent runs as when
-- a schedule or an event started it.
--
-- Idempotent: every statement can run again.

CREATE TABLE IF NOT EXISTS workflow_waiting_events (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT NOT NULL,
    workflow_id  TEXT NOT NULL,
    source       TEXT NOT NULL,
    fields       TEXT NOT NULL,
    arrived_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, workflow_id, source)
);

CREATE INDEX IF NOT EXISTS idx_workflow_waiting_events_oldest
    ON workflow_waiting_events (tenant_id, workflow_id, id);

-- The platform's tenant_isolation shape (081, 164, 169, 184).
ALTER TABLE workflow_waiting_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_waiting_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON workflow_waiting_events;
CREATE POLICY tenant_isolation ON workflow_waiting_events
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
SELECT '__default__', role, tool, 'deny'
FROM unnest(ARRAY['user', 'member', 'service']) AS role,
     unnest(ARRAY['pause_workflow', 'resume_workflow', 'reschedule_workflow']) AS tool
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;

-- Rollback (resume every paused workflow and let its events run first: the
-- table is the only place they are kept):
--   DELETE FROM role_permissions
--    WHERE tenant_id = '__default__'
--      AND tool_pattern IN ('pause_workflow', 'resume_workflow', 'reschedule_workflow');
--   DROP TABLE IF EXISTS workflow_waiting_events;
