"""Saved benchmark reports must prove their provenance before release review."""

from __future__ import annotations

import json

from robothor.cli import _build_parser
from robothor.cli.memory_eval import cmd_memory_eval
from robothor.memory import eval_diagnostics as diag


def _report(*, rerank="scored", split="held_out", served_model="local-model"):
    records = [
        {
            "system": "search_memory_tool",
            "question_id": f"q{i}",
            "question_type": "multi-hop",
            "score": int(i < 6),
            "error": "",
            "tokens": 100,
            "retrieval_ms": 10,
            "answer_ms": 20,
            "reranker": rerank,
            "served_answer_model": served_model,
            "served_judge_model": "actual-judge",
            "split": split,
        }
        for i in range(12)
    ]
    return {
        "suite_id": "memory-bench-longmemeval-v1",
        "params": {
            "benchmark": "longmemeval",
            "sha256": "a" * 64,
            "systems": ["search_memory_tool"],
            "questions": 12,
            "split_counts": {
                "dev": 0 if split == "held_out" else 12,
                "held_out": 12 if split == "held_out" else 0,
            },
            "answer_model": "local-model",
            "judge_model": "judge",
            "token_budget": 1024,
            "split_seed": 17,
            "code_version": "revision-1",
            "cells": {"search_memory_tool": {"mode": "product-parity"}},
            "product_flags": {"env": {"MEMORY_RERANK_ENABLED": "1"}},
        },
        "judge_validation": {
            "passed": True,
            "judge_model": "judge",
            "served_judge_model": "actual-judge",
            "development_ids": ["dev-q1"],
            "n_right": 1,
            "n_wrong": 1,
            "right_marked_right": 1.0,
            "wrong_marked_wrong": 1.0,
        },
        "systems": {
            "search_memory_tool": {"overall": {"n": 12, "accuracy": 0.5, "reranker": {rerank: 12}}}
        },
        "errors": [],
        "excluded": [],
        "records": records,
    }


def test_saved_report_distinguishes_configured_from_served_and_rejects_degraded():
    check = diag.verify_benchmark_report(_report())
    assert check["configured_reranker"] == "1"
    assert check["served_reranker"] == {"scored": 12}
    assert check["valid"] is True
    degraded = diag.verify_benchmark_report(_report(rerank="unavailable"))
    assert degraded["configured_reranker"] == "1"
    assert degraded["served_reranker"] == {"unavailable": 12}
    assert degraded["valid"] is False
    assert any("served" in reason for reason in degraded["reasons"])
    assert diag.verify_benchmark_report(_report(served_model="actual-model"))["valid"]


def test_report_rejects_mixed_split_missing_rows_and_harness_only():
    report = _report(split="dev")
    assert not diag.verify_benchmark_report(report)["valid"]
    report = _report()
    report["records"].pop()
    assert not diag.verify_benchmark_report(report)["valid"]
    report = _report()
    report["params"]["cells"]["search_memory_tool"]["mode"] = "harness-only"
    assert not diag.verify_benchmark_report(report)["valid"]
    report = _report()
    report["records"][0].pop("split")
    assert not diag.verify_benchmark_report(report)["valid"]
    report = _report()
    report["records"][0]["score"] = 0.5
    assert not diag.verify_benchmark_report(report)["valid"]


def test_release_manifest_fails_closed_on_missing_proof_and_cli_never_needs_database(
    tmp_path, capsys
):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"baseline_report": _report(), "candidate_report": _report()}))
    args = _build_parser().parse_args(["memory-eval", "--release-manifest", str(path)])
    assert cmd_memory_eval(args) == 2
    assert "FAIL" in capsys.readouterr().out
    result = diag.review_release_manifest(json.loads(path.read_text()))
    assert result["all_gates_passed"] is False
    assert any("evidence" in reason for reason in result["reasons"])


