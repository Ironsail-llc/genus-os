"""The workflow resume store's SQL, on the disposable canonical migration database."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg2
import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
def dsn(monkeypatch):
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires the disposable canonical migration harness")
    return dsn


def _seed(
    dsn: str,
    tenant: str,
    run_id: str,
    owner: str,
    *,
    hours: float = 3,
    beat: float | None = None,
) -> None:
    started = datetime.now(UTC) - timedelta(hours=hours)
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (tenant, tenant),
        )
        cur.execute(
            "INSERT INTO workflow_runs(id,tenant_id,workflow_id,trigger_type,trigger_detail,"
            "status,context,started_at) VALUES (%s,%s,'example-flow','cron','cron:x',"
            "'running',%s,%s)",
            (
                run_id,
                tenant,
                json.dumps(
                    {
                        "steps": {"s1": {"status": "completed"}},
                        "_resume": {
                            "owner": owner,
                            "count": 0,
                            **({} if beat is None else {"beat": beat}),
                        },
                    }
                ),
                started,
            ),
        )
        cur.execute(
            "INSERT INTO workflow_run_steps(run_id,step_id,step_type,status,started_at) "
            "VALUES (%s,'s1','tool','completed',%s),(%s,'think','agent','running',%s)",
            (run_id, started, run_id, started),
        )


def test_claim_charges_the_run_and_closes_its_in_flight_steps(dsn):
    from robothor.engine.models import WorkflowRun
    from robothor.engine.workflow_resume import ResumeStore

    tenant, run_id, agent_run = "resume-" + uuid4().hex, str(uuid4()), str(uuid4())
    child, grandchild = str(uuid4()), str(uuid4())
    try:
        _seed(dsn, tenant, run_id, "gone-" + uuid4().hex)
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_runs(id,tenant_id,agent_id,trigger_type,trigger_detail,"
                "correlation_id,status) VALUES (%s,%s,'example-agent','workflow',"
                "'workflow:example-flow:think',%s,'running')",
                (agent_run, tenant, run_id),
            )
            # It had spawned a child, which had spawned one of its own.
            for run, parent in ((child, agent_run), (grandchild, child)):
                cur.execute(
                    "INSERT INTO agent_runs(id,tenant_id,agent_id,trigger_type,parent_run_id,"
                    "status) VALUES (%s,%s,'example-worker','sub_agent',%s,'running')",
                    (run, tenant, parent),
                )
            # The interrupted agent run was inside spawn_agents: an earlier
            # engine left that call's effect uncertain.
            cur.execute(
                "INSERT INTO agent_runtime_effects(id,tenant_id,principal_id,request_id,run_id,"
                "agent_id,tool_name,fingerprint,target,state) VALUES (%s,%s,%s,%s,%s,"
                "'example-agent','spawn_agents','fp','{}','uncertain')",
                (str(uuid4()), tenant, "service:workflow:example-flow", run_id, agent_run),
            )
        store, me = ResumeStore(tenant), "me-" + uuid4().hex
        assert [r for r, _ in store.interrupted()] == [run_id]

        claim = store.claim(run_id, me)
        assert claim.outcome == "claimed"
        assert claim.resumes == 1
        assert claim.in_flight == [("think", "agent")]
        assert isinstance(claim.run, WorkflowRun)
        assert claim.run.context["steps"]["s1"]["status"] == "completed"

        # Held by a live engine now: nobody else claims it.
        store.hold(me)
        other = ResumeStore(tenant)
        assert other.claim(run_id, "other-" + uuid4().hex).outcome == "live"

        assert store.supersede_agent_runs(claim.run, ["think"], "Cancelled: superseded") == 1
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT status, error_message FROM agent_runs WHERE id=%s", (agent_run,))
            assert cur.fetchone() == ("cancelled", "Cancelled: superseded")
            cur.execute(
                "SELECT status, error_message FROM agent_runs WHERE id = ANY(%s::uuid[])",
                ([child, grandchild],),
            )
            assert cur.fetchall() == [("cancelled", "Cancelled: superseded")] * 2
            cur.execute(
                "SELECT status FROM workflow_run_steps WHERE run_id=%s AND step_id='think'",
                (run_id,),
            )
            assert cur.fetchone() == ("failed",)
            cur.execute(
                "SELECT state FROM agent_runtime_effects WHERE run_id=%s AND tool_name='spawn_agents'",
                (agent_run,),
            )
            assert cur.fetchone() == ("not_applied",)
            cur.execute("SELECT context->'_resume' FROM workflow_runs WHERE id=%s", (run_id,))
            marker = cur.fetchone()[0]
            assert {k: marker[k] for k in ("owner", "count")} == {"owner": me, "count": 1}
            assert isinstance(marker["beat"], float)  # the claim starts its own lease
        store.release()
    finally:
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM agent_runtime_effects WHERE tenant_id=%s", (tenant,))
            cur.execute(
                "DELETE FROM agent_runs WHERE id = ANY(%s::uuid[])",
                ([agent_run, child, grandchild],),
            )
            cur.execute("DELETE FROM workflow_runs WHERE tenant_id=%s", (tenant,))
            cur.execute("DELETE FROM crm_tenants WHERE id=%s", (tenant,))


def test_the_reaper_skips_a_resumable_run_and_reaps_an_unmarked_one(dsn):
    from robothor.engine.daemon import _cleanup_stale_workflow_runs

    tenant, marked, unmarked = "resume-" + uuid4().hex, str(uuid4()), str(uuid4())
    try:
        _seed(dsn, tenant, marked, "gone")
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_runs(id,tenant_id,workflow_id,status,started_at) "
                "VALUES (%s,%s,'example-flow','running',NOW() - INTERVAL '3 hours')",
                (unmarked, tenant),
            )
        assert _cleanup_stale_workflow_runs(tenant) == 1
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT id::text, status FROM workflow_runs WHERE tenant_id=%s", (tenant,))
            assert dict(cur.fetchall()) == {marked: "running", unmarked: "timeout"}
    finally:
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM workflow_runs WHERE tenant_id=%s", (tenant,))
            cur.execute("DELETE FROM crm_tenants WHERE id=%s", (tenant,))


def _graceful_family(dsn: str, tenant: str, run_id: str) -> tuple[str, str]:
    """A workflow agent run and its spawned child, both left ``cancelled`` by a stop."""
    agent_run, child = str(uuid4()), str(uuid4())
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_runs(id,tenant_id,agent_id,trigger_type,trigger_detail,"
            "correlation_id,status,error_message) VALUES (%s,%s,'example-agent','workflow',"
            "'workflow:example-flow:think',%s,'cancelled','Cancelled: engine shutting down')",
            (agent_run, tenant, run_id),
        )
        cur.execute(
            "INSERT INTO agent_runs(id,tenant_id,agent_id,trigger_type,parent_run_id,status,"
            "error_message) VALUES (%s,%s,'example-worker','sub_agent',%s,'cancelled',"
            "'Cancelled: engine shutting down')",
            (child, tenant, agent_run),
        )
    return agent_run, child


def _drop(dsn: str, tenant: str) -> None:
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM agent_runs WHERE tenant_id=%s", (tenant,))
        cur.execute("DELETE FROM workflow_runs WHERE tenant_id=%s", (tenant,))
        cur.execute("DELETE FROM crm_tenants WHERE id=%s", (tenant,))


def test_a_child_a_graceful_stop_cancelled_is_superseded_too(dsn):
    from robothor.engine.workflow_resume import SUPERSEDED_PREFIX, ResumeStore

    tenant, run_id = "resume-" + uuid4().hex, str(uuid4())
    try:
        _seed(dsn, tenant, run_id, "gone-" + uuid4().hex)
        _, child = _graceful_family(dsn, tenant, run_id)
        store = ResumeStore(tenant)
        claim = store.claim(run_id, "me-" + uuid4().hex)
        reason = f"{SUPERSEDED_PREFIX}{run_id}; the step runs again"
        assert store.supersede_agent_runs(claim.run, ["think"], reason) == 1
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT status, error_message FROM agent_runs WHERE id=%s", (child,))
            assert cur.fetchone() == ("cancelled", reason)
        store.release()
    finally:
        _drop(dsn, tenant)


def test_the_agent_resume_scan_skips_a_workflow_agent_runs_children(dsn):
    # At start the agent resume scans before the workflow resume supersedes
    # anything: a child of a workflow's agent run must not be resumed on its own.
    from robothor.engine.daemon import _resume_scan

    tenant, run_id = "resume-" + uuid4().hex, str(uuid4())
    try:
        _seed(dsn, tenant, run_id, "gone-" + uuid4().hex)
        _, child = _graceful_family(dsn, tenant, run_id)
        assert child not in [c.run_id for c in _resume_scan(tenant)]
    finally:
        _drop(dsn, tenant)


# ── The owner's lease (``_resume.beat``, on the database clock) ──


def _db_now(dsn: str) -> float:
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT EXTRACT(EPOCH FROM now())::float8")
        return float(cur.fetchone()[0])


def _marker(dsn: str, run_id: str) -> dict:
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT context->'_resume' FROM workflow_runs WHERE id=%s", (run_id,))
        return dict(cur.fetchone()[0])


def _drop(dsn: str, tenant: str) -> None:
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM agent_runs WHERE tenant_id=%s", (tenant,))
        cur.execute(
            "DELETE FROM workflow_run_steps WHERE run_id IN "
            "(SELECT id FROM workflow_runs WHERE tenant_id=%s)",
            (tenant,),
        )
        cur.execute("DELETE FROM workflow_runs WHERE tenant_id=%s", (tenant,))
        cur.execute("DELETE FROM crm_tenants WHERE id=%s", (tenant,))


def test_a_free_lock_with_a_fresh_lease_is_not_claimed(dsn):
    from robothor.engine.workflow_resume import ResumeStore

    tenant, run_id = "resume-" + uuid4().hex, str(uuid4())
    try:
        _seed(dsn, tenant, run_id, "quiet-" + uuid4().hex, beat=_db_now(dsn) - 30)
        assert ResumeStore(tenant).claim(run_id, "me-" + uuid4().hex).outcome == "live"
        assert _marker(dsn, run_id)["count"] == 0  # untouched
    finally:
        _drop(dsn, tenant)


def test_a_free_lock_with_a_lapsed_lease_is_claimed_with_a_new_lease(dsn):
    from robothor.engine.workflow_resume import LEASE_STALE_SECONDS, ResumeStore

    tenant, run_id, me = "resume-" + uuid4().hex, str(uuid4()), "me-" + uuid4().hex
    lapsed = _db_now(dsn) - LEASE_STALE_SECONDS - 60
    try:
        _seed(dsn, tenant, run_id, "gone-" + uuid4().hex, beat=lapsed)
        assert ResumeStore(tenant).claim(run_id, me).outcome == "claimed"
        marker = _marker(dsn, run_id)
        assert (marker["owner"], marker["count"]) == (me, 1)
        assert marker["beat"] > lapsed + LEASE_STALE_SECONDS
    finally:
        _drop(dsn, tenant)


def test_a_run_with_no_lease_is_claimed_on_a_free_lock(dsn):
    from robothor.engine.workflow_resume import ResumeStore

    tenant, run_id = "resume-" + uuid4().hex, str(uuid4())
    try:
        _seed(dsn, tenant, run_id, "gone-" + uuid4().hex)
        assert ResumeStore(tenant).claim(run_id, "me-" + uuid4().hex).outcome == "claimed"
    finally:
        _drop(dsn, tenant)


def test_beat_renews_its_own_runs_and_names_the_ones_another_owner_holds(dsn):
    from robothor.engine.workflow_resume import ResumeStore

    tenant, me, other = "resume-" + uuid4().hex, "me-" + uuid4().hex, "other-" + uuid4().hex
    mine, theirs, missing = str(uuid4()), str(uuid4()), str(uuid4())
    try:
        _seed(dsn, tenant, mine, me)
        _seed(dsn, tenant, theirs, other, beat=1.0)
        before = _db_now(dsn)

        assert ResumeStore(tenant).beat(me, [mine, theirs, missing]) == [theirs]
        assert _marker(dsn, mine)["beat"] >= before
        assert _marker(dsn, theirs)["beat"] == 1.0  # another owner's lease is not renewed
        assert ResumeStore(tenant).beat(me, []) == []
    finally:
        _drop(dsn, tenant)


def test_expire_drops_only_this_owners_leases(dsn):
    from robothor.engine.workflow_resume import ResumeStore

    tenant, me, other = "resume-" + uuid4().hex, "me-" + uuid4().hex, "other-" + uuid4().hex
    mine, theirs = str(uuid4()), str(uuid4())
    try:
        now = _db_now(dsn)
        _seed(dsn, tenant, mine, me, beat=now)
        _seed(dsn, tenant, theirs, other, beat=now)

        ResumeStore(tenant).expire(me)
        assert "beat" not in _marker(dsn, mine)
        assert _marker(dsn, mine)["owner"] == me
        assert _marker(dsn, theirs)["beat"] == now
    finally:
        _drop(dsn, tenant)
