-- Migration 204: Narrow tenant_handoff_grants.data_classification to phi | non_phi.
--
-- Removes the legacy 'standard' classification so every cross-tenant A2A
-- handoff grant is explicitly either 'phi' (requiring 'baa' attestation when
-- touching a regulated tenant) or 'non_phi' (structured data pinned by a
-- closed Draft 2020-12 JSON Schema). Any pre-existing 'standard' rows are
-- deactivated and migrated to 'non_phi' so an operator must attach a closed
-- input_schema before re-enabling them.
--
-- Idempotent: every statement can run again.

UPDATE tenant_handoff_grants
   SET data_classification = 'non_phi',
       active = FALSE,
       updated_at = now()
 WHERE data_classification = 'standard';

DO $$
DECLARE
    con_name TEXT;
BEGIN
    FOR con_name IN
        SELECT c.conname
          FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
         WHERE t.relname = 'tenant_handoff_grants'
           AND c.contype = 'c'
           AND pg_get_constraintdef(c.oid) LIKE '%data_classification%'
    LOOP
        EXECUTE format('ALTER TABLE tenant_handoff_grants DROP CONSTRAINT %I', con_name);
    END LOOP;
END $$;

ALTER TABLE tenant_handoff_grants
    ADD CONSTRAINT tenant_handoff_grants_data_classification_check
    CHECK (data_classification IN ('phi', 'non_phi'));

-- Narrow RBAC for the platform-triage A2A receiver template (matches manifest tools_allowed).
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
SELECT '__default__', 'platform_triage', tool, 'allow'
FROM unnest(ARRAY[
    'jira_search',
    'jira_get_issue',
    'jira_create_issue',
    'jira_add_comment',
    'create_task',
    'update_task',
    'resolve_task'
]) AS tool
ON CONFLICT DO NOTHING;

INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
VALUES ('__default__', 'platform_triage', '*', 'deny')
ON CONFLICT DO NOTHING;

-- Rollback:
--   DELETE FROM role_permissions WHERE tenant_id = '__default__' AND role = 'platform_triage';
--   ALTER TABLE tenant_handoff_grants DROP CONSTRAINT IF EXISTS tenant_handoff_grants_data_classification_check;
--   ALTER TABLE tenant_handoff_grants ADD CONSTRAINT tenant_handoff_grants_data_classification_check
--       CHECK (data_classification IN ('phi', 'non_phi', 'standard'));
