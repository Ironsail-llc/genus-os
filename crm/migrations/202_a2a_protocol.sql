-- Migration 202: A2A v1.0 protocol ledger — tasks, messages, and artifacts.
--
-- Durable tenant-isolated task state machine for Agent-to-Agent (A2A v1.0)
-- delegation, multi-turn replies, and artifact exchange. All three tables carry
-- `tenant_id` with ENABLE + FORCE ROW LEVEL SECURITY matching the platform's
-- `tenant_isolation` policy (migrations 081, 164, 169, 184).
--
-- Idempotent: every statement can run again.

CREATE TABLE IF NOT EXISTS a2a_tasks (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    context_id       TEXT NOT NULL,
    correlation_id   TEXT,
    idempotency_key  TEXT,
    caller_agent_id  TEXT NOT NULL,
    caller_tenant_id TEXT NOT NULL DEFAULT 'default',
    callee_agent_id  TEXT NOT NULL,
    callee_tenant_id TEXT NOT NULL DEFAULT 'default',
    callee_run_id    UUID,
    crm_task_id      UUID,
    direction        TEXT NOT NULL DEFAULT 'local'
                     CHECK (direction IN ('local', 'outbound', 'inbound')),
    skill_id         TEXT,
    state            TEXT NOT NULL DEFAULT 'TASK_STATE_SUBMITTED'
                     CHECK (state IN (
                         'TASK_STATE_UNSPECIFIED',
                         'TASK_STATE_SUBMITTED',
                         'TASK_STATE_WORKING',
                         'TASK_STATE_INPUT_REQUIRED',
                         'TASK_STATE_AUTH_REQUIRED',
                         'TASK_STATE_COMPLETED',
                         'TASK_STATE_FAILED',
                         'TASK_STATE_CANCELED',
                         'TASK_STATE_REJECTED'
                     )),
    status_message   TEXT,
    metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS a2a_messages (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    task_id            UUID NOT NULL REFERENCES a2a_tasks(id) ON DELETE CASCADE,
    message_id         TEXT NOT NULL,
    role               TEXT NOT NULL CHECK (role IN ('ROLE_USER', 'ROLE_AGENT')),
    parts              JSONB NOT NULL DEFAULT '[]'::jsonb,
    reference_task_ids TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    metadata           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS a2a_artifacts (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    task_id     UUID NOT NULL REFERENCES a2a_tasks(id) ON DELETE CASCADE,
    artifact_id TEXT NOT NULL,
    name        TEXT,
    description TEXT,
    parts       JSONB NOT NULL DEFAULT '[]'::jsonb,
    append      BOOLEAN NOT NULL DEFAULT FALSE,
    last_chunk  BOOLEAN NOT NULL DEFAULT TRUE,
    metadata    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Lookup & operational indexes
CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_context
    ON a2a_tasks (tenant_id, context_id);

CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_correlation
    ON a2a_tasks (tenant_id, correlation_id)
    WHERE correlation_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_callee_state
    ON a2a_tasks (tenant_id, callee_agent_id, state);

CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_crm_task
    ON a2a_tasks (tenant_id, crm_task_id)
    WHERE crm_task_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_idempotency
    ON a2a_tasks (tenant_id, caller_tenant_id, caller_agent_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_a2a_messages_task_created
    ON a2a_messages (task_id, created_at);

CREATE INDEX IF NOT EXISTS idx_a2a_artifacts_task_created
    ON a2a_artifacts (task_id, created_at);

-- Platform tenant_isolation RLS policy (081, 164, 169, 184)
ALTER TABLE a2a_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE a2a_tasks FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON a2a_tasks;
CREATE POLICY tenant_isolation ON a2a_tasks
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE a2a_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE a2a_messages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON a2a_messages;
CREATE POLICY tenant_isolation ON a2a_messages
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE a2a_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE a2a_artifacts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON a2a_artifacts;
CREATE POLICY tenant_isolation ON a2a_artifacts
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

-- RBAC denies for non-operator interactive roles (matching migration 157):
-- a2a_delegate, a2a_reply, and a2a_task_status mirror /a2a/v1/* (engine:control)
-- and are OPT_IN_TOOLS. 'service', 'owner', and 'admin' retain their allow rows;
-- 'a2a_discover' is a read-only listing and stays open.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
SELECT '__default__', role, tool_name, 'deny'
FROM unnest(ARRAY['user', 'member']) AS role
CROSS JOIN unnest(ARRAY['a2a_delegate', 'a2a_reply', 'a2a_task_status']) AS tool_name
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;

-- Rollback:
--   DELETE FROM role_permissions
--    WHERE tenant_id = '__default__'
--      AND role IN ('user', 'member')
--      AND tool_pattern IN ('a2a_delegate', 'a2a_reply', 'a2a_task_status');
--   DROP TABLE IF EXISTS a2a_artifacts;
--   DROP TABLE IF EXISTS a2a_messages;
--   DROP TABLE IF EXISTS a2a_tasks;