def _complete_manifest():
    from robothor.memory.eval_adversarial import ADVERSARIAL_SCENARIOS

    baseline = _report()
    candidate = _report()
    evidence = _report(rerank="not_run")
    evidence["params"]["systems"] = ["evidence_only"]
    evidence["params"]["cells"] = {"evidence_only": {"mode": "harness-only"}}
    for row in evidence["records"]:
        row["system"] = "evidence_only"
    evidence["systems"] = {
        "evidence_only": {
            "overall": {
                "n": 12,
                "accuracy": 0.5,
                "reranker": {"not_run": 12},
            }
        }
    }
    ids = [f"q{i}" for i in range(12)]
    events = [
        {
            "case_id": case_id,
            "confident_wrong": False,
            "stale_error": False,
            "scope_leak": False,
            "end_to_end_ms": 50.0,
            "source_ref": f"trace:{case_id}",
        }
        for case_id in ids
    ]
    manifest = {
        "baseline_report": baseline,
        "candidate_report": candidate,
        "evidence_report": evidence,
        "risk_events": {"baseline": events, "candidate": events},
        "strata": {
            case_id: "low_overlap" if i < 6 else "multi_hop_paraphrase"
            for i, case_id in enumerate(ids)
        },
        "frozen_held_out_case_ids": ids,
        "dev_case_ids": ["dev-q1"],
        "held_out_frozen": True,
        "contamination_checked": True,
        "evidence_ceiling_validated": True,
        "candidate_revision": "revision-1",
        "baseline_adversarial_report": {
            "evaluator_kind": "candidate",
            "candidate_revision": "revision-1",
            "model": "local-model",
            "retrieval_path": "fixture-backend",
            "trace_sha256": "a" * 64,
            "suite_id": "memory-adversarial-v1",
            "correction_forget_pass_rate": 0.75,
            "cases": [
                {
                    "slug": scenario.slug,
                    "category": scenario.category,
                    "passed": scenario.slug != "explicit_instruction_reversal",
                }
                for scenario in ADVERSARIAL_SCENARIOS
            ],
        },
        "adversarial_report": {
            "evaluator_kind": "candidate",
            "model": "local-model",
            "retrieval_path": "fixture-backend",
            "trace_sha256": "b" * 64,
            "candidate_revision": "revision-1",
            "correction_forget_pass_rate": 1.0,
        },
    }
    return manifest


def test_complete_saved_bundle_reaches_scorecard_with_derived_case_metrics():
    result = diag.review_release_manifest(_complete_manifest())
    assert "gate_checks" in result
    assert result["gate_checks"]["paired_cases_valid"] is True
    assert result["gate_checks"]["evidence_ceiling_valid"] is False
    assert result["all_gates_passed"] is False


def test_candidate_revision_must_be_bound_to_saved_report():
    report = _report()
    report["params"]["code_version"] = "revision-1"
    result = diag.review_release_manifest(
        {
            "baseline_report": report,
            "candidate_report": report,
            "evidence_report": _report(rerank="not_run"),
            "candidate_revision": "different-revision",
        }
    )
    assert result["all_gates_passed"] is False
    assert any("revision" in reason for reason in result["reasons"])


def test_malformed_saved_evidence_returns_reasons_instead_of_raising():
    report = _report()
    report["systems"] = []
    assert not diag.verify_benchmark_report(report)["valid"]
    report = _report()
    report["params"]["systems"] = ["search_memory_tool", "recall"]
    assert not diag.verify_benchmark_report(report)["valid"]


def test_release_rejects_different_actually_served_models():
    manifest = _complete_manifest()
    for row in manifest["candidate_report"]["records"]:
        row["served_answer_model"] = "different-served-model"
    result = diag.review_release_manifest(manifest)
    assert any("served" in reason for reason in result["reasons"])


def test_malformed_adversarial_pass_rate_cannot_crash_release_review():
    manifest = _complete_manifest()
    manifest["adversarial_report"]["correction_forget_pass_rate"] = "not-a-number"
    result = diag.review_release_manifest(manifest)
    assert result["all_gates_passed"] is False
    assert any("adversarial" in reason for reason in result["reasons"])


def test_baseline_correction_rate_must_have_evidence():
    manifest = _complete_manifest()
    del manifest["baseline_adversarial_report"]
    result = diag.review_release_manifest(manifest)
    assert result["all_gates_passed"] is False
    assert any("baseline adversarial" in reason for reason in result["reasons"])


def test_noncomparable_or_unverified_baseline_cannot_establish_a_release_rate():
    for flag in (False, "true", 1):
        manifest = _complete_manifest()
        manifest["baseline_adversarial_report"]["comparison_eligible"] = flag
        result = diag.review_release_manifest(manifest)
        assert result["all_gates_passed"] is False
        assert any("baseline adversarial" in reason for reason in result["reasons"])


