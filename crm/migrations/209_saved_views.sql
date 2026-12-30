-- Views (robothor/views): what a person kept, and the draft the assistant is
-- showing them. A draft belongs to one person and is never shared; saving it
-- gives it a name and makes it private or shared with the company.
CREATE TABLE IF NOT EXISTS saved_views (
    tenant_id   TEXT NOT NULL REFERENCES crm_tenants(id),
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    -- A user_accounts id. No foreign key, as for rooms: the row outlives a
    -- removed account and an admin can still clean it up.
    owner_id    UUID NOT NULL,
    title       TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    spec        JSONB NOT NULL CHECK (jsonb_typeof(spec) = 'object'),
    visibility  TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'shared')),
    state       TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'saved')),
    rev         INTEGER NOT NULL DEFAULT 1 CHECK (rev >= 1),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT saved_views_draft_is_private CHECK (state = 'saved' OR visibility = 'private')
);

CREATE INDEX IF NOT EXISTS idx_saved_views_owner
    ON saved_views (tenant_id, owner_id, state, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_saved_views_shared
    ON saved_views (tenant_id, updated_at DESC) WHERE visibility = 'shared';

ALTER TABLE saved_views ENABLE ROW LEVEL SECURITY;
ALTER TABLE saved_views FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON saved_views;
CREATE POLICY tenant_isolation ON saved_views
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

-- The assistant's view tools draw on the caller's own screen and change no
-- record. A viewer gets them too, except keeping a view. Named one by one:
-- the pattern view_* would also open the older view_image, which reads files.
-- The user role already has every tool.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access) VALUES
    ('__default__', 'member', 'view_list', 'allow'),
    ('__default__', 'member', 'view_read', 'allow'),
    ('__default__', 'member', 'view_show', 'allow'),
    ('__default__', 'member', 'view_update', 'allow'),
    ('__default__', 'member', 'view_save', 'allow'),
    ('__default__', 'viewer', 'view_list', 'allow'),
    ('__default__', 'viewer', 'view_read', 'allow'),
    ('__default__', 'viewer', 'view_show', 'allow'),
    ('__default__', 'viewer', 'view_update', 'allow')
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;
