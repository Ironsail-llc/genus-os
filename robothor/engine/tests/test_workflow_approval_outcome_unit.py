"""An unresolved approval checkpoint is neutral to the workflow breaker."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from robothor.engine import fleet_breakers
from robothor.engine.models import RunStatus, WorkflowRun


@pytest.mark.parametrize(
    ("status", "unverified"),
    [(RunStatus.AWAITING_APPROVAL, False), (RunStatus.FAILED, True)],
)
def test_waiting_or_unverified_checkpoint_does_not_record_a_terminal_outcome(
    status: RunStatus,
    unverified: bool,
) -> None:
    run = WorkflowRun(workflow_id="fictional-procedure", status=status)
    run.approval_checkpoint_unverified = unverified
    with (
        patch.object(fleet_breakers, "release_breaker_probe") as release,
        patch.object(fleet_breakers, "record_run_outcome") as record,
    ):
        fleet_breakers.record_workflow_outcome(run.workflow_id, run=run)
    release.assert_called_once()
    record.assert_not_called()


@pytest.mark.asyncio
async def test_a_slow_approval_neither_blocks_the_watchdog_nor_spawns_a_second_driver():
    import asyncio

    from robothor.engine import daemon
    from robothor.engine.task_registry import TaskRegistry
    from robothor.engine.tests.test_workflow_approval_steps import _engine, _wf

    engine = _engine(_wf())
    registered = TaskRegistry()
    began = asyncio.Event()
    stopped = asyncio.Event()

    async def continuing():
        try:
            began.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    with (
        patch("robothor.engine.task_registry.get_task_registry", return_value=registered),
        patch.object(engine, "drive_approvals", side_effect=continuing) as driver,
        patch.object(
            daemon, "_sweep_stale_questions", return_value={"prompts": 0, "questions": 0}
        ) as sweep,
    ):
        try:
            await asyncio.wait_for(daemon._drive_approvals_and_sweep(engine), timeout=1)
            await asyncio.wait_for(began.wait(), timeout=1)
            await asyncio.wait_for(daemon._drive_approvals_and_sweep(engine), timeout=1)
            assert registered.pending_count == 1
            driver.assert_awaited_once()
            assert sweep.await_count == 2
        finally:
            registered.cancel_all()
            await registered.drain(timeout=2)
        assert stopped.is_set()
