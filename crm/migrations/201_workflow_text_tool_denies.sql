-- Migration 201: reading and changing a workflow's text from a chat is for an
-- owner or admin.
--
-- read_workflow, edit_workflow and restore_workflow decide what the instance
-- runs, so they are denied to 'user' and 'member', and to 'service', which is
-- what an agent runs as when a schedule or an event started it. 'owner' and
-- 'admin' keep their catch-all allow.
--
-- The tools check who is asking by themselves as well
-- (robothor/engine/operator_access.py), so a rule that lets another role past
-- this one does not open them. As migrations 199 and 200.
--
-- Idempotent.
INSERT INTO role_permissions (tenant_id, role, tool_pattern, access)
SELECT '__default__', role, tool, 'deny'
FROM unnest(ARRAY['user', 'member', 'service']) AS role,
     unnest(ARRAY['read_workflow', 'edit_workflow', 'restore_workflow']) AS tool
ON CONFLICT (tenant_id, role, tool_pattern) DO NOTHING;

-- Rollback:
--   DELETE FROM role_permissions
--    WHERE tenant_id = '__default__'
--      AND role IN ('service', 'user', 'member')
--      AND tool_pattern IN ('read_workflow', 'edit_workflow', 'restore_workflow')
--      AND access = 'deny';
