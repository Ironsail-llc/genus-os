"""Planning and replanning use the run's inference ledger, without adding turns."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.models import AgentConfig, RunStatus, StepType
from robothor.engine.planner import PlanResult
from robothor.engine.run_replan import maybe_replan
from robothor.engine.runner import AgentRunner
from robothor.engine.scratchpad import Scratchpad
from robothor.engine.session import AgentSession

PLAN = json.dumps({"plan": [{"step": 1, "action": "Read the record", "tool": ""}]})


def _reply(content: str, cached: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=None), finish_reason="stop"
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=50,
            prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
        ),
    )


def _config() -> AgentConfig:
    return AgentConfig(
        id="accounting",
        name="Accounting",
        model_primary="test-model",
        planning_enabled=True,
        planning_model="planning-model",
        task_protocol=False,
    )


@pytest.mark.asyncio
async def test_a_completed_run_keeps_both_calls_and_the_answering_model(engine_config, mock_db):
    import litellm

    runner = AgentRunner(engine_config)
    response = litellm.ModelResponse(
        model="test-model",
        choices=[{"message": {"role": "assistant", "content": "Done."}, "finish_reason": "stop"}],
        usage={"prompt_tokens": 21, "completion_tokens": 7, "total_tokens": 28},
    )
    with (
        patch(
            "robothor.engine.planner.pooled_acompletion", AsyncMock(return_value=_reply(PLAN, 40))
        ) as plan,
        patch("litellm.acompletion", AsyncMock(return_value=response)) as answer,
        patch.object(runner.registry, "build_for_agent", return_value=[]),
        patch.object(runner.registry, "get_tool_names", return_value=[]),
    ):
        run = await runner.execute("accounting", "Check the record", agent_config=_config())

    plan.assert_awaited_once()
    answer.assert_awaited_once()
    assert run.status == RunStatus.COMPLETED
    assert (run.input_tokens, run.output_tokens, run.cache_read_tokens) == (121, 57, 40)
    assert run.model_used == "test-model"
    assert run.models_attempted == ["test-model"]
    calls = [s for s in run.steps if s.step_type == StepType.LLM_CALL]
    assert [s.model for s in calls] == ["planning-model", "test-model"]
    assert calls[0].cache_read_tokens == 40
    assert calls[0].tool_input is None and calls[0].tool_output is None


async def _revise(session: AgentSession, replies: list[object]) -> None:
    with (
        patch("robothor.engine.planner.should_replan", return_value=True),
        patch("robothor.engine.planner.pooled_acompletion", AsyncMock(side_effect=replies)) as call,
    ):
        result = await maybe_replan(
            session,
            _config(),
            plan_result=PlanResult(success=True),
            scratchpad=Scratchpad(),
            escalation=object(),
            models=["test-model", "fallback-model"],
            replan_count=0,
            readonly_mode=False,
            hook_registry=None,
        )
    assert result.replan_count == 1
    assert call.await_count == len(replies)


@pytest.mark.asyncio
async def test_invalid_planning_reply_still_consumed_tokens_before_fallback():
    session = AgentSession("accounting")
    session.record_llm_call("answer-model", 7, 2)
    first = _reply("invalid plan")
    first.usage.usage_estimated = True
    first.usage.cost = 0.01
    second = _reply(PLAN, 0)
    second.model = "served-planner"
    second.usage.cost = 0.03
    second.usage.cache_creation_input_tokens = 9
    await _revise(session, [first, second])

    run = session.run
    assert (run.input_tokens, run.output_tokens, run.cache_creation_tokens) == (207, 102, 9)
    assert run.total_cost_usd == pytest.approx(0.04)
    assert session.check_budget(max_cost_usd=0.035) == "exhausted"
    # No answering-model price has been observed yet.
    assert session.project_next_call_cost() == 0.0
    assert run.model_used == "answer-model" and run.models_attempted == ["answer-model"]
    _, discarded, accepted = run.steps
    assert discarded.model == "planning-model" and accepted.model == "served-planner"
    assert discarded.input_tokens_estimated and not accepted.input_tokens_estimated
    assert discarded.cache_read_tokens is None and accepted.cache_read_tokens == 0
    assert all(step.duration_ms is not None for step in (discarded, accepted))
    assert len(session.messages) == 1
    assert "invalid plan" not in str(session.messages)


@pytest.mark.asyncio
async def test_cheap_replan_does_not_discount_the_next_answer_at_the_hard_limit():
    session = AgentSession("accounting")
    session.record_llm_call("answer-model", 600, 75)
    session.record_step_cost(0.22)
    session.run.total_cost_usd = 0.22
    reply = _reply(PLAN)
    reply.usage.cost = 0.01
    await _revise(session, [reply])

    assert session.run.total_cost_usd == pytest.approx(0.23)
    assert session.project_next_call_cost() == pytest.approx(0.22)
    assert session.run.total_cost_usd + session.project_next_call_cost() > 0.40


@pytest.mark.asyncio
async def test_missing_usage_stays_unknown_and_a_transient_error_does_not_invent_tokens():
    session = AgentSession("accounting")
    reply = _reply(PLAN)
    reply.usage = None
    await _revise(session, [TimeoutError(), reply])

    assert (session.run.input_tokens, session.run.output_tokens) == (0, 0)
    assert not session.run.model_used and not session.run.models_attempted
    steps = [s for s in session.run.steps if s.model == "fallback-model"]
    assert len(steps) == 1
    step = steps[0]
    assert step.input_tokens is None and step.output_tokens is None
    assert step.cache_read_tokens is None


@pytest.mark.asyncio
async def test_unparseable_shape_keeps_billed_usage_without_a_retry_verdict():
    from robothor.engine.llm_attempts import describe_completion
    from robothor.engine.run_usage import run_token_telemetry

    session = AgentSession("accounting")
    reply = _reply("", 20)
    reply.choices = []
    shape = describe_completion(reply)
    assert not shape.parsed and not shape.no_answer
    await _revise(session, [reply, _reply(PLAN, 0)])

    assert (session.run.input_tokens, session.run.output_tokens) == (200, 100)
    assert session.run.cache_read_tokens == 20
    attrs, usage = run_token_telemetry(session.run)
    assert attrs["gen_ai.usage.input_tokens"] == 200
    assert usage["cache_hit_ratio"] == pytest.approx(0.1)


@pytest.mark.asyncio
async def test_recording_failure_does_not_retry_the_provider():
    session = AgentSession("accounting")
    with patch.object(session, "record_llm_call", side_effect=ValueError):
        await _revise(session, [_reply(PLAN)])
