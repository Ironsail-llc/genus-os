"""A decided approval is picked up by one driver only."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine.approvals import ApprovalDecision, decide_approval
from robothor.engine.models import RunStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf
from robothor.engine.workflow import WorkflowEngine

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_two_drivers_pick_up_one_decided_run() -> None:
    data = _wf()
    first_engine = _engine(data)
    with patch.object(first_engine, "_notify_approval_request"):
        first = await first_engine.execute(data["id"], trigger_type="cron")
    assert first.status == RunStatus.AWAITING_APPROVAL
    assert decide_approval(
        first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
    )

    arrivals = 0
    barrier = asyncio.Event()
    continued: list[str] = []
    original_steps = WorkflowEngine._execute_steps
    original_transform = WorkflowEngine._run_transform_step

    async def meet_before_resumed_steps(self, run, wf, start_step_id=""):
        nonlocal arrivals
        if start_step_id:
            arrivals += 1
            if arrivals == 2:
                barrier.set()
            with suppress(TimeoutError):
                await asyncio.wait_for(barrier.wait(), timeout=0.2)
        return await original_steps(self, run, wf, start_step_id)

    def count_transform(self, step, run, result):
        if step.id == "send":
            continued.append(run.id)
        return original_transform(self, step, run, result)

    try:
        with (
            patch.object(WorkflowEngine, "_execute_steps", meet_before_resumed_steps),
            patch.object(WorkflowEngine, "_run_transform_step", count_transform),
        ):
            runs = await asyncio.gather(
                _engine(data).resume_run(first.id), _engine(data).resume_run(first.id)
            )
        assert len([run for run in runs if run is not None]) == 1
        assert continued == [first.id]
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (first.id,))
            assert cur.fetchone()[0] == RunStatus.COMPLETED.value
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_recent_pickup_is_not_reaped_by_original_start_time() -> None:
    from robothor.engine import daemon

    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    assert first.status == RunStatus.AWAITING_APPROVAL
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE workflow_runs SET started_at = %s WHERE id = %s",
            (datetime.now(UTC) - timedelta(hours=3), first.id),
        )
        conn.commit()
    assert decide_approval(
        first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
    )

    entered = asyncio.Event()
    release = asyncio.Event()
    original_steps = WorkflowEngine._execute_steps

    async def pause_after_pickup(self, run, wf, start_step_id=""):
        if start_step_id:
            entered.set()
            await release.wait()
        return await original_steps(self, run, wf, start_step_id)

    task = None
    try:
        with patch.object(WorkflowEngine, "_execute_steps", pause_after_pickup):
            task = asyncio.create_task(_engine(data).resume_run(first.id))
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert daemon._cleanup_stale_workflow_runs(TENANT) == 0
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (first.id,))
                assert cur.fetchone()[0] == RunStatus.RUNNING.value
            release.set()
            assert (await task).status == RunStatus.COMPLETED
    finally:
        release.set()
        if task is not None and not task.done():
            await task
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_dead_claim_is_reaped_and_original_elapsed_is_retained() -> None:
    from robothor.engine import daemon

    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    old = datetime.now(UTC) - timedelta(hours=4)
    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("UPDATE workflow_runs SET started_at=%s WHERE id=%s", (old, first.id))
            conn.commit()
        assert decide_approval(
            first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        state = _engine(data)._load_suspended_run(first.id)
        assert state is not None
        assert _engine(data)._claim_decided_run(*state) == "claimed"
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, started_at, resume_claimed_at FROM workflow_runs WHERE id=%s",
                (first.id,),
            )
            status, started, claim = cur.fetchone()
            assert status == RunStatus.RUNNING.value and started == old and claim > old
            cur.execute(
                "UPDATE workflow_runs SET resume_claimed_at=NOW()-INTERVAL '3 hours' WHERE id=%s",
                (first.id,),
            )
            conn.commit()
        assert daemon._cleanup_stale_workflow_runs(TENANT) == 1
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, started_at, duration_ms FROM workflow_runs WHERE id=%s", (first.id,)
            )
            status, started, elapsed = cur.fetchone()
            assert status == RunStatus.TIMEOUT.value and started == old
            assert elapsed >= 4 * 60 * 60 * 1000
        assert _engine(data)._load_suspended_run(first.id) is None
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_unloaded_definition_does_not_claim_decided_run() -> None:
    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    try:
        assert decide_approval(
            first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        empty = _engine(data)
        empty._workflows.clear()
        assert await empty.resume_run(first.id) is None
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, resume_claimed_at FROM workflow_runs WHERE id=%s", (first.id,)
            )
            assert cur.fetchone() == (RunStatus.AWAITING_APPROVAL.value, None)
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_each_decided_gate_refreshes_claim_without_changing_original_start() -> None:
    data = _wf()
    data["steps"].extend(
        [
            {"id": "gate2", "type": "approval", "prompt": "Continue?"},
            {"id": "finish", "type": "transform", "expression": "done"},
        ]
    )
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT started_at, resume_claimed_at FROM workflow_runs WHERE id=%s", (first.id,)
            )
            original, claim = cur.fetchone()
            assert original is not None and claim is None
        assert decide_approval(
            first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        with patch.object(WorkflowEngine, "_notify_approval_request"):
            middle = await _engine(data).resume_run(first.id)
        assert middle.status == RunStatus.AWAITING_APPROVAL
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT started_at, resume_claimed_at FROM workflow_runs WHERE id=%s", (first.id,)
            )
            still_original, prior_claim = cur.fetchone()
            assert still_original == original and prior_claim is not None
        assert decide_approval(
            first.id, "gate2", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        finished = await _engine(data).resume_run(first.id)
        assert finished.status == RunStatus.COMPLETED
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT started_at, resume_claimed_at, duration_ms FROM workflow_runs WHERE id=%s",
                (first.id,),
            )
            still_original, last_claim, elapsed = cur.fetchone()
            assert still_original == original and last_claim >= prior_claim and elapsed >= 0
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_committed_claim_without_continuation_is_held() -> None:
    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    try:
        assert decide_approval(
            first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        state = _engine(data)._load_suspended_run(first.id)
        assert state is not None
        assert _engine(data)._claim_decided_run(*state) == "claimed"
        assert _engine(data)._load_suspended_run(first.id) is None
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, resume_claimed_at FROM workflow_runs WHERE id=%s", (first.id,)
            )
            status, claimed = cur.fetchone()
            assert status == RunStatus.RUNNING.value and claimed is not None
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_claim_waits_until_background_lane_is_acquired() -> None:
    from robothor.engine import workflow

    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    assert first.status == RunStatus.AWAITING_APPROVAL
    assert decide_approval(
        first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
    )
    entered = asyncio.Event()
    release = asyncio.Event()
    original_slot = workflow.run_slot

    @asynccontextmanager
    async def occupied_slot(lane):
        async with original_slot(lane):
            entered.set()
            await release.wait()
            yield

    task = None
    try:
        with patch.object(workflow, "run_slot", occupied_slot):
            task = asyncio.create_task(_engine(data).resume_run(first.id))
            await asyncio.wait_for(entered.wait(), timeout=5)
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status, resume_claimed_at FROM workflow_runs WHERE id=%s",
                    (first.id,),
                )
                assert cur.fetchone() == (RunStatus.AWAITING_APPROVAL.value, None)
            release.set()
            assert (await task).status == RunStatus.COMPLETED
    finally:
        release.set()
        if task is not None and not task.done():
            await task
        _cleanup(first.id)


@pytest.mark.asyncio
async def test_undecided_question_is_not_claimed_or_reentered() -> None:
    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    assert first.status == RunStatus.AWAITING_APPROVAL
    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, resume_claimed_at, context FROM workflow_runs WHERE id=%s",
                (first.id,),
            )
            before = cur.fetchone()
        resumed = await _engine(data).resume_run(first.id)
        assert resumed is not None and resumed.status == RunStatus.AWAITING_APPROVAL
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, resume_claimed_at, context FROM workflow_runs WHERE id=%s",
                (first.id,),
            )
            assert cur.fetchone() == before
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_long_wait_preserves_terminal_state_and_wall_clock(interrupted):
    from robothor.engine import daemon

    data = _wf(approval_timeout_hours=24 * 40)
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        first = await engine.execute(data["id"], trigger_type="cron")
    started = datetime.now(UTC) - timedelta(days=30)
    try:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("UPDATE workflow_runs SET started_at=%s WHERE id=%s", (started, first.id))
            conn.commit()
        assert decide_approval(
            first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        if interrupted:
            state = engine._load_suspended_run(first.id)
            assert state is not None and engine._claim_decided_run(*state) == "claimed"
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE workflow_runs SET resume_claimed_at=NOW()-INTERVAL '3 hours' WHERE id=%s",
                    (first.id,),
                )
                conn.commit()
            assert daemon._cleanup_stale_workflow_runs(TENANT) >= 1
            expected = RunStatus.TIMEOUT
        else:
            finished = await engine.resume_run(first.id)
            assert finished is not None and finished.status == RunStatus.COMPLETED
            assert finished.duration_ms >= 30 * 86400000
            expected = RunStatus.COMPLETED
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, started_at, completed_at, duration_ms FROM workflow_runs WHERE id=%s",
                (first.id,),
            )
            status, origin, end, elapsed = cur.fetchone()
        assert status == expected.value
        assert origin == started and end - origin >= timedelta(days=30)
        # The timestamps still carry the exact duration beyond int4.
        assert elapsed is None
    finally:
        _cleanup(first.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["sweep", "direct"])
@pytest.mark.parametrize("progress", ["completed", "started", "decision_only", "missing_wait"])
async def test_interrupted_legacy_continuation_is_held_for_reconciliation(path, progress):
    """The former worker could leave a decided run waiting after dispatch."""
    from robothor.engine import approvals

    data = _wf()
    engine = _engine(data)
    with patch.object(engine, "_notify_approval_request"):
        old = await engine.execute(data["id"], trigger_type="cron")
    assert old.status == RunStatus.AWAITING_APPROVAL
    ready = None
    try:
        assert decide_approval(
            old.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        with get_connection() as conn, conn.cursor() as cur:
            if progress == "missing_wait":
                cur.execute(
                    "DELETE FROM workflow_run_steps WHERE run_id=%s AND step_id='gate'", (old.id,)
                )
            if progress in {"completed", "decision_only"}:
                cur.execute(
                    "INSERT INTO workflow_run_steps (run_id,step_id,step_type,status) "
                    "VALUES (%s, 'gate', 'approval', 'completed')",
                    (old.id,),
                )
            if progress in {"completed", "started"}:
                cur.execute(
                    "INSERT INTO workflow_run_steps (run_id,step_id,step_type,status) "
                    "VALUES (%s, 'send', 'transform', %s)",
                    (old.id, "completed" if progress == "completed" else "running"),
                )
            conn.commit()
        fresh = _engine(data)
        if path == "direct":
            assert await fresh.resume_run(old.id) is None
        else:
            with patch.object(fresh, "_notify_approval_request"):
                ready = await fresh.execute(data["id"], trigger_type="cron")
            assert decide_approval(
                ready.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            with patch.object(approvals, "_DRIVER_BATCH", 1):
                assert (await fresh.drive_approvals())["resumed"] == 1

        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, resume_claimed_at FROM workflow_runs WHERE id=%s", (old.id,)
            )
            assert cur.fetchone() == ("awaiting_approval", None)
            cur.execute(
                "SELECT count(*) FROM workflow_run_steps WHERE run_id=%s AND step_id='send'",
                (old.id,),
            )
            assert cur.fetchone()[0] == int(progress in {"completed", "started"})
            if ready is not None:
                cur.execute("SELECT status FROM workflow_runs WHERE id=%s", (ready.id,))
                assert cur.fetchone()[0] == "completed"
        assert any(r.run_id == old.id for r in approvals.list_decided_approvals(tenant_id=TENANT))
    finally:
        _cleanup(old.id)
        if ready is not None:
            _cleanup(ready.id)
