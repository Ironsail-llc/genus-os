import pytest

pytestmark = pytest.mark.integration

import uuid
from contextlib import contextmanager

from routers import workflows


def test_workflow_queries_valid(db_conn, monkeypatch):
    @contextmanager
    def _fake():
        yield db_conn

    monkeypatch.setattr(workflows, "get_connection", _fake)
    assert isinstance(workflows._list_workflows("test-tenant"), list)
    assert isinstance(workflows._workflow_runs("none", 5, "test-tenant"), list)


def test_workflow_run_detail_query_valid(db_conn, monkeypatch):
    @contextmanager
    def _fake():
        yield db_conn

    monkeypatch.setattr(workflows, "get_connection", _fake)
    assert (
        workflows._workflow_run("none", "00000000-0000-4000-8000-000000000000", "test-tenant")
        is None
    )


def test_a_run_that_never_got_a_place_is_listed_where_it_belongs(db_conn, monkeypatch):
    """One that failed at once, or still waits for a free place, has no start time."""

    @contextmanager
    def _fake():
        yield db_conn

    monkeypatch.setattr(workflows, "get_connection", _fake)
    tenant = "test-tenant-not-started"
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, "Test"))
        for minutes_ago in range(25, 0, -1):
            cur.execute(
                "INSERT INTO workflow_runs (tenant_id, workflow_id, trigger_type, status, "
                "started_at, created_at) VALUES (%s, 'order-flow', 'hook', 'completed', "
                "now() - %s * interval '1 minute', now() - %s * interval '1 minute')",
                (tenant, minutes_ago, minutes_ago),
            )
        cur.execute(
            "INSERT INTO workflow_runs (tenant_id, workflow_id, trigger_type, status) "
            "VALUES (%s, 'order-flow', 'manual', 'failed')",
            (tenant,),
        )
    listed = workflows._workflow_runs("order-flow", 20, tenant)
    assert [r["status"] for r in listed] == ["failed"] + ["completed"] * 19


def test_a_run_started_by_hand_names_the_person(db_conn, monkeypatch):
    """``trigger_detail`` holds the account; the list and the detail give its name."""

    @contextmanager
    def _fake():
        yield db_conn

    monkeypatch.setattr(workflows, "get_connection", _fake)
    tenant = "test-tenant-started-by"
    alice, gone = str(uuid.uuid4()), str(uuid.uuid4())
    started = {
        "by-alice": ("manual", f"user:{alice}"),
        "by-someone-gone": ("manual", f"user:{gone}"),
        "by-the-api": ("manual", "api"),
        "by-a-schedule": ("cron", f"user:{alice}"),
    }
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, "Test"))
        cur.execute(
            "INSERT INTO user_accounts (id, tenant_id, email, display_name, role) "
            "VALUES (%s, %s, %s, %s, 'owner')",
            (alice, tenant, f"{alice}@example.com", "Alice"),
        )
        ids = {}
        for name, (trigger_type, detail) in started.items():
            ids[name] = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO workflow_runs (id, tenant_id, workflow_id, trigger_type, "
                "trigger_detail, status, started_at) "
                "VALUES (%s, %s, 'order-flow', %s, %s, 'completed', now())",
                (ids[name], tenant, trigger_type, detail),
            )
    expected = {
        "by-alice": (alice, "Alice"),
        "by-someone-gone": (gone, None),
        "by-the-api": (None, None),
        "by-a-schedule": (None, None),
    }
    listed = {str(r["id"]): r for r in workflows._workflow_runs("order-flow", 10, tenant)}
    for name, who in expected.items():
        detail = workflows._workflow_run("order-flow", ids[name], tenant)
        for row in (listed[ids[name]], detail):
            assert (row["started_by"], row["started_by_name"]) == who, name


def test_detail_uses_the_saved_event_to_mask_step_text_without_serving_it(db_conn, monkeypatch):
    from psycopg2.extras import Json

    @contextmanager
    def _fake():
        yield db_conn

    monkeypatch.setattr(workflows, "get_connection", _fake)
    tenant, run = "test-run-display", str(uuid.uuid4())
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants (id, display_name) VALUES (%s, %s)", (tenant, "Test"))
        cur.execute(
            "INSERT INTO workflow_runs (id, tenant_id, workflow_id, trigger_type, status, context) "
            "VALUES (%s, %s, 'sample', 'hook', 'completed', %s)",
            (run, tenant, Json({"event": {"password": "fictional event text"}})),
        )
        cur.execute(
            "INSERT INTO workflow_run_steps (run_id, step_id, step_type, status, output_text) "
            "VALUES (%s, 'read', 'tool', 'completed', 'echo fictional event text')",
            (run,),
        )
    assert workflows._workflow_run("sample", run, "other") is None
    detail = workflows._workflow_run("sample", run, tenant)
    assert (
        "context" not in detail and "fictional event text" not in detail["steps"][0]["output_text"]
    )
    with db_conn.cursor() as cur:
        cur.execute("SELECT output_text FROM workflow_run_steps WHERE run_id=%s", (run,))
        assert cur.fetchone()[0] == "echo fictional event text"
