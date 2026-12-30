-- Migration 210: who owns a waiting decision, and what the Inbox remembers about it.
--
-- A decision is a row somewhere else: an operation_actions draft, an
-- agent_questions row, a workflow_approvals row, or a crm_tasks row that waits
-- on a person. These tables hold only what those rows do not: who should
-- decide, who stands in, by when, and whether an expired one was put away.
-- A decision with no row here uses the defaults in robothor/decisions/store.py,
-- so nothing needs a backfill. See docs/DECISIONS.md.
--
-- Idempotent: every statement can run again.

CREATE TABLE IF NOT EXISTS decision_owners (
    tenant_id      TEXT NOT NULL,
    kind           TEXT NOT NULL,
    item_id        TEXT NOT NULL,
    -- A person or a role, never both. Both NULL means the default owner.
    owner_user_id  UUID,
    owner_role     TEXT CHECK (owner_role IN ('owner', 'admin')),
    backup_user_id UUID,
    backup_role    TEXT CHECK (backup_role IN ('owner', 'admin')),
    due_at         TIMESTAMPTZ,
    assigned_by    TEXT,
    -- An expired decision put away by a person, or proposed again as another.
    dismissed_at   TIMESTAMPTZ,
    dismissed_by   TEXT,
    renewed_as     TEXT,
    rev            INTEGER NOT NULL DEFAULT 1,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, kind, item_id),
    CHECK (owner_user_id IS NULL OR owner_role IS NULL),
    CHECK (backup_user_id IS NULL OR backup_role IS NULL)
);

-- One row per notice a person was sent. The key names the notice (which
-- decision, which stage, which deadline, or which day's summary), so a sweep
-- that runs twice, or in two engines, sends it once.
CREATE TABLE IF NOT EXISTS decision_notices (
    tenant_id  TEXT NOT NULL,
    user_id    UUID NOT NULL,
    notice_key TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id, notice_key)
);

-- A person's own Inbox preferences. No row: no daily summary.
CREATE TABLE IF NOT EXISTS decision_settings (
    tenant_id     TEXT NOT NULL,
    user_id       UUID NOT NULL,
    daily_summary BOOLEAN NOT NULL DEFAULT FALSE,
    summary_hour  INTEGER NOT NULL DEFAULT 8 CHECK (summary_hour BETWEEN 0 AND 23),
    timezone      TEXT NOT NULL DEFAULT 'UTC',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, user_id)
);

-- What a proposer declares when it proposes: this draft may be decided together
-- with others of its group, and this draft is safe to propose again unchanged
-- after it expired. Both default to no.
ALTER TABLE operation_actions ADD COLUMN IF NOT EXISTS groupable BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE operation_actions ADD COLUMN IF NOT EXISTS renewable BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS idx_operation_actions_review
    ON operation_actions (tenant_id, expires_at) WHERE status = 'review';
-- Practice activity is listed from every action ever proposed; the condition is
-- the one robothor/operations/practice.py filters on.
CREATE INDEX IF NOT EXISTS idx_operation_actions_practice
    ON operation_actions (tenant_id, created_at) WHERE payload @> '{"mode": "observe"}'::jsonb;

ALTER TABLE decision_owners ENABLE ROW LEVEL SECURITY;
ALTER TABLE decision_owners FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON decision_owners;
CREATE POLICY tenant_isolation ON decision_owners
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE decision_notices ENABLE ROW LEVEL SECURITY;
ALTER TABLE decision_notices FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON decision_notices;
CREATE POLICY tenant_isolation ON decision_notices
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE decision_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE decision_settings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON decision_settings;
CREATE POLICY tenant_isolation ON decision_settings
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));
