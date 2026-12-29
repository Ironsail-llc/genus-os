-- Run detail inherits tenant isolation from its parent run. A scoped app role
-- may read and write only children of a visible parent. Unbound maintenance
-- transactions retain appliance-wide access, as in the parent run policies.
-- Safe to reapply: policies are replaced and no data is rewritten.

DO $$
DECLARE
    child_table text;
    parent_table text;
BEGIN
    FOREACH child_table IN ARRAY ARRAY[
        'agent_run_steps',
        'agent_run_checkpoints',
        'agent_run_evidence',
        'agent_guardrail_events',
        'agent_tool_events',
        'workflow_run_steps'
    ] LOOP
        parent_table := CASE
            WHEN child_table = 'workflow_run_steps' THEN 'workflow_runs'
            ELSE 'agent_runs'
        END;

        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', child_table);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', child_table);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', child_table);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I '
            || 'USING (current_setting(''app.tenant_id'', true) IS NULL '
            || 'OR current_setting(''app.tenant_id'', true) = '''' '
            || 'OR EXISTS (SELECT 1 FROM %I parent WHERE parent.id = run_id)) '
            || 'WITH CHECK (current_setting(''app.tenant_id'', true) IS NULL '
            || 'OR current_setting(''app.tenant_id'', true) = '''' '
            || 'OR EXISTS (SELECT 1 FROM %I parent WHERE parent.id = run_id))',
            child_table, parent_table, parent_table
        );
    END LOOP;
END $$;
