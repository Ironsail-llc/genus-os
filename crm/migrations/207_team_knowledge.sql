-- Versioned, tenant-owned staff teaching. No personal chat transcript is copied.
CREATE TABLE IF NOT EXISTS team_knowledge_items (
    tenant_id TEXT NOT NULL REFERENCES crm_tenants(id),
    id UUID NOT NULL,
    version BIGINT NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
    title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 80),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 3000),
    staff_only BOOLEAN NOT NULL,
    removed BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by TEXT NOT NULL CHECK (char_length(updated_by) BETWEEN 1 AND 200),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source TEXT NOT NULL CHECK (source IN ('knowledge_page', 'chat')),
    search_tsv tsvector GENERATED ALWAYS AS
        (to_tsvector('english', title || ' ' || body)) STORED,
    embedding vector(1024),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS team_knowledge_versions (
    tenant_id TEXT NOT NULL,
    item_id UUID NOT NULL,
    version BIGINT NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
    title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 80),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 3000),
    staff_only BOOLEAN NOT NULL,
    removed BOOLEAN NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('knowledge_page', 'chat')),
    reason TEXT NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 200),
    PRIMARY KEY (tenant_id, item_id, version),
    FOREIGN KEY (tenant_id, item_id) REFERENCES team_knowledge_items(tenant_id, id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_team_knowledge_search
    ON team_knowledge_items USING GIN (search_tsv)
    WHERE NOT removed AND NOT staff_only;

CREATE INDEX IF NOT EXISTS idx_team_knowledge_embedding
    ON team_knowledge_items USING hnsw (embedding vector_cosine_ops)
    WHERE NOT removed AND NOT staff_only AND embedding IS NOT NULL;

ALTER TABLE team_knowledge_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE team_knowledge_items FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON team_knowledge_items;
CREATE POLICY tenant_isolation ON team_knowledge_items
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE team_knowledge_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE team_knowledge_versions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON team_knowledge_versions;
CREATE POLICY tenant_isolation ON team_knowledge_versions
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));
