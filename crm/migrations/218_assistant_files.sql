-- The files of a person's private chats (robothor/assistant/files.py), bytes
-- included. They are here and not in the workspace's inbox because every agent
-- with a file tool can read the workspace. Here the tenant's row security
-- covers them, and the keys below delete the bytes with the chat or project,
-- in the same transaction.
--
-- user_id is a user_accounts id with no foreign key, as in migration 214.

-- What the chat key below points at: the owner is part of it.
CREATE UNIQUE INDEX IF NOT EXISTS uq_assistant_chats_owner
    ON assistant_chats (tenant_id, user_id, id);

CREATE TABLE IF NOT EXISTS assistant_files (
    tenant_id  TEXT NOT NULL REFERENCES crm_tenants(id),
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    user_id    UUID NOT NULL,
    -- A file is a chat's or a project's. One that is neither was added to a
    -- message that is not sent yet.
    chat_id    UUID,
    project_id UUID,
    name       TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    type       TEXT NOT NULL DEFAULT 'application/octet-stream',
    size       INTEGER NOT NULL CHECK (size > 0),
    sha256     TEXT NOT NULL,
    data       BYTEA NOT NULL,
    -- Whether its text can be read, how much there is, and how it starts.
    state      TEXT NOT NULL CHECK (state IN ('ready', 'failed')),
    detail     TEXT NOT NULL,
    preview    JSONB,
    -- Scanned pages a vision model has read, by page number.
    scans      JSONB NOT NULL DEFAULT '{}',
    -- For a file the Assistant made: the chat_messages row it was answering.
    answers    BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, id),
    CHECK (chat_id IS NULL OR project_id IS NULL),
    FOREIGN KEY (tenant_id, user_id, chat_id)
        REFERENCES assistant_chats (tenant_id, user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, user_id, project_id)
        REFERENCES assistant_projects (tenant_id, user_id, id) ON DELETE CASCADE
);
-- Office files, PDFs and pictures are compressed already.
ALTER TABLE assistant_files ALTER COLUMN data SET STORAGE EXTERNAL;

CREATE INDEX IF NOT EXISTS idx_assistant_files_chat
    ON assistant_files (tenant_id, user_id, chat_id) WHERE chat_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_assistant_files_project
    ON assistant_files (tenant_id, user_id, project_id) WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_assistant_files_unsent
    ON assistant_files (tenant_id, created_at) WHERE chat_id IS NULL AND project_id IS NULL;

ALTER TABLE assistant_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE assistant_files FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON assistant_files;
CREATE POLICY tenant_isolation ON assistant_files
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

-- An ordinary member runs get_* and list_* tools only (migration 088). The
-- Assistant's tool that creates a file writes into that person's own chat.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access) VALUES
    ('__default__', 'member', 'create_chat_document', 'allow')
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;
