"""Calibrate judge-backed adapters. Separate local screens from published scores."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from robothor.memory import eval_bench as eb
from robothor.memory import eval_bench_data as data
from robothor.memory import eval_benchmarks_ext as ext
from robothor.memory import eval_diagnostics as ed
from robothor.memory import eval_hosted as eh
from robothor.memory import eval_systems as es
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
    version = "local_approximation_v3" if name == "longmemeval_v2" else "local_approximation_v5"
    assert result["params"]["scoring_protocol"] == version
    if name in ("ama_bench", "nolima"):
        assert (
            result["params"]["evidence_control_protocol"]
            == "conversation_v2_exact_unit_absence_full_history"
        )
    assert eb._judge_version(name) == version
    major = "v3" if name == "longmemeval_v2" else "v5"
    assert result["suite_id"] == f"memory-bench-{name}-local-{major}"
    rendered = eb.format_bench_markdown(result).lower()
    assert "local approximation" in rendered
    assert version in rendered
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


@pytest.mark.parametrize("score", [ext.ama_bench_score, ext.nolima_score])
@pytest.mark.parametrize(
    ("gold", "response", "accepted"),
    [
        ("8080", "The port was set to 8080.", True),
        ("blue", "The selected color is blue.", True),
        ("8080", "The port was 8000 or 8080.", False),
        ("8080", "The port was not set to 8080.", False),
        ("8080", "The port might be 8080.", False),
        ("8080", "The port was set to 8080.1.", False),
        ("8080", "The port was 8080 but is now 8000.", False),
        (
            "missing PORT env var",
            "It failed with exit code 2, because of a missing PORT env var.",
            True,
        ),
        ("missing PORT env var", "wrong secret, missing PORT env var", False),
        ("missing PORT env var", "wrong secret / missing PORT env var", False),
        ("missing PORT env var", "a wrong secret; missing PORT env var", False),
        ("missing PORT env var", "It may be a missing PORT env var.", False),
        ("missing PORT env var", "I cannot tell, but maybe a missing PORT env var.", False),
        (
            "missing PORT env var",
            "The deploy failed because of an invalid token and a missing PORT env var.",
            False,
        ),
        ("missing PORT env var", "It wasn't a missing PORT env var.", False),
        ("missing PORT env var", "It isn’t a missing PORT env var.", False),
        ("missing PORT env var", "I can't confirm it was a missing PORT env var.", False),
    ],
)
def test_declarative_answers_and_alternatives(score, gold, response, accepted):
    q = replace(_bench(1).questions[0], answer=gold)
    assert score(q, response) == float(accepted)


@pytest.mark.parametrize("score", [ext.ama_bench_score, ext.nolima_score])
@pytest.mark.parametrize(
    ("response", "accepted"),
    [
        ("The database password is not mentioned in the trajectory.", True),
        ("It is not mentioned in the context passages.", True),
        ("The value is not mentioned, but I think it is blue.", False),
        ("The color is blue and the size is not mentioned.", False),
        ("It is not mentioned in the context passages. Probably red.", False),
    ],
)
def test_complete_abstention_without_an_alternative(score, response, accepted):
    q = replace(_bench(1).questions[0], abstention=True)
    assert score(q, response) == float(accepted)


@pytest.mark.parametrize("prompt", [ext.ama_bench_answer_prompt, ext.nolima_answer_prompt])
def test_reader_asks_for_a_single_answer_or_exact_abstention(prompt):
    value = prompt("Which value?", ())
    assert "only the answer" in value and '"Not mentioned"' in value


@pytest.mark.parametrize("suite", ["ama_bench", "nolima"])
def test_evidence_ceiling_excludes_unrelated_context_and_reports_a_retrieval_miss(tmp_path, suite):
    if suite == "ama_bench":
        source = [
            {
                "trajectory_id": "run-a",
                "steps": [
                    {"step_id": "s1", "content": "A long unrelated observation."},
                    {"step_id": "s2", "observation": "The port was 8080."},
                    {"step_id": "s3", "content": "Another unrelated observation."},
                ],
                "qa": [
                    {
                        "question_id": "q1",
                        "question": "Which port?",
                        "answer": "8080",
                        "evidence_steps": ["s2"],
                    }
                ],
            }
        ]
    else:
        source = [
            {
                "id": "case-a",
                "haystack": ["Unrelated start.", "The port was 8080.", "Unrelated end."],
                "needle": "The port was 8080.",
                "question": "Which port?",
                "answer": "8080",
            }
        ]
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(source))
    bench = data.load_benchmark(suite, path)
    question = bench.questions[0]
    evidence = es.BenchmarkBoundSystem(evidence_only=True).from_benchmark(bench, question)
    full = es.BenchmarkBoundSystem(evidence_only=False).from_benchmark(bench, question)
    assert len(evidence.items) == 1
    assert len(full.items) == 3
    assert evidence.items[0].id != full.items[0].id
    missing = [{"id": full.items[0].id, "text": full.items[0].text}]
    assert eb.evidence_recall(question, missing) == 0.0
    assert (
        ed.classify_failure(
            {
                "score": 0,
                "question_type": "exact_lookup",
                "evidence_recall": 0.0,
                "answer_turns_complete": False,
            }
        )
        == "retrieval_miss"
    )


def test_trajectory_question_ids_are_scoped_and_numeric_gold_is_preserved(tmp_path):
    path = tmp_path / "trajectories.json"
    path.write_text(
        json.dumps(
            [
                {
                    "trajectory_id": tid,
                    "steps": [{"step_id": "s1", "content": "Answer is 0."}],
                    "qa": [
                        {
                            "question_id": "q1",
                            "question": "How many?",
                            "answer": 0,
                            "evidence_steps": ["s1"],
                        }
                    ],
                }
                for tid in ("one", "two")
            ]
        )
    )
    bench = data.load_benchmark("ama_bench", path)
    assert [q.id for q in bench.questions] == ["one:q1", "two:q1"]
    assert [q.answer for q in bench.questions] == ["0", "0"]


@pytest.mark.parametrize("suite", ["ama_bench", "nolima"])
def test_missing_evidence_labels_fail_before_scoring(tmp_path, suite):
    source = (
        [
            {
                "trajectory_id": "run-a",
                "steps": [{"step_id": "s1", "content": "Answer."}],
                "qa": [{"question": "What?", "answer": "Answer"}],
            }
        ]
        if suite == "ama_bench"
        else [{"id": "case-a", "haystack": ["Answer."], "question": "What?", "answer": "Answer"}]
    )
    path = tmp_path / "unlabelled.json"
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="evidence|needle"):
        data.load_benchmark(suite, path)


def test_malformed_present_date_is_not_replaced_by_file_order(tmp_path):
    path = tmp_path / "v2.json"
    path.write_text(
        json.dumps(
            [
                {
                    "question": "Current instruction?",
                    "answer": False,
                    "sessions": [
                        {"date": "2026/04/03", "turns": [{"content": "new"}]},
                        {"date": "2026-03-01", "turns": [{"content": "old"}]},
                    ],
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="date|timestamp"):
        data.load_benchmark("longmemeval_v2", path)


@pytest.mark.parametrize("suite", ["ama_bench", "nolima"])
def test_abstention_control_keeps_history_needed_to_establish_absence(tmp_path, suite):
    if suite == "ama_bench":
        source = [
            {
                "trajectory_id": "run-a",
                "steps": [{"step_id": "s1", "content": "No password is listed."}],
                "qa": [
                    {"question": "Which password?", "answer": "Not mentioned", "abstention": True}
                ],
            }
        ]
    else:
        source = [
            {
                "id": "case-a",
                "haystack": ["No password is listed."],
                "question": "Which password?",
                "answer": "Not mentioned",
                "abstention": True,
            }
        ]
    path = tmp_path / "absent.json"
    path.write_text(json.dumps(source))
    bench = data.load_benchmark(suite, path)
    q = bench.questions[0]
    full = es.BenchmarkBoundSystem(evidence_only=False).from_benchmark(bench, q)
    evidence = es.BenchmarkBoundSystem(evidence_only=True).from_benchmark(bench, q)
    assert full.items
    assert evidence.items == full.items


@pytest.mark.parametrize("suite", ["longmemeval_v2", "nolima"])
def test_boolean_and_numeric_gold_survive_valid_loader(tmp_path, suite):
    if suite == "longmemeval_v2":
        source = [
            {
                "question": "Enabled?",
                "answer": False,
                "sessions": [
                    {"date": "2026-03-01", "turns": [{"content": "Disabled", "has_answer": True}]}
                ],
            }
        ]
        expected = "False"
    else:
        source = [
            {
                "id": "case-a",
                "haystack": ["Count is 0."],
                "needle": "Count is 0.",
                "question": "How many?",
                "answer": 0,
            }
        ]
        expected = "0"
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(source))
    assert data.load_benchmark(suite, path).questions[0].answer == expected


@pytest.mark.parametrize("suite", ["ama_bench", "nolima", "longmemeval_v2"])
def test_duplicate_histories_cannot_replace_context_before_scoring(tmp_path, suite):
    path = tmp_path / "duplicate.json"
    record = {
        "trajectory_id": "t",
        "steps": [{"step_id": "s", "content": "Answer."}],
        "qa": [{"question": "What?", "answer": "Answer", "evidence_steps": ["s"]}],
        "question_id": "q",
        "question": "What?",
        "answer": "Answer",
        "haystack": ["Answer."],
        "needle": "Answer.",
        "sessions": [{"turns": [{"content": "Answer.", "has_answer": True}]}],
    }
    path.write_text(json.dumps([record, record]))
    with pytest.raises(ValueError, match="duplicate history"):
        data.load_benchmark(suite, path)


@pytest.mark.parametrize("other_tid,other_qid", [("t", "s:q"), ("t:s", "q")])
def test_history_scoped_question_cache_keys_cannot_alias(tmp_path, other_tid, other_qid):
    question = {"question": "What?", "answer": "Answer", "evidence_steps": ["s"]}
    steps = [{"step_id": "s", "content": "Answer."}]
    first = {"trajectory_id": "t", "steps": steps, "qa": [{**question, "id": "s:q"}]}
    records = [first]
    other = {**question, "id": other_qid}
    if other_tid == "t":
        first["qa"].append(other)
    else:
        records.append({"trajectory_id": other_tid, "steps": steps, "qa": [other]})
    path = tmp_path / "questions.json"
    path.write_text(json.dumps(records))
    with pytest.raises(ValueError, match="duplicate question"):
        data.load_benchmark("ama_bench", path)


def test_repeated_session_id_cannot_broaden_an_evidence_control(tmp_path):
    path = tmp_path / "sessions.json"
    sessions = [{"id": "s", "turns": [{"content": text}]} for text in ("first", "unrelated")]
    path.write_text(
        json.dumps(
            [
                {
                    "question": "What?",
                    "answer": "first",
                    "answer_session_ids": ["s"],
                    "sessions": sessions,
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="duplicate session"):
        data.load_benchmark("longmemeval_v2", path)


def test_trajectory_name_cannot_create_an_abstention(tmp_path):
    path = tmp_path / "trajectory.json"
    path.write_text(
        json.dumps(
            [
                {
                    "trajectory_id": "task_abstract_01",
                    "steps": [{"step_id": "s1", "content": "Value is 47."}],
                    "qa": [
                        {
                            "question_id": "q1",
                            "question": "Value?",
                            "answer": 47,
                            "evidence_steps": ["s1"],
                        }
                    ],
                }
            ]
        )
    )
    question = data.load_benchmark("ama_bench", path).questions[0]
    assert not question.abstention
    assert question.evidence_turn_ids == ("task_abstract_01#0a",)
    assert ext.ama_bench_score(question, "47") == 1


@pytest.mark.parametrize("delimiter", [" ", "\n\n"])
def test_nolima_string_history_supplies_just_the_answer_span_to_the_control(tmp_path, delimiter):
    path = tmp_path / "document.json"
    needle = "The compass is inside the tin."
    content = delimiter.join(["Ignore the noise.", needle, "Other unrelated details."])
    path.write_text(
        json.dumps(
            [
                {
                    "id": "task",
                    "haystack": content,
                    "question": "Where?",
                    "needle": needle,
                    "answer": "tin",
                }
            ]
        )
    )
    benchmark = data.load_benchmark("nolima", path)
    q = benchmark.questions[0]
    evidence = es.BenchmarkBoundSystem(evidence_only=True).from_benchmark(benchmark, q)
    assert [item.text for item in evidence.items] == ["User: " + needle]
    same_session = [{"id": evidence.items[0].id, "text": "Ignore the noise."}]
    assert eb.evidence_recall(q, same_session) == 0
    covering = [{"id": "other#0u", "text": content}]
    assert eb.evidence_recall(q, covering) == 1


@pytest.mark.parametrize("suite", ["ama_bench", "nolima"])
def test_labelled_adapter_context_keys_exclude_prior_fragment_ingest(tmp_path, suite):
    bench = panel(suite)
    question = bench.questions[0]
    legacy = eb._key(
        bench.name, bench.variant, bench.sha256, "segments", 300, "recall", question.id
    )
    assert eb.context_base(bench, "segments", 300, "recall", question) != legacy
