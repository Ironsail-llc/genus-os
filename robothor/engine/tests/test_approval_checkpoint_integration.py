"""A waiting approval step and its resume context commit together."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine.models import RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_approval_steps import _cleanup, _engine, _wf

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_waiting_step_survives_a_lost_final_run_write() -> None:
    data = _wf()
    engine = _engine(data)
    try:
        with (
            patch.object(engine, "_persist_run_end", return_value=None) as final_write,
            patch.object(engine, "_notify_approval_request"),
        ):
            run = await engine.execute(data["id"], trigger_type="cron")
        final_write.assert_not_called()
        assert run.status == RunStatus.AWAITING_APPROVAL
        assert "send" not in run.context["steps"]
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, context FROM workflow_runs WHERE id = %s", (run.id,))
            status, context = cur.fetchone()
            cur.execute(
                "SELECT status FROM workflow_run_steps WHERE run_id = %s AND step_id = 'gate'",
                (run.id,),
            )
            step_status = cur.fetchone()[0]
        assert status == RunStatus.AWAITING_APPROVAL.value
        assert step_status == WorkflowStepStatus.WAITING.value
        assert context["_resume_step"] == "gate"
        assert context["steps"]["prepare"]["output_text"] == "ready"
        assert _engine(data)._load_suspended_run(run.id) is not None
    finally:
        if "run" in locals():
            _cleanup(run.id)
