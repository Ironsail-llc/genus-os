"""Operator visibility for decisions held at a durable approval gate."""

from __future__ import annotations

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from robothor.cli import workflow as cli_workflow
from robothor.db.connection import get_connection
from robothor.engine import approvals
from robothor.engine.tests.test_workflow_approval_steps import TENANT, _cleanup, _engine, _wf

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_held_current_decisions_are_distinct_from_untouched_and_other_runs() -> None:
    data = _wf()
    runs = []
    try:
        for _ in range(4):
            engine = _engine(data)
            with patch.object(engine, "_notify_approval_request"):
                runs.append(await engine.execute(data["id"], trigger_type="cron"))
        held, untouched, wrong_step, missing_wait = runs
        for run in runs:
            assert approvals.decide_approval(
                run.id,
                "gate",
                approvals.ApprovalDecision.APPROVED,
                decided_by="operator",
                tenant_id=TENANT,
            )
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_run_steps (run_id, step_id, step_type, status) "
                "VALUES (%s, 'send', 'transform', 'running')",
                (held.id,),
            )
            cur.execute(
                "UPDATE workflow_runs SET context = context || "
                "jsonb_build_object('_resume_step', 'not-this-gate') WHERE id = %s",
                (wrong_step.id,),
            )
            cur.execute(
                "DELETE FROM workflow_run_steps WHERE run_id = %s AND step_id = 'gate'",
                (missing_wait.id,),
            )
            conn.commit()

        held_ids = {r.id for r in approvals.list_held_approvals(tenant_id=TENANT)}
        assert approvals.get_approval(held.id, "gate", tenant_id=TENANT).id in held_ids
        assert approvals.get_approval(missing_wait.id, "gate", tenant_id=TENANT).id in held_ids
        assert approvals.get_approval(untouched.id, "gate", tenant_id=TENANT).id not in held_ids
        assert approvals.get_approval(wrong_step.id, "gate", tenant_id=TENANT).id not in held_ids
        assert not any(
            r.run_id == held.id for r in approvals.list_held_approvals(tenant_id="other")
        )
        with patch.object(approvals, "_DRIVER_BATCH", 1):
            assert approvals.get_held_approval(held.id, "gate", tenant_id=TENANT).run_id == held.id
            assert approvals.get_held_approval(untouched.id, "gate", tenant_id=TENANT) is None
        assert not approvals.decide_approval(
            held.id,
            "gate",
            approvals.ApprovalDecision.REJECTED,
            decided_by="second operator",
            tenant_id=TENANT,
        )
    finally:
        for run in runs:
            _cleanup(run.id)


@pytest.mark.asyncio
async def test_pending_cli_names_held_ids_without_repeating_sensitive_question(capsys) -> None:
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
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO workflow_run_steps (run_id, step_id, step_type, status) "
                "VALUES (%s, 'send', 'transform', 'running')",
                (run.id,),
            )
            cur.execute(
                "UPDATE workflow_approvals SET prompt = 'private question', "
                "detail = 'private detail' WHERE run_id = %s",
                (run.id,),
            )
            conn.commit()
        req = approvals.get_approval(run.id, "gate", tenant_id=TENANT)
        with patch(
            "robothor.engine.config.EngineConfig.from_env",
            return_value=SimpleNamespace(tenant_id=TENANT),
        ):
            assert cli_workflow._cmd_workflow_pending() == 0
        output = capsys.readouterr().out
        assert req.id in output and run.id in output
        assert "held" in output.lower() and "reconcil" in output.lower()
        assert "private question" not in output and "private detail" not in output
        assert "approve " not in output
    finally:
        _cleanup(run.id)


def test_cli_does_not_promise_daemon_pickup_after_unconfirmed_resume(capsys) -> None:
    req = SimpleNamespace(run_id="run-1", step_id="gate", id="approval-1")
    config = SimpleNamespace(tenant_id=TENANT, workflow_dir="unused")
    engine = SimpleNamespace(load_workflows=lambda _: None, resume_run=lambda _: _none())
    with (
        patch("robothor.engine.config.EngineConfig.from_env", return_value=config),
        patch("robothor.engine.approvals.decide_approval", return_value=True),
        patch("robothor.engine.approvals.get_held_approval", return_value=req),
        patch("robothor.engine.runner.AgentRunner"),
        patch("robothor.engine.workflow.WorkflowEngine", return_value=engine),
    ):
        result = cli_workflow._cmd_workflow_decide(
            Namespace(run_id="run-1", step="gate", note=""), "approve"
        )
    output = capsys.readouterr().out.lower()
    assert result != 0
    assert "reconcil" in output and "approval-1" in output
    assert "daemon will pick it up" not in output


async def _none():
    return None


@pytest.mark.asyncio
async def test_chat_decision_and_schema_do_not_promise_a_pickup_time() -> None:
    from robothor.engine.tools.handlers.approvals import _handle_approve_workflow_step
    from robothor.engine.tools.schemas import _HUMAN_IN_THE_LOOP_SCHEMAS

    with patch("robothor.engine.approvals.decide_approval", return_value=True):
        result = await _handle_approve_workflow_step(
            {"run_id": "run-1", "step_id": "gate"},
            SimpleNamespace(tenant_id=TENANT, agent_id="test-agent"),
        )
    assert result["settled"] is True
    assert "within a minute" not in result["message"].lower()
    assert "within a minute" not in str(_HUMAN_IN_THE_LOOP_SCHEMAS["approve_workflow_step"]).lower()
