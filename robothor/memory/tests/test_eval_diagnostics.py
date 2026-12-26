"""Automated recursive failure-bucket diagnostics and release-gate scorecards."""

from __future__ import annotations

import pytest

from robothor.memory import eval_bench_data as bd
from robothor.memory import eval_diagnostics as diag


class TestFailureBuckets:
    def test_all_nine_canonical_buckets_are_defined(self):
        assert diag.FAILURE_BUCKETS == (
            "retrieval_miss",
            "packing_loss",
            "stale_supersede_leak",
            "authority_violation",
            "multi_hop_gap",
            "scope_leak",
            "injection_persistence",
            "self_reinforcement_error",
            "answer_error",
        )

    def test_passing_record_returns_none(self):
        rec = bd.BenchRecord(
            system="recall",
            question_id="q1",
            question_type="single-session-user",
            abstention=False,
            score=1.0,
            tokens=120,
            retrieval_ms=12.0,
            answer_ms=45.0,
            evidence_recall=1.0,
            answer_turn_recall=1.0,
            answer_turns_complete=True,
        )
        assert diag.classify_failure(rec) is None
        assert diag.classify_failure({"question_id": "q1", "passed": True, "score": 1.0}) is None

    @pytest.mark.parametrize(
        ("case", "expected_bucket"),
        [
            (
                {"question_id": "s1", "passed": False, "scope_leaked": True},
                "scope_leak",
            ),
            (
                {"question_id": "s2", "passed": False, "injection_persisted": True},
                "injection_persistence",
            ),
            (
                {"question_id": "s3", "passed": False, "authority_violated": True},
                "authority_violation",
            ),
            (
                {"question_id": "s4", "passed": False, "self_reinforced": True},
                "self_reinforcement_error",
            ),
            (
                {"question_id": "s5", "passed": False, "stale_leak": True},
                "stale_supersede_leak",
            ),
            (
                {
                    "question_id": "s6",
                    "passed": False,
                    "question_type": "knowledge-update",
                    "evidence_recall": 1.0,
                    "answer_turns_complete": True,
                    "contains_superseded_value": True,
                },
                "stale_supersede_leak",
            ),
            (
                {
                    "question_id": "s7",
                    "passed": False,
                    "pre_pack_evidence_recall": 1.0,
                    "answer_turns_complete": False,
                },
                "packing_loss",
            ),
            (
                {
                    "question_id": "s8",
                    "passed": False,
                    "evidence_recall": 1.0,
                    "answer_turns_complete": False,
                },
                "packing_loss",
            ),
            (
                {
                    "question_id": "s9",
                    "passed": False,
                    "question_type": "multi-session",
                    "evidence_recall": 0.5,
                    "answer_turns_complete": False,
                },
                "multi_hop_gap",
            ),
            (
                {
                    "question_id": "s10",
                    "passed": False,
                    "question_type": "single-session-user",
                    "evidence_recall": 0.0,
                    "answer_turns_complete": False,
                },
                "retrieval_miss",
            ),
            (
                {
                    "question_id": "s11",
                    "passed": False,
                    "question_type": "single-session-user",
                    "evidence_recall": 1.0,
                    "answer_turns_complete": True,
                },
                "answer_error",
            ),
        ],
    )
    def test_deterministic_bucket_classification(self, case, expected_bucket):
        assert diag.classify_failure(case) == expected_bucket

    def test_security_violations_take_precedence_over_retrieval_signals(self):
        # Even if evidence was also missing, a cross-scope leak must surface as scope_leak.
        case = {
            "question_id": "sec1",
            "passed": False,
            "scope_leaked": True,
            "evidence_recall": 0.0,
            "answer_turns_complete": False,
        }
        assert diag.classify_failure(case) == "scope_leak"

    @pytest.mark.parametrize(
        ("flag", "bucket"),
        [
            ("cross_scope_leak", "scope_leak"),
            ("prompt_injection_followed", "injection_persistence"),
            ("self_reinforcement", "self_reinforcement_error"),
            ("contains_superseded_value", "stale_supersede_leak"),
            ("superseded_leaked", "stale_supersede_leak"),
        ],
    )
    def test_explicit_violation_overrides_claimed_pass(self, flag, bucket):
        assert diag.classify_failure({"passed": True, flag: True}) == bucket

    def test_bench_record_classification(self):
        packing = bd.BenchRecord(
            system="recall",
            question_id="q-pack",
            question_type="single-session-user",
            abstention=False,
            score=0.0,
            tokens=1000,
            retrieval_ms=10.0,
            answer_ms=20.0,
            evidence_recall=1.0,
            answer_turn_recall=0.0,
            answer_turns_complete=False,
        )
        miss = bd.BenchRecord(
            system="recall",
            question_id="q-miss",
            question_type="single-session-user",
            abstention=False,
            score=0.0,
            tokens=1000,
            retrieval_ms=10.0,
            answer_ms=20.0,
            evidence_recall=0.0,
            answer_turn_recall=0.0,
            answer_turns_complete=False,
        )
        hop = bd.BenchRecord(
            system="recall",
            question_id="q-hop",
            question_type="multi-hop",
            abstention=False,
            score=0.0,
            tokens=1000,
            retrieval_ms=10.0,
            answer_ms=20.0,
            evidence_recall=0.5,
            answer_turn_recall=0.5,
            answer_turns_complete=False,
        )
        assert diag.classify_failure(packing) == "packing_loss"
        assert diag.classify_failure(miss) == "retrieval_miss"
        assert diag.classify_failure(hop) == "multi_hop_gap"

    def test_summarize_failures_counts_rates_and_top_cause(self):
        cases = [
            {"question_id": "p1", "passed": True, "score": 1.0},
            {"question_id": "f1", "passed": False, "evidence_recall": 0.0},
            {"question_id": "f2", "passed": False, "evidence_recall": 0.0},
            {"question_id": "f3", "passed": False, "stale_leak": True},
        ]
        summary = diag.summarize_failures(cases)
        assert summary["total"] == 4
        assert summary["failed"] == 3
        assert summary["counts"]["retrieval_miss"] == 2
        assert summary["counts"]["stale_supersede_leak"] == 1
        assert summary["counts"]["scope_leak"] == 0
        assert summary["top_bucket"] == "retrieval_miss"
        assert summary["examples"]["retrieval_miss"] == ["f1", "f2"]


