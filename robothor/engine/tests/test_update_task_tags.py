"""The ``update_task`` tool edits tags without replacing them.

The tool (and its MCP twin) takes ``addTags`` / ``removeTags`` beside the full
``tags`` list, and ``allowDroppingEngineTags`` to drop an engine-owned tag on
purpose. The merge itself happens in the DAL (``robothor.crm.task_tags``); here
the contract is the tool surface: arguments reach the DAL, scoped to the
caller's tenant, and the result reports the task's tags and any engine-owned
tag that was kept.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from robothor.engine.tools import dispatch as _dispatch  # noqa: F401 — registry import order
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import crm as crm_handlers
from robothor.engine.tools.handlers.crm import HANDLERS

CTX = ToolContext(agent_id="worker-agent", tenant_id="test-tenant")
TID = "11111111-1111-4111-8111-111111111111"


def _dal_result(tags, kept=()):
    return {"success": True, "tags": list(tags), "kept_engine_tags": list(kept)}


class TestEngineTool:
    async def test_add_and_remove_reach_the_dal_in_the_callers_tenant(self):
        with patch("robothor.crm.dal.update_task", return_value=_dal_result(["a", "b"])) as dal:
            result = await HANDLERS["update_task"](
                {"id": TID, "addTags": ["b"], "removeTags": ["c"]}, CTX
            )
        kwargs = dal.call_args.kwargs
        assert kwargs["add_tags"] == ["b"]
        assert kwargs["remove_tags"] == ["c"]
        assert kwargs["tenant_id"] == "test-tenant"
        assert "allow_dropping_engine_tags" not in kwargs
        assert result == {"success": True, "id": TID, "tags": ["a", "b"], "kept_engine_tags": []}

    async def test_reports_kept_engine_tags(self):
        with patch(
            "robothor.crm.dal.update_task",
            return_value=_dal_result(["thread", "escalation"], ["escalation"]),
        ):
            result = await HANDLERS["update_task"]({"id": TID, "tags": ["thread"]}, CTX)
        assert result["success"] is True
        assert result["kept_engine_tags"] == ["escalation"]
        assert result["tags"] == ["thread", "escalation"]

    async def test_override_is_passed_through(self):
        with patch("robothor.crm.dal.update_task", return_value=_dal_result(["thread"])) as dal:
            await HANDLERS["update_task"](
                {"id": TID, "tags": ["thread"], "allowDroppingEngineTags": True}, CTX
            )
        assert dal.call_args.kwargs["allow_dropping_engine_tags"] is True

    async def test_update_without_tags_is_unchanged(self):
        with patch("robothor.crm.dal.update_task", return_value=True) as dal:
            result = await HANDLERS["update_task"]({"id": TID, "title": "New"}, CTX)
        assert result == {"success": True, "id": TID}
        assert "add_tags" not in dal.call_args.kwargs

    @pytest.mark.parametrize("bad", ["thread", [1], {"a": 1}])
    async def test_non_list_add_tags_is_refused_before_the_dal(self, bad):
        with patch("robothor.crm.dal.update_task") as dal:
            result = await HANDLERS["update_task"]({"id": TID, "addTags": bad}, CTX)
        dal.assert_not_called()
        assert "error" in result

    @pytest.mark.parametrize("bad", ["false", "true", 1, 0, ["x"]])
    async def test_non_boolean_override_is_refused_before_the_dal(self, bad):
        """The one guard on engine-owned tags: a string "false" must not turn it on."""
        with patch("robothor.crm.dal.update_task") as dal:
            result = await HANDLERS["update_task"](
                {"id": TID, "tags": ["x"], "allowDroppingEngineTags": bad}, CTX
            )
        dal.assert_not_called()
        assert "allowDroppingEngineTags" in result["error"]

    async def test_requires_human_is_judged_on_the_tags_after_the_edit(self):
        """addTags: [payment] on a task tagged [ci] lands a task tagged payment."""
        with (
            patch.object(crm_handlers, "requires_human_tags", return_value=("payment",)),
            patch("robothor.crm.dal.get_task", return_value={"id": TID, "tags": ["ci"]}),
            patch("robothor.crm.dal.update_task", return_value=_dal_result(["ci", "payment"])),
        ):
            result = await HANDLERS["update_task"](
                {"id": TID, "requiresHuman": True, "addTags": ["payment"]}, CTX
            )
        assert "error" not in result

    async def test_requires_human_refused_when_remove_drops_the_reserved_tag(self):
        with (
            patch.object(crm_handlers, "requires_human_tags", return_value=("payment",)),
            patch("robothor.crm.dal.get_task", return_value={"id": TID, "tags": ["payment"]}),
            patch("robothor.crm.dal.update_task") as dal,
        ):
            result = await HANDLERS["update_task"](
                {"id": TID, "requiresHuman": True, "removeTags": ["payment"]}, CTX
            )
        dal.assert_not_called()
        assert result.get("guard") == "requires_human_tags"


class TestSchema:
    def test_update_task_schema_offers_the_tag_edits(self):
        from robothor.api.mcp import get_tool_definitions

        tool = next(t for t in get_tool_definitions() if t["name"] == "update_task")
        props = tool["inputSchema"]["properties"]
        assert props["addTags"]["type"] == "array"
        assert props["removeTags"]["type"] == "array"
        assert props["allowDroppingEngineTags"]["type"] == "boolean"
        assert "replaces" in props["tags"]["description"].lower()


class TestMcpTool:
    async def test_mcp_update_task_passes_tag_edits_and_reports(self):
        from robothor.api.mcp import handle_tool_call

        with patch(
            "robothor.crm.dal.update_task",
            return_value=_dal_result(["a", "escalation"], ["escalation"]),
        ) as dal:
            result = await handle_tool_call(
                "update_task",
                {
                    "id": TID,
                    "addTags": ["a"],
                    "removeTags": ["escalation"],
                    "allowDroppingEngineTags": False,
                },
            )
        kwargs = dal.call_args.kwargs
        assert kwargs["add_tags"] == ["a"]
        assert kwargs["remove_tags"] == ["escalation"]
        assert kwargs["allow_dropping_engine_tags"] is False
        assert result == {
            "success": True,
            "id": TID,
            "tags": ["a", "escalation"],
            "kept_engine_tags": ["escalation"],
        }

    async def test_mcp_refuses_a_non_boolean_override(self):
        from robothor.api.mcp import handle_tool_call

        with patch("robothor.crm.dal.update_task") as dal:
            result = await handle_tool_call(
                "update_task",
                {"id": TID, "removeTags": ["escalation"], "allowDroppingEngineTags": "false"},
            )
        dal.assert_not_called()
        assert "error" in result

    async def test_mcp_update_without_tags_is_unchanged(self):
        from robothor.api.mcp import handle_tool_call

        with patch("robothor.crm.dal.update_task", return_value=True):
            result = await handle_tool_call("update_task", {"id": TID, "title": "x"})
        assert result == {"success": True, "id": TID}
