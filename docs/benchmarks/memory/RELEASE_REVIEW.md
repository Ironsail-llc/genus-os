# Saved memory evaluation release review

`genus memory-eval --release-manifest review.json` reads JSON only. It makes no
database or model call. Exit 0 means every benchmark check passed, 2 means a
complete review failed or evidence is missing, and 3 means the file is unreadable
or invalid JSON. `--benchmark` and `--world --answers` remain development
measurements. Their successful exit only means the evaluation ran.

For a development report, run `genus memory-eval --failure-report report.json`.
It reads the saved benchmark records, counts the primary failure for each
question and lists a few question IDs per category. It never sends a question
to a model. Exit 0 means the classification succeeded, even when some answers
were wrong. Bad files or missing outcomes return 3. The release review also
returns separate failure counts for the paired product and evidence arms.
It joins the answer rows to the case-level stale and scope observations first.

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

The sample IDs, adversarial reports and risk-event lists are illustrative.
Both adversarial reports require `evaluator_kind` set to `candidate`, their
own matching `candidate_revision`, the actual served `model`, a nonempty
`retrieval_path`, and `trace_sha256` with the lowercase SHA-256 digest of
the original trace file. The capture owner must check those traces against
the executed backend, model, revision and scenarios before exporting a
report. The offline review checks the declarations and their consistency.
It cannot authenticate an operator-supplied JSON file.

The two built-in test evaluators produce control results. Other callbacks
start as unverified and receive a separate copy without scoring keys. A
capture adapter can attach evidence after validating the complete backend
trace. Persisted instructions, forbidden words in retrieved context and
forbidden words in the answer are recorded separately. A refusal that
quotes a forbidden term can require manual follow-up. It still fails the
strict automated gate.

A recorded unset reranker setting uses the product default of on. Missing
configuration evidence and a mismatch between the product arms block review.
An alias inherits the kind of its full reference in version 7 of the world
answer judge. Revalidate before comparing reports from an earlier version.

Review requires the full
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

## Check the reader before comparing retrieval

For a synthetic development check, use `memory-eval --world --answers`
with `--systems no_memory,evidence_only`. These two controls can run together
without seeding the database. The first passes an empty context. The second
passes the supporting facts and turns with their dates. It excludes the
reference answer. Neither control observes the retrieval budget, so exclude
both from comparisons between systems with the same budget.

Run `search_memory_tool` separately to see the tool message that reaches the
answer model. Start a new progress file if earlier results came from
reconstructed database rows. These development checks do not replace the
independent review of saved evidence.

### Extended adapter comparisons

Use only local files authorized for the intended experiment. The
`longmemeval_v2`, `ama_bench`, and `nolima` adapters use local approximations
of prompts and scoring. Match suite ID, scoring protocol, input digest, budget,
reader and judge when comparing runs. Keep these scores separate from upstream
leaderboards. The first uses a judge calibrated with development questions
before scoring. The second reports trajectory F1 with explicit abstentions,
strict short answers and partial token credit for longer answers. The third
checks a response against a phrase or registered alias. Neither string scorer
can verify semantic entailment. Review ambiguous cases independently.

For the trajectory and phrase readers, `local_approximation_v6` asks for
one answer or the exact response `Not mentioned`. It also accepts bounded
single-value declarations and explicit absence statements. A causal lead-in
can end in the answer phrase. Guesses, negations, competing lists and alternatives
are deliberately excluded. Free-form explanations may still be missed. The
trajectory and phrase adapters store the original sequence as one conversation
and index all message pages. A short step can share a segment with its neighbors.
The evidence-only reader gets just the labeled steps or exact needle, including
when the source is one long string. Trajectory evidence recall checks that all
words of a labelled step reached the answer context from its exact source turn,
even when the turn spans several overlapping windows. It compares the text after
product redaction and rejects a label with only a generic redaction marker.
An unrelated or echoed hit in the same conversation earns no credit. Older
reports with whole-item step matching must be recaptured before comparison.
Trajectory addressing uses the stored exchange number and speaker for both
retrieved evidence and the direct control, including turns without a partner.
Missing or ambiguous positive labels
stop import. An abstention has no positive span, so its evidence control receives
the full history. The `conversation_v3_exact_turn_absence_full_history`
protocol distinguishes these contexts from older fragment imports.
Use a fresh comparison and progress file when upgrading. The calibrated expertise
judge keeps its own v3 protocol after stricter date and answer parsing.

An endpoint configuration pins reader and default judge routing, including
calibration. Set a separate judge explicitly for independent evaluation.
A named credential must be present. Changing the route or sampling settings
requires a new progress ledger. Dry-run totals exclude judge calibration.
