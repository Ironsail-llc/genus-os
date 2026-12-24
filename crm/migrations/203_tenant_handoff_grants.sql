-- Migration 203: Cross-tenant A2A handoff grants.
--
-- Appliance-wide, root-governed policy table authorizing explicit agent-to-agent
-- delegation across tenant cells (parent_to_child, child_to_parent, sibling).
-- Spans two tenants (from_tenant_id, to_tenant_id) like crm_tenants, so it carries
-- no single tenant_id column; write authority is enforced by root-shell and
-- root-operator checks in robothor/a2a/grants.py and Bridge.
--
-- Idempotent: every statement can run again.

CREATE TABLE IF NOT EXISTS tenant_handoff_grants (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    from_tenant_id        TEXT NOT NULL REFERENCES crm_tenants(id) ON DELETE CASCADE,
    to_tenant_id          TEXT NOT NULL REFERENCES crm_tenants(id) ON DELETE CASCADE,
    direction             TEXT NOT NULL CHECK (direction IN ('parent_to_child', 'child_to_parent', 'sibling')),
    allowed_caller_agents TEXT[] NOT NULL DEFAULT '{}',
    allowed_target_agents TEXT[] NOT NULL DEFAULT '{}',
    allowed_skills        TEXT[] NOT NULL DEFAULT '{}',
    data_classification   TEXT NOT NULL DEFAULT 'non_phi'
                          CHECK (data_classification IN ('phi', 'non_phi', 'standard')),
    input_schema          JSONB,
    reply_schema          JSONB,
    allow_input_required  BOOLEAN NOT NULL DEFAULT FALSE,
    required_attestations TEXT[] NOT NULL DEFAULT '{}',
    allow_unattended      BOOLEAN NOT NULL DEFAULT FALSE,
    max_rpm               INTEGER NOT NULL DEFAULT 30 CHECK (max_rpm > 0),
    active                BOOLEAN NOT NULL DEFAULT TRUE,
    created_by            TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (from_tenant_id, to_tenant_id, direction),
    CHECK (from_tenant_id <> to_tenant_id)
);

CREATE INDEX IF NOT EXISTS idx_tenant_handoff_grants_from_active
    ON tenant_handoff_grants (from_tenant_id)
    WHERE active = TRUE;

CREATE INDEX IF NOT EXISTS idx_tenant_handoff_grants_to_active
    ON tenant_handoff_grants (to_tenant_id)
    WHERE active = TRUE;

-- Rollback:
--   DROP TABLE IF EXISTS tenant_handoff_grants;
