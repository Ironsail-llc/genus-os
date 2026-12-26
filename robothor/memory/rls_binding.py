"""Bind new memory evidence tables for explicitly configured single-tenant apps."""

from __future__ import annotations

from typing import Any

from robothor.db.connection import _rls_enabled, process_tenant


def bind_memory_evidence_tenant(cur: Any, tenant_id: str) -> None:
    """Set a transaction-local tenant when legacy RLS checkout binding is off.

    The configured process tenant is host authority. A caller-supplied tenant
    never creates a bind and cannot broaden an RLS-enabled connection.
    Without explicit process authority, strict table policies fail closed.
    """
    if _rls_enabled():
        return
    configured = process_tenant()
    if not configured:
        return
    if configured != tenant_id:
        raise ValueError("memory evidence tenant differs from configured process tenant")
    cur.execute("SELECT set_config('app.tenant_id', %s, true)", (configured,))
