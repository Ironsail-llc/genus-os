"""Run detail remains private to its parent run's tenant under the app role."""

from __future__ import annotations

import uuid

import psycopg2
import pytest

pytestmark = pytest.mark.integration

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
