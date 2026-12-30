"""Ordinary approval ordering across durable checkpoints."""

from __future__ import annotations

import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from robothor.engine import approvals
from robothor.engine.approvals import ApprovalDecision, decide_approval, get_approval
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize("postcommit", ["decided", "unreadable"])
async def test_new_wait_notifies_only_if_postcommit_question_is_still_pending(postcommit):
    data = _wf()
    engine = _engine(data)
    real_persist = engine._persist_step
    real_get = approvals.get_approval
    committed = False

    def persist_then_change(*args, **kwargs):
        nonlocal committed
        req = real_persist(*args, **kwargs)
        if args[1].status == WorkflowStepStatus.WAITING:
            committed = True
            if postcommit == "decided":
                assert decide_approval(
                    args[0].id,
                    args[1].step_id,
                    ApprovalDecision.APPROVED,
                    decided_by="fictional-operator",
                    tenant_id=TENANT,
                )
        return req

    def current_question(*args, **kwargs):
        if committed and postcommit == "unreadable":
            raise RuntimeError("synthetic postcommit read outage")
        return real_get(*args, **kwargs)

    try:
        with (
            patch.object(engine, "_persist_step", side_effect=persist_then_change),
            patch.object(approvals, "get_approval", side_effect=current_question),
            patch.object(engine, "_notify_approval_request") as notify,
        ):
            run = await engine.execute(data["id"], trigger_type="cron")
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert committed
        notify.assert_not_called()
        req = real_get(run.id, "gate", tenant_id=TENANT)
        assert req is not None
        assert req.status == ("approved" if postcommit == "decided" else "pending")
    finally:
        if "run" in locals():
            _cleanup(run.id)


@pytest.mark.asyncio
async def test_two_gates_commit_distinct_resume_points_without_reasking():
    data = _wf()
    data["steps"].insert(2, {"id": "second_gate", "type": "approval", "prompt": "Archive?"})
    with patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request") as notify:
        first = await _engine(data).execute(data["id"], trigger_type="cron")
        try:
            assert first.status == RunStatus.AWAITING_APPROVAL
            assert get_approval(first.id, "gate", tenant_id=TENANT).status == "pending"
            assert get_approval(first.id, "second_gate", tenant_id=TENANT) is None
            assert notify.call_count == 1

            assert decide_approval(
                first.id,
                "gate",
                ApprovalDecision.APPROVED,
                decided_by="operator",
                tenant_id=TENANT,
            )
            second = await _engine(data).resume_run(first.id)
            assert second.status == RunStatus.AWAITING_APPROVAL
            assert second.context["_resume_step"] == "second_gate"
            assert get_approval(first.id, "second_gate", tenant_id=TENANT).status == "pending"
            assert notify.call_count == 2
            assert (await _engine(data).resume_run(first.id)).status == RunStatus.AWAITING_APPROVAL
            assert notify.call_count == 2

            assert decide_approval(
                first.id,
                "second_gate",
                ApprovalDecision.APPROVED,
                decided_by="operator",
                tenant_id=TENANT,
            )
            done = await _engine(data).resume_run(first.id)
            assert done.status == RunStatus.COMPLETED
            assert done.context["steps"]["send"]["status"] == "completed"
            assert await _engine(data).resume_run(first.id) is None

            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT step_id, status, count(*) FROM workflow_run_steps "
                    "WHERE run_id = %s GROUP BY step_id, status",
                    (first.id,),
                )
                step_counts = {(sid, status): count for sid, status, count in cur.fetchall()}
                cur.execute(
                    "SELECT count(*) FROM workflow_approvals WHERE run_id = %s", (first.id,)
                )
                question_count = cur.fetchone()[0]
            assert step_counts[("prepare", "completed")] == 1
            assert step_counts[("send", "completed")] == 1
            assert step_counts[("gate", "waiting")] == 1
            assert step_counts[("gate", "completed")] == 1
            # Explicitly re-entering an undecided gate writes a second
            # diagnostic waiting row, as on the unpatched base. It does not
            # create another question or run the following step.
            assert step_counts[("second_gate", "waiting")] == 2
            assert step_counts[("second_gate", "completed")] == 1
            assert question_count == 2
        finally:
            _cleanup(first.id)


@pytest.mark.asyncio
async def test_pending_gate_uses_its_declared_expiry():
    data = _wf(approval_timeout_hours=1)
    started = datetime.now(UTC)
    with patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request"):
        run = await _engine(data).execute(data["id"], trigger_type="cron")
    try:
        req = get_approval(run.id, "gate", tenant_id=TENANT)
        assert req is not None
        assert started + timedelta(minutes=59) <= req.expires_at
        assert req.expires_at <= datetime.now(UTC) + timedelta(minutes=61)
    finally:
        _cleanup(run.id)


def test_a_question_cannot_be_seen_or_decided_before_its_checkpoint_commits():
    data = _wf()
    inserted = threading.Event()
    allow_commit = threading.Event()
    original = approvals.request_approval_in_transaction

    def pause_after_insert(cur, **kwargs):
        req = original(cur, **kwargs)
        inserted.set()
        if not allow_commit.wait(timeout=10):
            raise TimeoutError("test release of approval transaction")
        return req

    def run_in_new_loop():
        return asyncio.run(_engine(data).execute(data["id"], trigger_type="cron"))

    with (
        patch.object(approvals, "request_approval_in_transaction", pause_after_insert),
        patch("robothor.engine.workflow.WorkflowEngine._notify_approval_request"),
        ThreadPoolExecutor(max_workers=1) as workers,
    ):
        future = workers.submit(run_in_new_loop)
        try:
            assert inserted.wait(timeout=10)
            # The run id is visible from the durable run-start row. The
            # uncommitted question must not be offered to a decision reader.
            from robothor.db.connection import get_connection

            with get_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT id FROM workflow_runs WHERE workflow_id = %s", (data["id"],))
                run_id = str(cur.fetchone()[0])
            assert get_approval(run_id, "gate", tenant_id=TENANT) is None
            assert not decide_approval(
                run_id,
                "gate",
                ApprovalDecision.APPROVED,
                decided_by="operator",
                tenant_id=TENANT,
            )
        finally:
            allow_commit.set()
        run = future.result(timeout=15)
    try:
        assert run.id == run_id
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert get_approval(run_id, "gate", tenant_id=TENANT).status == "pending"
        assert decide_approval(
            run_id,
            "gate",
            ApprovalDecision.APPROVED,
            decided_by="operator",
            tenant_id=TENANT,
        )
    finally:
        _cleanup(run.id)


def test_standalone_request_reads_a_decision_committed_just_after_publication():
    from robothor.db import connection

    run_id = str(uuid.uuid4())
    original = connection.get_connection

    @contextmanager
    def after_commit():
        with original() as conn:

            class CommittingConnection:
                def cursor(self):
                    return conn.cursor()

                def commit(self):
                    conn.commit()
                    with patch.object(connection, "get_connection", original):
                        assert decide_approval(
                            run_id,
                            "gate",
                            ApprovalDecision.APPROVED,
                            decided_by="operator",
                            tenant_id=TENANT,
                        )

            yield CommittingConnection()

    try:
        with patch.object(connection, "get_connection", after_commit):
            req = approvals.request_approval(
                run_id=run_id,
                workflow_id="ordinary-workflow",
                step_id="gate",
                prompt="Proceed?",
                tenant_id=TENANT,
            )
        assert req.newly_created
        assert req.status == ApprovalDecision.APPROVED
    finally:
        with original() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM workflow_approvals WHERE run_id = %s", (run_id,))
            conn.commit()
