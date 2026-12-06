# Operator goal pursuit

Goal pursuit is opt-in per tenant. Short-term goals continue across runs until
verified complete, blocked, paused, canceled, or budget-limited. Long-term goals
coordinate short-term execution children, existing CRM tasks, dates and event
watches. Ongoing goals assess a target repeatedly instead of completing.

## Enable and use

Apply the canonical migration chain, including `crm/migrations/126_goal_pursuit.sql`
and `crm/migrations/127_goal_pursuit_cost.sql`, before
running the new engine or bridge. No existing session goal starts executing as a
result of migration. The tenant switch starts disabled.

126 is not a hard dependency of anything else. Without it the engine runs
exactly as it did before goal pursuit existed: the agent task inbox and the
thread claim keep returning tasks, and the feature reports itself off. The same
holds after rolling 126 back. The check is a single probe per process, so the
task inbox pays nothing per query for it — which also means a long-running
engine that was started before the goal migrations were applied needs a
restart before it will see them.

The Goals view supports creation, execution enable/disable, progress inspection,
pause/resume, cancellation, steering and completion approval. Chat has four tools:
`create_pursuit_goal`, `get_pursuit_goal`, `list_pursuit_goals`, and
`update_pursuit_goal`. Main owns these goals; specialists execute delegated work.
Create goals only on explicit operator requests or as execution children of an
already authorized long-term goal. Tool permissions and action approvals remain
in force.

All four tools require a verified owner or admin on the run. An unattended run —
cron, heartbeat, scheduled: the runs that read inbound email — carries no
identity and is refused, so content the agent reads cannot create, steer or
cancel a goal.

The single exception is the goal executor itself, which is already running an
authorized goal and is recognised by that goal's lease rather than by a role.
That exemption is scoped to the goal it was authorized for: it may **create**
only an execution child of that goal, and may **update** only that goal or one
of its own execution children. It cannot reach a top-level goal, somebody
else's child, or any other goal in the tenant — so one authorized goal can
neither fan out into siblings with ceilings of their own, nor record progress,
fabricate evidence, cancel or complete work that is not its own. This matters
because `complete` is the signal an operator reads to know work is finished
and `evidence` is what backs it; a goal run is exactly where untrusted content
lands. Autonomous goal creation is not available; if it is ever wanted it will
be a per-tenant setting an operator turns on.

CLI examples:

```sh
genus goals --tenant example enable
genus goals --tenant example create "Prepare the report" --criterion "Report delivered and receipt verified"
genus goals --tenant example create "Keep reports current" --kind long --mode ongoing --criterion "Latest report covers the previous day" --review-seconds 86400
genus goals --tenant example list
genus goals --tenant example get GOAL_ID
genus goals --tenant example pause GOAL_ID
genus goals --tenant example create "Prepare the report" --criterion "Report delivered" --cost-budget-usd 25 --max-attempts 20 --deadline-seconds 604800
genus goals --tenant example resume GOAL_ID --cost-budget-usd 50
genus goals --tenant example resume GOAL_ID --clear-cost-budget
genus goals --tenant example reconcile GOAL_ID --note "Verified external state"
genus goals --tenant example update GOAL_ID --file update.json
```

`update.json` is a `GoalUpdate` object, including the current `version`. For example:

```json
{"action":"wait","version":4,"note":"Waiting for the reply","event_type":"email.new","event_match":{"thread_id":"abc"},"wake_at":"2030-01-02T14:00:00Z"}
```

API: `GET/POST /api/goals`, `GET/PATCH /api/goals/{id}`,
`PATCH /api/goals/settings`, and `POST /api/goals/adopt`. These routes require a
verified owner/admin in the request tenant, and reject service credentials.
Creation accepts objective, criteria, kind (`short`/`long`), mode
(`finite`/`ongoing`), optional parent, optional monetary budget in USD (`cost_budget_usd`),
optional `max_attempts` and `deadline_seconds`, human review, review interval,
priority and idempotency `request_key`. Legacy payloads passing `token_budget`
are accepted for backward compatibility and ignored. Reusing a request key returns the existing
goal. Automatic child keys include the parent, criteria and ongoing assessment
period; use an explicit different key for intentionally distinct repeat work.