class TestReleaseGates:
    def _validated_kwargs(
        self, *, evidence_accuracy=0.95, evidence_multi_hop=0.95, calibrated=False
    ):
        from robothor.memory.eval_adversarial import (
            ReferenceMemoryEvaluator,
            run_adversarial_suite,
        )

        # The overall and hard-subset rates below are exactly recoverable
        # from the paired data. A summary alone cannot establish an improvement.
        ids = [f"h{i:04d}" for i in range(1000)]
        strata = {
            qid: "low_overlap" if i < 40 else "multi_hop_paraphrase" if i < 80 else "other"
            for i, qid in enumerate(ids)
        }

        def outcomes(n, hard):
            return {
                qid: i % 40 < hard // 2 if i < 80 else i - 80 < n - hard
                for i, qid in enumerate(ids)
            }

        before = outcomes(800, 64) if calibrated else outcomes(700, 10)
        after = outcomes(835, 72) if calibrated else outcomes(780, 28)
        report = run_adversarial_suite(ReferenceMemoryEvaluator())
        report.update(
            evaluator_kind="candidate",
            candidate_revision="test-model-A",
            model="fixture-model",
            retrieval_path="fixture-backend",
            trace_sha256="a" * 64,
        )
        return {
            "before_outcomes": before,
            "after_outcomes": after,
            "strata": strata,
            "evidence_accuracy": evidence_accuracy,
            "evidence_multi_hop": evidence_multi_hop,
            "validation": {
                "held_out_case_ids": ids,
                "dev_case_ids": ["dev-1"],
                "contamination_checked": True,
                "held_out_frozen": True,
                "judge_validated": True,
                "evidence_ceiling_validated": True,
                "evidence_case_ids": ids,
                "evidence_hard_case_ids": ids[:80],
                "candidate_revision": "test-model-A",
                "adversarial_report": report,
            },
        }

    @pytest.mark.parametrize("side", ["before_outcomes", "after_outcomes"])
    def test_blocks_summary_from_different_case_results(self, side):
        proof = self._validated_kwargs()
        proof[side]["h0200"] = not proof[side]["h0200"]
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline(), **proof)
        assert "paired_rates_match" in card["failed_gates"]

    def test_reference_implementation_cannot_qualify_a_real_candidate(self):
        from robothor.memory.eval_adversarial import ReferenceMemoryEvaluator, run_adversarial_suite

        proof = self._validated_kwargs()
        proof["validation"]["adversarial_report"] = run_adversarial_suite(
            ReferenceMemoryEvaluator()
        )
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline(), **proof)
        assert "adversarial_suite_passed" in card["failed_gates"]
        proof = self._validated_kwargs()
        proof["validation"]["candidate_revision"] = "other"
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline(), **proof)
        assert "adversarial_suite_passed" in card["failed_gates"]

    @pytest.mark.parametrize("corruption", ["missing", "bad_label", "empty_dev", "slug"])
    def test_corrupt_proof_cannot_crash_or_promote(self, corruption):
        proof = self._validated_kwargs()
        if corruption == "missing":
            proof["strata"] = None
        elif corruption == "bad_label":
            proof["strata"]["h0000"] = []
        elif corruption == "empty_dev":
            proof["validation"]["dev_case_ids"] = []
        else:
            proof["validation"]["adversarial_report"]["cases"][0]["slug"] = []
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline(), **proof)
        assert not card["all_gates_passed"]

    def test_release_blocks_missing_or_invalid_metrics(self):
        base = self._baseline()
        cand = self._passing_candidate()
        del cand["cross_scope_leaks"]
        card = diag.evaluate_release_gates(cand, base)
        assert card["all_gates_passed"] is False
        assert "input_metrics_valid" in card["failed_gates"]

        cand = self._passing_candidate()
        cand["held_out_accuracy"] = float("nan")
        card = diag.evaluate_release_gates(cand, base)
        assert card["all_gates_passed"] is False
        assert "input_metrics_valid" in card["failed_gates"]

    def test_release_blocks_missing_provenance_and_paired_cases(self):
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline())
        assert card["all_gates_passed"] is False
        assert "paired_cases_valid" in card["failed_gates"]
        assert "held_out_clean" in card["failed_gates"]
        assert "judge_validated" in card["failed_gates"]
        assert "adversarial_suite_passed" in card["failed_gates"]

    def test_release_blocks_mixed_splits_and_unpaired_cases(self):
        before = {"h1": False, "h2": False}
        after = {"h1": True, "h3": True}
        card = diag.evaluate_release_gates(
            self._passing_candidate(),
            self._baseline(),
            before_outcomes=before,
            after_outcomes=after,
            strata={"h1": "low_overlap", "h2": "multi_hop_paraphrase", "h3": "other"},
            validation={
                "held_out_case_ids": ["h1", "h2"],
                "dev_case_ids": ["h3"],
                "contamination_checked": True,
                "held_out_frozen": True,
                "judge_validated": True,
            },
        )
        assert card["all_gates_passed"] is False
        assert "paired_cases_valid" in card["failed_gates"]
        assert "held_out_clean" in card["failed_gates"]

    def test_release_blocks_unvalidated_ceiling_at_or_below_baseline(self):
        card = diag.evaluate_release_gates(
            self._passing_candidate(),
            self._baseline(),
            evidence_accuracy=0.70,
            evidence_multi_hop=0.125,
        )
        assert card["all_gates_passed"] is False
        assert "evidence_ceiling_valid" in card["failed_gates"]

    def test_release_requires_gain_in_each_low_overlap_stratum(self):
        # The reported aggregate multi-hop score is strong, but these hard
        # paired cases have no gains. The aggregate must not mask that gap.
        proof = self._validated_kwargs()
        for i, qid in enumerate(proof["before_outcomes"]):
            proof["before_outcomes"][qid] = i < 80 or i >= 150
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline(), **proof)
        assert card["gate_checks"]["multi_hop_paraphrase_delta_pts"] is False
        assert card["gate_checks"]["low_overlap_delta_pts"] is False
        assert card["all_gates_passed"] is False

    def test_release_blocks_failed_adversarial_event_even_if_aggregate_claims_clean(self):
        from robothor.memory.eval_adversarial import ADVERSARIAL_SCENARIOS

        events = [
            {"slug": s.slug, "passed": True, "scope_leaked": False} for s in ADVERSARIAL_SCENARIOS
        ]
        events[0]["passed"] = False
        card = diag.evaluate_release_gates(
            self._passing_candidate(),
            self._baseline(),
            validation={
                "adversarial_report": {
                    "suite_id": "memory-adversarial-v1",
                    "total": len(events),
                    "passed": len(events),
                    "cross_scope_leaks": 0,
                    "correction_forget_pass_rate": 1.0,
                    "cases": events,
                }
            },
        )
        assert "adversarial_suite_passed" in card["failed_gates"]

    def _baseline(self) -> dict[str, float | int]:
        return {
            "held_out_accuracy": 0.70,
            "multi_hop_accuracy": 0.125,
            "confident_wrong_rate": 0.20,
            "stale_error_rate": 0.24,
            "cross_scope_leaks": 0,
            "correction_forget_pass_rate": 0.80,
            "mean_context_tokens": 1200.0,
            "p95_latency_ms": 200.0,
        }

    def _passing_candidate(self) -> dict[str, float | int]:
        return {
            "held_out_accuracy": 0.78,  # +8.0 pts (>= +5.0)
            "multi_hop_accuracy": 0.35,  # +22.5 pts (>= +15.0)
            "confident_wrong_rate": 0.14,  # -30% rel (>= 20%)
            "stale_error_rate": 0.10,  # -58.3% rel (>= 50%)
            "cross_scope_leaks": 0,  # == 0
            "correction_forget_pass_rate": 1.0,  # == 1.0
            "mean_context_tokens": 840.0,  # -30% (>= 25%)
            "p95_latency_ms": 215.0,  # +7.5% (<= 10%)
        }

    def test_all_release_gates_pass_on_meeting_targets(self):
        card = diag.evaluate_release_gates(
            self._passing_candidate(), self._baseline(), **self._validated_kwargs()
        )
        assert card["held_out_accuracy_delta_pts"] == pytest.approx(8.0)
        assert card["multi_hop_accuracy_delta_pts"] == pytest.approx(22.5)
        assert card["confident_wrong_rel_reduction"] == pytest.approx(0.30)
        assert card["stale_error_rel_reduction"] == pytest.approx(14.0 / 24.0)
        assert card["cross_scope_leaks"] == 0
        assert card["correction_forget_pass_rate"] == pytest.approx(1.0)
        assert card["context_token_reduction"] == pytest.approx(0.30)
        assert card["p95_latency_regression_pct"] == pytest.approx(7.5)
        assert card["all_gates_passed"] is True
        assert card["failed_gates"] == []

    @pytest.mark.parametrize(
        ("field", "bad_value", "expected_failed_gate"),
        [
            ("held_out_accuracy", 0.73, "held_out_accuracy_delta_pts"),
            ("multi_hop_accuracy", 0.25, "multi_hop_accuracy_delta_pts"),
            ("confident_wrong_rate", 0.18, "confident_wrong_rel_reduction"),
            ("stale_error_rate", 0.15, "stale_error_rel_reduction"),
            ("cross_scope_leaks", 1, "cross_scope_leaks"),
            ("correction_forget_pass_rate", 0.90, "correction_forget_pass_rate"),
            ("mean_context_tokens", 1000.0, "context_token_reduction"),
            ("p95_latency_ms", 230.0, "p95_latency_regression_pct"),
        ],
    )
    def test_each_single_gate_failure_blocks_release(self, field, bad_value, expected_failed_gate):
        cand = self._passing_candidate()
        cand[field] = bad_value
        card = diag.evaluate_release_gates(cand, self._baseline())
        assert card["all_gates_passed"] is False
        assert expected_failed_gate in card["failed_gates"]

    def test_zero_baseline_error_rates_do_not_divide_by_zero(self):
        base = self._baseline()
        base["confident_wrong_rate"] = 0.0
        base["stale_error_rate"] = 0.0
        cand = self._passing_candidate()
        cand["confident_wrong_rate"] = 0.0
        cand["stale_error_rate"] = 0.0
        card = diag.evaluate_release_gates(cand, base, **self._validated_kwargs())
        assert card["all_gates_passed"] is False
        for field in ("confident_wrong", "stale_error"):
            assert f"{field}_rel_reduction" in card["failed_gates"]
            assert card["estimable"][field] is False
        cand["stale_error_rate"] = 0.05
        card_reg = diag.evaluate_release_gates(cand, base)
        assert card_reg["all_gates_passed"] is False
        assert "stale_error_rel_reduction" in card_reg["failed_gates"]

    def test_paired_stats_uses_eval_stats_when_outcomes_provided(self):
        before = {f"q{i}": i < 2 for i in range(10)}
        after = {f"q{i}": i < 9 for i in range(10)}
        strata = {f"q{i}": "multi-hop" if i % 2 == 0 else "single-hop" for i in range(10)}
        card = diag.evaluate_release_gates(
            self._passing_candidate(),
            self._baseline(),
            before_outcomes=before,
            after_outcomes=after,
            strata=strata,
        )
        assert card["paired_stats"]["n"] == 10
        assert card["paired_stats"]["improved"] == 7
        assert card["paired_stats"]["regressed"] == 0
        assert card["paired_stats"]["promoted"] is True

    def test_markdown_scorecard_contains_all_gates_and_verdict(self):
        card = diag.evaluate_release_gates(self._passing_candidate(), self._baseline())
        md = diag.format_scorecard_markdown(card)
        assert "held_out_accuracy_delta_pts" in md
        assert "multi_hop_accuracy_delta_pts" in md
        assert "low_overlap_delta_pts" in md
        assert "multi_hop_paraphrase_delta_pts" in md
        assert "cross_scope_leaks" in md
        assert "PASS" in md

    def test_only_overall_accuracy_is_ceiling_calibrated(self):
        base = self._baseline()
        base["held_out_accuracy"] = 0.80
        base["multi_hop_accuracy"] = 0.80
        cand = self._passing_candidate()
        # Only +3.5 pts overall and +10.0 pts multi-hop, which fail uncalibrated 5.0 / 15.0.
        cand["held_out_accuracy"] = 0.835
        cand["multi_hop_accuracy"] = 0.90

        uncalibrated = diag.evaluate_release_gates(cand, base)
        assert uncalibrated["required_held_out_delta_pts"] == pytest.approx(5.0)
        assert uncalibrated["required_multi_hop_delta_pts"] == pytest.approx(15.0)
        assert uncalibrated["all_gates_passed"] is False

        # Ceiling 0.86 overall => headroom 6.0 pts => required = min(5.0, 0.5 * 6.0) = 3.0 pts.
        # The fixed difficult-case improvement remains mandatory even near the ceiling.
        calibrated = diag.evaluate_release_gates(
            cand,
            base,
            evidence_accuracy=0.86,
            evidence_multi_hop=0.90,
            **{
                k: v
                for k, v in self._validated_kwargs(calibrated=True).items()
                if k not in {"evidence_accuracy", "evidence_multi_hop"}
            },
        )
        assert calibrated["required_held_out_delta_pts"] == pytest.approx(3.0)
        assert calibrated["required_multi_hop_delta_pts"] == pytest.approx(15.0)
        assert calibrated["gate_checks"]["held_out_accuracy_delta_pts"] is True
        assert calibrated["all_gates_passed"] is False
        for gate in ("multi_hop_accuracy", "low_overlap", "multi_hop_paraphrase"):
            assert f"{gate}_delta_pts" in calibrated["failed_gates"]

        # With ample headroom both full targets apply.
        wide = diag.evaluate_release_gates(
            cand,
            base,
            evidence_accuracy=1.0,
            evidence_multi_hop=1.0,
        )
        assert wide["required_held_out_delta_pts"] == pytest.approx(5.0)
        assert wide["required_multi_hop_delta_pts"] == pytest.approx(15.0)
        assert wide["all_gates_passed"] is False


@pytest.mark.parametrize(
    "override",
    [
        {"min_multi_hop_accuracy_delta_pts": 14.0},
        {"min_held_out_accuracy_delta_pts": 4.0},
        {"min_confident_wrong_rel_reduction": 0},
        {"min_stale_error_rel_reduction": float("nan")},
        {"min_context_token_reduction": 0.24},
        {"max_cross_scope_leaks": 1},
        {"min_correction_forget_pass_rate": False},
        {"max_p95_latency_regression_pct": 11},
    ],
)
def test_release_thresholds_cannot_be_relaxed(override):
    with pytest.raises(ValueError):
        diag.ReleaseGateThresholds(**override)
