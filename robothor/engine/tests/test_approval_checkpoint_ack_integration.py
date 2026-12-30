"""A committed wait survives a lost database commit acknowledgement."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import pytest

from robothor.db import connection
from robothor.engine.approvals import get_approval
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf

pytestmark = pytest.mark.integration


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
            1 if commit_mode == "ack_lost" and not verification_unavailable else 0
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
