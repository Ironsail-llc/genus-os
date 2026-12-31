"""A resumed workflow keeps the logical outcome recorded at the gate."""

from __future__ import annotations

import asyncio
from argparse import Namespace
from unittest.mock import patch

import pytest

from robothor.cli import workflow as cli_workflow
from robothor.db.connection import get_connection
from robothor.engine.approvals import ApprovalDecision, decide_approval
from robothor.engine.models import RunStatus
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf
from robothor.engine.workflow import WorkflowEngine

pytestmark = pytest.mark.integration


def _outcome(run_id):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT status, steps_completed, steps_failed, steps_skipped "
            "FROM workflow_runs WHERE id = %s",
            (run_id,),
        )
        return cur.fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier", ["retried", "skipped"])
@pytest.mark.parametrize("late_failure", [True, False])
async def test_approval_counts_finished_steps_separately_from_attempts(earlier, late_failure):
    data = _wf()
    data["steps"][0].update(retry_count=int(earlier == "retried"), on_failure="skip")
    data["steps"].insert(2, {"id": "review", "type": "approval", "prompt": "Publish?"})
    calls = []
    transform = WorkflowEngine._run_transform_step

    def attempt(self, step, run, result):
        calls.append(step.id)
        if len(calls) == 1 or (late_failure and step.id == "send"):
            raise RuntimeError("cannot transform")
        transform(self, step, run, result)

    completed = int(earlier == "retried")
    skipped = 1 - completed
    with (
        patch.object(WorkflowEngine, "_run_transform_step", attempt),
        patch("robothor.engine.workflow._retry_delay", return_value=0),
        patch.object(WorkflowEngine, "_notify_run_failure") as notices,
        patch.object(WorkflowEngine, "_notify_approval_request"),
    ):
        initial = await _engine(data).execute(data["id"], trigger_type="cron")
        try:
            assert _outcome(initial.id) == ("awaiting_approval", completed, 0, skipped)
            for step in ("gate", "review"):
                assert decide_approval(
                    initial.id,
                    step,
                    ApprovalDecision.APPROVED,
                    decided_by="operator",
                    tenant_id=TENANT,
                )
                resumed = await _engine(data).resume_run(initial.id)
                assert resumed is not None
                if step == "gate":
                    before_final = _outcome(initial.id)
            assert calls == ["prepare"] * (completed + 1) + ["send"]
            with get_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM workflow_run_steps "
                    "WHERE run_id = %s AND step_id='prepare' AND status='failed'",
                    (initial.id,),
                )
                assert cur.fetchone()[0] == 1  # The audit still includes the failed attempt.
            assert before_final == ("awaiting_approval", completed + 1, 0, skipped)
            expected = RunStatus.FAILED if late_failure else RunStatus.COMPLETED
            assert resumed.status == expected
            assert _outcome(initial.id) == (
                expected.value,
                completed + 3 - late_failure,
                int(late_failure),
                skipped,
            )
            assert notices.call_count == int(late_failure)
        finally:
            _cleanup(initial.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("next_gate", [False, True])
async def test_cli_reads_back_progress_if_the_watchdog_wins(capsys, next_gate):
    data = _wf()
    if next_gate:
        data["steps"].insert(2, {"id": "next_gate", "type": "approval", "prompt": "Archive?"})
    initial = _engine(data)
    cli = _engine(data)
    watchdog = _engine(data)
    with patch.object(WorkflowEngine, "_notify_approval_request"):
        run = await initial.execute(data["id"], trigger_type="cron")
        expected = "awaiting_approval" if next_gate else "completed"

        async def lost_race(run_id):
            assert (await watchdog.resume_run(run_id)).status.value == expected
            # The CLI arrived after another worker applied this decision.
            return

        try:
            with (
                patch("robothor.engine.config.EngineConfig.from_env", return_value=cli.config),
                patch("robothor.engine.runner.AgentRunner"),
                patch("robothor.engine.workflow.WorkflowEngine", return_value=cli),
                patch.object(cli, "load_workflows"),
                patch.object(cli, "resume_run", lost_race),
                patch.object(cli_workflow, "_operator_identity", return_value="operator"),
            ):
                result = await asyncio.to_thread(
                    cli_workflow._cmd_workflow_decide,
                    Namespace(run_id=run.id, step="gate", note=""),
                    "approve",
                )
            output = capsys.readouterr().out
            assert _outcome(run.id)[0] == expected
            assert result == 0 and f"Status: {expected}" in output
            assert "unconfirmed" not in output.lower()
        finally:
            _cleanup(run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("after_decision", [False, True])
async def test_only_a_retried_read_before_the_question_is_safe_to_resume(after_decision):
    from robothor.engine import approvals

    data = _wf(retry_count=1)
    original = approvals.get_approval
    read_failures = []

    def interrupted_read(*args, **kwargs):
        if not read_failures:
            read_failures.append(True)
            raise RuntimeError("approval read interrupted")
        return original(*args, **kwargs)

    with (
        patch.object(approvals, "get_approval", interrupted_read),
        patch("robothor.engine.workflow._retry_delay", return_value=0),
        patch.object(WorkflowEngine, "_notify_approval_request"),
        patch.object(WorkflowEngine, "_notify_run_failure") as notices,
    ):
        run = await _engine(data).execute(data["id"], trigger_type="cron")
        try:
            assert read_failures and _outcome(run.id) == ("awaiting_approval", 1, 0, 0)
            assert decide_approval(
                run.id, "gate", ApprovalDecision.APPROVED, decided_by="operator", tenant_id=TENANT
            )
            if after_decision:
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO workflow_run_steps (run_id,step_id,step_type,status,completed_at) "
                        "VALUES (%s,'gate','approval','failed',NOW())",
                        (run.id,),
                    )
                    conn.commit()
            swept = await _engine(data).drive_approvals()
            assert swept["resumed"] == int(not after_decision)
            assert await _engine(data).resume_run(run.id) is None
            assert notices.call_count == 0
            expected = ("awaiting_approval", 1, 0, 0) if after_decision else ("completed", 3, 0, 0)
            assert _outcome(run.id) == expected
            held = approvals.get_held_approval(run.id, "gate", tenant_id=TENANT)
            assert bool(held) == after_decision
        finally:
            _cleanup(run.id)


@pytest.mark.asyncio
async def test_cli_records_a_decision_when_the_definition_is_only_on_the_worker(capsys):
    data = _wf()
    with patch.object(WorkflowEngine, "_notify_approval_request"):
        first = await _engine(data).execute(data["id"], trigger_type="cron")
    cli = _engine(data)
    cli._workflows.clear()
    try:
        with (
            patch("robothor.engine.config.EngineConfig.from_env", return_value=cli.config),
            patch("robothor.engine.runner.AgentRunner"),
            patch("robothor.engine.workflow.WorkflowEngine", return_value=cli),
            patch.object(cli, "load_workflows"),
            patch.object(cli_workflow, "_operator_identity", return_value="operator"),
        ):
            result = await asyncio.to_thread(
                cli_workflow._cmd_workflow_decide,
                Namespace(run_id=first.id, step="gate", note=""),
                "approve",
            )
        output = capsys.readouterr().out.lower()
        assert result == 0
        assert "decision recorded" in output and "not loaded" in output
        assert "will pick it up" not in output
        assert _outcome(first.id)[0] == "awaiting_approval"
        assert (await _engine(data).resume_run(first.id)).status == RunStatus.COMPLETED
    finally:
        _cleanup(first.id)
