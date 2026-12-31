"""A guarded finalizer preserves committed waits at a second gate."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from robothor.db import connection
from robothor.engine.approvals import ApprovalDecision, decide_approval, get_approval
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["committed_ack_lost", "rejected_transaction", "rolled_back_at_commit"]
)
async def test_second_gate_conditional_failure_update(outcome: str) -> None:
    data = _wf()
    data["steps"].insert(2, {"id": "second_gate", "type": "approval", "prompt": "Archive?"})
    first_engine = _engine(data)
    with patch.object(first_engine, "_notify_approval_request"):
        first = await first_engine.execute(data["id"], trigger_type="cron")
    assert first.status == RunStatus.AWAITING_APPROVAL
    assert decide_approval(
        first.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
    )
    engine = _engine(data)
    real_persist = engine._persist_step
    real_get = connection.get_connection
    lost = {"raised": False}
    constraint = "qa_refuse_second_gate_" + uuid.uuid4().hex[:8]

    class CommitProxy:
        def __init__(self, actual):
            self.actual = actual

        def __getattr__(self, name):
            return getattr(self.actual, name)

        def commit(self):
            if not lost["raised"]:
                lost["raised"] = True
                if outcome == "rolled_back_at_commit":
                    self.actual.rollback()
                    raise RuntimeError("commit rolled back")
                self.actual.commit()
                raise RuntimeError("lost commit acknowledgement")
            self.actual.commit()

    @contextmanager
    def lost_ack_connection(*args, **kwargs):
        if outcome == "committed_ack_lost" and kwargs.get("read_only") and lost["raised"]:
            raise RuntimeError("verification read unavailable")
        with real_get(*args, **kwargs) as conn:
            yield CommitProxy(conn)

    def persist(*args, **kwargs):
        if args[1].step_id != "second_gate" or args[1].status != WorkflowStepStatus.WAITING:
            return real_persist(*args, **kwargs)
        if outcome in {"committed_ack_lost", "rolled_back_at_commit"}:
            with patch.object(connection, "get_connection", lost_ack_connection):
                return real_persist(*args, **kwargs)
        return real_persist(*args, **kwargs)

    try:
        if outcome == "rejected_transaction":
            with real_get() as conn, conn.cursor() as cur:
                cur.execute(
                    f"ALTER TABLE workflow_runs ADD CONSTRAINT {constraint} "
                    f"CHECK (id <> '{first.id}'::uuid OR context->>'_resume_step' "
                    "IS DISTINCT FROM 'second_gate')"
                )
                conn.commit()
        with (
            patch.object(engine, "_persist_step", side_effect=persist),
            patch.object(engine, "_notify_approval_request"),
            patch.object(engine, "_notify_run_failure"),
        ):
            resumed = await engine.resume_run(first.id)
        assert resumed is not None
        with real_get() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, context FROM workflow_runs WHERE id = %s", (first.id,))
            status, context = cur.fetchone()
        if outcome == "committed_ack_lost":
            assert lost["raised"]
            assert status == RunStatus.AWAITING_APPROVAL.value
            assert context["_resume_step"] == "second_gate"
            assert get_approval(first.id, "second_gate", tenant_id=TENANT) is not None
        else:
            if outcome == "rolled_back_at_commit":
                assert lost["raised"]
            assert status == RunStatus.FAILED.value
            assert "_resume_step" not in context
            assert get_approval(first.id, "second_gate", tenant_id=TENANT) is None
    finally:
        if outcome == "rejected_transaction":
            with real_get() as conn, conn.cursor() as cur:
                cur.execute(f"ALTER TABLE workflow_runs DROP CONSTRAINT IF EXISTS {constraint}")
                conn.commit()
        _cleanup(first.id)
