"""Current-run provider usage remains distinct from estimates and missing data."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from robothor.engine.llm_attempts import (
    LLMAttempt,
    describe_completion,
    estimate_missing_usage,
    record_attempt_steps,
)
from robothor.engine.run_finalizer import RunFinalizationMixin
from robothor.engine.run_llm_calls import LLMCallMixin
from robothor.engine.run_usage import client_call_attributes, run_token_telemetry
from robothor.engine.session import AgentSession
from robothor.engine.telemetry import TraceContext


def response(*, prompt=None, output=None, cached=None, estimated=False):
    detail = SimpleNamespace(cached_tokens=cached) if cached is not None else None
    usage = SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=output,
        prompt_tokens_details=detail,
    )
    return SimpleNamespace(
        model="example-model",
        usage=usage,
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(
                    content="ok",
                    tool_calls=None,
                ),
            )
        ],
        model_extra={"provider_metadata": {"usage_estimated": estimated}},
    )


def test_provider_estimate_and_missing_cache_survive_ordinary_and_stream_rebuild():
    measured_zero = response(prompt=0, output=0, cached=0)
    assert describe_completion(measured_zero).cached_tokens == 0
    assert describe_completion(measured_zero).estimated is False
    assert describe_completion(response(prompt=100, output=4)).cached_tokens is None
    assert describe_completion(response(prompt=100, output=4, cached=0, estimated=True)).estimated

    rebuilt = response(prompt=100, output=4, cached=0)
    chunk = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=100,
            usage_estimated=True,
        )
    )
    assert (
        estimate_missing_usage(rebuilt, [chunk], [{"role": "user", "content": "sample"}]) is rebuilt
    )
    assert describe_completion(rebuilt).estimated is True


def test_session_keeps_missing_zero_and_failed_retry_separate():
    session = AgentSession("example-agent")
    missing = session.record_llm_call(
        "example-model", input_tokens=None, output_tokens=None, cache_read_tokens=None
    )
    zero = session.record_llm_call(
        "example-model", input_tokens=0, output_tokens=0, cache_read_tokens=0
    )
    estimated = session.record_llm_call(
        "example-model",
        input_tokens=100,
        input_tokens_estimated=True,
        output_tokens=4,
        cache_read_tokens=20,
    )
    record_attempt_steps(
        session,
        [
            LLMAttempt(
                "example-model",
                "empty",
                12,
                input_tokens=40,
                output_tokens=0,
                cached_tokens=10,
                input_tokens_estimated=True,
            )
        ],
    )
    assert missing.cache_read_tokens is None and missing.input_tokens is None
    assert zero.cache_read_tokens == 0 and zero.input_tokens == 0
    assert estimated.input_tokens_estimated is True
    assert session.run.input_tokens == 100 and session.run.cache_read_tokens == 20
    assert session.run.steps[-1].error_message and session.run.steps[-1].cache_read_tokens == 10
    assert session.run.steps[-1].input_tokens_estimated is True


def test_run_and_client_spans_hide_ratio_on_partial_or_estimated_prompt():
    session = AgentSession("example-agent")
    session.record_llm_call(
        "example-model", input_tokens=100, output_tokens=10, cache_read_tokens=0
    )
    session.record_llm_call(
        "example-model",
        input_tokens=80,
        input_tokens_estimated=True,
        output_tokens=5,
        cache_read_tokens=30,
    )
    session.record_llm_call(
        "example-model", input_tokens=70, output_tokens=5, cache_read_tokens=None
    )
    attrs, event = run_token_telemetry(session.run)
    assert event["prompt_usage_observed_calls"] == 2
    assert event["prompt_usage_estimated_calls"] == 1
    assert event["cache_read_observed_calls"] == 2
    assert event["cache_read_missing_calls"] == 1
    assert event["input_tokens"] == 250  # budget lower bound includes the estimate
    assert event["input_tokens_observed"] == 170
    assert event["cache_hit_ratio"] is None
    assert "gen_ai.usage.cache_hit_ratio" not in attrs
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "gen_ai.usage.cache_read_input_tokens" not in attrs

    estimate_attrs = client_call_attributes(
        response(prompt=80, output=5, cached=30, estimated=True), "fallback"
    )
    assert estimate_attrs["llm.prompt_tokens_estimated"] is True
    assert "gen_ai.usage.input_tokens" not in estimate_attrs
    assert "gen_ai.usage.cache_hit_ratio" not in estimate_attrs
    assert estimate_attrs["gen_ai.usage.cache_read_input_tokens"] == 30


def test_complete_measured_zero_reaches_matching_run_span_and_event():
    session = AgentSession("example-agent")
    session.record_llm_call("example-model", input_tokens=100, output_tokens=0, cache_read_tokens=0)
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_hit_ratio"] == 0.0
    assert attrs["gen_ai.usage.cache_read_input_tokens"] == 0
    assert attrs["gen_ai.usage.cache_hit_ratio"] == 0.0
    assert (
        client_call_attributes(response(prompt=100, output=0, cached=0), "fallback")[
            "gen_ai.usage.cache_hit_ratio"
        ]
        == 0.0
    )

    trace = TraceContext(run_id=session.run.id, agent_id="example-agent")
    trace.publish_metrics = MagicMock()
    RunFinalizationMixin._publish_run_telemetry(trace, session.run)
    span = next(item for item in trace.spans if item.name == "run_summary")
    emitted = trace.publish_metrics.call_args.args[0]
    assert span.attributes["gen_ai.usage.cache_hit_ratio"] == emitted["cache_hit_ratio"] == 0.0
    assert emitted["cache_read_observed_calls"] == 1
    assert emitted["cache_read_missing_calls"] == 0


def test_aggregate_only_compatibility_does_not_claim_observed_calls():
    session = AgentSession("example-agent")
    session.run.input_tokens = 100
    session.run.cache_read_tokens = 20
    attrs, event = run_token_telemetry(session.run)
    assert attrs["run.usage_source"] == event["usage_source"] == "aggregate_only"
    assert event["input_tokens_observed"] is None
    assert event["cache_read_tokens_observed"] is None
    assert event["prompt_usage_observed_calls"] == 0


def test_redis_stream_omits_unknown_ratio_but_keeps_coverage():
    trace = TraceContext(run_id="synthetic-run", agent_id="example-agent")
    fields = trace._stream_fields(
        {
            "status": "completed",
            "usage_source": "successful_steps",
            "cache_read_tokens": 0,
            "cache_hit_ratio": None,
            "cache_read_observed_calls": 0,
            "cache_read_missing_calls": 1,
            "prompt_usage_observed_calls": 1,
            "prompt_usage_estimated_calls": 0,
        }
    )
    assert "cache_hit_ratio" not in fields
    assert fields["cache_read_tokens"] == "0"
    assert fields["cache_read_missing_calls"] == "1"
    assert fields["usage_source"] == "successful_steps"


@pytest.mark.asyncio
async def test_ordinary_provider_estimate_reaches_step_and_client_span():
    class Runner(LLMCallMixin):
        @property
        def _active_watchdog(self):
            return None

        async def _do_llm_call(self, *_args, **_kwargs):
            return response(prompt=100, output=5, cached=20, estimated=True)

        def _response_cost(self, **_kwargs):
            return 0.0

    session = AgentSession("example-agent")
    trace = TraceContext(run_id=session.run.id, agent_id="example-agent")
    await Runner()._llm_call_and_record(session, ["example-model"], [], None, set(), 0.0, trace)
    assert session.run.steps[-1].input_tokens_estimated is True
    client = next(item for item in trace.spans if item.name == "llm_call")
    assert client.attributes["llm.prompt_tokens_estimated"] is True
    assert "gen_ai.usage.input_tokens" not in client.attributes
    assert client.attributes["gen_ai.usage.cache_read_input_tokens"] == 20


@pytest.mark.asyncio
async def test_stream_provider_estimate_survives_rebuilt_usage():
    from robothor.engine.tests.test_streamed_usage import (
        _chunk,
        _llm_step,
        _openai_usage,
        _streamed,
    )

    usage_chunk = _chunk(choices=False, usage=_openai_usage())
    usage_chunk.usage.usage_estimated = True
    session, _sent = await _streamed(
        "openai/gpt-6-luna", [_chunk("ok", finish="stop"), usage_chunk]
    )
    step = _llm_step(session)
    assert step.input_tokens == 1200
    assert step.input_tokens_estimated is True
    assert step.cache_read_tokens == 300


@pytest.mark.parametrize(("prompt", "cached"), [(0, 0), (15, 20)])
def test_undefined_or_impossible_cache_fraction_is_not_a_measured_ratio(prompt, cached):
    session = AgentSession("example-agent")
    session.record_llm_call(
        "example-model", input_tokens=prompt, output_tokens=5, cache_read_tokens=cached
    )
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_hit_ratio"] is None
    assert "gen_ai.usage.cache_hit_ratio" not in attrs
    client = client_call_attributes(response(prompt=prompt, cached=cached), "example-model")
    assert "gen_ai.usage.cache_hit_ratio" not in client


def test_bad_pair_is_not_hidden_by_a_later_uncached_prompt():
    session = AgentSession("example-agent")
    session.record_llm_call("example-model", input_tokens=15, cache_read_tokens=20)
    session.record_llm_call("example-model", input_tokens=100, cache_read_tokens=0)
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_hit_ratio"] is None
    assert "gen_ai.usage.cache_hit_ratio" not in attrs


def test_run_ratio_uses_the_measured_pair_instead_of_an_outdated_budget_counter():
    session = AgentSession("example-agent")
    session.record_llm_call("example-model", input_tokens=10, cache_read_tokens=4)
    session.run.input_tokens = 0
    session.run.cache_read_tokens = 0
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_hit_ratio"] == attrs["gen_ai.usage.cache_hit_ratio"] == 0.4


def test_only_failed_attempts_have_no_successful_cache_ratio():
    session = AgentSession("example-agent")
    record_attempt_steps(session, [LLMAttempt("example-model", "empty", 2, input_tokens=21)])
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_hit_ratio"] is None
    assert "gen_ai.usage.cache_hit_ratio" not in attrs


def test_conflicting_reported_hit_counts_have_unknown_coverage():
    result = response(prompt=100, cached=10)
    result.usage.cache_read_input_tokens = 90
    assert describe_completion(result).cached_tokens is None
    assert "gen_ai.usage.cache_hit_ratio" not in client_call_attributes(result, "default")


@pytest.mark.parametrize("malformed", [False, -1, "8"])
def test_invalid_step_cache_counts_cannot_corrupt_the_run_summary(malformed):
    session = AgentSession("example-agent")
    step = session.record_llm_call("example-model", input_tokens=30, cache_read_tokens=2)
    step.cache_read_tokens = malformed
    attrs, event = run_token_telemetry(session.run)
    assert event["cache_read_missing_calls"] == 1
    assert event["cache_hit_ratio"] is None
    assert "gen_ai.usage.cache_hit_ratio" not in attrs


def test_mixed_provider_run_keeps_observed_cache_lower_bound_in_storage(monkeypatch):
    session = AgentSession("example-agent")
    session.record_llm_call("example-model", input_tokens=100, cache_read_tokens=75)
    session.record_llm_call("fallback", input_tokens=80, cache_read_tokens=None)
    persist = MagicMock()
    monkeypatch.setattr("robothor.engine.run_finalizer.update_run", persist)
    monkeypatch.setattr("robothor.engine.run_finalizer.create_steps_batch", MagicMock())
    finalizer = RunFinalizationMixin()
    monkeypatch.setattr(finalizer, "_update_task_for_run", MagicMock())
    finalizer._persist_run_sync(session.run)
    attrs, event = run_token_telemetry(session.run)
    assert (
        persist.call_args.kwargs["cache_read_tokens"] == event["cache_read_tokens_observed"] == 75
    )
    assert event["cache_read_missing_calls"] == 1
    assert "gen_ai.usage.cache_read_input_tokens" not in attrs
    assert "gen_ai.usage.cache_hit_ratio" not in attrs


def test_cache_creation_reaches_summary_without_implying_a_cache_hit_rate():
    session = AgentSession("example-agent")
    session.record_llm_call("example-model", input_tokens=100, cache_creation_tokens=25)
    trace = TraceContext(run_id=session.run.id, agent_id="example-agent")
    trace.publish_metrics = MagicMock()
    RunFinalizationMixin._publish_run_telemetry(trace, session.run)
    span = next(item for item in trace.spans if item.name == "run_summary")
    emitted = trace.publish_metrics.call_args.args[0]
    assert span.attributes["gen_ai.usage.cache_creation_input_tokens"] == 25
    assert emitted["cache_creation_tokens"] == 25
    assert "gen_ai.usage.cache_hit_ratio" not in span.attributes
    assert emitted["cache_hit_ratio"] is None


@pytest.mark.asyncio
async def test_plan_alignment_check_preserves_cache_and_missing_usage():
    from robothor.engine.plan_integrity import check_alignment

    class _AlignRunner:
        def __init__(self, reply):
            self._reply = reply

        async def _call_llm(self, *_args, **_kwargs):
            return self._reply

    aligned = response(prompt=100, output=10, cached=40)
    aligned.choices[0].message.content = "ALIGNED"
    session = AgentSession("example-agent")
    session.record_llm_call(
        "example-model", input_tokens=100, output_tokens=20, cache_read_tokens=60
    )
    assert await check_alignment(_AlignRunner(aligned), session, ["example-model"], "plan") is True

    attrs, event = run_token_telemetry(session.run)
    assert event["cache_read_observed_calls"] == 2
    assert event["cache_read_missing_calls"] == 0
    assert event["cache_hit_ratio"] == attrs["gen_ai.usage.cache_hit_ratio"] == 0.5

    missing = response(prompt=None, output=None, cached=None)
    missing.choices[0].message.content = "ALIGNED"
    session_missing = AgentSession("example-agent")
    assert (
        await check_alignment(_AlignRunner(missing), session_missing, ["example-model"], "plan")
        is True
    )
    step = session_missing.run.steps[-1]
    assert step.input_tokens is None
    assert step.output_tokens is None
    assert step.cache_read_tokens is None


@pytest.mark.asyncio
async def test_stream_without_provider_usage_does_not_mark_output_or_cache_as_measured():
    from robothor.engine.tests.test_streamed_usage import _chunk, _llm_step, _streamed

    session, _sent = await _streamed(
        "openai/gpt-6-luna", [_chunk("hel"), _chunk("lo", finish="stop")]
    )
    step = _llm_step(session)
    assert step.input_tokens_estimated is True
    assert step.output_tokens is None
    assert step.cache_read_tokens is None

    attrs, event = run_token_telemetry(session.run)
    assert event["completion_usage_observed_calls"] == 0
    assert event["completion_usage_missing_calls"] == 1
    assert event["cache_read_observed_calls"] == 0
    assert "gen_ai.usage.output_tokens" not in attrs
    assert "gen_ai.usage.cache_read_input_tokens" not in attrs
    assert "gen_ai.usage.cache_hit_ratio" not in attrs
