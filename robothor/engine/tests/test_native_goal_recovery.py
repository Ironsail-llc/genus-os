"""Native runner recovery against the disposable, fully migrated goal store."""

import json
import os
import signal
import subprocess
import sys
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

import litellm
import psycopg2
import pytest

from robothor.engine.runner import AgentRunner
from robothor.engine.task_registry import get_task_registry
from robothor.goals import store
from robothor.goals.controller import GoalController
from robothor.goals.model import CreateGoal

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("wait_early", [False, True])
async def test_native_goal_recovery_waits_safely_or_reconciles_explicitly(
    engine_config, sample_agent_config, crash, wait_early
):
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires the disposable canonical migration harness")
    tenant = "native-recovery-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s)", (tenant, tenant))
    engine_config = replace(engine_config, tenant_id=tenant)
    sample_agent_config.id = "main"
    sample_agent_config.task_protocol = False
    sample_agent_config.difficulty_class = "simple"
    sample_agent_config.tools_allowed = ["get_pursuit_goal", "update_pursuit_goal"]
    sample_agent_config.model_fallbacks = []
    store.set_enabled(tenant, True, "operator")
    goal = store.create(
        tenant,
        CreateGoal(
            objective="Recover synthetic work",
            success_criteria=["Reply received"],
            token_budget=1000000,
        ),
        "operator",
    )
    if crash:
        env = {key: value for key, value in os.environ.items() if key.startswith("ROBOTHOR_DB_")}
        env.update(PATH=os.environ["PATH"], ROBOTHOR_TEST_DB_DSN=dsn, RUNTIME_CRASH_TENANT=tenant)
        child = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-s", __file__ + "::test_native_crash_worker"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert child.returncode == -signal.SIGKILL, child.stdout + child.stderr
        marker = next(
            line.removeprefix("NATIVE_CRASH ")
            for line in child.stdout.splitlines()
            if line.startswith("NATIVE_CRASH ")
        )
        old_attempt = json.loads(marker)["attempt"]
    else:
        _, old_attempt = store.claim(tenant)
        store.heartbeat(tenant, goal["id"], old_attempt, tokens=30)
    with store.transaction() as cur:
        cur.execute(
            """INSERT INTO agent_runtime_effects
               (id,tenant_id,principal_id,request_id,run_id,agent_id,goal_id,tool_name,fingerprint,state)
               VALUES (%s,%s,'operator',%s,%s,'main',%s,'create_note',%s,'uncertain')""",
            (
                str(uuid4()),
                tenant,
                f"req-{uuid4().hex}",
                f"run-{uuid4().hex}",
                goal["id"],
                f"fp-{uuid4().hex}",
            ),
        )
        cur.execute(
            "UPDATE pursuit_goals SET lease_until=now()-interval '1 minute' WHERE tenant_id=%s",
            (tenant,),
        )
    recovered, attempt = store.claim(tenant)
    assert recovered["recovery_required"] and attempt != old_attempt
    prior_tokens = recovered["tokens_used"]
    assert prior_tokens >= 0 if crash else prior_tokens == 30
    calls = []

    async def provider(**kwargs):
        state = store.control(tenant, goal["id"])
        index = len(calls)
        calls.append(kwargs)
        assert index < 3, "native runner continued after the goal yielded"
        action = "wait" if wait_early or index == 2 else "reconciled" if index == 1 else "complete"
        if action == "reconciled":
            # Simulate audit readback confirming the interrupted external effect
            # before the agent records explicit reconciliation.
            with store.transaction() as cur:
                cur.execute(
                    """UPDATE agent_runtime_effects SET state='confirmed'
                       WHERE tenant_id=%s AND goal_id=%s AND state='uncertain'""",
                    (tenant, goal["id"]),
                )
        if index < 2:
            assert state["recovery_required"]
        else:
            assert not state["recovery_required"]
        args = {
            "goal_id": goal["id"],
            "version": state["version"],
            "action": action,
            "note": "Synthetic audit checked"
            if action == "reconciled"
            else "Await synthetic reply",
        }
        if action == "wait":
            args["event_type"] = "fixture.reply"
        return litellm.ModelResponse(
            model=sample_agent_config.model_primary,
            choices=[
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"recovery_{index}",
                                "type": "function",
                                "function": {
                                    "name": "update_pursuit_goal",
                                    "arguments": json.dumps(args),
                                },
                            }
                        ],
                    },
                }
            ],
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        )

    with (
        patch(
            "robothor.engine.config.load_agent_config_or_broken", return_value=sample_agent_config
        ),
        patch("litellm.acompletion", side_effect=provider),
    ):
        controller = GoalController(AgentRunner(engine_config), engine_config)
        await controller.execute(recovered, attempt)
        with patch("robothor.goals.events.capture"):
            await controller.tick()
        await get_task_registry().drain(timeout=5)
    result = store.get(tenant, goal["id"])
    expected_calls = 1 if wait_early else 3
    assert len(calls) == expected_calls
    assert result["status"] == "waiting", result
    assert result["recovery_required"] is wait_early
    assert result["tokens_used"] == prior_tokens + 150 * expected_calls
    store.finish(tenant, goal["id"], old_attempt, tokens=30)
    assert store.get(tenant, goal["id"])["tokens_used"] == prior_tokens + 150 * expected_calls
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT status,runtime_context FROM agent_runs WHERE tenant_id=%s AND runtime_context->>'attempt_id'=%s",
            (tenant, attempt),
        )
        rows = cur.fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "completed"
        assert rows[0][1]["goal_id"] == goal["id"]
        assert rows[0][1]["attempt_id"] == attempt

        cur.execute(
            "SELECT s.tool_input,s.tool_output FROM agent_run_steps s JOIN agent_runs r ON r.id=s.run_id WHERE r.tenant_id=%s AND r.runtime_context->>'attempt_id'=%s AND s.tool_name='update_pursuit_goal' ORDER BY s.step_number",
            (tenant, attempt),
        )
        tools = cur.fetchall()
        expected_actions = ["wait"] if wait_early else ["complete", "reconciled", "wait"]
        assert [args["action"] for args, _ in tools] == expected_actions
        assert tools[-1][1]["goal"]["status"] == "waiting"
        assert tools[-1][1]["goal"]["recovery_required"] is wait_early
        if not wait_early:
            assert "inspect previous run results" in json.dumps(tools[0][1])
            assert tools[1][1]["goal"]["recovery_required"] is False
        if crash:
            cur.execute(
                "SELECT count(*) FROM agent_run_steps s JOIN agent_runs r ON r.id=s.run_id WHERE r.tenant_id=%s AND s.tool_input->>'action'='progress'",
                (tenant,),
            )
            assert cur.fetchone()[0] == 1, "recovery repeated the pre-crash update"
            cur.execute(
                "SELECT status,tokens FROM pursuit_goal_attempts WHERE tenant_id=%s AND id=%s",
                (tenant, old_attempt),
            )
            assert cur.fetchone() == ("interrupted", prior_tokens)


