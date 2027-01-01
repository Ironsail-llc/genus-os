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
    -- When the agent was sent for. Empty: whoever sent it stopped halfway, and
    -- sending it again starts from nothing.
    sent_at     TIMESTAMPTZ,
    -- The run whose words the chat has, while the job is still open.
    told_run_id UUID,
    -- When the chat was told how the job ended.
    answered_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, task_id)
);

-- The files that went with it: the agent's own copies, so it never needs the
-- person's. The bytes go when the job ends; the names stay, for the chat.
CREATE TABLE IF NOT EXISTS assistant_handoff_files (
    tenant_id  TEXT NOT NULL REFERENCES crm_tenants(id),
    handoff_id UUID NOT NULL,
    position   INTEGER NOT NULL,
    -- The assistant_files row it was copied from, which may be gone.
    file_id    UUID NOT NULL,
    name       TEXT NOT NULL,
    type       TEXT NOT NULL,
    data       BYTEA,
    -- A job nobody closes loses its copies some days after this (engine/retention.py).
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, handoff_id, position),
    FOREIGN KEY (tenant_id, handoff_id)
        REFERENCES assistant_handoffs (tenant_id, id) ON DELETE CASCADE
);
-- Office files, PDFs and pictures are compressed already.
ALTER TABLE assistant_handoff_files ALTER COLUMN data SET STORAGE EXTERNAL;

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

ALTER TABLE assistant_handoff_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_handoff_files FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_handoff_files;
CREATE POLICY tenant_isolation ON assistant_handoff_files
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));
