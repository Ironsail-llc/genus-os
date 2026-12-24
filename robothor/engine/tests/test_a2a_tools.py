"""Tests for the 4 A2A agent tools: discover, delegate, reply, task_status."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from robothor.a2a import dispatcher as disp_mod
from robothor.a2a.models import (
    Artifact,
    Message,
    MessageRole,
    Part,
    Task,
    TaskState,
    TaskStatus,
)
from robothor.engine.config import EngineConfig
from robothor.engine.tools.constants import A2A_TOOLS, READONLY_TOOLS
from robothor.engine.tools.dispatch import ToolContext, builtin_handlers
from robothor.engine.tools.handlers import a2a as a2a_handlers
from robothor.engine.tools.schemas import get_engine_schemas
from robothor.engine.wrapped_call import is_read_only_call

if TYPE_CHECKING:
    from pathlib import Path


def test_a2a_tools_registered_with_schemas_and_readonly_classification() -> None:
    expected = {"a2a_discover", "a2a_delegate", "a2a_reply", "a2a_task_status"}
    assert expected == A2A_TOOLS

    schemas = get_engine_schemas()
    handlers = builtin_handlers()
    for name in expected:
        assert name in schemas, f"missing schema for {name}"
        assert name in handlers, f"missing handler for {name}"

    assert "a2a_discover" in READONLY_TOOLS
    assert is_read_only_call("a2a_discover", {}) is True
    assert is_read_only_call("a2a_task_status", {"task_id": "t-1"}) is True
    assert is_read_only_call("a2a_task_status", {"task_id": "t-1", "cancel": False}) is True
    assert is_read_only_call("a2a_task_status", {"task_id": "t-1", "cancel": True}) is False
    assert is_read_only_call("a2a_delegate", {"target": "agent-beta", "message": "hi"}) is False
    assert is_read_only_call("a2a_reply", {"task_id": "t-1", "message": "hi"}) is False


@pytest.mark.asyncio
async def test_a2a_discover_filters_by_tag_and_agent_id(tmp_path: Path) -> None:
    for agent_id, tags in (("agent-beta", ["analysis", "ops"]), ("agent-gamma", ["billing"])):
        (tmp_path / f"{agent_id}.yaml").write_text(
            yaml.safe_dump(
                {
                    "id": agent_id,
                    "name": agent_id,
                    "description": f"Worker {agent_id}",
                    "version": "2026-01-01",
                    "department": "operations",
                    "a2a": {
                        "exposed": True,
                        "skills": [
                            {
                                "id": f"{agent_id}-skill",
                                "name": "Skill",
                                "description": "Does work",
                                "tags": tags,
                            }
                        ],
                    },
                }
            )
        )

    fake_disp = MagicMock()
    fake_disp.config = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    fake_disp.base_url = "http://127.0.0.1:18800"
    disp_mod.set_dispatcher(fake_disp)

    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a", workspace=str(tmp_path))
    try:
        all_res = await a2a_handlers.HANDLERS["a2a_discover"]({"scope": "local"}, ctx)
        assert len(all_res["agents"]) == 2

        by_tag = await a2a_handlers.HANDLERS["a2a_discover"]({"tag": "analysis"}, ctx)
        assert [a["agent_id"] for a in by_tag["agents"]] == ["agent-beta"]

        by_id = await a2a_handlers.HANDLERS["a2a_discover"]({"agent_id": "agent-gamma"}, ctx)
        assert [a["agent_id"] for a in by_id["agents"]] == ["agent-gamma"]
    finally:
        disp_mod.set_dispatcher(None)


def _write_exposed_agent(folder: Path, agent_id: str) -> None:
    (folder / f"{agent_id}.yaml").write_text(
        yaml.safe_dump(
            {
                "id": agent_id,
                "name": agent_id.title(),
                "description": f"Worker {agent_id}. " + "Handles a wide range of requests. " * 4,
                "version": "2026-01-01",
                "department": "operations",
                "a2a": {
                    "exposed": True,
                    "skills": [
                        {
                            "id": f"{agent_id}-skill",
                            "name": "Skill",
                            "description": f"Ask {agent_id} about its own area of work. " * 4,
                            "tags": ["ops"],
                        }
                    ],
                },
            }
        )
    )


@pytest.mark.asyncio
async def test_a2a_discover_names_every_colleague_within_what_a_model_is_shown(
    tmp_path: Path,
) -> None:
    """An agent that looks for a colleague sees all of them, not the first few of a cut answer."""
    names = [f"agent-{n:02d}" for n in range(10)]
    for name in names:
        _write_exposed_agent(tmp_path, name)
    fake_disp = MagicMock()
    fake_disp.config = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    fake_disp.base_url = "http://127.0.0.1:18800"
    disp_mod.set_dispatcher(fake_disp)
    ctx = ToolContext(agent_id="agent-00", tenant_id="tenant-a", workspace=str(tmp_path))
    try:
        listed = await a2a_handlers.HANDLERS["a2a_discover"]({}, ctx)
        shown = json.dumps(listed)[:4000]
        for name in names[1:]:
            assert f'"agent_id": "{name}"' in shown
            assert f"Ask {name} about" in shown

        one = await a2a_handlers.HANDLERS["a2a_discover"]({"agent_id": "agent-03"}, ctx)
        assert one["agents"][0]["card"]["skills"][0]["id"] == "agent-03-skill"
    finally:
        disp_mod.set_dispatcher(None)


@pytest.mark.asyncio
async def test_a2a_discover_does_not_offer_the_asker_to_itself(tmp_path: Path) -> None:
    for name in ("agent-alpha", "agent-beta"):
        _write_exposed_agent(tmp_path, name)
    fake_disp = MagicMock()
    fake_disp.config = EngineConfig(tenant_id="tenant-a", workspace=tmp_path, manifest_dir=tmp_path)
    fake_disp.base_url = "http://127.0.0.1:18800"
    disp_mod.set_dispatcher(fake_disp)
    ctx = ToolContext(agent_id="agent-alpha", tenant_id="tenant-a", workspace=str(tmp_path))
    try:
        listed = await a2a_handlers.HANDLERS["a2a_discover"]({}, ctx)
        assert [a["agent_id"] for a in listed["agents"]] == ["agent-beta"]
    finally:
        disp_mod.set_dispatcher(None)


@pytest.mark.asyncio
async def test_a2a_delegate_reply_and_task_status_handlers() -> None:
    task_id = str(uuid.uuid4())
    completed_task = Task(
        id=task_id,
        context_id="ctx-1",
        status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED, timestamp=datetime.now(UTC)),
        artifacts=[Artifact(artifact_id="a-1", parts=[Part(text="output")])],
        history=[Message(message_id="m-1", role=MessageRole.ROLE_USER, parts=[Part(text="work")])],
        metadata={"calleeAgentId": "agent-beta"},
    )
    canceled_task = completed_task.model_copy(
        update={
            "status": TaskStatus(state=TaskState.TASK_STATE_CANCELED, timestamp=datetime.now(UTC))
        }
    )

    fake_disp = MagicMock()
    fake_disp.send_message = AsyncMock(return_value=completed_task)
    fake_disp.reply_task = AsyncMock(return_value=completed_task)
    fake_disp.get_task = AsyncMock(return_value=completed_task)
    fake_disp.cancel_task = AsyncMock(return_value=canceled_task)
    disp_mod.set_dispatcher(fake_disp)

    ctx = ToolContext(
        agent_id="agent-alpha", run_id="run-1", tenant_id="tenant-a", trace_id="trace-1"
    )
    try:
        del_res = await a2a_handlers.HANDLERS["a2a_delegate"](
            {
                "target": "agent-beta",
                "message": "Run check",
                "data": {"item": 1},
                "skill": "verify",
                "context_id": "ctx-1",
                "reference_task_ids": ["prev-1"],
                "wait_seconds": 10,
                "idempotency_key": "idem-9",
            },
            ctx,
        )
        assert del_res["task"]["id"] == task_id
        send_kwargs = fake_disp.send_message.await_args.kwargs
        assert send_kwargs["target_agent_id"] == "agent-beta"
        assert send_kwargs["caller_agent_id"] == "agent-alpha"
        assert send_kwargs["idempotency_key"] == "idem-9"
        assert send_kwargs["wait_seconds"] == 10
        assert len(send_kwargs["message"].parts) == 2  # text + data

        rep_res = await a2a_handlers.HANDLERS["a2a_reply"](
            {
                "task_id": task_id,
                "message": "Need clarification",
                "state": "TASK_STATE_INPUT_REQUIRED",
            },
            ctx,
        )
        assert rep_res["task"]["id"] == task_id
        assert (
            fake_disp.reply_task.await_args.kwargs["requested_state"]
            == TaskState.TASK_STATE_INPUT_REQUIRED
        )

        status_res = await a2a_handlers.HANDLERS["a2a_task_status"]({"task_id": task_id}, ctx)
        assert status_res["task"]["status"]["state"] == "TASK_STATE_COMPLETED"

        cancel_res = await a2a_handlers.HANDLERS["a2a_task_status"](
            {"task_id": task_id, "cancel": True}, ctx
        )
        assert cancel_res["task"]["status"]["state"] == "TASK_STATE_CANCELED"
        fake_disp.cancel_task.assert_awaited_once()
    finally:
        disp_mod.set_dispatcher(None)
