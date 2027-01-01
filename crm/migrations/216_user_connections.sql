-- A person's own sign-ins to other apps (robothor/connections).
--
-- connector_catalog: which apps an admin offers, and where they live. Kept here,
-- not in a file, because the engine and the bridge both read it and share
-- nothing else. The declaration holds no secret. An app that wants a client
-- secret has it in sealed_client_secret, bound to the tenant and the connector.
CREATE TABLE IF NOT EXISTS connector_catalog (
    tenant_id   TEXT NOT NULL REFERENCES crm_tenants(id),
    connector   TEXT NOT NULL CHECK (connector ~ '^[a-z][a-z0-9-]{0,39}$'),
    declaration JSONB NOT NULL CHECK (jsonb_typeof(declaration) = 'object'),
    sealed_client_secret BYTEA,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, connector)
);

-- One sign-in per person and app. sealed_tokens is bound to the tenant, the
-- person and the connector, so a row copied to anyone else does not open.
CREATE TABLE IF NOT EXISTS user_connections (
    tenant_id          TEXT NOT NULL REFERENCES crm_tenants(id),
    user_id            UUID NOT NULL REFERENCES user_accounts(id) ON DELETE CASCADE,
    connector          TEXT NOT NULL CHECK (connector ~ '^[a-z][a-z0-9-]{0,39}$'),
    account_label      TEXT NOT NULL DEFAULT '' CHECK (char_length(account_label) <= 200),
    scopes             TEXT[] NOT NULL DEFAULT '{}',
    sealed_tokens      BYTEA,
    -- When the access token ends. NULL: the other app did not say.
    expires_at         TIMESTAMPTZ,
    state              TEXT NOT NULL CHECK (state IN ('connected', 'needs_sign_in')),
    -- Set while one process renews the token; rev is that process's claim.
    refresh_started_at TIMESTAMPTZ,
    -- It starts from the clock, not 1: a row made after a disconnect must never
    -- reach a number that a renewal of the deleted one still holds.
    rev                BIGINT NOT NULL
        DEFAULT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint,
    connected_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id, connector),
    CONSTRAINT user_connections_tokens_match_state
        CHECK ((state = 'connected') = (sealed_tokens IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_user_connections_user ON user_connections (user_id);

-- A sign-in that was started and not finished. At most one per person and app.
CREATE TABLE IF NOT EXISTS connection_sign_ins (
    tenant_id  TEXT NOT NULL REFERENCES crm_tenants(id),
    user_id    UUID NOT NULL REFERENCES user_accounts(id) ON DELETE CASCADE,
    connector  TEXT NOT NULL CHECK (connector ~ '^[a-z][a-z0-9-]{0,39}$'),
    state_hash BYTEA NOT NULL UNIQUE,
    sealed     BYTEA NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, user_id, connector)
);
CREATE INDEX IF NOT EXISTS idx_connection_sign_ins_user ON connection_sign_ins (user_id);

ALTER TABLE connector_catalog ENABLE ROW LEVEL SECURITY;
ALTER TABLE connector_catalog FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON connector_catalog;
CREATE POLICY tenant_isolation ON connector_catalog
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE user_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_connections FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON user_connections;
CREATE POLICY tenant_isolation ON user_connections
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE connection_sign_ins ENABLE ROW LEVEL SECURITY;
ALTER TABLE connection_sign_ins FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON connection_sign_ins;
CREATE POLICY tenant_isolation ON connection_sign_ins
    USING (current_setting('app.tenant_id', true) IS NULL
           OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL
                OR current_setting('app.tenant_id', true) = ''
                OR tenant_id = current_setting('app.tenant_id', true));
