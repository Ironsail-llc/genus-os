-- Migration 208: Review list workspaces (rooms.kind = 'review').
--
-- Extends shared threads ("rooms", migration 169) with a generic review-list
-- workspace: items needing human judgment, append-only human decisions, and
-- saved filter/sort views.
--
-- Follows 169's conventions: tenant-keyed, forced row-level security with the
-- platform's tenant_isolation shape, and single-column references to rooms(id)
-- so ``genus tenant move-workload`` can re-tenant rows in place.
--
-- Idempotent: every statement can run again.

DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    SELECT c.conname INTO constraint_name
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    WHERE t.relname = 'rooms'
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) LIKE '%kind%';
    IF constraint_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE rooms DROP CONSTRAINT %I', constraint_name);
    END IF;
    ALTER TABLE rooms
        ADD CONSTRAINT rooms_kind_check
        CHECK (kind IN ('report', 'agent', 'task', 'review'));
END $$;

CREATE TABLE IF NOT EXISTS room_review_items (
    tenant_id           TEXT NOT NULL,
    id                  UUID NOT NULL,
    room_id             UUID NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    external_key        TEXT NOT NULL,
    item_kind           TEXT NOT NULL,
    title               TEXT NOT NULL,
    subtitle            TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'new',
    needs_decision      BOOLEAN NOT NULL DEFAULT TRUE,
    priority_score      DOUBLE PRECISION,
    fields              JSONB NOT NULL DEFAULT '{}'::jsonb,
    suggested_fields    JSONB NOT NULL DEFAULT '{}'::jsonb,
    sections            JSONB NOT NULL DEFAULT '[]'::jsonb,
    crm_person_id       UUID,
    crm_company_id      UUID,
    operation_action_id UUID,
    rev                 INTEGER NOT NULL DEFAULT 1,
    decided_by          UUID,
    decided_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (id),
    UNIQUE (tenant_id, room_id, external_key)
);

CREATE INDEX IF NOT EXISTS idx_room_review_items_queue
    ON room_review_items (tenant_id, room_id, needs_decision, priority_score DESC NULLS LAST, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_room_review_items_status
    ON room_review_items (tenant_id, room_id, status);
CREATE INDEX IF NOT EXISTS idx_room_review_items_action
    ON room_review_items (tenant_id, operation_action_id)
    WHERE operation_action_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS room_review_decisions (
    tenant_id           TEXT NOT NULL,
    id                  UUID NOT NULL,
    room_id             UUID NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    item_id             UUID NOT NULL REFERENCES room_review_items (id) ON DELETE CASCADE,
    item_rev            INTEGER NOT NULL,
    action_id           TEXT NOT NULL,
    from_status         TEXT NOT NULL,
    to_status           TEXT NOT NULL,
    decided_by          UUID NOT NULL,
    reason              TEXT NOT NULL DEFAULT '',
    field_changes       JSONB NOT NULL DEFAULT '{}'::jsonb,
    operation_action_id UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (id)
);

CREATE INDEX IF NOT EXISTS idx_room_review_decisions_item
    ON room_review_decisions (tenant_id, item_id, created_at DESC);

CREATE TABLE IF NOT EXISTS room_review_views (
    tenant_id   TEXT NOT NULL,
    id          UUID NOT NULL,
    room_id     UUID NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    filters     JSONB NOT NULL DEFAULT '[]'::jsonb,
    sort        JSONB NOT NULL DEFAULT '[]'::jsonb,
    columns     JSONB NOT NULL DEFAULT '[]'::jsonb,
    shared      BOOLEAN NOT NULL DEFAULT FALSE,
    is_default  BOOLEAN NOT NULL DEFAULT FALSE,
    created_by  UUID NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (id)
);

CREATE INDEX IF NOT EXISTS idx_room_review_views_room
    ON room_review_views (tenant_id, room_id, shared, created_by);

CREATE TABLE IF NOT EXISTS room_review_suggested_views (
    tenant_id      TEXT NOT NULL,
    room_id        UUID NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    user_id        UUID NOT NULL,
    filters        JSONB NOT NULL DEFAULT '[]'::jsonb,
    sort           JSONB NOT NULL DEFAULT '[]'::jsonb,
    search         TEXT NOT NULL DEFAULT '',
    select_item_id UUID,
    label          TEXT NOT NULL DEFAULT '',
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, room_id, user_id)
);

ALTER TABLE room_review_suggested_views ENABLE ROW LEVEL SECURITY;
ALTER TABLE room_review_suggested_views FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON room_review_suggested_views;
CREATE POLICY tenant_isolation ON room_review_suggested_views
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE room_review_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE room_review_items FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON room_review_items;
CREATE POLICY tenant_isolation ON room_review_items
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE room_review_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE room_review_decisions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON room_review_decisions;
CREATE POLICY tenant_isolation ON room_review_decisions
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE room_review_views ENABLE ROW LEVEL SECURITY;
ALTER TABLE room_review_views FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON room_review_views;
CREATE POLICY tenant_isolation ON room_review_views
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

-- Viewer gets read-only review tools alongside room_list and room_read;
-- member/user already receive room_* from migration 169.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access) VALUES
    ('__default__', 'viewer', 'room_review_list_items', 'allow'),
    ('__default__', 'viewer', 'room_review_get_item', 'allow')
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;
