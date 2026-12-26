-- Durable, tenant-scoped provenance for conversational corrections and forgetting.
-- Payloads may contain user-provided reasons, so they stay in the memory data class.
CREATE TABLE IF NOT EXISTS memory_orchestrator_audit (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    target_id TEXT,
    replacement_id TEXT,
    action TEXT NOT NULL,
    payload JSONB NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_memory_orchestrator_audit_target
    ON memory_orchestrator_audit (tenant_id, target_id, recorded_at);

CREATE INDEX IF NOT EXISTS idx_memory_orchestrator_audit_replacement
    ON memory_orchestrator_audit (tenant_id, replacement_id, recorded_at);

ALTER TABLE memory_orchestrator_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_orchestrator_audit FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON memory_orchestrator_audit;
CREATE POLICY tenant_isolation ON memory_orchestrator_audit
    USING (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (current_setting('app.tenant_id', true) IS NULL OR current_setting('app.tenant_id', true) = ''
           OR tenant_id = current_setting('app.tenant_id', true));

-- Rollback: DROP TABLE memory_orchestrator_audit;
