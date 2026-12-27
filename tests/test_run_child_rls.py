"""Run detail remains private to its parent run's tenant under the app role."""

from __future__ import annotations

import uuid

import psycopg2
import pytest

pytestmark = pytest.mark.integration
pytest_plugins = ["tests.rls_app_role"]

AGENT_CHILDREN = {
    "agent_run_steps": "step_number, step_type",
    "agent_run_checkpoints": "step_number",
    "agent_run_evidence": "kind",
    "agent_guardrail_events": "step_number, guardrail_name, action",
    "agent_tool_events": "tool_name, success",
}
VALUES = {
    "agent_run_steps": "1, 'tool_call'",
    "agent_run_checkpoints": "1",
    "agent_run_evidence": "'tool'",
    "agent_guardrail_events": "1, 'rbac', 'blocked'",
    "agent_tool_events": "'example_tool', true",
}


@pytest.fixture
def runs(db_conn):
    names = {key: f"test-tenant-{uuid.uuid4().hex[:10]}" for key in ("a", "b")}
    ids = {key: str(uuid.uuid4()) for key in ("a", "b")}
    workflows = {key: str(uuid.uuid4()) for key in ("a", "b")}
    with db_conn.cursor() as cur:
        for key in ("a", "b"):
            cur.execute(
                "INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)",
                (names[key], key),
            )
            cur.execute(
                "INSERT INTO agent_runs (id, tenant_id, agent_id, trigger_type) "
                "VALUES (%s, %s, 'example-agent', 'manual')",
                (ids[key], names[key]),
            )
            cur.execute(
                "INSERT INTO workflow_runs (id, tenant_id, workflow_id) "
                "VALUES (%s, %s, 'example-workflow')",
                (workflows[key], names[key]),
            )
            for table, columns in AGENT_CHILDREN.items():
                cur.execute(
                    f"INSERT INTO {table} (run_id, {columns}) VALUES (%s, {VALUES[table]})",
                    (ids[key],),
                )
            cur.execute(
                "INSERT INTO workflow_run_steps (run_id, step_id, step_type) "
                "VALUES (%s, 'example-step', 'noop')",
                (workflows[key],),
            )
    return names, ids, workflows


def test_app_role_reads_only_the_parent_runs_tenant(db_conn, runs):
    names, _, _ = runs
    with db_conn.cursor() as cur:
        cur.execute("SET ROLE robothor_app")
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["a"],))
        for table in (*AGENT_CHILDREN, "workflow_run_steps"):
            cur.execute(f"SELECT count(*) FROM {table}")
            assert cur.fetchone()[0] == 1, table
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["b"],))
        for table in (*AGENT_CHILDREN, "workflow_run_steps"):
            cur.execute(f"SELECT count(*) FROM {table}")
            assert cur.fetchone()[0] == 1, table
        cur.execute("RESET ROLE")


def test_every_run_child_forces_row_level_security(db_conn):
    with db_conn.cursor() as cur:
        for table in (*AGENT_CHILDREN, "workflow_run_steps"):
            cur.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                (table,),
            )
            assert cur.fetchone() == (True, True), table


def test_child_visibility_follows_a_parent_tenant_move(db_conn, runs):
    names, ids, workflows = runs
    with db_conn.cursor() as cur:
        cur.execute("UPDATE agent_runs SET tenant_id = %s WHERE id = %s", (names["b"], ids["a"]))
        cur.execute(
            "UPDATE workflow_runs SET tenant_id = %s WHERE id = %s", (names["b"], workflows["a"])
        )
        cur.execute("SET ROLE robothor_app")
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["a"],))
        for table in (*AGENT_CHILDREN, "workflow_run_steps"):
            cur.execute(f"SELECT count(*) FROM {table}")
            assert cur.fetchone()[0] == 0, table
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["b"],))
        for table in (*AGENT_CHILDREN, "workflow_run_steps"):
            cur.execute(f"SELECT count(*) FROM {table}")
            assert cur.fetchone()[0] == 2, table
        cur.execute("RESET ROLE")


@pytest.mark.parametrize("table", [*AGENT_CHILDREN, "workflow_run_steps"])
def test_app_role_cannot_insert_under_another_tenants_run(db_conn, runs, table):
    names, ids, workflows = runs
    columns = AGENT_CHILDREN.get(table, "step_id, step_type")
    values = VALUES.get(table, "'another-step', 'noop'")
    foreign_run = workflows["b"] if table == "workflow_run_steps" else ids["b"]
    with db_conn.cursor() as cur:
        cur.execute("SET ROLE robothor_app")
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["a"],))
        cur.execute("SAVEPOINT foreign_child")
        with pytest.raises(psycopg2.Error):
            cur.execute(
                f"INSERT INTO {table} (run_id, {columns}) VALUES (%s, {values})",
                (foreign_run,),
            )
        cur.execute("ROLLBACK TO SAVEPOINT foreign_child")
        cur.execute("RESET ROLE")


