"""Independent synthetic chain questions with no query/second-hop keyword overlap."""

from __future__ import annotations

from robothor.memory.eval_benchmarks_ext import measure_lexical_overlap
from robothor.memory.eval_low_overlap import (
    build_low_overlap_challenge,
    build_low_overlap_dev_challenge,
)


def test_frozen_low_overlap_challenge_has_independent_two_hop_evidence():
    benchmark = build_low_overlap_challenge()
    assert benchmark.name == "low_overlap_challenge"
    assert benchmark.variant == "held_out_v1"
    assert len(benchmark.questions) >= 6
    assert len({q.id for q in benchmark.questions}) == len(benchmark.questions)
    for q in benchmark.questions:
        assert q.question_type == "low_overlap"
        history = benchmark.histories[q.history_id]
        assert len(history.sessions) == 3  # link, answer, distractor
        assert q.evidence_sessions == (history.sessions[0].id, history.sessions[1].id)
        bridge = history.sessions[1].turns[0].text
        assert measure_lexical_overlap(q.question, bridge) == 0.0
        assert q.answer.lower() in bridge.lower()


def test_dev_set_is_separate_and_preserves_zero_second_hop_overlap():
    held = build_low_overlap_challenge()
    dev = build_low_overlap_dev_challenge()
    assert dev.variant == "dev_v1"
    assert len(dev.questions) >= 6
    assert dev.sha256 != held.sha256
    assert {q.id for q in dev.questions}.isdisjoint(q.id for q in held.questions)
    assert {q.answer for q in dev.questions}.isdisjoint(q.answer for q in held.questions)
    held_facts = {
        turn.text
        for history in held.histories.values()
        for session in history.sessions
        for turn in session.turns
    }
    dev_facts = {
        turn.text
        for history in dev.histories.values()
        for session in history.sessions
        for turn in session.turns
    }
    assert dev_facts.isdisjoint(held_facts)
    for q in dev.questions:
        assert q.question_type == "low_overlap"
        bridge = dev.histories[q.history_id].sessions[1].turns[0].text
        assert measure_lexical_overlap(q.question, bridge) == 0.0
