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
