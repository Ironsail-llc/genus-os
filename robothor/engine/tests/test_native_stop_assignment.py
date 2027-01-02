"""A circuit-breaker stop must leave an unresolved assigned task open."""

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

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("should_loop", [False, True])
async def test_stuck_loop_cannot_complete_assigned_task(
    engine_config, sample_agent_config, monkeypatch, should_loop
):
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires disposable canonical migration harness")

    tenant = "cap-assignment-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s)", (tenant, tenant))

    monkeypatch.setattr(dal, "get_connection", effects.get_connection)
    monkeypatch.setattr(dal, "_safe_audit", lambda *a, **k: None)
    monkeypatch.setattr("robothor.events.bus.publish", lambda *a, **k: None)
    monkeypatch.setenv("ROBOTHOR_RUN_VERIFICATION_ENABLED", "0")
    monkeypatch.setenv("ROBOTHOR_TODO_ESCALATE_ENABLED", "0")
    monkeypatch.delenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", raising=False)

    agent = replace(sample_agent_config, id="cap-worker")
    agent.difficulty_class = "simple"
    agent.auto_task = False
    agent.task_protocol = False
    agent.todo_list_enabled = False
    agent.tools_allowed = ["get_task"]
    agent.model_fallbacks = []
    agent.max_iterations = 12
    runner = AgentRunner(replace(engine_config, tenant_id=tenant))

    task = dal.create_task(
        title="Synthetic unresolved work" if should_loop else "Synthetic completed work",
        body="Check the assigned task status",
        status="IN_PROGRESS",
        assigned_to_agent=agent.id,
        created_by_agent=agent.id,
        tenant_id=tenant,
    )
    assert isinstance(task, str)
    calls = 0

    async def provider(**kwargs):
        nonlocal calls
        calls += 1
        if should_loop or calls == 1:
            assert calls <= 5, "breaker failed to stop repeated reads"
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"repeat-read-{calls}",
                        "type": "function",
                        "function": {"name": "get_task", "arguments": json.dumps({"id": task})},
                    }
                ],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "The task is currently in progress."}
            finish = "stop"
        return litellm.ModelResponse(
            choices=[{"message": message, "finish_reason": finish}],
            usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        )

    monkeypatch.setattr("litellm.acompletion", provider)
    run = await runner.execute(
        agent.id,
        "Check the assigned task status",
        agent_config=agent,
        trigger_type=TriggerType.HOOK,
        trigger_detail="crm:task.assigned",
        tenant_id=tenant,
        run_task_id=task,
        user_id="service:cap-worker",
        user_role="service",
    )
    await get_task_registry().drain(timeout=5)
    assert run.task_id == task and run.parent_run_id is None

    assert calls == (5 if should_loop else 2)
    assert run.status == RunStatus.COMPLETED, run.error_message
    assert run.budget_exhausted is should_loop
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT status, outcome_assessment, budget_exhausted, error_message
                 FROM agent_runs WHERE id=%s AND tenant_id=%s""",
            (run.id, tenant),
        )
        saved = cur.fetchone()
        cur.execute(
            """SELECT tool_name, error_message FROM agent_run_steps
                 WHERE run_id=%s AND step_type='tool_call' """,
            (run.id,),
        )
        assert cur.fetchall() == [("get_task", None)] * (5 if should_loop else 1)
        cur.execute("SELECT status FROM crm_tasks WHERE id=%s AND tenant_id=%s", (task, tenant))
        status = cur.fetchone()[0]
    assert saved[0] == "completed"
    if should_loop:
        assert saved[1:3] == ("partial", True)
        assert "stuck_loop" in (saved[3] or "")
        assert status == "IN_PROGRESS"
        row = dal.get_task(task, tenant_id=tenant)
        assert row["nextActionAgent"] == agent.id
        assert "verify" in row["nextAction"].lower()
    else:
        assert not saved[2] and not saved[3]
        assert status == "DONE"