Updates support progress, evidence, wait, block, complete, assess, pause, resume,
cancel, approve, steer, revise, link_task, unlink_task, and reconciled. Evidence identifies a
zero-based criterion, reference, explanation and `satisfied` assessment. Latest
assessment for each criterion controls completion; tests/commits are not required
for non-coding goals. `revise` is operator-only and clears old criterion evidence;
the previous contract remains in history. `resume`, `approve`, and `steer` are also
operator controls. Autonomous creation and lifecycle tools do not enable the
execution switch.

Legacy session/performance tools remain available, clearly labeled as legacy.
`genus goal` and its explicit alias `genus legacy-goal` preserve their old behavior.
`genus goals adopt LEGACY_TASK_ID` explicitly enrolls a legacy objective, preserving
its source/evidence for reassessment. Adoption is idempotent and does not mutate
the source record.

## Execution and recovery

The scheduler owns a background controller. It polls for newly ready work every
second and continues immediately after each coordination run. One durable lease
per tenant prevents concurrent goal coordinators, including across processes.
Priority then oldest-ready ordering rotates work at run boundaries. Waiting goals
consume no model calls. Pausing a parent pauses its children; resuming restores
the children it paused. A running tool cannot be undone; cancellation stops
subsequent work.

### Which linked tasks the inbox hides

A CRM task linked to a goal is held out of `list_agent_tasks` and the thread
claim only while that goal is **paused, blocked or awaiting review** — live
goals whose work is deliberately on hold, visible in the Goals view, and whose
tasks come straight back on `resume`.

A goal that is complete or canceled owns nothing: its tasks return to their
agents' inboxes. So does every linked task when the tenant switch is off,
because with pursuit disabled no coordinator can be dispatched to collide with
them. Either behaviour would otherwise be permanent — nothing expires a link —
so `update_pursuit_goal` also takes `unlink_task` with a `task_id`, which is
allowed while a goal is held precisely because that is when it matters.

Goal tool admission checks the lease and lifecycle state. When an interrupted
execution or expired lease leaves unresolved mutating effects in
`agent_runtime_effects`, `recovery_required` is set so prior tool results and
external state are inspected and `reconciled` is recorded (by the agent, via
`genus goals reconcile`, or via **Reconcile & resume** in the Goals view) before
mutating tools are allowed. Clean restarts, operator pauses, and zero-write runs
do not wedge goals in recovery or count as agent failures. CRM tasks created
within an execution are linked in the same transaction and deduplicated across
retries by goal, title, body and assignee. Execution children also deduplicate.
External actions retain their existing idempotency contracts; the recovery gate
does not claim exactly-once external execution.

Leases renew every five seconds and expire after 90 seconds. Usage snapshots are
saved with lease renewals. A recovered lease bills its saved usage once and
preserves a reconciliation requirement when unresolved effects exist. Token
counts (`tokens_used`) are tracked
as read-only usage telemetry across coordinator runs, spawned runs, and execution
children, never as a cap or blocker. Optional monetary budgets (`cost_budget_usd`)
enforce actual USD spend across the goal and its execution children; separately
scheduled CRM tasks keep their existing task controls. Monetary caps are checked
between requests and at iteration/tool boundaries; an already in-flight model call
completes before the next request is refused.

### Optional ceilings

Goals are **unbounded by default**: leaving any limit unset (`null`) means
unlimited rather than applying a forced ceiling.

| Limit | Default | Behavior |
|-------|---------|----------|
| Monetary budget (`cost_budget_usd`) | `null` (unlimited) | Enforces actual USD spend across the goal and its execution children. Local `$0.00` models never trip a monetary budget. |
| Maximum runs (`max_attempts`) | `null` (unlimited) | Optional cap on total coordination runs. |
| Deadline (`deadline_seconds` / `deadline_at`) | `null` (unlimited) | Optional wall-clock deadline. |

