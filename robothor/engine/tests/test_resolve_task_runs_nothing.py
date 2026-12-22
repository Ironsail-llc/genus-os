"""The text of a task is never run as a command.

An agent that wants to check something before it resolves a task runs the check
itself, with the tools it holds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers.crm import HANDLERS

if TYPE_CHECKING:
    from pathlib import Path

TASK_ID = "aaaaaaa1-0000-4000-8000-000000000001"


@pytest.mark.parametrize("line", ["touch {file}", "touch {file}; false"])
async def test_resolving_a_task_runs_nothing_from_its_text(tmp_path: Path, line: str) -> None:
    file = tmp_path / "ran"
    body = f"Publish the page.\n\n```accept\n{line.format(file=file)}\n```\n"
    ctx = ToolContext(agent_id="example-agent", tenant_id="t1")

    with (
        patch("robothor.crm.dal.get_task", return_value={"id": TASK_ID, "body": body}),
        patch("robothor.crm.dal.resolve_task", return_value=True) as resolve,
    ):
        result = await HANDLERS["resolve_task"]({"id": TASK_ID, "resolution": "Published."}, ctx)

    assert not file.exists()
    assert result == {"success": True, "id": TASK_ID}
    assert resolve.call_args.kwargs["resolution"] == "Published."
