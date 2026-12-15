# Budgets and Stops

Every place an agent run (interactive chat, scheduled, workflow step, hook,
sub-agent) can be **refused**, **stopped** partway or **degraded** by a budget,
a cap or a stop, with the setting, its default, and what you see.

**Budget** means a limit on spend: dollars, tokens or calls. **Control** means
something else: a stop you issued, a timeout, a safety valve. The platform's
direction is that budgets report and controls act. A spend budget that is
reached records a step and alerts. It does not stop the run. The one exception
is the runaway-token hard cap, which stops the run that reaches it (see
[Spend budgets that report](#spend-budgets-that-report)).

## How a stop is recorded

A stop marked **yes** in the `budget_stop` column below leaves one structured
run step of type `budget_stop`:

| Field (step `tool_input`) | Meaning |
|---|---|
| `stop` | Which budget or control. Also the step's `tool_name`. |
| `reason` | The sentence the engine logged |
| `setting` | The environment variable or manifest field that controls it |
| `limit` | The limit in force |
| `observed` | The value that crossed it |
| `mode` | `observe`: a spend budget was reached, and the run went on. `enforce`: a control stopped the run. |

The same fields, plus `run_id`, `agent_id` and `tenant_id`, are published as an
`agent.budget_stop` event on the `robothor:events:telemetry` Redis stream. The
publish happens off the event loop. The Runs view shows the step in the run's
step list, and
`genus doctor --only budget_stops.recent` counts the last 24 hours by stop and
mode:

```bash
genus doctor --only budget_stops.recent
```

The check id is `budget_stops.recent`. Doctor check ids are dotted
`<area>.<name>` (`db.migrations`, `provider.keys`). This check's area is the same
as its category, `budget_stops`, which is also its module name
(`robothor/doctor/checks/budget_stops.py`), so `genus doctor --category
budget_stops` selects it too. It is an `info` check: it reports a count and is
never a verdict on the instance.

An hourly cap crossing also raises a `warning` alert through the existing
alert path, which writes a digest row rather than paging. The runaway-token cap
raises a `critical` alert, which is how the stop of a scheduled run is heard.

## Spend budgets that report

| Budget | Setting (default) | When it is reached |
|---|---|---|
| Fleet hourly cost cap (`hourly_cost_cap`) | `ROBOTHOR_HOURLY_COST_CAP_USD` (5.0; 0 turns the report off) | Scheduled runs are still admitted by `admission.py`. The run carries a `budget_stop` step with mode `observe`, and a warning alert is raised (at most once an hour). Surfaced in `GET /api/breakers` for reporting visibility only; never stops or refuses a run. |
| Fleet rolling 24h & per-agent 1h spend velocity (`spend_velocity_cap`) | `ROBOTHOR_DAILY_COST_CAP_USD` (0.0 = off), `ROBOTHOR_AGENT_HOURLY_COST_CAP_USD` (0.0 = off) | Tracked across rolling 1-hour and 24-hour windows in `fleet_breakers.py` (`SpendVelocityBreaker`). Evaluated at scheduled/hook/workflow admission and between tool iterations in `circuit_breakers.py`. Disabled until configured; once set, skips new runs or terminates the active run cleanly with `budget_exhausted` (`mode=enforce`). |
| Runaway-token hard cap (`runaway_token_cap`) | `ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS` (5,000,000) | The run stops before its next model call. It is recorded with `budget_exhausted`, the reason as its error message, an ERROR step and the `budget_stop` step (mode `enforce`), and the critical alert is raised. No wrap-up call is made. The person who asked gets a plain answer: the request grew too large; narrow it or split it. |
| Runaway-cost circuit breaker (`runaway_cost_cap`) | `ROBOTHOR_RUNAWAY_COST_USD` (25.0; 0 turns it off) | Stops a single runaway run cleanly once its spend reaches the ceiling (honoring any larger per-agent `max_cost_usd` and skipping `continuous` agents without a cap). Records `budget_exhausted`, an ERROR step, a `budget_stop` step (mode `enforce`), emits `circuit_breaker_tripped`, increments Prometheus trip metrics, and raises a critical alert. |
| Runaway-token alert (`ROBOTHOR_RUNAWAY_ALERT_TOKENS`) | 500,000 | An alert, batched to one page an hour. The run continues. |

The hourly cap's number is a threshold for the report: setting it, in the
environment, in config.yaml or with `genus config set`, moves the threshold,
and no setting turns it into a stop. The runaway cap's number is where the run
stops. It comes from the environment variable only; raise it for an instance
whose legitimate runs need more. The cap is the only code path, with no
observe-only mode: rolling it back is a revert. Its pages say the run was
stopped.

A long scheduled review that reads a lot (around 0.6M to 1.2M input tokens a
run) crosses the alert, not the cap. Before lowering the cap, check the largest
runs your instance has: the Runs view sorts by tokens.

The hourly cap is only consulted when fleet admission is on
(`ROBOTHOR_ADMISSION_ENABLED` with `ROBOTHOR_ADMISSION_MODE`). It never applies
to interactive runs. Concurrency admission, meaning the slot cap and the reservation for
interactive work, is capacity rather than spend, and is unchanged. See
[Configuration](reference/configuration.md) for every setting.

## Inventory

**Mid-run?** answers whether the *default* can stop or refuse an interactive
or workflow run partway through.

### Admission and scheduling

| Stop | Where | Setting (default) | Mid-run? | What you see | Kind | `budget_stop` |
|---|---|---|---|---|---|---|
| Fleet hourly cost cap | `pool.py` `FleetPool.cost_cap_crossed`, `admission.py` `admit` | See above | No; never refuses | The step on the run and a warning alert | Budget (report) | yes, observe |
| Fleet concurrency and interactive reservation | `pool.py` `can_start` | `ROBOTHOR_MAX_CONCURRENT_AGENTS` (3), `ROBOTHOR_RESERVED_INTERACTIVE_SLOTS` (1), admission flags (off) | Refuses scheduled fires only | SKIPPED deferral row and a guardrail event | Control (capacity) | no |
| Capacity governor | `capacity_governor.py` | Mode policy and thermal readings | No; lowers the pool's slot count | Log "Capacity: mode=..." | Control | no |
| Cron dedup, agent error breaker, spend velocity, safety timeout | `scheduler.py`, `hooks.py`, `workflow_backlog.py`, `fleet_breakers.py` | `ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS` (5; 0 = off), `ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS` (3; 0 = off), `ROBOTHOR_AGENT_BREAKER_ERROR_RATE` (0.60; 0.0 = off), `ROBOTHOR_AGENT_BREAKER_MIN_SAMPLES` (5), `ROBOTHOR_AGENT_BREAKER_WINDOW_SECONDS` (3600), `ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS` (900); timeout + 120 s | Refuses scheduled, hook, and queued workflow runs while open (single half-open probe after cooldown) | Structured `event=circuit_breaker_tripped` log, Prometheus metrics, and a paused CRM task for scheduled runs | Control (safety) | yes, `agent_error_breaker` / `spend_velocity_cap` |
| Workflow already running or rate-limited | `workflow.py` | `rate_limit_per_minute` (0, meaning 60) | Refuses at start | SKIPPED "Skipped: workflow already running" or "Deferred: tool-call rate limit reached" | Control / budget (calls) | no |
| Workflow agent step whose agent stays busy | `workflow.py` `_acquire_agent_instance` | The workflow's `timeout_seconds` (900) | Yes; the step waits, then fails | Step FAILED "Agent <id> busy: ...", then the step's `retry_count` and `on_failure` | Control | no |

### The run loop

| Stop | Where | Setting (default) | Mid-run? | What you see | Kind | `budget_stop` |
|---|---|---|---|---|---|---|
| Runaway-token hard cap | `loop_guards.py` `_runaway` | See above | Yes, at 5,000,000 tokens | "I had to stop: this request grew too large…", `budget_exhausted`, the step and a critical alert | Budget (stop) | yes, `runaway_token_cap`, enforce |
| Runaway-cost circuit breaker | `loop_guards.py` `_runaway_cost` | `ROBOTHOR_RUNAWAY_COST_USD` (25.0; 0 = off) | Yes, at $25 (or larger `max_cost_usd`) | "I had to stop: this run reached the emergency spend circuit-breaker…", `budget_exhausted`, the step and a critical alert | Control (safety) | yes, `runaway_cost_cap`, enforce |
| Stuck-loop circuit breaker | `loop_guards.py` `_stuck_loop` | `ROBOTHOR_STUCK_LOOP_THRESHOLD` (5; 0 = off) | Yes, at 5 identical calls | "I had to stop: the same tool call repeated without making progress…", `budget_exhausted`, the step | Control (safety) | yes, `stuck_loop`, enforce |
| Runaway-token soft alert | `loop_guards.py` `_runaway` | `ROBOTHOR_RUNAWAY_ALERT_TOKENS` (500,000) | No; alert only | Alert "Runaway-token alert" | Budget (alert) | no |
| Per-agent cost cap | `runner.py` `_run_loop` hard-budget check | `v2.hard_budget` (false) and `v2.max_cost_usd` (0) | No; off unless the manifest sets both | A forced final summary, "Hard budget limit reached (explicit cost cap).", `budget_exhausted` | Budget (explicit) | yes, `hard_budget`, enforce |
| Per-agent cost pre-flight | `runner.py` `_run_loop` | Same as the per-agent cost cap | No; off by default | Tools removed for the next call | Budget (explicit) | no |
| Goal token budget | `goals/runtime.py`, `runtime/provider_budget.py` | The goal's explicit token budget (none) | Only for goal runs that set one | "Explicit goal token budget exhausted" | Budget (explicit) | no |
| Funded request budget | `request_budget.py`, `brave_budget.py` | Opt-in budget scopes only (sales, benchmarks) | No by default | `RequestBudgetError` text | Budget (explicit) | no |
| Iteration safety cap | `runner.py` `_run_loop` | Manifest `safety_cap` (200; heartbeat 50, worker 80; 0 = none) | Yes, at 200 iterations | A forced final summary, "Safety limit reached (N iterations).", `budget_exhausted` | Control (safety) | yes, `safety_cap`, enforce |
| Soft check-in | `run_pacing.py` | `ROBOTHOR_MAX_ITERATIONS` (20) | No; a nudge | An engine note | Control | no |
| Error escalation abort | `runner.py` | 10 total errors (constant) | Yes | "Too many errors (N total)." | Control (safety) | no |
| Context compaction and ceiling | `context_budget.py`, `compaction.py`, `context_fit.py` | `ROBOTHOR_COMPACTION_TRIGGER_TOKENS` (80,000) | Degrades only (older tool results elided, history summarized) | An engine note; log "Proactive compaction at iter N: a→b messages, ~x→~y tokens", with "nothing reduced: <why>" when it could not shrink | Budget (tokens), degrade | no |
| Wall-clock run budget, wrap-up and expiry | `run_deadline.py` | `ROBOTHOR_RUN_WRAPUP_FRACTION` (0.9), `ROBOTHOR_RUN_BUDGET_SECONDS` (0), only under `ROBOTHOR_STEP_EFFICIENCY_MODE=enforce` | No by default | "Wall-clock budget exhausted", plus a guardrail event `run_budget` | Control (time) | no; guardrail event |
| Loop wall-clock self-check, stall watchdog, outer timeout | `loop_guards.py`, `stall_watchdog.py`, `runner.py` | Agent `timeout_seconds` (600; Telegram 86,400); `ROBOTHOR_MAX_WALLCLOCK_SECONDS` | Yes, at the timeout | TIMEOUT, "Circuit-breaker hard timeout" or "No progress for Ns" | Control (time) | no |
| Durable operator stop (pause or cancel) | `runtime/controls.py`, `runtime/provider_budget.py`, `runtime/failure.py` | `agent_runtime_controls` rows you write | Yes, on your instruction | CANCELLED "Stopped as requested." | Control | yes, `durable_stop`, enforce |
| Operator interrupt | `loop_guards.py` | Your action | Yes | CANCELLED | Control | no |
| Host runtime deadline | `runtime/deadlines.py` | The managed host's deadline | When the host sets one | "Runtime deadline expired" | Control | no |
| Finalization budget | `finalization_budget.py` | 60 s per step, 150 s total (constants) | After the loop; skips steps | Log line | Control | no |
| Daemon shutdown budget | `shutdown_budget.py` | 12 s plus 3 s margin (constants) | On restart | "Cancelled: engine shutdown mid-run" | Control | no |

### Models, tools and sub-agents

| Stop | Where | Setting (default) | Mid-run? | What you see | Kind | `budget_stop` |
|---|---|---|---|---|---|---|
| Per-call LLM timeout | `llm_budgets.py`, `llm_client.py` | `ROBOTHOR_LLM_TIMEOUT` (120), `ROBOTHOR_LLM_TIMEOUT_BATCH` (300) | Degrades to the next model; the whole chain failing fails the run | Retry log lines; FAILED | Control (time) | no |
| Model breaker and spent credentials | `llm_client.py` | `ROBOTHOR_MODEL_BREAKER_THRESHOLD` (3), `ROBOTHOR_MODEL_BREAKER_COOLDOWN` (600) | Degrades (fallback model) | Log line and breaker alert | Control | no |
| Workflow deadline and outer timeout | `workflow_budget.py`, `workflow.py` | Workflow `timeout_seconds` (900) | Yes | Step or run TIMEOUT naming the step | Control (time) | no |
| Tool rate limit | `guardrails.py`, `tool_throttle.py` | `v2.rate_limit_per_minute` (0, meaning 60/min) | No; a call over the limit waits for room, bounded by the run's deadline. A call the deadline reaches first is not run | Nothing on a paced call; at the deadline the call reads "Not run: the run reached its wall-clock budget" | Budget (calls), degrade | no |
| Per-tool timeout | `tool_turn.py`, `tools/registry.py` | `v2.tool_timeout_seconds` (120) | The tool fails; the run continues | "Tool 'x' timed out" | Control | no |
| `execute_code` and RLM caps | `tool_turn.py`, `rlm_tool.py` | `ROBOTHOR_EXECUTE_CODE_MAX_CALLS` (200), `ROBOTHOR_RLM_MAX_BUDGET` (2.0) | Refuses the tool call | "RLM budget exceeded" | Budget / control | no |
| Spawn limits | `tools/handlers/spawn.py`, `spawn_limits.py` | Nesting depth 2, `ROBOTHOR_MAX_SPAWN_BATCH` (10), `ROBOTHOR_MAX_CONCURRENT_SPAWNS` (10) | Refuses the spawn call | "Max nesting depth exceeded" and similar | Control | no |
| Memory block budget | `memory/blocks.py` | `MEMORY_BLOCK_BUDGET` (off) | No | A note naming the block | Budget | no |

`robothor/autonomy/budget.py` is a monthly spend projection, not a run stop.

## Uniform fleet circuit-breakers

Rather than capping legitimate high-volume traffic with static daily run, pass,
or turn limits, the engine uses rolling anomaly circuit-breakers in
`robothor/engine/fleet_breakers.py` and `robothor/engine/circuit_breakers.py`:

* **Agent error breaker (`AgentErrorBreaker`)**: tracks a thread-safe rolling
  window of outcomes per scope (`agent_id`, `<agent_id>:<kind>` such as
  `<agent_id>:heartbeat`, or `workflow:<id>`). Healthy traffic of any volume
  stays `closed`. A scope trips `open` when consecutive failures reach
  `ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS` (default `5`), consecutive
  identical error signatures reach `ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS`
  (default `3`), or the rolling failure ratio reaches
  `ROBOTHOR_AGENT_BREAKER_ERROR_RATE` (default `0.60`) with at least
  `ROBOTHOR_AGENT_BREAKER_MIN_SAMPLES` (default `5`) samples inside
  `ROBOTHOR_AGENT_BREAKER_WINDOW_SECONDS` (default `3600`). Automatic trips
  transition to `half_open` after `ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS`
  (default `900`), admitting a single probe run; a passing probe closes the
  circuit and clears the pre-recovery failure window, while a failing probe
  re-opens it. Persisted `agent_schedules.consecutive_errors` pauses stay
  `open` until explicitly reset via `POST /api/breakers/{scope}/reset` or the
  Automations `reset-breaker` endpoint, matching the dashboard's
  `breaker_tripped` state so slower hourly/daily jobs are never silently
  unpaused after cooldown.
  * **Enforced paths**: `agent_id` (and `<agent_id>:<kind>`) scopes are enforced
    on scheduled agent runs (cron, heartbeat, worker, ambient) and event-hook
    agent triggers (hook events skipped by an open breaker are delayed-requeued
    and dead-lettered if the requeue budget expires, never silently dropped).
    `workflow:<id>` scopes are enforced on cron-triggered workflows
    (`CronScheduler._run_workflow`), hook-triggered workflows
    (`EventHooks._run_workflow`, which dead-letters skipped events), and
    queued workflow backlog draining (`WorkflowBacklog._drain` / `run_now`,
    which pauses queued entries in Redis while tripped). Interactive
    chat turns, explicit manual `/api/agents/{id}/trigger` requests, and nested
    workflow agent steps are not blocked by `AgentErrorBreaker` (in-loop safety
    and spend breakers still apply to every run).
* **Spend velocity breaker (`SpendVelocityBreaker`)**: maintains a thread-safe
  rolling 24-hour spend buffer warmed from recent `agent_runs` rows in
  PostgreSQL at engine boot (`seed_from_runs()`) and updated live from
  incremental tool cost deltas and run completions (`run_finalizer.py` for
  interactive, sub-agent, workflow, scheduled, and hook runs, de-duplicated per
  `run_id`). After warm-start, spend is tracked in-process per engine replica.
  Enforces rolling 24-hour fleet spend (`ROBOTHOR_DAILY_COST_CAP_USD`, default
  `0.0` disabled) and rolling 1-hour per-agent spend
  (`ROBOTHOR_AGENT_HOURLY_COST_CAP_USD`, default `0.0` disabled) directly once
  configured. The existing observe-only `ROBOTHOR_HOURLY_COST_CAP_USD` ($5/hr
  reporting threshold) is included in snapshots for visibility only and never
  stops or refuses a run.
* **In-loop safety breakers**: `stuck_loop` (`ROBOTHOR_STUCK_LOOP_THRESHOLD`)
  and `runaway_cost_cap` (`ROBOTHOR_RUNAWAY_COST_USD`) stop single runaway runs
  cleanly between tool iterations without truncating normal reasoning.

### Structured logs and Prometheus metrics

Every trip emits a structured `WARNING` line:

```text
event=circuit_breaker_tripped breaker=<name> scope=<scope> state=open mode=enforce reason="<reason>" observed=<val> limit=<val>
```

Every automatic recovery or manual reset emits:

```text
event=circuit_breaker_recovered breaker=<name> scope=<scope> state=closed reason="<reason>"
```

The engine exposes four Prometheus metrics on `/metrics`:

| Metric | Type | Labels | Purpose |
|---|---|---|---|
| `robothor_circuit_breaker_trips_total` | Counter | `breaker`, `scope`, `mode` | Total circuit-breaker trips |
| `robothor_circuit_breaker_state` | Gauge | `breaker`, `scope` | Live state (`0=closed`, `1=open`, `2=half_open`) for stateful breakers (`agent_error_breaker`, `spend_velocity_cap`); one-shot per-run stops (`stuck_loop`, `runaway_cost_cap`) increment trips only |
| `robothor_budget_stops_total` | Counter | `stop`, `mode` | Total structured `budget_stop` records |
| `robothor_spend_usd_total` | Counter | `agent_id` | Cumulative incremental USD spend per agent |

### Operator inspection and kill-switch API

Mounted on the engine HTTP surface (`robothor/engine/routers/breakers.py`):

* `GET /api/breakers` (`engine:read`) — returns live snapshots of
  `agent_breakers`, `spend_breaker` (rolling 1h/24h totals and caps),
  `model_breakers`, and `manual_trips`.
* `POST /api/breakers/{scope}/trip` (`engine:control`) — opens the manual
  kill-switch for `scope` (`agent_id`, `<agent_id>:<kind>`, or `workflow:<id>`)
  with optional JSON body `{"reason": "..."}`. Manual trips ignore automatic
  cooldown and remain open until explicitly reset.
* `POST /api/breakers/{scope}/reset` (`engine:control`) — closes and clears the
  breaker state for `scope` (including `workflow:<id>`, `spend`/`fleet:spend`,
  and slash-containing model IDs such as `openrouter/anthropic/claude-haiku-4.5`,
  plus any persisted schedule error counter).

## Open questions for the operator

- **One spend stop.** The runaway-token hard cap stops a run; the hourly cost
  cap does not. Rolling the stop back is a revert.

- **Iteration safety cap.** `safety_cap` defaults to 200 and stops a run
  partway. It is recorded as a `budget_stop` step and still enforces. It is
  infinite-loop protection rather than spend, so making it observe by default
  is your decision.
- **Tool rate limit.** The default is 60 calls per minute, above the measured
  peak of normal runs (about 37). In an agent run a call over it waits until
  the minute has room, so the model never sees a refusal for a burst; the
  run's deadline bounds the wait. It is not the runaway guard: `safety_cap`,
  the run's deadline and the runaway-token cap stop a run that never stops
  calling tools.
- **Stops without a `budget_stop` step yet.** The wall-clock, stall, LLM-timeout
  and workflow-deadline stops are controls. They already end the run with a
  TIMEOUT or FAILED status and an ERROR step. They do not record a
  `budget_stop` step yet.