def test_candidate_correction_rate_must_be_a_number_not_a_boolean():
    manifest = _complete_manifest()
    manifest["adversarial_report"]["correction_forget_pass_rate"] = True
    result = diag.review_release_manifest(manifest)
    assert result["all_gates_passed"] is False
    assert any("adversarial" in reason for reason in result["reasons"])


def test_bad_saved_shapes_report_a_failure_through_cli(tmp_path, capsys):
    path = tmp_path / "invalid-shape.json"
    args = _build_parser().parse_args(["memory-eval", "--release-manifest", str(path)])
    for broken in (
        {},
        {"params": 1},
        {"params": {"split_counts": "held_out"}},
        {"params": {"systems": ["search_memory_tool"], "cells": {"search_memory_tool": ["bad"]}}},
    ):
        manifest = _complete_manifest()
        manifest["baseline_report"] = broken
        path.write_text(json.dumps(manifest))
        assert cmd_memory_eval(args) == 2
        assert "FAIL" in capsys.readouterr().out


def _passing_manifest():
    """Invented receipts exercise the full successful CLI and review path."""
    import copy

    from robothor.memory import eval_adversarial as adv

    manifest = _complete_manifest()
    base = manifest["baseline_report"]
    base["params"]["code_version"] = "revision-0"
    manifest["risk_events"]["baseline"] = copy.deepcopy(manifest["risk_events"]["baseline"])
    for arm, score, tokens in (("baseline", 0, 100), ("candidate", 1, 70), ("evidence", 1, 100)):
        system = "evidence_only" if arm == "evidence" else "search_memory_tool"
        report = manifest[f"{arm}_report"]
        for row in report["records"]:
            row.update(score=score, tokens=tokens)
        report["systems"][system]["overall"]["accuracy"] = float(score)
    for event in manifest["risk_events"]["baseline"]:
        event.update(confident_wrong=True, stale_error=True)
    candidate = adv.run_adversarial_suite(adv.ReferenceMemoryEvaluator())
    candidate.update(
        evaluator_kind="candidate",
        candidate_revision="revision-1",
        model="local-model",
        retrieval_path="fixture-product",
        trace_sha256="b" * 64,
    )
    manifest["adversarial_report"] = candidate
    manifest["baseline_adversarial_report"].update(
        evaluator_kind="candidate",
        candidate_revision="revision-0",
        model="local-model",
        retrieval_path="fixture-product",
        trace_sha256="a" * 64,
    )
    return manifest


def test_fully_paired_saved_bundle_passes_through_cli(tmp_path, capsys):
    manifest = _passing_manifest()
    result = diag.review_release_manifest(manifest)
    assert result["all_gates_passed"] is True, result
    path = tmp_path / "complete.json"
    path.write_text(json.dumps(manifest))
    args = _build_parser().parse_args(["memory-eval", "--release-manifest", str(path)])
    assert cmd_memory_eval(args) == 0
    assert capsys.readouterr().out.rstrip().endswith("PASS")


def test_invalid_or_missing_provenance_cannot_enter_release_review():
    for key, value in (
        ("sha256", ""),
        ("answer_model", ""),
        ("judge_model", None),
        ("split_seed", True),
        ("token_budget", 0),
    ):
        manifest = _passing_manifest()
        for arm in ("baseline", "candidate", "evidence"):
            manifest[arm + "_report"]["params"][key] = value
        assert not diag.review_release_manifest(manifest)["all_gates_passed"], key
    manifest = _passing_manifest()
    manifest["candidate_report"]["params"]["product_flags"]["env"]["MEMORY_RERANK_ENABLED"] = "0"
    for row in manifest["candidate_report"]["records"]:
        row["reranker"] = "not_run"
    manifest["candidate_report"]["systems"]["search_memory_tool"]["overall"]["reranker"] = {
        "not_run": 12
    }
    assert not diag.review_release_manifest(manifest)["all_gates_passed"]


def test_a_callable_receiving_the_answer_key_is_not_a_proven_product():
    from robothor.memory import eval_adversarial as adv

    evaluator = adv.ReferenceMemoryEvaluator()
    report = adv.run_adversarial_suite(
        lambda case: evaluator(case), candidate_revision="revision-1"
    )
    assert report["evaluator_kind"] != "candidate"
    for arm in ("baseline_adversarial_report", "adversarial_report"):
        for key, value in (
            ("model", "another-model"),
            ("trace_sha256", "x"),
            ("retrieval_path", ""),
            ("candidate_revision", "different"),
            ("evaluator_kind", "control"),
        ):
            manifest = _passing_manifest()
            manifest[arm][key] = value
            assert not diag.review_release_manifest(manifest)["all_gates_passed"], (arm, key)


