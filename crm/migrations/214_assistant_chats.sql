-- A person's private chats with the Assistant (robothor/assistant).
--
-- Each row belongs to one person. Their chats, projects, saved prompts and
-- preferences are read by nobody else, an admin or the tenant owner included:
-- row security below is per tenant, and robothor/assistant/store.py filters
-- every statement by user as well. The messages stay in chat_sessions and
-- chat_messages under agent:assistant:chat:{id}.
--
-- user_id is a user_accounts id with no foreign key, as for rooms and views.
CREATE TABLE IF NOT EXISTS assistant_projects (
    tenant_id    TEXT NOT NULL REFERENCES crm_tenants(id),
    id           UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id      UUID NOT NULL,
    name         TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    instructions TEXT NOT NULL DEFAULT '' CHECK (char_length(instructions) <= 20000),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, user_id, id)
);

CREATE TABLE IF NOT EXISTS assistant_chats (
    tenant_id       TEXT NOT NULL REFERENCES crm_tenants(id),
    id              UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL,
    -- Empty until the first message names it.
    title           TEXT NOT NULL DEFAULT '' CHECK (char_length(title) <= 200),
    project_id      UUID,
    archived_at     TIMESTAMPTZ,
    last_message_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    -- The owner is part of the key: a chat cannot sit in someone else's project.
    FOREIGN KEY (tenant_id, user_id, project_id)
        REFERENCES assistant_projects (tenant_id, user_id, id)
);
CREATE INDEX IF NOT EXISTS idx_assistant_chats_recent
    ON assistant_chats (tenant_id, user_id, (COALESCE(last_message_at, created_at)) DESC);
CREATE INDEX IF NOT EXISTS idx_assistant_chats_project
    ON assistant_chats (tenant_id, user_id, project_id) WHERE project_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS assistant_prompts (
    tenant_id  TEXT NOT NULL REFERENCES crm_tenants(id),
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id    UUID NOT NULL,
    title      TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    body       TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 20000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS idx_assistant_prompts_user
    ON assistant_prompts (tenant_id, user_id);

CREATE TABLE IF NOT EXISTS assistant_preferences (
    tenant_id       TEXT NOT NULL REFERENCES crm_tenants(id),
    user_id         UUID NOT NULL,
    instructions    TEXT NOT NULL DEFAULT '' CHECK (char_length(instructions) <= 20000),
    -- Show a change and wait for an OK before making it.
    confirm_changes BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id)
);

ALTER TABLE assistant_projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_projects FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_projects;
CREATE POLICY tenant_isolation ON assistant_projects
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE assistant_chats ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_chats FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_chats;
CREATE POLICY tenant_isolation ON assistant_chats
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE assistant_prompts ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_prompts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_prompts;
CREATE POLICY tenant_isolation ON assistant_prompts
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE assistant_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_preferences FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_preferences;
CREATE POLICY tenant_isolation ON assistant_preferences
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

-- A run that answers a private chat is still a run: an admin sees that it
-- happened, which tools it used, what it cost and whether it failed. What was
-- said stays in the chat. Many writers fill the tables below, so the rule
-- sits on the tables and no writer, present or future, can forget it.
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS private BOOLEAN NOT NULL DEFAULT FALSE;

-- The kind of failure, without its message, which can quote the chat.
CREATE OR REPLACE FUNCTION private_error(message TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN message IS NULL OR message = '' THEN message ELSE
        COALESCE(substring(message FROM '^[A-Za-z_.]*(?:Error|Exception|Timeout|Cancelled)\M'),
                 'Failed') || ' (private chat: details are not recorded)' END
$$;

CREATE OR REPLACE FUNCTION keep_private_run_wordless() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT NEW.private THEN
        NEW.private := COALESCE(NEW.trigger_detail, '') ~ '(^|:)agent:assistant:chat:'
            OR (TG_OP = 'INSERT' AND NEW.parent_run_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM agent_runs p WHERE p.id = NEW.parent_run_id AND p.private));
    END IF;
    IF NEW.private THEN
        NEW.task_text := NULL;
        NEW.output_text := NULL;
        NEW.error_traceback := NULL;
        NEW.outcome_notes := NULL;
        NEW.verification := NULL;
        IF TG_OP = 'INSERT' OR NEW.error_message IS DISTINCT FROM OLD.error_message THEN
            NEW.error_message := private_error(NEW.error_message);
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS private_run_wordless ON agent_runs;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_runs
    FOR EACH ROW EXECUTE FUNCTION keep_private_run_wordless();

CREATE OR REPLACE FUNCTION keep_private_row_wordless() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = NEW.run_id AND r.private) THEN
        RETURN NEW;
    END IF;
    CASE TG_TABLE_NAME
        WHEN 'agent_run_steps' THEN
            NEW.tool_input := NULL;
            NEW.tool_output := NULL;
            NEW.error_message := private_error(NEW.error_message);
        WHEN 'agent_tool_events' THEN
            NEW.error_message := private_error(NEW.error_message);
        WHEN 'agent_guardrail_events' THEN
            NEW.reason := NULL;
        WHEN 'agent_run_evidence' THEN
            NEW.reference := '';
            NEW.detail := NULL;
        WHEN 'run_interventions' THEN
            NEW.detail := NULL;
        ELSE  -- agent_run_checkpoints: the conversation itself, so no row
            RETURN NULL;
    END CASE;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS private_run_wordless ON agent_run_steps;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_run_steps
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
DROP TRIGGER IF EXISTS private_run_wordless ON agent_tool_events;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_tool_events
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
DROP TRIGGER IF EXISTS private_run_wordless ON agent_guardrail_events;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_guardrail_events
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
DROP TRIGGER IF EXISTS private_run_wordless ON agent_run_evidence;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_run_evidence
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
DROP TRIGGER IF EXISTS private_run_wordless ON run_interventions;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON run_interventions
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
DROP TRIGGER IF EXISTS private_run_wordless ON agent_run_checkpoints;
CREATE TRIGGER private_run_wordless BEFORE INSERT OR UPDATE ON agent_run_checkpoints
    FOR EACH ROW EXECUTE FUNCTION keep_private_row_wordless();
