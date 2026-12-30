"""A committed wait survives a lost database commit acknowledgement."""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import pytest

from robothor.db import connection
from robothor.engine.approvals import ApprovalDecision, decide_approval, get_approval
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf
from robothor.engine.workflow import WorkflowEngine, _UncertainApprovalCheckpointError

pytestmark = pytest.mark.integration


def _fault(engine, commit_mode, verification_unavailable):
    real_persist = engine._persist_step
    real_get = connection.get_connection
    state = {"raised": False}

    class CommitProxy:
        def __init__(self, actual):
            self.actual = actual

        def __getattr__(self, name):
            return getattr(self.actual, name)

        def commit(self):
            if not state["raised"]:
                state["raised"] = True
                if commit_mode == "rolled_back":
                    self.actual.rollback()
                    raise RuntimeError("commit rolled back")
                self.actual.commit()
                raise RuntimeError("lost commit acknowledgement")
            self.actual.commit()

    @contextmanager
    def lost_ack_connection(*args, **kwargs):
        if verification_unavailable and kwargs.get("read_only") and state["raised"]:
            raise RuntimeError("verification read unavailable")
        with real_get(*args, **kwargs) as conn:
            yield CommitProxy(conn)

    def persist_with_lost_ack(*args, **kwargs):
        if args[1].status != WorkflowStepStatus.WAITING:
            return real_persist(*args, **kwargs)
        with patch.object(connection, "get_connection", lost_ack_connection):
            return real_persist(*args, **kwargs)

    return state, persist_with_lost_ack


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("commit_mode", "verification_unavailable", "reconciliation_unavailable"),
    [
        ("ack_lost", False, False),
        ("ack_lost", True, False),
        ("ack_lost", True, True),
        ("rolled_back", False, False),
        ("rolled_back", True, False),
    ],
)
async def test_committed_wait_survives_lost_commit_acknowledgement(
    commit_mode: str,
    verification_unavailable: bool,
    reconciliation_unavailable: bool,
) -> None:
    data = _wf()
    engine = _engine(data)
    state, persist_with_lost_ack = _fault(engine, commit_mode, verification_unavailable)
    real_get = connection.get_connection
    try:
        with (
            patch.object(engine, "_persist_step", side_effect=persist_with_lost_ack),
            patch.object(engine, "_notify_approval_request") as notify,
            (
                patch.object(
                    engine,
                    "_load_suspended_run",
                    side_effect=RuntimeError("synthetic ledger read outage"),
                )
                if reconciliation_unavailable
                else nullcontext()
            ),
        ):
            run = await engine.execute(data["id"], trigger_type="cron")
        assert state["raised"]
        assert run.status == (
            RunStatus.FAILED
            if commit_mode == "rolled_back" or reconciliation_unavailable
            else RunStatus.AWAITING_APPROVAL
        )
        if commit_mode == "ack_lost":
            assert run.completed_at is None
            assert run.approval_checkpoint_unverified is reconciliation_unavailable
        assert "send" not in run.context["steps"]
        assert notify.call_count == (
            1 if commit_mode == "ack_lost" and not reconciliation_unavailable else 0
        )
        with real_get() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, context FROM workflow_runs WHERE id = %s", (run.id,))
            status, context = cur.fetchone()
            cur.execute(
                "SELECT status FROM workflow_run_steps WHERE run_id = %s AND step_id = 'gate'",
                (run.id,),
            )
            step_status = cur.fetchone()[0]
        if commit_mode == "ack_lost":
            assert status == RunStatus.AWAITING_APPROVAL.value
            assert context["_resume_step"] == "gate"
            assert step_status == WorkflowStepStatus.WAITING.value
            assert get_approval(run.id, "gate", tenant_id=TENANT) is not None
            assert _engine(data)._load_suspended_run(run.id) is not None
        else:
            assert status == RunStatus.FAILED.value
            assert "_resume_step" not in context
            assert step_status == WorkflowStepStatus.FAILED.value
            assert get_approval(run.id, "gate", tenant_id=TENANT) is None
    finally:
        if "run" in locals():
            _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_gate", [False, True])
async def test_timeout_with_unreadable_wait_does_not_finish_the_run(second_gate):
    data = _wf()
    data["timeout_seconds"] = 1
    step = "review" if second_gate else "gate"
    if second_gate:
        data["steps"].insert(2, {"id": step, "type": "approval", "prompt": "Release?"})
        with patch.object(WorkflowEngine, "_notify_approval_request"):
            before = await _engine(data).execute(data["id"], trigger_type="cron")
        assert decide_approval(
            before.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )

    owner = _engine(data)
    original = owner._load_suspended_run
    state, persist = _fault(owner, "ack_lost", True)
    release = threading.Event()
    saved = []

    def delayed(run, result, **kwargs):
        try:
            return persist(run, result, **kwargs)
        except _UncertainApprovalCheckpointError:
            saved.append(run.id)
            release.wait(6)
            raise

    def unavailable(run_id):
        if state["raised"]:
            raise RuntimeError("read unavailable")
        return original(run_id)

    async def wait_for_deadline():
        while not task.cancelling() and not task.done():
            await asyncio.sleep(0.01)
        assert task.cancelling()

    with (
        patch.object(owner, "_persist_step", side_effect=delayed),
        patch.object(owner, "_load_suspended_run", side_effect=unavailable),
        patch.object(owner, "_notify_approval_request") as notify,
        patch.object(owner, "_notify_run_failure"),
    ):
        action = (
            owner.resume_run(before.id)
            if second_gate
            else owner.execute(data["id"], trigger_type="cron")
        )
        task = asyncio.create_task(action)
        try:
            await asyncio.wait_for(wait_for_deadline(), timeout=4)
            release.set()
            run = await task
            assert saved == [run.id]
            assert run.approval_checkpoint_unverified
            with connection.get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT status, context->>'_resume_step', completed_at FROM workflow_runs WHERE id=%s",
                    (run.id,),
                )
                assert cur.fetchone() == ("awaiting_approval", step, None)
            assert original(run.id)[1] == step
            assert get_approval(run.id, step, tenant_id=TENANT).is_pending
            assert run.completed_at is None and run.status != RunStatus.TIMEOUT
            notify.assert_not_called()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            if saved:
                _cleanup(saved[0])
            elif second_gate:
                _cleanup(before.id)


@pytest.mark.asyncio
async def test_late_failure_cannot_overwrite_another_workers_pickup():
    data = _wf()
    owner = _engine(data)
    successor = _engine(data)
    final = owner._persist_run_end
    state, persist = _fault(owner, "ack_lost", True)
    claimed = []

    def finish(run, **kwargs):
        assert decide_approval(
            run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
        )
        saved, step_id = successor._load_suspended_run(run.id)
        claimed.append(successor._claim_decided_run(saved, step_id))
        return final(run, **kwargs)

    with (
        patch.object(owner, "_persist_step", side_effect=persist),
        patch.object(owner, "_persist_run_end", side_effect=finish),
        patch.object(owner, "_notify_approval_request") as notify,
        patch.object(owner, "_notify_run_failure"),
    ):
        run = await owner.execute(data["id"], trigger_type="cron")
    try:
        assert claimed == ["claimed"] and state["raised"]
        with connection.get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, completed_at FROM workflow_runs WHERE id=%s", (run.id,))
            assert cur.fetchone() == ("running", None)
        notify.assert_not_called()
    finally:
        _cleanup(run.id)
