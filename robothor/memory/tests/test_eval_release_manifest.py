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
        "judge_validation": {"passed": True},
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
