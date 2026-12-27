"""Labelled trajectory evidence must come from the delivered source step."""

from __future__ import annotations

from robothor.memory import eval_bench as bench
from robothor.memory import eval_bench_data as data
from robothor.memory import eval_diagnostics as diagnostics
from robothor.memory import segments, turn_windows
from robothor.secrets.redaction import redact


def _question(step: str) -> data.BenchQuestion:
    return data.BenchQuestion(
        "trajectory-1:q",
        "trajectory-1",
        "causal-trace",
        "What happened?",
        "ready",
        evidence_sessions=("trajectory-1",),
        evidence_turns=(step,),
        evidence_turn_ids=("trajectory-1#7a",),
        evidence_unit="step",
    )


def _pieces(step: str, *, turn: str = "trajectory-1#7a") -> list[dict[str, str]]:
    split = segments._split_long(segments.Turn(7, "assistant", redact(step)))
    return [
        {"id": f"{turn}#{n}", "text": f"Assistant: {piece.text}"} for n, piece in enumerate(split)
    ]


def test_long_step_requires_every_piece_of_the_same_source_turn() -> None:
    step = "[step-seven] Observation: " + " ".join(f"sample{i:04d}" for i in range(950))
    items = _pieces(step)
    assert len(items) > 1
    assert bench.evidence_recall(_question(step), items) == 1.0
    assert bench.evidence_recall(_question(step), items[:-1]) == 0.0
    other_turn = [items[0], {**items[1], "id": "trajectory-1#8a#1"}]
    assert bench.evidence_recall(_question(step), other_turn) == 0.0
    assert (
        diagnostics.classify_failure(
            {
                "score": 0,
                "question_type": "causal-trace",
                "evidence_recall": 1.0,
                "answer_turns_complete": True,
            }
        )
        == "answer_error"
    )


def test_redacted_step_counts_only_with_label_and_substantive_source_text() -> None:
    step = (
        "[step-seven] Observation: API_KEY=sk-ABCDEFGHIJKLMNOPQRST "
        "The build status returned READY at 09:10 from the staging host."
    )
    items = _pieces(step)
    assert "sk-ABC" not in items[0]["text"]
    assert bench.evidence_recall(_question(step), items) == 1.0
    assert (
        bench.evidence_recall(
            _question(step),
            [
                {"id": "trajectory-2#7a", "text": items[0]["text"]},
            ],
        )
        == 0.0
    )
    generic = "[step-seven] Observation: API_KEY=sk-ABCDEFGHIJKLMNOPQRST"
    assert bench.evidence_recall(_question(generic), _pieces(generic)) == 0.0


def test_short_step_still_requires_whole_labelled_text() -> None:
    step = "[step-seven] Observation: The repair returned READY at 09:10."
    assert bench.evidence_recall(_question(step), _pieces(step)) == 1.0
    assert (
        bench.evidence_recall(
            _question(step),
            [
                {"id": "trajectory-1#7a", "text": "Assistant: [step-seven] Observation: READY"},
            ],
        )
        == 0.0
    )


def test_actual_overlapping_windows_require_complete_labelled_turn() -> None:
    step = "[step-seven] Observation: " + " ".join(f"signal{i:04d}" for i in range(950))
    windows = turn_windows.turn_windows([segments.Turn(7, "assistant", step)])
    assert len(windows) > 2
    items = [
        {
            "id": f"trajectory-1#7a#{n}",
            "text": window.text,
            "meta": {"start_turn_id": "trajectory-1#7a", "end_turn_id": "trajectory-1#7a"},
        }
        for n, window in enumerate(windows)
    ]
    assert bench.evidence_recall(_question(step), items) == 1.0
    assert bench.evidence_recall(_question(step), items[:-1]) == 0.0
    first = {**items[0], "id": "trajectory-1#6u"}
    assert bench.evidence_recall(_question(step), [first, *items[1:]]) == 1.0


