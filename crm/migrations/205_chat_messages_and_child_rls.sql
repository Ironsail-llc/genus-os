-- Migration 205: Row-Level Security on untenanted child tables and
-- same-tenant enforcement on channel_message_map.chat_message_id.
--
-- WHY. Migrations 081 and 120 enumerated only tables with a direct tenant_id
-- column. Child tables whose tenancy lives on a parent row (chat_messages via
-- chat_sessions; agent_run_steps / checkpoints / evidence / guardrail / tool
-- events via agent_runs; workflow_run_steps via workflow_runs) carried no RLS
-- policy, so a non-superuser app role scoped to tenant B could read or mutate
-- tenant A's rows directly by id or retain access after a session changed
-- tenant. In addition, channel_message_map.chat_message_id had a bare FK to
-- chat_messages(id) with no tenant check, allowing tenant B to link a mapping
-- row to tenant A's chat_messages row.
--
-- HOW IT WORKS. Mirrors migration 194 (memory_segment_windows): each child
-- table's policy delegates visibility to EXISTS (...) against its parent table,
-- which is itself under FORCE ROW LEVEL SECURITY, while staying permissive when
-- app.tenant_id is unset (matching 081/120 for migrations and maintenance).
-- channel_message_map's policy and a BEFORE INSERT OR UPDATE trigger require
-- any non-null chat_message_id to belong to a chat_sessions row in the same
-- tenant.
--
-- Idempotent: every statement can run twice.

-- 1. chat_messages -> chat_sessions(id)
ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_messages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON chat_messages;
CREATE POLICY tenant_isolation ON chat_messages
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM chat_sessions s WHERE s.id = session_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM chat_sessions s WHERE s.id = session_id)
    );

-- 2. channel_message_map: bind chat_message_id to same-tenant chat_sessions
ALTER TABLE channel_message_map ENABLE ROW LEVEL SECURITY;
ALTER TABLE channel_message_map FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON channel_message_map;
CREATE POLICY tenant_isolation ON channel_message_map
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR (
            tenant_id = current_setting('app.tenant_id', true)
            AND (
                chat_message_id IS NULL
                OR EXISTS (
                    SELECT 1
                    FROM chat_messages m
                    JOIN chat_sessions s ON s.id = m.session_id
                    WHERE m.id = chat_message_id
                      AND s.tenant_id = channel_message_map.tenant_id
                )
            )
        )
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR (
            tenant_id = current_setting('app.tenant_id', true)
            AND (
                chat_message_id IS NULL
                OR EXISTS (
                    SELECT 1
                    FROM chat_messages m
                    JOIN chat_sessions s ON s.id = m.session_id
                    WHERE m.id = chat_message_id
                      AND s.tenant_id = channel_message_map.tenant_id
                )
            )
        )
    );

CREATE OR REPLACE FUNCTION check_channel_message_map_tenant()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    msg_tenant TEXT;
BEGIN
    IF NEW.chat_message_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT s.tenant_id
      INTO msg_tenant
      FROM chat_messages m
      JOIN chat_sessions s ON s.id = m.session_id
     WHERE m.id = NEW.chat_message_id;
    IF NOT FOUND OR msg_tenant IS DISTINCT FROM NEW.tenant_id THEN
        RAISE EXCEPTION 'channel_message_map.chat_message_id must belong to the same tenant'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_channel_message_map_tenant ON channel_message_map;
CREATE TRIGGER trg_channel_message_map_tenant
    BEFORE INSERT OR UPDATE OF tenant_id, chat_message_id
    ON channel_message_map
    FOR EACH ROW
    EXECUTE FUNCTION check_channel_message_map_tenant();

-- 3. Remaining FOLLOWS_PARENT child run tables -> agent_runs(id) / workflow_runs(id)
ALTER TABLE agent_run_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_run_steps FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON agent_run_steps;
CREATE POLICY tenant_isolation ON agent_run_steps
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    );

ALTER TABLE agent_run_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_run_checkpoints FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON agent_run_checkpoints;
CREATE POLICY tenant_isolation ON agent_run_checkpoints
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    );

ALTER TABLE agent_run_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_run_evidence FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON agent_run_evidence;
CREATE POLICY tenant_isolation ON agent_run_evidence
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    );

ALTER TABLE agent_guardrail_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_guardrail_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON agent_guardrail_events;
CREATE POLICY tenant_isolation ON agent_guardrail_events
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    );

ALTER TABLE agent_tool_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_tool_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON agent_tool_events;
CREATE POLICY tenant_isolation ON agent_tool_events
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = run_id)
    );

ALTER TABLE workflow_run_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_run_steps FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON workflow_run_steps;
CREATE POLICY tenant_isolation ON workflow_run_steps
    USING (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM workflow_runs r WHERE r.id = run_id)
    )
    WITH CHECK (
        current_setting('app.tenant_id', true) IS NULL
        OR current_setting('app.tenant_id', true) = ''
        OR EXISTS (SELECT 1 FROM workflow_runs r WHERE r.id = run_id)
    );

-- Rollback:
--   DROP TRIGGER IF EXISTS trg_channel_message_map_tenant ON channel_message_map;
--   DROP FUNCTION IF EXISTS check_channel_message_map_tenant();
--   DROP POLICY IF EXISTS tenant_isolation ON chat_messages;
--   ALTER TABLE chat_messages DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON agent_run_steps;
--   ALTER TABLE agent_run_steps DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON agent_run_checkpoints;
--   ALTER TABLE agent_run_checkpoints DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON agent_run_evidence;
--   ALTER TABLE agent_run_evidence DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON agent_guardrail_events;
--   ALTER TABLE agent_guardrail_events DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON agent_tool_events;
--   ALTER TABLE agent_tool_events DISABLE ROW LEVEL SECURITY;
--   DROP POLICY IF EXISTS tenant_isolation ON workflow_run_steps;
--   ALTER TABLE workflow_run_steps DISABLE ROW LEVEL SECURITY;
