-- Set by the CRM layer, in its own committed statement, before a host-keyed
-- create (a task or note written under the id the effect journal reserved)
-- begins its write. That write holds a lock for its whole transaction and
-- checks the record is still open before it commits, so for such an attempt
-- a missing row with no lock held proves it can no longer land. An attempt
-- without the flag (a cross-tenant or adapter-routed call, or a row written
-- before this migration) is never settled by absence.
ALTER TABLE agent_runtime_effects ADD COLUMN IF NOT EXISTS keyed_write BOOLEAN NOT NULL DEFAULT false;
