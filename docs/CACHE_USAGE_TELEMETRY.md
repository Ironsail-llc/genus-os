# Cache usage telemetry

The engine records provider usage separately for each successful model call. A
reported token count of `0` is an observation; a missing field is unknown. An
estimated prompt count is useful for run budgeting, but is not a measured
prompt count.

Client spans include exact prompt, completion, and cache read counts only when
the provider supplies them. The prompt estimate marker is
`llm.prompt_tokens_estimated`. The cache hit ratio appears only when both the
prompt and cache read counts are observed for that call. Streamed responses
use the same rule after usage chunks are assembled.

Run summary spans and completion events include successful-call coverage:
`prompt_usage_observed_calls`, `prompt_usage_estimated_calls`,
`prompt_usage_missing_calls`, `completion_usage_observed_calls`, and
`cache_read_observed_calls`/`cache_read_missing_calls`. Numeric run totals
serve as budget counters. They can include estimates or omit missing calls.
The persisted cache-read counter retains the measured subtotal even if
another call lacks cache detail. Its database default is zero, so this
counter alone cannot prove a measured zero or establish cache coverage.
Cache creation is recorded independently of cache reads.
The run cache hit ratio is available only if every successful call has a
measured prompt and cache read count, each pair is consistent and the
prompt total is positive. The denominator comes from the same calls as the
numerator. Conflicting cache fields are treated as missing. Failed retries have separate attempt
steps; they are excluded from successful-call coverage and run totals.

Some legacy callers provide aggregate totals without call steps. Their
`usage_source` is `aggregate_only`; the aggregate ratio is retained for
legacy dashboards, including their zero-denominator convention. Their
`*_observed` totals are unknown and observed-call coverage is zero. `usage_source=successful_steps` indicates current-run call-level
coverage. Historical persisted steps do not carry the estimate marker in this
change, so this classification is for live runs and is not a historical
backfill.

This reports the fields supplied to the engine by its model client. If an
upstream provider or client has already replaced an omitted value with zero,
the engine cannot recover that omission from the normalized response.

No prompt text or cache content is emitted by these metrics.