@pytest.mark.parametrize("table", [*AGENT_CHILDREN, "workflow_run_steps"])
def test_app_role_cannot_move_or_delete_another_tenants_child(db_conn, runs, table):
    names, ids, workflows = runs
    own_run = workflows["a"] if table == "workflow_run_steps" else ids["a"]
    foreign_run = workflows["b"] if table == "workflow_run_steps" else ids["b"]
    with db_conn.cursor() as cur:
        cur.execute("SET ROLE robothor_app")
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (names["a"],))
        cur.execute("SAVEPOINT foreign_child")
        with pytest.raises(psycopg2.Error):
            cur.execute(f"UPDATE {table} SET run_id = %s WHERE run_id = %s", (foreign_run, own_run))
        cur.execute("ROLLBACK TO SAVEPOINT foreign_child")
        cur.execute(f"DELETE FROM {table} WHERE run_id = %s", (foreign_run,))
        assert cur.rowcount == 0, table
        cur.execute("RESET ROLE")


def test_root_operator_verdict_reads_events_from_every_tenant(db_conn, runs, app_role):
    from robothor.flags.evidence import verdict

    with app_role():
        result = verdict("ROBOTHOR_RBAC_MODE", "enforce")
    assert result.count_7d == 2


def test_run_evidence_verdict_includes_both_tenants(db_conn, runs, app_role):
    from robothor.flags.evidence import verdict

    with db_conn.cursor() as cur:
        cur.execute("UPDATE agent_run_evidence SET verified = true WHERE kind = 'tool'")
    with app_role():
        assert verdict("ROBOTHOR_TOOL_VERIFY_MODE", "enforce").count_7d == 2


def test_tenant_scoped_flag_sources_do_not_gain_other_tenants_runs(db_conn, runs, app_role):
    from robothor.db.connection import tenant_scope
    from robothor.flags.evidence import verdict

    tenants, ids, _ = runs
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_runs SET agent_id = 'main', trigger_type = 'sub_agent', "
            "trigger_detail = 'spawned_by:example' WHERE id IN (%s,%s)",
            (ids["a"], ids["b"]),
        )
    with app_role(), tenant_scope(tenants["a"]):
        assert verdict("ROBOTHOR_RIP_1_ENABLED", "true").count_7d == 1


def test_root_guardrail_stats_reads_events_from_every_tenant(db_conn, runs, app_role):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "crm" / "bridge"))
    from routers.audit import _get_guardrail_stats

    with app_role():
        result = _get_guardrail_stats(24)
    assert result["total_events"] == 2


def test_root_guardrail_endpoint_reads_events_from_every_tenant(db_conn, runs, app_role):
    import sys
    from pathlib import Path
    from unittest.mock import patch

    from starlette.requests import Request

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "crm" / "bridge"))
    from routers.audit import get_guardrail_events

    request = Request({"type": "http", "method": "GET", "path": "/api/audit/guardrails"})
    with patch("routers.audit.require_root_audit_reader", return_value="operator:alice"):
        with app_role():
            result = get_guardrail_events(
                request, since=None, until=None, policy=None, action=None, limit=50
            )
    assert result["count"] == 2


@pytest.mark.parametrize(
    "table",
    [
        "agent_run_steps",
        "agent_tool_events",
        "agent_run_checkpoints",
        "agent_guardrail_events",
        "workflow_run_steps",
    ],
)
def test_retention_prunes_child_rows_in_every_tenant(db_conn, runs, app_role, table, monkeypatch):
    from robothor.db.connection import _apply_tenant_scope
    from tests.rls_app_role import AppRoleConn

    # This fixture keeps all seed data in one rollback transaction. Simulate
    # the end of SET LOCAL so a missing second-batch widening really fails.
    monkeypatch.setattr(AppRoleConn, "commit", lambda self: _apply_tenant_scope(self))

    from robothor.engine.retention import RETENTION_POLICY, _cleanup_table

    policy = RETENTION_POLICY[table]
    with db_conn.cursor() as cur:
        cur.execute(f"UPDATE {table} SET created_at = now() - interval '91 days'")
    with app_role():
        assert _cleanup_table(table, policy["days"], policy["timestamp_col"], batch_size=1) == 2


def test_retention_preserves_tenant_scope_for_unrelated_tables(db_conn, runs, app_role):
    from robothor.db.connection import tenant_scope
    from robothor.engine.retention import RETENTION_POLICY, _cleanup_table

    tenants, _, _ = runs
    with db_conn.cursor() as cur:
        for tenant in tenants.values():
            cur.execute(
                "INSERT INTO ingested_items (tenant_id, source_name, item_id, content_hash, "
                "ingested_at) VALUES (%s, 'example', %s, 'sample', now() - interval '91 days')",
                (tenant, tenant),
            )
    with tenant_scope(tenants["a"]), app_role():
        assert _cleanup_table("ingested_items", **RETENTION_POLICY["ingested_items"]) == 1
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT tenant_id FROM ingested_items WHERE item_id IN (%s, %s)",
            (tenants["a"], tenants["b"]),
        )
        assert cur.fetchall() == [(tenants["b"],)]


def test_cross_tenant_readback_writes_evidence_under_source_run(db_conn, runs, app_role):
    import asyncio

    from robothor.db.connection import tenant_scope
    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.tools.verification import (
        VerificationOutcome,
        _record,
        source_evidence_scope,
    )

    names, ids, _ = runs
    ctx = ToolContext(agent_id="example-agent", run_id=ids["a"], tenant_id=names["b"])
    with source_evidence_scope(names["a"]), tenant_scope(names["b"]):
        asyncio.run(
            _record(
                ctx,
                "example_tool",
                VerificationOutcome(reference="example", verified=True, kind="test-evidence"),
            )
        )
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM agent_run_evidence WHERE run_id = %s AND kind = 'test-evidence'",
            (ids["a"],),
        )
        assert cur.fetchone()[0] == 1