@pytest.mark.asyncio
async def test_zero_write_interruption_leaves_recovery_required_false(engine_config):
    """An expired lease with no unresolved mutating effects must not wedge in recovery."""
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires the disposable canonical migration harness")
    tenant = "native-zero-write-" + uuid4().hex
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id,display_name) VALUES (%s,%s)", (tenant, tenant))
    store.set_enabled(tenant, True, "operator")
    goal = store.create(
        tenant,
        CreateGoal(objective="Read-only interrupted work", success_criteria=["Done"]),
        "operator",
    )
    _, old_attempt = store.claim(tenant)
    with store.transaction() as cur:
        cur.execute(
            "UPDATE pursuit_goals SET lease_until=now()-interval '1 minute' WHERE tenant_id=%s AND id=%s",
            (tenant, goal["id"]),
        )
    recovered, new_attempt = store.claim(tenant)
    assert new_attempt != old_attempt
    assert recovered["recovery_required"] is False


@pytest.mark.asyncio
async def test_native_crash_worker(engine_config, sample_agent_config):
    """Only the parent test enables this worker in its private database."""
    tenant = os.environ.get("RUNTIME_CRASH_TENANT")
    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if not tenant or "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("subprocess crash worker only")
    engine_config = replace(engine_config, tenant_id=tenant)
    sample_agent_config.id = "main"
    sample_agent_config.task_protocol = False
    sample_agent_config.difficulty_class = "simple"
    sample_agent_config.tools_allowed = ["get_pursuit_goal", "update_pursuit_goal"]
    sample_agent_config.model_fallbacks = []
    goal, attempt = store.claim(tenant)
    calls = 0

    async def provider(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            # The first native tool effect and its step must already be durable.
            with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM agent_run_steps s JOIN agent_runs r ON r.id=s.run_id WHERE r.tenant_id=%s AND s.tool_input->>'action'='progress'",
                    (tenant,),
                )
                assert cur.fetchone()[0] == 1
            assert store.control(tenant, goal["id"])["checkpoint"] == "Saved before crash"
            print("NATIVE_CRASH " + json.dumps({"attempt": attempt}), flush=True)
            os.kill(os.getpid(), signal.SIGKILL)
        state = store.control(tenant, goal["id"])
        return litellm.ModelResponse(
            model=sample_agent_config.model_primary,
            choices=[
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "before_crash",
                                "type": "function",
                                "function": {
                                    "name": "update_pursuit_goal",
                                    "arguments": json.dumps(
                                        {
                                            "goal_id": goal["id"],
                                            "version": state["version"],
                                            "action": "progress",
                                            "note": "Saved before crash",
                                            "next_action": "Read saved progress",
                                        }
                                    ),
                                },
                            }
                        ],
                    },
                }
            ],
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        )

    with (
        patch(
            "robothor.engine.config.load_agent_config_or_broken", return_value=sample_agent_config
        ),
        patch("litellm.acompletion", side_effect=provider),
    ):
        await GoalController(AgentRunner(engine_config), engine_config).execute(goal, attempt)
    pytest.fail("worker returned instead of reaching the crash point")
