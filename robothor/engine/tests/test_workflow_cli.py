"""``genus workflow list`` and ``run`` go by what an admin set, not by the file alone."""

from __future__ import annotations

import argparse
import asyncio
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from robothor.cli.workflow import _cmd_workflow_list, _cmd_workflow_run
from robothor.engine.workflow_edits import WorkflowEdits

if TYPE_CHECKING:
    from pathlib import Path

FLOWS: dict[str, dict[str, Any]] = {
    "nightly-report": {"type": "cron", "cron": "0 6 * * *", "timezone": "America/New_York"},
    "order-flow": {"type": "hook", "stream": "example", "event_type": "order.created"},
}


@pytest.fixture
def edits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WorkflowEdits:
    monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ROBOTHOR_WORKFLOW_DIR", str(tmp_path / "docs" / "workflows"))
    shipped = tmp_path / "docs" / "workflows"
    shipped.mkdir(parents=True)
    for workflow_id, trigger in FLOWS.items():
        steps = [{"id": "s", "type": "noop"}]
        text = yaml.safe_dump({"id": workflow_id, "triggers": [trigger], "steps": steps})
        (shipped / f"{workflow_id}.yaml").write_text(text)
    return WorkflowEdits(tmp_path)


def _line(out: str, workflow_id: str) -> str:
    return next(line for line in out.splitlines() if line.startswith(workflow_id))


def test_the_list_shows_the_schedule_in_force_and_a_pause(edits, capsys):
    asyncio.run(edits.set_schedule("nightly-report", "30 14 * * *", "Europe/London", "alice"))
    asyncio.run(edits.pause("order-flow", "alice"))
    assert _cmd_workflow_list() == 0
    out = capsys.readouterr().out
    assert "cron:30 14 * * * (Europe/London)" in _line(out, "nightly-report")
    assert "0 6 * * *" not in out
    assert _line(out, "order-flow").endswith("paused")
    assert "paused" not in _line(out, "nightly-report")


def test_a_paused_workflow_is_not_run_from_the_command_line(edits, capsys):
    asyncio.run(edits.pause("order-flow", "alice"))
    assert _cmd_workflow_run(argparse.Namespace(workflow_id="order-flow")) == 1
    assert "This workflow is paused. Resume it to run it." in capsys.readouterr().out
