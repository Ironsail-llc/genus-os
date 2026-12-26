"""Strict evidence tables need host authority even on older single-tenant setups."""

from unittest.mock import Mock

import pytest


def test_evidence_binding_does_not_replace_an_existing_checkout(monkeypatch):
    from robothor.memory import rls_binding

    monkeypatch.setattr(rls_binding, "_rls_enabled", lambda: True)
    monkeypatch.setattr(rls_binding, "process_tenant", lambda: "other")
    cur = Mock()
    rls_binding.bind_memory_evidence_tenant(cur, "reader")
    cur.execute.assert_not_called()


def test_evidence_binding_requires_an_explicit_matching_host(monkeypatch):
    from robothor.memory import rls_binding

    monkeypatch.setattr(rls_binding, "_rls_enabled", lambda: False)
    monkeypatch.setattr(rls_binding, "process_tenant", lambda: "")
    cur = Mock()
    rls_binding.bind_memory_evidence_tenant(cur, "untrusted")
    cur.execute.assert_not_called()
    monkeypatch.setattr(rls_binding, "process_tenant", lambda: "owner")
    with pytest.raises(ValueError):
        rls_binding.bind_memory_evidence_tenant(cur, "untrusted")
    cur.execute.assert_not_called()
    rls_binding.bind_memory_evidence_tenant(cur, "owner")
    cur.execute.assert_called_once_with("SELECT set_config('app.tenant_id', %s, true)", ("owner",))
