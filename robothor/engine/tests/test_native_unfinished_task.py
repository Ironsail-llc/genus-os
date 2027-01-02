"""A completed worker turn must retain its explicitly unfinished parent task."""

import json
import os
from dataclasses import replace
from uuid import uuid4

import litellm
import psycopg2
import pytest

from robothor.crm import dal
from robothor.engine.models import RunStatus, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.runtime import effects
from robothor.engine.task_registry import get_task_registry
from robothor.engine.tools.handlers import spawn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("outcome", ["pending", "completed", "failed"])
@pytest.mark.parametrize("tenant_kind", ["default", "isolated"])
async def test_worker_completion_keeps_known_unfinished_task_open(
    engine_config, sample_agent_config, monkeypatch, tenant_kind, outcome
):
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires disposable canonical migration harness")
    tenant = "default" if tenant_kind == "default" else "unfinished-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (tenant, tenant),
        )
    monkeypatch.setattr(dal, "get_connection", effects.get_connection)
    monkeypatch.setattr(dal, "_safe_audit", lambda *a, **k: None)
    monkeypatch.setattr("robothor.events.bus.publish", lambda *a, **k: None)
    monkeypatch.setenv("ROBOTHOR_TODO_ESCALATE_ENABLED", "1")
    monkeypatch.setenv("ROBOTHOR_TODO_PROMOTE_SUBTASKS_ENABLED", "0")
    # Known unfinished items must stay open even without a model-based verifier.
    monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_ENABLED", "0")
    parent = dal.create_task(
        title="Synthetic unfinished work",
        body="Two steps",
        status="IN_PROGRESS",
        assigned_to_agent="lead",
        created_by_agent="lead",
        tenant_id=tenant,
    )
    assert isinstance(parent, str)
    sample_agent_config.id = "worker"
    sample_agent_config.difficulty_class = "simple"
    sample_agent_config.task_protocol = True
    sample_agent_config.todo_list_enabled = True
    sample_agent_config.auto_task = False
    sample_agent_config.tools_allowed = ["todo_write"]
    sample_agent_config.model_fallbacks = []
    runner = AgentRunner(replace(engine_config, tenant_id=tenant))
    unfinished = outcome == "pending"
    calls = []

    async def worker_response(**kwargs):
        calls.append(True)
        if outcome == "failed":
            raise litellm.BadRequestError(
                "Worker unavailable", model="fixture", llm_provider="fixture"
            )
        assert len(calls) <= 2
        if len(calls) == 1:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "record-progress",
                        "type": "function",
                        "function": {
                            "name": "todo_write",
                            "arguments": json.dumps(
                                {
                                    "todos": [
                                        {
                                            "content": "Check first item",
                                            "status": "completed",
                                            "activeForm": "Checking first item",
                                        },
                                        {
                                            "content": "Check remaining item",
                                            "status": "pending" if unfinished else "completed",
                                            "activeForm": "Checking remaining item",
                                        },
                                    ]
                                }
                            ),
                        },
                    }
                ],
            }
        else:
            message = {
                "role": "assistant",
                "content": (
                    "The first item is done. The remaining item still needs checking."
                    if unfinished
                    else "Both items are done."
                ),
            }
        return litellm.ModelResponse(
            choices=[
                {"message": message, "finish_reason": "tool_calls" if len(calls) == 1 else "stop"}
            ],
            usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        )

    async def load_worker(agent_id, *args, **kwargs):
        if agent_id != "worker":
            raise AssertionError(agent_id)
        return replace(sample_agent_config), ""

    coordinator = replace(
        sample_agent_config,
        id="lead",
        can_spawn_agents=True,
        spawn_allowed_agents=["worker"],
        tools_allowed=["spawn_agent"],
        todo_list_enabled=False,
    )
    monkeypatch.setattr("robothor.engine.spawn_release.load_child_config", load_worker)
    monkeypatch.setattr(spawn, "get_runner", lambda: runner)
    turns = []
    answers = []

    async def provider(**kwargs):
        names = {tool["function"]["name"] for tool in kwargs.get("tools", [])}
        turns.append("worker" if "todo_write" in names else "lead")
        if "todo_write" in names:
            return await worker_response(**kwargs)
        if len(turns) == 1:
            args = {
                "agent_id": "worker",
                "message": "Record progress on the two items",
                "parent_task_id": parent,
            }
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "delegate",
                        "type": "function",
                        "function": {"name": "spawn_agent", "arguments": json.dumps(args)},
                    }
                ],
            }
        else:
            answers.extend(m["content"] for m in kwargs["messages"] if m["role"] == "tool")
            report = (
                "The worker could not complete either check."
                if outcome == "failed"
                else "The worker finished its turn."
            )
            message = {"role": "assistant", "content": report}
        return litellm.ModelResponse(
            choices=[
                {"message": message, "finish_reason": "tool_calls" if len(turns) == 1 else "stop"}
            ],
            usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        )

    async def assigned_run(agent, message):
        run = await runner.execute(
            "lead",
            message,
            agent_config=agent,
            trigger_type=TriggerType.HOOK,
            trigger_detail="crm:task.assigned",
            tenant_id=tenant,
            run_task_id=parent,
            user_id="service:lead",
            user_role="service",
        )
        await get_task_registry().drain(timeout=5)
        assert run.status == RunStatus.COMPLETED, run.error_message
        assert run.task_id == parent and not run.parent_run_id
        return run

    monkeypatch.setattr("litellm.acompletion", provider)
    lead = await assigned_run(coordinator, "Ask the worker to check both items")
    if outcome == "failed":
        assert turns == ["lead", "worker", "lead"]
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT agent_id, status, parent_run_id::text FROM agent_runs
                   WHERE task_id=%s AND tenant_id=%s ORDER BY agent_id""",
                (parent, tenant),
            )
            assert cur.fetchall() == [
                ("lead", "completed", None),
                ("worker", "failed", str(lead.id)),
            ]
        task = dal.get_task(parent, tenant_id=tenant)
        assert task["status"] == "IN_PROGRESS"
        assert task["nextActionAgent"] == "lead" and "verify" in task["nextAction"].lower()
        assert len(answers) == 1 and "task_hold" in answers[0]
        return
    assert turns == ["lead", "worker", "worker", "lead"]
    assert len(calls) == 2
    assert len(answers) == 1
    assert ("remaining item still needs" in answers[0]) == unfinished
    assert ("task_hold" in answers[0]) == unfinished
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT r.agent_id, s.tool_name, s.error_message, r.parent_run_id::text, r.status
                 FROM agent_runs r JOIN agent_run_steps s ON s.run_id=r.id
                WHERE r.task_id=%s AND r.tenant_id=%s AND s.step_type='tool_call'
                ORDER BY r.agent_id""",
            (parent, tenant),
        )
        assert cur.fetchall() == [
            ("lead", "spawn_agent", None, None, "completed"),
            ("worker", "todo_write", None, str(lead.id), "completed"),
        ]
        cur.execute(
            "SELECT status,next_action FROM crm_tasks WHERE id=%s AND tenant_id=%s",
            (parent, tenant),
        )
        status, next_action = cur.fetchone()
    if unfinished:
        assert status == "IN_PROGRESS", (
            "A completed parent turn closed the worker's unfinished task"
        )
        assert next_action == "Continue: Check remaining item"
        # A new turn on the owning agent finishes the remaining check.
        unfinished = False
        calls.clear()
        follow_up = replace(sample_agent_config, id="lead")
        await assigned_run(follow_up, "Complete both checks")
        assert len(calls) == 2
        assert dal.get_task(parent, tenant_id=tenant)["status"] == "DONE"
    else:
        assert status == "DONE"
        assert next_action is None
