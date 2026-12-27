"""Operator reports count shared guardrail evidence without widening run history."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class ScopedConnection:
    """An app-role connection whose RLS view returns to one tenant on rollback."""

    def __init__(self):
        self.scope = "tenant"
        self.queries: list[tuple[str, str]] = []
        self._one = None
        self._all = []
        self.autocommit = False
        self.connection = self

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        self.queries.append((sql, self.scope))
        if "to_regclass" in sql:
            self._one = (params[0],)
        elif "FROM agent_guardrail_events" in sql:
            if "GROUP BY guardrail_name" in sql:
                self._all = [("example", "observed", "observe", 2)] if self.scope == "all" else []
            elif "GROUP BY action" in sql:
                self._all = [("observed", 2)] if self.scope == "all" else []
            else:
                self._one = (
                    dt.datetime(2026, 1, 2, tzinfo=dt.UTC) if self.scope == "all" else None,
                )
        elif "FROM agent_run_evidence" in sql:
            self._one = (dt.datetime(2026, 1, 2, tzinfo=dt.UTC), 2 if self.scope == "all" else 0)
        elif "FROM agent_reviews" in sql:
            self._one = (dt.datetime(2026, 1, 2, tzinfo=dt.UTC), 1)
        elif "FROM agent_runs" in sql:
            if "GROUP BY status" in sql:
                self._all = [("failed", 1 if self.scope == "tenant" else 3)]
            else:
                self._one = (dt.datetime(2026, 1, 1, tzinfo=dt.UTC),)
        else:
            self._one = (None,)

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all

    def rollback(self):
        self.scope = "tenant"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _widen(conn):
    conn.scope = "all"


def test_soak_counts_all_guardrail_events_but_not_other_tenants_runs(monkeypatch, capsys):
    import robothor.db.connection as db

    watch = _script("guardrail_watch")
    conn = ScopedConnection()
    monkeypatch.setattr(db, "get_connection", lambda: conn)
    monkeypatch.setattr(db, "read_every_tenant_in_transaction", _widen)
    monkeypatch.setattr(watch, "check_db_slos", lambda slos=None: None)
    monkeypatch.setattr(watch, "check_stale_goals", lambda: None)
    monkeypatch.setattr(watch, "check_memory_scoping_is_not_vacuous", lambda: None)

    watch._run_db_dependent_checks()

    out = capsys.readouterr().out
    assert "observed" in out and "would BLOCK on enforce" in out
    assert "(no guardrail events" not in out
    assert "(1/1)" in out
    sources = [
        ("events" if "FROM agent_guardrail_events" in sql else "runs", scope)
        for sql, scope in conn.queries
        if "FROM agent_guardrail_events" in sql or "FROM agent_runs" in sql
    ]
    assert sources == [("events", "all"), ("runs", "tenant")]


def test_flag_evidence_rewidens_each_source_and_rescopes_run_probes(monkeypatch):
    import robothor.db.connection as db
    from robothor.flags.evidence import EVIDENCE_SOURCES

    audit = _script("flag_audit")
    conn = ScopedConnection()
    monkeypatch.setattr(db, "read_every_tenant_in_transaction", _widen)
    flags = ["ROBOTHOR_RBAC_MODE", "ROBOTHOR_TOOL_VERIFY_MODE", "ROBOTHOR_RBAC_MODE"]
    for flag in flags:
        result = audit._fetch_one_evidence(conn, flag, EVIDENCE_SOURCES[flag])
        assert result.rows_7d in ({"observed": 2}, {"rows": 2})
        assert result.last_probe is not None

    evidence_scopes = [
        scope
        for sql, scope in conn.queries
        if "FROM agent_guardrail_events" in sql or "FROM agent_run_evidence" in sql
    ]
    probe_scopes = [scope for sql, scope in conn.queries if "FROM agent_runs" in sql]
    assert evidence_scopes == ["all", "all", "all", "all", "all"]
    assert probe_scopes == ["tenant", "tenant", "tenant"]


def test_non_guardrail_evidence_keeps_existing_tenant_scope(monkeypatch):
    import robothor.db.connection as db
    from robothor.flags.evidence import EVIDENCE_SOURCES

    audit = _script("flag_audit")
    conn = ScopedConnection()
    widened = []
    monkeypatch.setattr(db, "read_every_tenant_in_transaction", lambda c: widened.append(True))
    audit._fetch_one_evidence(
        conn, "ROBOTHOR_JUDGE_ENABLED", EVIDENCE_SOURCES["ROBOTHOR_JUDGE_ENABLED"]
    )
    assert widened == []
    assert all(scope == "tenant" for _, scope in conn.queries)
