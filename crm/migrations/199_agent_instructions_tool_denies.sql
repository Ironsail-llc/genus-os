-- Migration 199: changing how an agent behaves is for an owner or admin.
--
-- read_agent_instructions, update_agent_instructions and
-- restore_agent_instructions work on an agent's standing instructions, the
-- text its operator wrote for it. The roles' default allow (migration 037)
-- would let an unattended run and every other person in a chat reach them. So:
--
--   * 'service' -- schedules, webhooks, workflows, anything nobody is asking
--     for -- is denied them. No unattended agent has a use for them, so unlike
--     run_workflow (157) there is no manifest to let decide.
--   * 'user' and 'member' -- people who are not an owner or admin -- are
--     denied them.
--   * 'owner' and 'admin' keep their catch-all allow.
--
-- The tools check who is asking by themselves as well
-- (robothor/engine/operator_access.py), so a rule that lets another role past
-- this one does not open them.
--
-- Most-specific pattern wins in check_tool_permission (exact beats '*'), so
-- these exact denies beat the roles' '*' allow.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
SELECT '__default__', role, tool, 'deny'
FROM unnest(ARRAY['service', 'user', 'member']) AS role,
     unnest(ARRAY['read_agent_instructions', 'update_agent_instructions',
                  'restore_agent_instructions']) AS tool
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;

-- Rollback:
--   DELETE FROM role_permissions
--    WHERE tenant_id = '__default__'
--      AND role IN ('service', 'user', 'member')
--      AND tool_pattern IN ('read_agent_instructions', 'update_agent_instructions',
--                           'restore_agent_instructions')
--      AND access = 'deny';
