"""Both task tool surfaces must report a rejected update as a failed write."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from robothor.engine.run_verification import step_succeeded
from robothor.engine.runtime.effect_results import cacheable
from robothor.engine.tools import dispatch as _dispatch  # noqa: F401
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers.crm import HANDLERS

TASK = "11111111-1111-4111-8111-111111111111"
CTX = ToolContext(agent_id="example-agent", tenant_id="test-tenant")


@pytest.mark.parametrize("surface", ["engine", "mcp"])
async def test_rejected_transition_is_a_failed_write_on_both_surfaces(surface):
    from robothor.api.mcp import handle_tool_call

    rejected = {"error": "Invalid transition", "from": "TODO", "to": "DONE"}
    with patch("robothor.crm.dal.update_task", return_value=rejected):
        if surface == "engine":
            result = await HANDLERS["update_task"]({"id": TASK, "status": "DONE"}, CTX)
        else:
            result = await handle_tool_call("update_task", {"id": TASK, "status": "DONE"})
    assert result == {
        "success": False,
        "error": "Invalid transition",
        "from": "TODO",
        "to": "DONE",
        "id": TASK,
    }
    step = SimpleNamespace(error_message=None, tool_output=result)
    assert not step_succeeded(step)
    assert not cacheable(result, "update_task")


@pytest.mark.parametrize(
    ("dal_result", "expected"),
    [
        (True, {"success": True, "id": TASK}),
        (False, {"success": False, "id": TASK}),
        (
            {"success": True, "tags": ["thread"], "kept_engine_tags": []},
            {"success": True, "tags": ["thread"], "kept_engine_tags": [], "id": TASK},
        ),
        (
            {"success": True, "warning": "Subtasks remain", "from": "IN_PROGRESS", "to": "DONE"},
            {
                "success": True,
                "warning": "Subtasks remain",
                "from": "IN_PROGRESS",
                "to": "DONE",
                "id": TASK,
            },
        ),
    ],
)
@pytest.mark.parametrize("surface", ["engine", "mcp"])
async def test_other_task_results_keep_their_contract(surface, dal_result, expected):
    from robothor.api.mcp import handle_tool_call

    with patch("robothor.crm.dal.update_task", return_value=dal_result):
        if surface == "engine":
            result = await HANDLERS["update_task"]({"id": TASK, "title": "Updated"}, CTX)
        else:
            result = await handle_tool_call("update_task", {"id": TASK, "title": "Updated"})
    assert result == expected
