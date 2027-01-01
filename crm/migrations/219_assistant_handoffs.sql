-- Jobs a person gave an agent from a private chat (robothor/assistant/handoff.py).
--
-- The job itself is a CRM task, which the company sees in Work. Which chat it
-- came from is here and nowhere else, so neither the task, the agent nor the
-- company learns of the chat. No foreign key to either: the work goes on when
-- the chat is deleted, and a deleted chat is never written to again.
CREATE TABLE IF NOT EXISTS assistant_handoffs (
    tenant_id   TEXT NOT NULL REFERENCES crm_tenants(id),
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL,
    chat_id     UUID NOT NULL,
    task_id     UUID NOT NULL,
    agent_id    TEXT NOT NULL,
    agent_name  TEXT NOT NULL,
    -- When the chat was told how the job ended.
    answered_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, task_id)
);

ALTER TABLE assistant_handoffs ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_handoffs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_handoffs;
CREATE POLICY tenant_isolation ON assistant_handoffs
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));
