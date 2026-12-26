# Saved memory evaluation release review

`genus memory-eval --release-manifest review.json` reads JSON only. It makes no
database or model call. Exit 0 means every benchmark check passed, 2 means a
complete review failed or evidence is missing, and 3 means the file is unreadable
or invalid JSON. `--benchmark` and `--world --answers` remain development
measurements. Their successful exit only means the evaluation ran.

The manifest contains `baseline_report`, `candidate_report`, and
`evidence_report`, each a saved `memory-eval --benchmark longmemeval` report
covering exactly the same held-out question IDs, source digest, model, judge,
token budget, and split seed. The first two reports must select the product
`search_memory_tool` cell; the oracle uses `evidence_only`. Every question must
have a judged score and actual served answer-model identity. The product
reports must record per-question reranker outcomes. A configured
`MEMORY_RERANK_ENABLED=1` with `unavailable`, `fell_back`, or `not_run` outcomes
is not evidence of reranking. Missing row telemetry fails the review.

The following example shows the additional case-level fields.

```json
{
  "strata": {"case-id": "low_overlap"},
  "frozen_held_out_case_ids": ["case-id"],
  "dev_case_ids": ["different-dev-id"],
  "held_out_frozen": true,
  "contamination_checked": true,
  "evidence_ceiling_validated": true,
  "candidate_revision": "candidate-code-revision",
  "baseline_adversarial_report": {"suite_id": "memory-adversarial-v1",
    "cases": [], "correction_forget_pass_rate": 0.75},
  "adversarial_report": {"suite_id": "memory-adversarial-v1"},
  "risk_events": {
    "baseline": [{"case_id": "case-id", "confident_wrong": false,
      "stale_error": false, "scope_leak": false, "end_to_end_ms": 50,
      "source_ref": "trace:case-id"}],
    "candidate": [{"case_id": "case-id", "confident_wrong": false,
      "stale_error": false, "scope_leak": false, "end_to_end_ms": 50,
      "source_ref": "trace:case-id"}]
  }
}
```

The sample IDs and risk-event lists are illustrative. Review requires the full
held-out set, at least six cases in each of `low_overlap` and
`multi_hop_paraphrase`, a disjoint development set, a passing candidate
adversarial suite, the complete baseline adversarial case set, validated judge
and evidence ceiling, and the quantitative
scorecard targets. `risk_events` are reviewed case-level annotations with raw
synthetic trace references. End-to-end latency must include retrieval and generation of the user-visible answer. The reviewer derives scores, wrong-answer and
stale-error rates, context tokens, and p95 latency from individual rows. Hand-entered aggregates are insufficient.

Historical reports lack actual served answer-model identity, and the current
benchmark adapter does not produce reviewed stale-error or end-to-end latency
events. Such reports are useful for development diagnosis but cannot pass this
release review. This review excludes LoCoMo.

## Interpreting a result

Overall accuracy must improve by five percentage points or half the measured
positive gap to the evidence-only score, whichever is lower. Both difficult
strata must improve by at least fifteen percentage points each. Do not
rescale that target when the oracle score leaves little headroom. A zero
baseline count for stale answers or confident errors leaves the reduction
unmeasurable. The review returns a failed check for that metric.

A benchmark pass covers only the supplied cases. Validate resource use on
complete trajectories, including background work and failures, before a
release decision. Keep long-term user outcomes and deployment approval
separate.
