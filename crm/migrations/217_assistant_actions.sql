-- What the Assistant did, or asks to do, in a person's own apps
-- (robothor/assistant/actions.py). One row an action.
--
-- A change is stored here before the person is asked, and only the stored
-- arguments are ever sent. Its state moves one way, each step by one UPDATE that
-- names the state it leaves, which is what makes a change happen once:
--   waiting -> approved -> running -> done | failed | unknown
--   waiting -> skipped | cancelled
--
-- Read by that person alone: row security is per tenant, and actions.py names
-- the person in every statement. Deleting the chat blanks what was said and
-- keeps that it was done. user_id has no foreign key, as for the chats.
CREATE TABLE IF NOT EXISTS assistant_actions (
    tenant_id  TEXT NOT NULL REFERENCES crm_tenants(id),
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id    UUID NOT NULL,
    -- NULL once the chat is deleted.
    chat_id    UUID,
    -- What is shown and decided together: one tool's calls in one answer.
    set_id     UUID NOT NULL,
    seq        BIGINT GENERATED ALWAYS AS IDENTITY,
    -- The answer it is shown under. NULL while that is being written, 0 when it
    -- was never kept.
    message_id BIGINT,
    connector  TEXT NOT NULL,
    app        TEXT NOT NULL,
    -- The account it is for, as the app names it ('' when it does not), and since
    -- when the person was signed in to it. It is made in that account or not at all.
    account    TEXT NOT NULL DEFAULT '',
    connected_at TIMESTAMPTZ,
    tool       TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '',
    reads      BOOLEAN NOT NULL,
    -- JSON, not JSONB: kept to the character, as it was shown.
    arguments  JSON NOT NULL DEFAULT '{}',
    state      TEXT NOT NULL CHECK (state IN (
        'waiting', 'approved', 'running', 'done', 'failed', 'unknown', 'skipped', 'cancelled')),
    answer     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    touched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS idx_assistant_actions_set
    ON assistant_actions (tenant_id, user_id, set_id, seq);
CREATE INDEX IF NOT EXISTS idx_assistant_actions_chat
    ON assistant_actions (tenant_id, chat_id, message_id) WHERE chat_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_assistant_actions_recent
    ON assistant_actions (tenant_id, user_id, touched_at DESC);

ALTER TABLE assistant_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_actions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_actions;
CREATE POLICY tenant_isolation ON assistant_actions
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

-- Members run search_*, get_* and list_* tools only. This one acts as them, in
-- their own account, and asks them before a change. Nobody but the Assistant in
-- their private chat is offered it, and it refuses every other caller.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access) VALUES
    ('__default__', 'member', 'use_my_app', 'allow')
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;
