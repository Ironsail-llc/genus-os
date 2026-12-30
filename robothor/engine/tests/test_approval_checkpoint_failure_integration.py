"""A rejected wait checkpoint cannot publish an unresumable question."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from robothor.db.connection import get_connection
from robothor.engine.approvals import get_approval
from robothor.engine.models import RunStatus
from robothor.engine.tests.test_workflow_approval_steps import (
    TENANT,
    _cleanup,
    _engine,
    _wf,
)

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_failed_wait_transaction_leaves_no_pending_question() -> None:
    data = _wf()
    engine = _engine(data)
    run_id = str(uuid.uuid4())
    constraint = "qa_refuse_approval_checkpoint"
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"ALTER TABLE workflow_runs ADD CONSTRAINT {constraint} "
            f"CHECK (id <> '{run_id}'::uuid OR status <> 'awaiting_approval')"
        )
        conn.commit()
    try:
        with patch.object(engine, "_notify_approval_request") as notify:
            run = await engine.execute(data["id"], trigger_type="cron", run_id=run_id)
        assert run.status == RunStatus.FAILED
        assert "send" not in run.context["steps"]
        assert get_approval(run_id, "gate", tenant_id=TENANT) is None
        notify.assert_not_called()
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status FROM workflow_runs WHERE id = %s", (run_id,))
            assert cur.fetchone()[0] == RunStatus.FAILED.value
            cur.execute(
                "SELECT count(*) FROM workflow_run_steps "
                "WHERE run_id = %s AND step_id = 'gate' AND status = 'waiting'",
                (run_id,),
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT status FROM workflow_run_steps "
                "WHERE run_id = %s AND step_id = 'gate' ORDER BY started_at",
                (run_id,),
            )
            assert [row[0] for row in cur.fetchall()] == ["failed"]
            cur.execute("SELECT steps_failed FROM workflow_runs WHERE id = %s", (run_id,))
            assert cur.fetchone()[0] == 1
    finally:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(f"ALTER TABLE workflow_runs DROP CONSTRAINT {constraint}")
            conn.commit()
        _cleanup(run_id)