def test_same_text_in_another_turn_is_not_the_labelled_source() -> None:
    step = "[step-seven] Observation: The repair returned READY at 09:10."
    echoed = [{"id": "trajectory-1#8a", "text": "Assistant: " + step}]
    assert bench.evidence_recall(_question(step), echoed) == 0.0
    alleged_span = [
        {
            **echoed[0],
            "meta": {
                "start_turn_id": "trajectory-1#8a",
                "end_turn_id": "trajectory-1#8a",
            },
        }
    ]
    assert bench.evidence_recall(_question(step), alleged_span) == 0.0
    forged_id = [{**echoed[0], "id": "trajectory-1#7a", "meta": alleged_span[0]["meta"]}]
    assert bench.evidence_recall(_question(step), forged_id) == 0.0
    missing_end = [
        {
            **echoed[0],
            "id": "trajectory-1#7a",
            "meta": {
                "start_turn_id": "trajectory-1#7a",
            },
        }
    ]
    assert bench.evidence_recall(_question(step), missing_end) == 0.0


def test_mixed_trajectory_steps_use_exact_stored_exchange_positions(tmp_path):
    import json

    from robothor.memory.eval_systems import BenchmarkBoundSystem

    raw = [
        {"role": role, "step_id": str(i), "content": f"Checkpoint {i}."}
        for i, role in enumerate(("user", "assistant", "assistant", "user", "user", "assistant"))
    ]
    path = tmp_path / "trajectory.json"
    path.write_text(
        json.dumps(
            [
                {
                    "trajectory_id": "task#17",
                    "steps": raw,
                    "qa": [
                        {
                            "question": "Which?",
                            "answer": "last",
                            "evidence_steps": ["1", "2", "3", "5"],
                        }
                    ],
                }
            ]
        )
    )
    corpus = data.load_benchmark("ama_bench", path)
    question = corpus.questions[0]
    expected = ("task#17#0a", "task#17#1a", "task#17#2u", "task#17#3a")
    assert question.evidence_turn_ids == expected
    oracle = BenchmarkBoundSystem(evidence_only=True).from_benchmark(corpus, question)
    assert tuple(item.id for item in oracle.items) == expected
    stored = [
        {"id": tid, "text": text}
        for tid, text in zip(expected, question.evidence_turns, strict=True)
    ]
    assert bench.evidence_recall(question, stored) == 1.0


def test_a_user_echo_before_the_labelled_reply_is_not_the_source():
    step = "[step-seven] Observation: The repair returned READY at 09:10."
    for wrong_side in ("7u", "7z", "+7a", "007a", "-7a"):
        other = f"trajectory-1#{wrong_side}"
        row = {
            "id": other,
            "text": step,
            "meta": {"start_turn_id": other, "end_turn_id": other},
        }
        assert bench.evidence_recall(_question(step), [row]) == 0.0


def test_a_plain_fragment_matching_the_step_is_not_a_source_identifier():
    step = "[step-seven] Observation: The repair returned READY at 09:10."
    for forged in ("trajectory-1#7a#not-a-position", "trajectory-1#7a#1#2"):
        assert bench.evidence_recall(_question(step), [{"id": forged, "text": step}]) == 0.0


def test_step_controls_deliver_the_same_sanitized_source_as_storage(tmp_path):
    import json

    from robothor.memory.eval_systems import BenchmarkBoundSystem

    credential = "sk-" + "A" * 24
    observation = f"API_KEY={credential} The build status returned READY after the second attempt."
    path = tmp_path / "trajectory.json"
    path.write_text(
        json.dumps(
            [
                {
                    "trajectory_id": "task#1",
                    "steps": [
                        {"role": "user", "step_id": "0", "content": "Please check the build."},
                        {"role": "assistant", "step_id": "1", "content": observation},
                    ],
                    "qa": [
                        {
                            "question": "What was the result?",
                            "answer": "READY",
                            "evidence_steps": ["1"],
                        }
                    ],
                }
            ]
        )
    )
    corpus = data.load_benchmark("ama_bench", path)
    question = corpus.questions[0]
    assert credential in question.evidence_turns[0]
    for only in (True, False):
        bundle = BenchmarkBoundSystem(evidence_only=only).from_benchmark(corpus, question)
        items = bench._bundle_to_row(bundle, {})["items"]
        assert bench.evidence_recall(question, items) == 1.0
        assert credential not in json.dumps(items)
        assert any(redact(observation) in item["text"] for item in items)
        assert (
            bench.evidence_recall(
                question,
                [{**item, "text": item["text"].replace("READY", "STOPPED")} for item in items],
            )
            == 0.0
        )
