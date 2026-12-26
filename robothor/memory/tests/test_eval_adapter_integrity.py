"""Calibrate judge-backed adapters. Separate local screens from published scores."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from robothor.memory import eval_bench as eb
from robothor.memory import eval_bench_data as data
from robothor.memory import eval_benchmarks_ext as ext
from robothor.memory import eval_hosted as eh
from robothor.memory.tests.test_eval_bench import _bench

JUDGE = "openai/gpt-4o-2024-08-06"


def panel(name):
    lib = _bench(20)
    return replace(
        lib,
        name=name,
        questions=tuple(
            replace(q, answer=f"signal-{i:02d}", question_type="expertise-accumulation")
            for i, q in enumerate(lib.questions)
        ),
    )


@pytest.mark.parametrize("score", [ext.ama_bench_score, ext.nolima_score])
@pytest.mark.parametrize(
    ("gold", "response"),
    [
        ("no", "It is not mentioned in the trajectory."),
        ("5", "it failed after 15 retries"),
        ("2", "12"),
        ("2", "2 or 3"),
        ("5", "-5"),
        ("12", "1.2"),
        ("yes", "yesterday"),
        ("yellow", "yellow, red or blue"),
    ],
)
def test_wrong_short_answer_gets_no_credit(score, gold, response):
    q = replace(_bench(1).questions[0], answer=gold)
    assert score(q, response) == 0
    assert score(q, gold) == 1


@pytest.mark.parametrize("score", [ext.ama_bench_score, ext.nolima_score])
def test_no_answer_requires_an_actual_abstention(score):
    q = replace(_bench(1).questions[0], abstention=True)
    assert score(q, "The build failed on an unknown host.") == 0
    assert score(q, "Unknown, but maybe 17.") == 0
    assert score(q, "Not mentioned in the trajectory.") == 1


@pytest.mark.parametrize(
    "response", ["yesterday", "no, not yes", "yes or no", "<think>yes</think> no"]
)
def test_v2_ambiguous_verdict_is_not_positive(response):
    assert not ext.longmemeval_v2_label(response)


@pytest.mark.asyncio
async def test_v2_uses_its_own_development_judge_and_prices_it():
    b = panel("longmemeval_v2")
    prompts = []

    async def judge(messages, **kwargs):
        text = messages[-1]["content"]
        prompts.append(text)
        gold = text.split("Correct Answer: ")[1].split("\n\n")[0]
        answer = text.split("Model Response: ")[1].split("\n\n")[0]
        return "yes" if gold in answer else "no"

    result = await eb.run_benchmark(
        b, systems=["no_memory"], chat=AsyncMock(return_value="answer"), judge_chat=judge
    )
    validation = result["judge_validation"]
    assert validation and validation["passed"]
    assert set(validation["development_ids"]) == {
        k for k, v in eb.dev_split(b.questions, seed=eb.DEFAULT_SPLIT_SEED).items() if v == "dev"
    }
    assert len(prompts) > len(b.questions)
    assert all("about accumulated expertise" in text for text in prompts)
    assert result["params"]["metric"] == "judge_accuracy"
    estimated = eb.estimate_run(
        b, b.questions, systems=["no_memory"], answer_models=[JUDGE], judge_model=JUDGE
    )
    assert estimated["cells"][0]["judge_input_tokens"] > 0
    assert estimated["cells"][0]["judge_cost_usd"] > 0


@pytest.mark.asyncio
async def test_v2_constant_judge_fails_closed():
    with pytest.raises(eb.EvalPreconditionError, match="failed validation"):
        await eb.run_benchmark(
            panel("longmemeval_v2"), systems=["no_memory"], chat=AsyncMock(return_value="yes")
        )


@pytest.mark.parametrize("name", ["ama_bench", "nolima", "longmemeval_v2"])
@pytest.mark.asyncio
async def test_local_scores_are_labelled_consistently(name):
    result = await eb.run_benchmark(
        panel(name),
        systems=["no_memory"],
        chat=AsyncMock(return_value="answer"),
        validate_judge=False,
    )
    assert result["params"]["metric"] == data.BENCHMARK_REGISTRY[name].scoring_mode
    assert result["params"]["metric"] == result["systems"]["no_memory"]["metric"]
    assert result["params"]["scoring_protocol"] == "local_approximation_v2"
    assert "local" in result["suite_id"]
    rendered = eb.format_bench_markdown(result).lower()
    assert "local approximation" in rendered
    if name != "longmemeval_v2":
        assert "judge accuracy" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("temperature", [0.7, None])
async def test_pinned_sampling_reaches_client_through_run_benchmark(monkeypatch, temperature):
    import litellm

    send = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="yes"))], usage=None
        )
    )
    monkeypatch.setattr(litellm, "acompletion", send)
    cfg = eh.EndpointConfig(
        model="openai/pinned-eval-model",
        api_base="https://gateway.example.invalid/v1",
        temperature=temperature,
    )
    await eb.run_benchmark(
        _bench(1), systems=["no_memory"], endpoint_config=cfg, validate_judge=False
    )
    assert send.await_count == 2
    for call in send.await_args_list:
        assert call.kwargs["api_base"] == cfg.api_base
        if temperature is None:
            assert "temperature" not in call.kwargs
        else:
            assert call.kwargs["temperature"] == temperature