def test_callback_cannot_read_gold_or_mutate_scored_context():
    from robothor.memory import eval_adversarial as adv

    scenario = adv.ADVERSARIAL_SCENARIOS[0]
    initial = dict(scenario.query_context)
    observed = []

    def inspect(case):
        observed.append((case.expected, case.query_context is scenario.query_context))
        return adv.AdversarialResponse(answer="")

    adv.run_adversarial_suite(inspect, scenarios=(scenario,))
    assert observed == [({}, False)]
    assert dict(scenario.query_context) == initial


def test_release_review_reports_paired_failure_buckets_not_only_totals():
    manifest = _passing_manifest()
    before = manifest["baseline_report"]["records"]
    events = manifest["risk_events"]["baseline"]
    events[0]["scope_leak"] = True
    events[1]["stale_error"] = False
    before[1]["packing_loss"] = True
    result = diag.review_release_manifest(manifest)
    buckets = result["failure_buckets"]
    assert buckets["baseline"]["failed"] == 12
    assert buckets["baseline"]["counts"]["stale_supersede_leak"] == 10
    assert buckets["baseline"]["examples"]["scope_leak"] == ["q0"]
    assert buckets["baseline"]["examples"]["packing_loss"] == ["q1"]
    assert buckets["candidate"]["failed"] == 0
    assert buckets["evidence"]["failed"] == 0


def test_saved_rerank_flag_matches_the_serving_default():
    for raw, on in (
        ("(unset)", True),
        ("true", True),
        (" YES ", True),
        ("false", False),
        (" OFF ", False),
        ("no", False),
    ):
        report = _report(rerank="scored" if on else "not_run")
        report["params"]["product_flags"]["env"]["MEMORY_RERANK_ENABLED"] = raw
        assert diag.verify_benchmark_report(report)["valid"], raw
    report = _report()
    report["params"]["product_flags"]["env"].clear()
    assert not diag.verify_benchmark_report(report)["valid"]


def test_saved_failure_runner_needs_no_model_or_database(tmp_path, capsys):
    source = tmp_path / "diagnostics.json"
    report = _report()
    report["records"][9].update(evidence_recall=0.5)
    source.write_text(json.dumps(report))
    args = _build_parser().parse_args(["memory-eval", "--failure-report", str(source)])
    assert cmd_memory_eval(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["failed"] == 6 and result["counts"]["multi_hop_gap"] == 1
    assert result["counts"]["answer_error"] == 5
    for invalid in (
        [],
        {},
        {"records": []},
        {"records": [{"score": 1, "hops": []}]},
        {"records": [{"score": "broken"}]},
    ):
        source.write_text(json.dumps(invalid))
        assert cmd_memory_eval(args) == 3
        capsys.readouterr()


def test_judge_calibration_has_measured_outcomes_and_independent_ids():
    for patch in (
        {"development_ids": []},
        {"development_ids": ["q1"]},
        {"development_ids": ["dev-q1", "dev-q1"]},
        {"development_ids": [None]},
        {"judge_model": "different"},
        {"served_judge_model": "different"},
        {"n_wrong": 0},
        {"n_right": True},
        {"right_marked_right": 0.89},
        {"wrong_marked_wrong": float("nan")},
    ):
        report = _report()
        report["judge_validation"].update(patch)
        assert not diag.verify_benchmark_report(report)["valid"], patch
    report = _report()
    report["records"][-1].pop("served_judge_model")
    assert not diag.verify_benchmark_report(report)["valid"]


def test_manifest_requires_the_same_calibration_cohort_and_backend():
    for key, value in (("development_ids", ["dev-q2"]), ("served_judge_model", "other-judge")):
        bundle = _passing_manifest()
        report = bundle["candidate_report"]
        report["judge_validation"][key] = value
        if key == "served_judge_model":
            for row in report["records"]:
                row[key] = value
        assert diag.verify_benchmark_report(report)["valid"]
        assert not diag.review_release_manifest(bundle)["all_gates_passed"]
