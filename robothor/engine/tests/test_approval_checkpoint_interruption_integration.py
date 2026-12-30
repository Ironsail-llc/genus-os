"""A delayed notification must not undo a committed approval wait."""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine import approvals
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf
from robothor.engine.workflow import WorkflowEngine

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["shutdown", "timeout"])
@pytest.mark.parametrize("second_gate", [False, True])
async def test_interrupted_notice_preserves_the_committed_wait(interruption, second_gate):
    data = _wf()
    data["timeout_seconds"] = 1 if interruption == "timeout" else 30
    gate = "review" if second_gate else "gate"
    if second_gate:
        data["steps"].insert(2, {"id": gate, "type": "approval", "prompt": "Publish?"})
        with patch.object(WorkflowEngine, "_notify_approval_request"):
            initial = await _engine(data).execute(data["id"], trigger_type="cron")
        assert approvals.decide_approval(
            initial.id,
            "gate",
            approvals.ApprovalDecision.APPROVED,
            decided_by="operator",
            tenant_id=TENANT,
        )
    owner = _engine(data)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    finished = asyncio.Event()
    saved = []
    original = approvals.get_approval

    def stall_after_commit(run_id, step_id, **kwargs):
        req = original(run_id, step_id, **kwargs)
        if req and step_id == gate:
            saved.append(req)
            loop.call_soon_threadsafe(entered.set)
            release.wait(5)
            loop.call_soon_threadsafe(finished.set)
        return req

    with (
        patch.object(approvals, "get_approval", stall_after_commit),
        patch.object(owner, "_notify_approval_request"),
        patch.object(owner, "_notify_run_failure") as notices,
    ):
        action = (
            owner.resume_run(initial.id)
            if second_gate
            else owner.execute(data["id"], trigger_type="cron")
        )
        task = asyncio.create_task(action)
        try:
            await asyncio.wait_for(entered.wait(), timeout=3)
            if interruption == "shutdown":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                result = await asyncio.wait_for(task, timeout=3)
                assert result.status == RunStatus.AWAITING_APPROVAL
            (pending,) = saved
            assert pending.is_pending
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status, context->>'_resume_step', completed_at FROM workflow_runs "
                    "WHERE id=%s",
                    (pending.run_id,),
                )
                assert cur.fetchone() == ("awaiting_approval", gate, None)
            notices.assert_not_called()
        finally:
            release.set()
            if saved:
                await asyncio.wait_for(finished.wait(), timeout=2)
                _cleanup(saved[0].run_id)
            elif second_gate:
                _cleanup(initial.id)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_wait_and_inbox_use_a_worker_and_the_run_workspace():
    data = _wf()
    engine = _engine(data)
    on_loop = threading.get_ident()
    persisted = []
    notices = []
    original = engine._persist_step

    def persist(run, step, **kwargs):
        if step.status == WorkflowStepStatus.WAITING:
            persisted.append(threading.get_ident())
        return original(run, step, **kwargs)

    def notify(**kwargs):
        notices.append((threading.get_ident(), kwargs.get("tenant_id")))
        return "recorded"

    with (
        patch.object(engine, "_persist_step", side_effect=persist),
        patch("robothor.engine.alerts.alert", return_value=None),
        patch("robothor.engine.task_registry.get_task_registry") as registry,
        patch("robothor.crm.dal.send_notification", side_effect=notify),
    ):
        registry.return_value.spawn.side_effect = lambda coro, **kwargs: coro.close()
        run = await engine.execute(data["id"], trigger_type="cron")
        try:
            assert run.status == RunStatus.AWAITING_APPROVAL
            (db_thread,) = persisted
            ((inbox_thread, inbox_tenant),) = notices
            assert inbox_tenant == run.tenant_id
            assert db_thread != on_loop and inbox_thread != on_loop
        finally:
            _cleanup(run.id)


@pytest.mark.asyncio
async def test_shutdown_during_the_commit_acknowledgement_keeps_the_wait():
    data = _wf()
    engine = _engine(data)
    loop = asyncio.get_running_loop()
    original = engine._persist_step
    saved = []

    def interrupt(run, step, **kwargs):
        req = original(run, step, **kwargs)
        if req is not None:
            saved.append(run.id)
            loop.call_soon_threadsafe(task.cancel)
        return req

    with (
        patch.object(engine, "_persist_step", side_effect=interrupt),
        patch.object(engine, "_notify_approval_request") as notice,
    ):
        task = asyncio.create_task(engine.execute(data["id"], trigger_type="cron"))
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
            notice.assert_awaited_once()
            (run_id,) = saved
            assert _engine(data)._load_suspended_run(run_id) is not None
            assert approvals.get_approval(run_id, "gate", tenant_id=TENANT).is_pending
        finally:
            for run_id in saved:
                _cleanup(run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", [False, True])
async def test_a_notice_failure_cannot_finalize_a_committed_wait(second):
    data = _wf()
    step = "review" if second else "gate"
    if second:
        data["steps"].insert(2, {"id": step, "type": "approval", "prompt": "Release?"})
        with patch.object(WorkflowEngine, "_notify_approval_request"):
            first = await _engine(data).execute(data["id"], trigger_type="cron")
        assert approvals.decide_approval(
            first.id,
            "gate",
            approvals.ApprovalDecision.APPROVED,
            decided_by="operator",
            tenant_id=TENANT,
        )
    engine = _engine(data)
    with (
        patch.object(
            engine, "_notify_approval_request", side_effect=RuntimeError("inbox stopped")
        ) as notice,
        patch.object(engine, "_notify_run_failure") as failed,
    ):
        run = (
            await engine.resume_run(first.id)
            if second
            else await engine.execute(data["id"], trigger_type="cron")
        )
        try:
            notice.assert_awaited_once()
            assert approvals.get_approval(run.id, step, tenant_id=TENANT).is_pending
            saved = _engine(data)._load_suspended_run(run.id)
            assert saved is not None and saved[1] == step
            assert run.status == RunStatus.AWAITING_APPROVAL
            assert run.completed_at is None
            failed.assert_not_called()
        finally:
            _cleanup(run.id)