Token budgets are no longer enforced. Legacy rows carrying `token_budget` load
cleanly and never block on token counts. Provider requests pass through without
pre-request token reservations, USD-to-token conversion, `max_tokens` clipping, or
refusal of multimodal payloads and provider-side tools.

Each optional limit can be set at creation (`--cost-budget-usd`, `--max-attempts`,
`--deadline-seconds`, the matching `CreateGoal` fields, and the Goals form) and
raised or cleared to unlimited on `resume` (for example `--clear-cost-budget` or
`cost_budget_usd: null`). Resuming a goal does not force supplying a ceiling
unless an explicit limit was reached. Blocking on an explicit limit is a request
for an operator decision, never a claim that the goal succeeded or failed.

Coordination runs are paced: at most one run every 30 seconds per tenant. A
single ready goal can no longer hold the controller loop, and a parent cannot
spin turns while its execution child waits for the lease. The pacing clock
lives in the controller process, so an engine that is crash-looping restarts
it each time; stuck-loop detection and optional monetary limits still bound
runaway spend.

Three consecutive repeated blocker reports stop automatic pursuit. Three runs
without a new progress checkpoint or evidence also block — but note that the
pursuit prompt asks for a progress note every run, so that guard resets on the
behaviour it asks for and is not a substitute for the ceilings above. Technical
failures retry with bounded backoff and block after three failed runs. Limits
never imply success.
A finite goal cannot complete with unfinished execution children. Ongoing
assessments require fresh evidence for each period and have a default daily review.

Task-change wake records commit in the same PostgreSQL transaction as task updates.
Waiting on a task that is already `DONE` or `CANCELED` keeps the goal queued so
it inspects the result on the next turn instead of sleeping until its fallback
review. Existing Redis streams are replayed into a durable inbox with
transactional per-tenant cursors and idempotent event IDs. Tenant-scoped events
match their tenant, and untagged events belong to the root/default tenant only.
When no goal is waiting on events, cursors fast-forward via `XREVRANGE count=1`
instead of scanning idle streams, so a watch registered later starts from now
rather than replaying a backlog. Processed events are kept
seven days and goal history 180 days, trimmed on the same once-a-minute timer as
capture. Event capture runs at most once a minute between coordination
turns. No new external watcher integrations are installed. Every wait has a timed
fallback, covering missing or trimmed stream events. Duplicate wakes coalesce,
old events cannot satisfy newly registered watches, and paused goals cannot be
restarted by events. A missed recurring interval causes one current assessment.

## Operations and validation

Inspect goal history and attempts for dispatches, wake events, recovery, retries,
usage and lifecycle changes. Goal history records who changed the objective or
criteria. Important completion, review, blocker, promotion and assessment changes
also enter Main's existing notification inbox. Disabling execution prevents new
dispatches and stops in-flight pursuit; history stays available.

Run `pytest robothor/goals/tests` for lifecycle, controller, HTTP, tool, event and
transaction tests. PostgreSQL tests launch and stop their own temporary cluster
on a private Unix socket; they do not connect to the live database. UI tests live
in `app/__tests__/components/goals-view.test.tsx`.

### Cost when the feature is off

An instance that never enables goal pursuit should not notice it. The
controller polls once a minute rather than once a second while the tenant
switch is off; the `crm_tasks` change trigger returns on a primary-key probe of
that switch before doing any other lookup, and the two lookups behind it are
indexed; and the per-tool-call admission check skips the database entirely for
a tenant with no goal-linked tasks, re-checked at most every thirty seconds.
The one consequence of that cache: if another process creates a tenant's very
first goal-task link, the gate can take up to thirty seconds to start applying
to it. Every link after the first is immediate.

Roll out by applying the migrations, deploying engine/bridge/UI with execution
disabled, then enabling one tenant. Disabling the switch is the runtime rollback:
it stops new dispatches and in-flight pursuit, leaves history intact, and
returns every goal-linked CRM task to its agent's ordinary inbox. Retain the
additive tables and history. Apply code rollback only with execution
disabled. No production migration, service restart or tenant activation is part of
the development/test workflow.
