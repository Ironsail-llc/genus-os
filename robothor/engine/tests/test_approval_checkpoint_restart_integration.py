"""An interrupted pickup must leave either a safe retry or an operator receipt."""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine import approvals, daemon, detectors
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def decided_gate():
    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        run = await engine.execute(data["id"], trigger_type="cron")
    try:
        assert approvals.decide_approval(
            run.id,
            "gate",
            approvals.ApprovalDecision.APPROVED,
            decided_by="operator",
            tenant_id=TENANT,
        )
        yield data, run.id
    finally:
        _cleanup(run.id)


def _status(run_id):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT status, context->>'_resume_step' FROM workflow_runs WHERE id=%s", (run_id,)
        )
        return cur.fetchone()


async def test_cancel_as_claim_commits_releases_an_undispatched_gate(decided_gate):
    data, run_id = decided_gate
    owner = _engine(data)
    original = owner._claim_decided_run
    committed = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def pause(*args):
        answer = original(*args)
        loop.call_soon_threadsafe(committed.set)
        release.wait(5)
        return answer

    with patch.object(owner, "_claim_decided_run", side_effect=pause):
        task = asyncio.create_task(owner.resume_run(run_id))
        try:
            await asyncio.wait_for(committed.wait(), 3)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
    assert _status(run_id) == ("awaiting_approval", "gate")
    assert (await _engine(data).drive_approvals())["resumed"] == 1
    assert _status(run_id) == ("completed", None)
    assert (await _engine(data).drive_approvals())["resumed"] == 0


@pytest.mark.parametrize("missing_receipts", [False, True])
async def test_cancel_after_dispatch_requires_reconciliation(decided_gate, missing_receipts):
    data, run_id = decided_gate
    owner = _engine(data)
    entered = asyncio.Event()
    actions = []
    invoke = owner._execute_single_step

    async def pause(step, *args, **kwargs):
        result = await invoke(step, *args, **kwargs)
        if step.id == "send":
            actions.append(step.id)
            entered.set()
            await asyncio.Event().wait()
        return result

    with patch.object(owner, "_execute_single_step", side_effect=pause):
        task = asyncio.create_task(owner.resume_run(run_id))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            # Simulate a missing dispatch ledger. An absent step is not proof
            # that an effect was never attempted.
            if missing_receipts:
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM workflow_run_steps WHERE run_id=%s AND "
                        "(step_id='send' OR (step_id='gate' AND status <> 'waiting'))",
                        (run_id,),
                    )
                    conn.commit()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    assert approvals.get_held_approval(run_id, "gate", tenant_id=TENANT) is not None
    assert _status(run_id) == ("awaiting_approval", "gate")
    assert (await _engine(data).drive_approvals())["resumed"] == 0
    assert await _engine(data).resume_run(run_id) is None
    assert actions == ["send"]


async def test_boot_release_fences_a_late_worker_and_leaves_other_tenants_alone(decided_gate):
    data, run_id = decided_gate
    owner = _engine(data)
    run, gate = owner._load_suspended_run(run_id)
    assert owner._claim_decided_run(run, gate) == "claimed"
    assert approvals.recover_undispatched(tenant_id="other") == 0
    assert approvals.recover_undispatched(tenant_id=TENANT) == 1
    assert approvals.recover_undispatched(tenant_id=TENANT) == 0
    fresh, gate = owner._load_suspended_run(run_id)
    assert owner._claim_decided_run(fresh, gate) == "claimed"
    assert not approvals.begin_continuation(run, gate)
    assert not approvals.release_continuation(run, gate)
    assert approvals.begin_continuation(fresh, gate)
    assert approvals.recover_undispatched(tenant_id=TENANT) == 0
    assert _status(run_id) == ("running", "gate")
    assert not approvals.begin_continuation(fresh, gate)


async def test_dead_dispatched_approval_remains_visible_after_cleanup(decided_gate):
    data, run_id = decided_gate
    engine = _engine(data)
    run, gate = engine._load_suspended_run(run_id)
    assert engine._claim_decided_run(run, gate) == "claimed"
    assert approvals.begin_continuation(run, gate)
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_runs SET started_at=now()-interval '4 hours', "
            "resume_claimed_at=now()-interval '3 hours' WHERE id=%s",
            (run_id,),
        )
        conn.commit()
    assert daemon._cleanup_stale_workflow_runs(TENANT) >= 1
    assert _status(run_id) == ("timeout", "gate")
    assert approvals.get_held_approval(run_id, gate, tenant_id=TENANT) is not None
    assert approvals.get_held_approval(run_id, gate, tenant_id="other") is None
    assert (await engine.drive_approvals())["resumed"] == 0


async def test_detector_measures_work_since_pickup_not_the_human_wait(decided_gate):
    data, run_id = decided_gate
    engine = _engine(data)
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_runs SET started_at=now()-interval '4 hours' WHERE id=%s", (run_id,)
        )
        conn.commit()
    assert engine._claim_decided_run(*engine._load_suspended_run(run_id)) == "claimed"

    def overdue():
        return {str(row["id"]): row["age_s"] for row in detectors.check_stuck_workflow_runs()}

    assert run_id not in overdue()
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_runs SET resume_claimed_at=now()-interval '2 hours' WHERE id=%s",
            (run_id,),
        )
        conn.commit()
    assert 7200 <= overdue()[run_id] < 7320


@pytest.mark.parametrize("dispatch_committed", [False, True])
async def test_interrupted_admission_cannot_strand_or_replay_a_decision(
    decided_gate, dispatch_committed
):
    data, run_id = decided_gate
    owner = _engine(data)
    original = approvals.begin_continuation

    def lost_ack(run, step_id):
        if dispatch_committed:
            assert original(run, step_id)
        raise ConnectionError("dispatch unavailable")

    with patch.object(approvals, "begin_continuation", side_effect=lost_ack):
        assert await owner.resume_run(run_id) is None
    assert _status(run_id) == ("awaiting_approval", "gate")
    assert bool(approvals.get_held_approval(run_id, "gate", tenant_id=TENANT)) == dispatch_committed
    assert (await owner.drive_approvals())["resumed"] == int(not dispatch_committed)


async def test_normal_completion_hook_receives_only_the_run_on_its_own_loop():
    import uuid

    data = _wf()
    data["steps"] = data["steps"][:1]
    engine = _engine(data)
    loop = asyncio.get_running_loop()
    calls = []
    persist = engine._persist_run_end

    def completed(run):
        calls.append((run.id, asyncio.get_running_loop()))
        return persist(run)

    run_id = str(uuid.uuid4())
    try:
        with patch.object(engine, "_persist_run_end", side_effect=completed):
            run = await engine.execute(data["id"], trigger_type="cron", run_id=run_id)
        assert calls == [(run_id, loop)]
        assert run.status.value == "completed"
        assert _status(run_id) == ("completed", None)
    finally:
        _cleanup(run_id)
