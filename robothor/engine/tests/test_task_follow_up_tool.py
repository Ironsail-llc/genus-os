"""Agents arm ``task.due`` through the task tools' ``followUpAt`` argument.

``create_task`` and ``update_task`` take ``followUpAt``: ISO 8601 with a
timezone. On update, null or an empty string clears it. A malformed time, or
one without a timezone, is a clear tool error and nothing is written. The time
is passed to the DAL's ``follow_up_at`` and returned in the result.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.crm import dal
from robothor.crm.tests.test_task_due_event import T0, FakeTasks
from robothor.engine.tools import dispatch as _dispatch  # noqa: F401 — registry import order
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers.crm import HANDLERS

CTX = ToolContext(agent_id="example-agent", tenant_id="t1")
TASK = "33333333-3333-3333-3333-333333333333"


@pytest.fixture
def tasks():
    """The in-memory ``crm_tasks`` of the task.due tests, with the task tools'
    DAL writes landing in it."""
    table = FakeTasks()

    def create_task(**kw: Any) -> str:
        table.add(
            TASK,
            tenant=kw["tenant_id"],
            follow_up_at=kw.get("follow_up_at"),
            tags=kw.get("tags") or [],
            assigned_to_agent=kw.get("assigned_to_agent"),
        )
        return TASK

    def update_task(task_id: str, **kw: Any) -> bool:
        if "follow_up_at" in kw:
            table.get(task_id)["follow_up_at"] = kw["follow_up_at"]
        return True

    with (
        patch.object(dal, "get_connection", side_effect=lambda *a, **k: table.connection()),
        patch.object(dal, "create_task", side_effect=create_task),
        patch.object(dal, "update_task", side_effect=update_task),
    ):
        yield table


@pytest.fixture
def bus():
    published: list[dict[str, Any]] = []

    def publish(stream: str, event_type: str, payload: dict[str, Any], **kw: Any) -> str:
        published.append({"stream": stream, "type": event_type, "payload": payload})
        return f"{len(published)}-0"

    with patch("robothor.events.bus.publish", side_effect=publish):
        yield published


def _due(published: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in published if e["type"] == "task.due"]


async def test_create_with_follow_up_at_arms_the_event(tasks, bus):
    at = T0 + timedelta(minutes=1)
    result = await HANDLERS["create_task"](
        {"title": "Chase the reply", "tags": ["example"], "followUpAt": at.isoformat()}, CTX
    )
    assert result["id"] == TASK
    assert result["followUpAt"] == at.isoformat()
    assert tasks.get(TASK)["follow_up_at"] == at

    dal.resurface_due_followups(tenant_id="t1")
    assert _due(bus) == []  # not due yet

    tasks.now = at + timedelta(seconds=1)
    dal.resurface_due_followups(tenant_id="t1")
    events = _due(bus)
    assert len(events) == 1
    assert events[0]["payload"]["task_id"] == TASK
    assert events[0]["payload"]["follow_up_at"] == at.isoformat()


async def test_create_accepts_a_z_suffix_and_an_offset():
    with patch("robothor.crm.dal.create_task", return_value=TASK) as create:
        await HANDLERS["create_task"]({"title": "A", "followUpAt": "2026-01-05T09:00:00Z"}, CTX)
        assert create.call_args.kwargs["follow_up_at"] == datetime(2026, 1, 5, 9, tzinfo=UTC)
        await HANDLERS["create_task"](
            {"title": "A", "followUpAt": "2026-01-05T10:00:00+01:00"}, CTX
        )
        assert create.call_args.kwargs["follow_up_at"] == datetime(2026, 1, 5, 9, tzinfo=UTC)


async def test_create_without_it_is_unchanged():
    with patch("robothor.crm.dal.create_task", return_value=TASK) as create:
        result = await HANDLERS["create_task"]({"title": "A"}, CTX)
    assert result == {"id": TASK, "title": "A"}
    assert create.call_args.kwargs.get("follow_up_at") is None


async def test_update_sets_moves_and_clears_it(tasks, bus):
    tasks.add(TASK)

    first = T0 - timedelta(minutes=1)
    result = await HANDLERS["update_task"]({"id": TASK, "followUpAt": first.isoformat()}, CTX)
    assert result["success"] is True
    assert result["followUpAt"] == first.isoformat()
    dal.resurface_due_followups(tenant_id="t1")
    assert len(_due(bus)) == 1

    later = T0 + timedelta(hours=1)
    await HANDLERS["update_task"]({"id": TASK, "followUpAt": later.isoformat()}, CTX)
    tasks.now = later + timedelta(seconds=1)
    dal.resurface_due_followups(tenant_id="t1")
    assert [e["payload"]["follow_up_at"] for e in _due(bus)] == [
        first.isoformat(),
        later.isoformat(),
    ]

    again = later + timedelta(hours=1)
    await HANDLERS["update_task"]({"id": TASK, "followUpAt": again.isoformat()}, CTX)
    result = await HANDLERS["update_task"]({"id": TASK, "followUpAt": None}, CTX)
    assert result["followUpAt"] is None
    assert tasks.get(TASK)["follow_up_at"] is None
    tasks.now = again + timedelta(seconds=1)
    dal.resurface_due_followups(tenant_id="t1")
    assert len(_due(bus)) == 2  # cleared: no event at the old time


@pytest.mark.parametrize("cleared", [None, ""], ids=["null", "empty"])
async def test_update_with_null_or_empty_passes_a_clear_to_the_dal(cleared):
    with patch("robothor.crm.dal.update_task", return_value=True) as update:
        await HANDLERS["update_task"]({"id": TASK, "followUpAt": cleared}, CTX)
    assert "follow_up_at" in update.call_args.kwargs
    assert update.call_args.kwargs["follow_up_at"] is None


async def test_update_without_it_leaves_it_alone():
    with patch("robothor.crm.dal.update_task", return_value=True) as update:
        result = await HANDLERS["update_task"]({"id": TASK, "title": "B"}, CTX)
    assert "follow_up_at" not in update.call_args.kwargs
    assert result == {"success": True, "id": TASK}


@pytest.mark.parametrize(
    "value",
    ["tomorrow", "2026-13-40T09:00:00Z", "2026-01-05T09:00:00", "2026-01-05", 1767603600],
    ids=["words", "impossible", "no-timezone", "date-only", "number"],
)
@pytest.mark.parametrize("tool", ["create_task", "update_task"])
async def test_a_malformed_time_is_a_clear_tool_error(tool, value):
    with (
        patch("robothor.crm.dal.create_task") as create,
        patch("robothor.crm.dal.update_task") as update,
    ):
        result = await HANDLERS[tool]({"id": TASK, "title": "A", "followUpAt": value}, CTX)
    create.assert_not_called()
    update.assert_not_called()
    assert "followUpAt" in result["error"]
    assert "ISO 8601" in result["error"]


def test_dal_update_with_follow_up_at_none_clears_the_column():
    cur = MagicMock()
    cur.fetchone.return_value = {"status": "TODO"}
    cur.rowcount = 1
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    with patch.object(dal, "get_connection", return_value=conn):
        assert dal.update_task(TASK, tenant_id="t1", follow_up_at=None)
    sql = " ".join(c.args[0] for c in cur.execute.call_args_list)
    assert "follow_up_at = NULL" in sql


@pytest.mark.parametrize("tool", ["create_task", "update_task"])
def test_the_tool_schemas_carry_follow_up_at(tool):
    from robothor.api.mcp import get_tool_definitions

    schema = next(d for d in get_tool_definitions() if d["name"] == tool)
    prop = schema["inputSchema"]["properties"]["followUpAt"]
    assert "task.due" in prop["description"]
    assert "ISO 8601" in prop["description"]


def test_update_task_schema_accepts_null_for_follow_up_at():
    from robothor.api.mcp import get_tool_definitions

    schema = next(d for d in get_tool_definitions() if d["name"] == "update_task")
    assert schema["inputSchema"]["properties"]["followUpAt"]["type"] == ["string", "null"]


async def test_mcp_create_and_update_return_follow_up_at():
    from robothor.api import mcp

    with (
        patch("robothor.crm.dal.create_task", return_value=TASK),
        patch("robothor.crm.dal.update_task", return_value=True),
    ):
        created = await mcp.handle_tool_call(
            "create_task", {"title": "Call back", "followUpAt": "2030-01-05T09:00:00Z"}
        )
        moved = await mcp.handle_tool_call(
            "update_task", {"id": TASK, "followUpAt": "2030-01-06T09:00:00+00:00"}
        )
        cleared = await mcp.handle_tool_call("update_task", {"id": TASK, "followUpAt": None})
    assert created["followUpAt"] == "2030-01-05T09:00:00+00:00"
    assert moved["followUpAt"] == "2030-01-06T09:00:00+00:00"
    assert cleared["followUpAt"] is None and "followUpAt" in cleared


@pytest.mark.parametrize("outcome", [False, {"error": "Invalid transition"}])
async def test_a_failed_update_does_not_echo_follow_up_at(outcome):
    from robothor.api import mcp

    with patch("robothor.crm.dal.update_task", return_value=outcome):
        engine = await HANDLERS["update_task"](
            {"id": TASK, "followUpAt": "2030-01-06T09:00:00Z"}, CTX
        )
        via_mcp = await mcp.handle_tool_call(
            "update_task", {"id": TASK, "followUpAt": "2030-01-06T09:00:00Z"}
        )
    assert "followUpAt" not in engine
    assert "followUpAt" not in via_mcp
