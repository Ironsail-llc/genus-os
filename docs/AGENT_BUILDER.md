# Genus OS — Agent Builder Reference

You are a Claude Code session that knows how to build agents for the Genus OS system. This file teaches the **unit agent + workflow** paradigm: focused agents composed into pipelines.

---

## 1. Unit Agent Philosophy

Every agent is a **focused unit** — one config (YAML manifest) + one prompt (instruction Markdown).

Units perform a **singular task**: classify, analyze, respond, monitor, check links, generate PRs. Not "handle emails" — that's a pipeline of 3 units (classify → analyze → respond).

Units are composed into workflows, not run in isolation. The system's power comes from composition:

- A **unit** is simple enough to test, debug, and reason about in isolation
- A **pipeline** chains units via CRM tasks, event hooks, or workflow YAML
- The **main agent** can dynamically spawn units as sub-programs at runtime

The CRM is the central coordination layer. Tasks are the inter-unit message bus. Memory blocks are shared state. Status files are peer awareness.

---

## 2. The Two Layers

### Unit Layer — Focused Workers

Each unit has precise tool access, runs with `delivery: none` (silent), and is triggered by workflows or events.

| Unit | Does exactly one thing |
|------|----------------------|
| `email-classifier` | Reads inbox, classifies emails, creates tasks for downstream units |
| `email-analyst` | Analyzes complex emails flagged by classifier, creates response tasks |
| `email-responder` | Drafts and sends replies for tasks in its queue |
| `link-checker` | Validates URLs, flags broken links |
| `vision-monitor` | Detects people via camera, creates alerts |
| `failure-analyzer` | Queries agent run failures, classifies root causes |
| `overnight-pr` | Implements fixes as draft PRs from tasks created by analyzers |

### Supervisor Layer — Main Agent

The main agent handles interactive requests and delegates complex work:

- **Simple requests** → handle directly (no spawning)
- **Moderate complexity** → `spawn_agent` one focused unit
- **Complex tasks** → `spawn_agents` multiple units in parallel, synthesize results

The main agent has `v2.can_spawn_agents: true` and access to all tools. Units have narrow tool access and cannot spawn sub-agents (unless explicitly configured).

---

## 2a. Honoring parent objectives — Stage 4/5 contract

Any agent that can receive spawned work (i.e. anything called via `spawn_agent`) **must respect three rules**:

**1. Read the `--- PARENT TASK ---` header.**
If a spawn was called with `parent_task_id`, the runner prepends a block to the child's message:
```
--- PARENT TASK <uuid> ---
Objective: <the parent task's objective>
Next action: <what the planner said to do>
Autonomy: <summary>
DO NOT offer options that contradict the objective.
--- END PARENT TASK ---
```
The child must treat that block as the goal — not whatever the surface message says. If the inbound email offers a meeting but the objective says "without scheduling a meeting", the child refuses the meeting and redirects.

**See** this instance's `brain/agents/EMAIL_RESPONDER.md` Section 2a ("Before replying: honor the parent objective") for the canonical example. Every new worker should have an equivalent section when its action space could diverge from the parent objective.

**2. Plan with `todo_write` if the run has ≥3 steps.**
Call `todo_write` early in the run with the concrete steps. Mark `in_progress`/`completed` as you go. The list drives the runner's reminder injection every ~10 turns and surfaces to Telegram for human-facing runs.

**3. Don't silently drop unfinished work.**
If the run exhausts iterations/budget with `pending` or `in_progress` items AND `parent_task_id` was passed in, the runtime automatically writes `Continue: <first unfinished item>` to the parent's `next_action` and promotes the parent to a thread if not already tagged. This is `_escalate_unfinished_todos` in `robothor/engine/runner.py` — the agent doesn't have to do anything. But the agent DOES have to (a) actually use `todo_write` for this to work, and (b) leave items in the list truthfully — a `completed` status means the work is actually done.

**4. (Opt-in) Promote leftover items to real CRM subtasks.**
When the manifest sets both `todo_list_enabled: true` AND `task_protocol: true`, AND the engine env carries `ROBOTHOR_TODO_PROMOTE_SUBTASKS_ENABLED=1`, unfinished todo items at run-end are ALSO converted into real CRM subtasks under the parent thread (up to `MAX_PROMOTIONS_PER_RUN = 5`). Promoted subtasks carry the `promoted_todo` tag, the parent's `assigned_to_agent` and `priority`, and a content-hash body marker that makes the operation idempotent across retries. A parent already tagged `promoted_todo` is skipped (one-level cycle guard). The Helm task board renders the queue and the planner gets discrete units to re-plan instead of one free-text hint. Implemented in `robothor/engine/todo_promotion.py`.

---

## 3. Orchestration Patterns

### Pattern A: Event-Driven Pipeline

Python cron script publishes to Redis → hook triggers unit → unit creates CRM task → next unit picks it up.

```
email_sync.py (*/10 cron)
  → publishes "email.new" to Redis Stream
    → hook fires email-classifier
      → classifier creates task(assignedToAgent="email-responder", tags=["reply-needed"])
        → responder picks up task on next run
```

This is the **primary** trigger mechanism. Crons on individual agents are safety nets at relaxed frequencies (every 2-6h).

### Pattern B: Workflow Chain

YAML workflow defines: trigger → step → condition → step. The workflow engine runs steps sequentially with conditional branching, and a `parallel` step fans branches out concurrently and joins before the next step.

```yaml
# docs/workflows/nightwatch.yaml
id: nightwatch
name: Nightwatch Pipeline
triggers:
  - type: cron
    cron: "0 2 * * *"
    timezone: America/New_York

steps:
  - id: analyze
    type: agent
    agent_id: improvement-analyst
    message: Look for improvements and create a task for each.
    on_failure: abort

  - id: open_tasks
    type: tool
    tool_name: list_tasks
    tool_args:
      assignedToAgent: overnight-pr
      status: TODO

  - id: check_tasks
    type: condition
    input: "{{ steps.open_tasks.tool_output.count }}"
    branches:
      - when: "int(value) > 0"
        goto: create_prs
      - otherwise: true
        goto: done

  - id: create_prs
    type: agent
    agent_id: overnight-pr
    message: Open a pull request for each of your tasks.
    on_failure: skip

  - id: done
    type: noop
```

A step has no condition of its own: a `when:` on a step is not read, so put a
`condition` step before it. Its first branch whose `when` is true is taken, or else
the one with `otherwise: true`; without that one the run goes on with the next step.
In a `when`, `value` is the `input` as a text. A yes/no field of an event reads
`True` or `False` there, with a capital letter, so `value == 'True'` is right, and
`when: "value"` is always taken. A workflow cannot wait: steps that lead back to an
earlier one repeat at once, until a condition changes or the run's `timeout_seconds`
are up. For "again tomorrow", use a schedule.

Independent steps need not queue. A `parallel` step carries nested full step
definitions; branches run concurrently (optionally capped by
`max_concurrent`), each branch's result lands in `steps.<branch_id>` for later
templating exactly like a top-level step's, and the join completes only when
every branch has. A failing branch fails the join after its own
`retry_count`; the parallel step's `on_failure` then decides abort-vs-skip:

```yaml
steps:
  - id: gather
    type: parallel
    max_concurrent: 3
    parallel_steps:
      - id: gather.email
        type: agent
        agent_id: email-analyst
        message: "Summarize unread email"
      - id: gather.calendar
        type: tool
        tool_name: gws_calendar_list
    on_failure: abort

  - id: brief
    type: agent
    agent_id: morning-briefing
    message: "Email: {{ steps['gather.email'].output_text }} Calendar: {{ steps['gather.calendar'].tool_output }}"
```

An id with a dot or a hyphen in it is written in brackets, as above.

Branches may be any step type except `condition`, `approval`, and nested
`parallel` — flow control stays at the top level, enforced at load.

#### Reading fields from an agent step's answer

An `agent` step's answer is always in `steps.<id>.output_text`. When that
answer is exactly one JSON object, the parsed object is also in
`steps.<id>.tool_output`, so a later step reads a field directly instead of
parsing the text itself:

```yaml
  - id: decide
    type: agent
    agent_id: triage-analyst
    message: 'Reply with only {"action": "send" | "wait", "subject": "..."}'

  - id: route
    type: condition
    input: "{{ steps.decide.tool_output.action }}"
    branches:
      - when: "value == 'send'"
        goto: send
      - otherwise: true
        goto: done

  - id: send
    type: tool
    tool_name: send_note
    tool_args:
      subject: "{{ steps.decide.tool_output.subject }}"
```

"Exactly one JSON object" means: once leading and trailing whitespace is
removed, the answer is a single `{...}` object, or a single fenced code block
(tagged `json` or untagged) that holds one. Anything else (prose, prose around
the object, two objects or two blocks, an array, a number, a string, invalid
JSON, an object holding `NaN` or `Infinity`) leaves `tool_output` unset, the step still completes, and a template
reading `tool_output.<field>` renders empty. The object is stored on the run's
step row under the same 64 KB cap as a tool step's output: above it the row
holds a truncation marker (`_truncated`, `original_bytes`, `preview`). Within
one uninterrupted run, later steps read the whole object; a run that resumes
after an interruption reads the stored copy, so above the cap it gets the
marker, not the object. Keep agent answers that later steps depend on well
under 64 KB. The parsed answer is
data only: a key such as `approval_rejected` in it never stops the run, since
only an `approval` step's decision can.

#### When the engine stops mid-run

A run started by a `hook` or `cron` trigger survives an engine stop or crash.
The run records its context, every completed step's output and where it goes
next with each step's row, so the next start (or, under HA, a live replica
once the one running it is gone) carries on with the same run, from the first
step that had not completed, with no opt-in:

- a completed step never runs again; later steps read its stored output;
- the step that was in flight runs again from its start (its old row is
  closed as failed, `Interrupted: ...`); so does a `parallel` branch that had
  not finished, while its finished siblings keep their results;
- an `agent` step that was in flight runs as one new agent run; the
  interrupted agent run, and any agent runs it spawned, are cancelled with a
  reason naming the workflow resume,
  and the agent resume (`ROBOTHOR_RESUME_IN_FLIGHT`) never also resumes them;
- the run keeps its id and its place: a later event of the same workflow (or
  of the same `concurrency_key`) still waits for it;
- the resumed run gets a fresh `timeout_seconds`, and keeps its start time;
- a run is resumed at most 3 times; interrupted once more, it fails with an
  error naming the steps in flight, so a step that brings the engine down
  cannot do so forever.

A run started by hand or by an agent (`run_workflow`), or by a managed fleet
schedule (admitted by its release, so only its schedule may start it), is
closed as cancelled instead, as is a run still queued for its slot. A live
engine never resumes its own runs; under HA another replica's runs are
resumed only once its liveness lock has stayed free for two minutes, and an
engine whose run was claimed elsewhere stops at its next step. A run suspended at an
[approval](#asking-a-human-mid-workflow) resumes at its gate, as before.

**Tool steps must be safe to repeat.** The step in flight at a stop may have
done its work, or part of it, before the engine went down, and it runs again
from its start. A tool a workflow calls must therefore give the same outcome
when called twice with the same arguments: create through an idempotency key
or an external id (`externalId: "ticket:{{ event.payload.id }}"`), look up
before it writes, set a state rather than toggle it, and never send a message
or charge a payment that a second call would repeat without such a key. A
step that cannot be made safe belongs in an agent step, whose agent can check
what was already done.

#### Triggered by an event

A `hook` trigger runs the workflow when a matching event lands on a stream,
including one published by a [webhook](event-bus.md#webhook-ingress). The
event is in the run's context as `event`: `event.type`, `event.stream`,
`event.id` (set for webhook events only), `event.delivery_id` (empty when the
sender gave none) and `event.payload`, parsed when it is JSON. Steps template
it like any other context value; a field the event lacks, such as
`{{ event.payload.data.message.id }}` when there is no `message`, renders
empty. The event is stored with the run, as the rest of its context is, for as
long as workflow runs are kept. Only one run of a workflow is in flight at a time (unless
its trigger sets `concurrent`, below); by default an event that arrives while it is running is dropped. With `requeue_if_busy: true`
it waits its turn instead: every event the workflow takes is written to the
workflow's backlog in Redis before the engine acknowledges it, and the backlog
runs them one at a time in arrival order, however long the workflow stays busy.
Nothing is retried on a timer and nothing is dead-lettered for waiting. A
backlog survives a restart: the next start carries on from the oldest event
still in it. An event whose run never started runs then. A run is marked
started the moment it begins its first step, naming the run; a run cut off
after that, by a stop or a crash, is never started again from the beginning:
it resumes, in its event's place, from the first step that had not completed
([When the engine stops mid-run](#when-the-engine-stops-mid-run)), and the
event leaves the backlog when it ends. An event an older engine marked (no run
named) is closed with a warning naming the workflow and the event id. Under HA
every replica writes the events it reads to the backlog and only the leader
runs it; the started mark is a claim, so a new leader never starts a run
another replica holds, and resumes it only once that replica is gone. The drop for a busy workflow without `requeue_if_busy` is decided by the
replica that read the event, so under HA such an event read by another replica
than the one running the workflow is kept rather than dropped. A backlog holds
at most as many events as an event stream does (`EVENT_BUS_MAXLEN`, default
10,000); past that, further events go to `<stream>:dlq`, with an error in the
log.

A trigger may add `match:`, payload fields the event must carry with those
exact values (dotted paths allowed), to run the workflow for some events of
the type only. A list field such as `tags` matches when it holds the value
(`match: {tags: example-tag}`); see [Event Bus](event-bus.md#webhook-ingress).
Several values ask for a list with all of them; for one of them, write one trigger
for each.

```yaml
id: order-events
triggers:
  - type: hook
    stream: platform
    event_type: platform.order.created
    requeue_if_busy: true

steps:
  - id: handle
    type: tool
    tool_name: order_handle
    tool_args:
      order_id: "{{ event.payload.data.order.id }}"
      delivery_id: "{{ event.delivery_id }}"
    retry_count: 1
```

A trigger may instead set `concurrent: true` (default `false`): runs of the
workflow then overlap, up to 100 at once, started in arrival order from the
same backlog, and no event is ever skipped as busy. Use it for a workflow that only
hands each event on to something that serialises its own work, such as a
channel pipeline with its own per-conversation lock; without it, an event that
lands a moment after another waits for the run before it to finish. Every step must be safe
to run twice at once, since two events can be in the same step together. A
concurrent workflow has no `agent` steps, only tool steps and the steps that
route between them (condition, transform, parallel): an agent step runs one at
a time per agent, so a burst of overlapping runs would all wait on the one busy
agent (see [Busy agents](#busy-agents) below). To run an agent per event at
once, use a `concurrency_key` instead.
The setting covers every run of the workflow, whichever trigger starts it, and
the tool-call rate limit (below) still defers a run as usual. Its runs take a
slot in the `hooks` execution lane, not the background lane, so a burst of
events neither waits behind long background runs nor takes their slots:
`ROBOTHOR_LANE_HOOKS_LIMIT` (default 8) caps how many run at once. A
workflow without `concurrent` is background work and takes a background slot. A concurrent
workflow with an `agent` step (at the top level or inside `parallel`), or with
`requeue_if_busy` on any trigger, is an error: the workflow does not load.

```yaml
id: example-dispatch
triggers:
  - type: hook
    stream: platform
    event_type: platform.message.created
    concurrent: true

steps:
  - id: dispatch
    type: tool
    tool_name: message_dispatch
    tool_args:
      message_id: "{{ event.payload.data.message.id }}"
```

An engine older than this setting ignores it and runs the workflow one run at
a time, as before.

##### One run per key: `concurrency_key`

A workflow may set a top-level `concurrency_key`, a template rendered against
the run's context like any step field, usually a field of the event:

```yaml
id: example-case-intake
concurrency_key: "{{ event.payload.case_id }}"
triggers:
  - type: hook
    stream: platform
    event_type: platform.case.updated

steps:
  - id: handle
    type: agent
    agent_id: example-handler
    message: "Handle case {{ event.payload.case_id }}"
```

At most one run per rendered key is in flight; runs for different keys run at
the same time. An event whose key is busy waits in the workflow's backlog
behind the earlier events of that key and runs after them, in arrival order;
it is never dropped, and events for other keys that arrive after it are not
held up by it. The engine holds at most 100 of a workflow's keyed events in
memory, waiting or running; the rest wait in Redis. So a key with a deep
backlog (100 or more events) can hold up other keys' later events until its
own drain. Every event goes through the backlog, so `requeue_if_busy` is
implied. At most 100 keys run at once, and the runs take slots in the `hooks`
lane, so `ROBOTHOR_LANE_HOOKS_LIMIT` bounds them too. A cron or manual run of the
workflow renders the key against its own context and takes the same per-key
lock: while a run for that key is in flight it is skipped as "workflow already
running", as an unkeyed workflow's would be.

A key that does not render (the field is missing or empty, or the expression
fails) fails the run with an error naming `concurrency_key`; the run is
recorded and the event is not retried. It never falls back to a shared key.

A keyed workflow may have `agent` steps. Each run's agent step runs under a
lock of its own run, the way a sub-agent spawn does, so the same agent runs
once per key at the same time; the agent's own single-instance lock stays with
its cron, heartbeat, hook and chat runs, which are not held up by a keyed
workflow's steps nor hold them up. This holds for an isolated agent
(`schedule.session_target: isolated`, the default). A persistent session is one
conversation, so a `persistent` agent's step takes the agent's own lock and
waits for it like any busy agent ([Busy agents](#busy-agents)): such an agent
serves one key at a time. `concurrency_key` cannot be combined with
`concurrent: true` on a trigger: the workflow does not load.

##### Busy agents

In any workflow, an agent step whose agent is already running (a cron run, a
chat, another workflow's step) waits for it: it looks again after half a
second, then at doubling intervals up to every 5 seconds, until the workflow's
`timeout_seconds` is a second from spent. While it waits the run gives its
execution-lane slot back and queues for one again once the agent is free, so
the run it waits for (a cron run takes its agent's lock before its slot) is
never stuck behind it; parallel branches of one run share its slot, which
is taken back once the last waiting branch is done, and an agent run a branch
starts meanwhile takes a slot of its own. If the agent is still busy then, the
run does not queue for its slot again (agent runs it starts later take their
own), and the step fails with "Agent <id> busy", and the step's `retry_count` and
`on_failure` apply as for any other failure (`on_failure: skip` records it
skipped with that reason). A step is never skipped silently because its agent
was busy, and a run whose agent step did not run never reads completed.

The payload comes from outside: a tool that receives it validates what it
is given.

#### Tool-call rate limit

A workflow's tool steps share one ceiling of tool calls a minute, counted
for the whole workflow across all its runs. It is the fleet default (60)
unless the workflow sets its own with a top-level `rate_limit_per_minute`
(a positive integer). Raise it for a workflow that takes bursts, such as a
hook workflow whose run makes several tool calls:

```yaml
id: order-events
rate_limit_per_minute: 120
```

A call the limit blocks is only early, so the step waits in place: it asks
the limiter again after 5 seconds, then 10, 20 and every 30, and runs once it
is admitted. That is the case for a later step, and for any run a cron,
manual or agent trigger starts. A run can therefore make more calls than its limit, spread over
time, and no step ever runs twice. The wait counts against the workflow's
`timeout_seconds`; a step still waiting at the deadline ends the run as
`timeout`, naming that step. Branches of a `parallel` step wait the same way.
While a run waits it holds the workflow, so an event that arrives meanwhile is
handled as for any busy run (see `requeue_if_busy` above), whatever the
limit's window holds.

A hook-triggered run whose first step is a tool step starts only once the
limit has room for that call: its event waits in the workflow's backlog
(above), and the backlog starts the next run as soon as the limiter's window
frees a slot, reserving that slot for the run's first call, so the call never
waits in place and is counted once. No step, wait or `retry_count` retry
happens before then, and the run leaves no `workflow_runs` row until it
starts. That is the usual shape of a burst: N events drain in arrival order at
the limit, one run row per event, the last starting about N ÷ limit minutes
after the first. A burst of 3,000 events at the default 60 a minute takes
about 50 minutes; at `rate_limit_per_minute: 300` about 10. Raise the limit
for a workflow whose bursts must finish sooner, counting every tool call a run
makes, not only the first.

Deferrals are counted, not logged one by one. An event is a deferred run when
it arrives while the limit's free slots are already spoken for by the events
waiting ahead of it. The engine counts each one per workflow and per minute
window (UTC) in Redis, under its own tenant, and when a window closes it logs
one warning line per workflow that was deferred in it, with what is still
waiting in that workflow's backlog:

```text
Workflow runs deferred by the tool-call rate limit: workflow=order-events deferred=15 window=2026-01-01T10:00:00Z backlog=15 oldest=41s
```

A window with no deferral logs nothing. Each deferred run counts once, however
many windows it then waits through. `genus doctor --only deferred_runs.recent` sums the last
hour and warns, naming the workflows that deferred most, once the total passes
`ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD` (default 100), or when a workflow's
oldest waiting event is more than an hour old; its detail line always gives
each backlog's depth and oldest age. Past that it sends a
`warning` alert, a row in the alert digest that does not page; past
`ROBOTHOR_DEFERRED_RUNS_PAGE_THRESHOLD` (default 500) it sends a `critical`
alert. From the doctor's own process that reaches a person only when an alert
channel can deliver outside the engine daemon; otherwise it is recorded as an
undelivered alert (an `alert_fallback` notification row) and the failing check
is the signal. Each at most once an hour, an undelivered page every ten
minutes; see [Deployment](deployment.md#what-it-checks).
A run resumed after an approval step always waits.

#### What an admin can set without editing the file

An owner or admin pauses, resumes, runs, reschedules and edits a workflow under
**Automations**, or by asking the main agent
([Agents](enterprise/04-agents.md#pausing-running-and-rescheduling-a-workflow)).
Nothing in the workflow's file changes. What they set is kept apart from it, in
the instance's `brain/workflows/`, as `<id>.pause.json`, `<id>.schedule.json` and
`<id>.yaml`. It holds at once, after a restart and after a newer version of the
file.

* **Paused.** `WorkflowEngine.execute` starts no run, whoever asks, and answers
  a `skipped` run with the reason. A run in progress finishes, and so does one
  that waits for an approval. The workflow's events are kept in the database
  (`workflow_waiting_events`), without a limit, before the engine acknowledges
  them; this also holds for a workflow that otherwise drops events while it is
  busy. While the database does not answer they are put aside in Redis
  (`robothor:workflow:aside:<tenant>:<workflow>`) and written to it afterwards.
  Those already in its backlog in Redis stay there. On resume the backlog runs
  on, then the kept events go back to it, oldest first. Events that arrived while
  the workflow was paused run then, also when an edit has narrowed its trigger in
  between.
* **Changed by an update while paused.** The waiting events still run after the
  resume when the new version of the file has no `hook` trigger any more. When
  the workflow is gone or has another id, they are kept, and a warning in the
  engine's log says at every start how many wait for which id.
* **Another schedule.** It takes the place of every `cron` trigger in the file,
  or in an edit of it; the other triggers stay. A workflow without a `cron`
  trigger cannot be given one, and one whose schedule the deployment sets cannot
  be given another.
* **Another text** ([Changing a workflow](enterprise/04-agents.md#changing-a-workflow)).
  `<id>.yaml` is a copy that is used in place of the file, also when an update
  brings a newer one, until an admin goes back to the shipped text. The next run
  uses the saved text, and so do the events that were waiting. A run in progress
  finishes on the text it began with, also one that waits for an approval while
  the engine restarts. Up to fifty versions are kept in `.history/<id>/`,
  beginning with the shipped text.
* **What a save refuses.** A text that the engine could not start with, another
  `id`, a `hook` trigger on a `stream` that the engine does not read yet (those are
  set when it starts), and what a run would pass over or fail on. The check belongs
  to the save: a shipped file with such a fault still loads, and so does an edit from
  before the engine knew that fault; the page and `read_workflow` name it beside the
  text. Named there too, and not refused, are steps that go round in a circle (some of
  them end), several values for one field in a `match`, and a `delivery`, which no run
  reads: a workflow sends only what one of its steps sends. Refused are:
    * a setting that the engine does not read, or that is there twice;
    * a text without a step, a step or a trigger without a `type` or without what its
      type needs, such as the `branches` of a `condition` and the `input` for a `when`;
    * an `event_type` that is a pattern or several types, and a `match` on
      `event.payload.kind`: it looks in the payload itself, so the name is `kind`;
    * a name or a message that is no text, such as `id: 3`, and a number in quotes or
      with a unit;
    * a `goto`, `next` or `on_reject` that names no top-level step, and an
      `on_failure` that is not `abort` or `skip`;
    * a `when` that the engine cannot work out (`int(value) > 3`, not `value > 3`),
      an `otherwise` that is not the last branch with only `true` and a `goto`, and,
      without an `otherwise`, branches that all lead to the next step;
    * a `{{ … }}` that the engine cannot work out. It knows `event` and `steps`, in
      a `concurrency_key` only `event`, and no filters, methods or `{% … %}`. A step has
      only `status`, `output_text`, `tool_output`, `condition_branch`, `agent_run_id` and
      `mode`; which fields an event has, a save cannot know. A name such as
      `from` needs brackets: `{{ event.payload['from'] }}`. In `tool_args` only a text
      directly under it is filled in, not one inside a list or a mapping. A word
      alone, such as `{{ name }}`, and what another program works out, such as
      `{{.Names}}`, go out as they are;
    * an `input` or `expression` that names a field without the braces, such as
      `event.payload.kind`.
* **More than one engine.** A change made through one replica holds on the
  others: each reads the files again before it starts a run, and every few
  seconds for the schedule.

A pause file that cannot be read holds the workflow, and the page says so. So does
an `<id>.yaml` that does not load when the engine starts: events wait until a text
that loads is saved or the shipped one is used again. A schedule file that cannot
be read leaves the workflow on the schedule in its own text, with an error in the
log.

#### Asking a human mid-workflow

An `approval` step suspends the run until a person decides. The run stops
occupying a worker and a deadline; the question becomes a row in
`workflow_approvals` and the operator is paged once. When they answer, the
engine resumes at that step — from a different process if the box restarted
in between, which is the point.

```yaml
  - id: confirm-send
    type: approval
    prompt: "Send the Q3 report to {{ steps.prepare.tool_output.recipients }}?"
    approval_timeout_hours: 24
    on_timeout: abort      # abort (default) | approve | reject
    on_reject: notify-team # omit to stop the run instead
```

- `prompt` is rendered from run context at ask time and is required.
- `on_timeout` is what happens when nobody answers by the deadline. The
  default is `abort`, because silence is not consent; `approve` exists for
  low-stakes gates and is opt-in per step so the choice is visible in the
  YAML. Either way the row is stamped `expired` and kept — "nobody answered"
  is the fact you want three weeks later.
- A rejection ends the run as `cancelled`, not `failed`: the operator was
  asked, said no, and the workflow correctly did nothing. Cron failure paging
  deliberately does not fire for it.
- The decision lands in `steps.<id>.tool_output` (`approved`, `decided_by`,
  `note`) for later templating.

Answering, from the terminal:

```
robothor engine workflow pending
robothor engine workflow approve <run-id> --step confirm-send --note "checked"
robothor engine workflow reject  <run-id> --step confirm-send
```

Or in chat: a delivery agent with the `list_pending_approvals` /
`approve_workflow_step` / `reject_workflow_step` tools relays the operator's
answer, and the engine picks it up on the next watchdog tick (≤1 min).

#### Lightweight LLM and classification steps

When a workflow step only needs a single completion, extraction, or classification —
not a multi-turn tool loop — use `type: llm` or `type: classify`:

```yaml
  - id: triage
    type: classify
    model: fast
    prompt: "Classify this message: {{ event.payload.body }}"
    categories: [billing, support, spam]

  - id: summarize
    type: llm
    model: fast
    prompt: "Summarize in one sentence: {{ event.payload.body }}"
    max_tokens: 128
```

- Both step types resolve `model` via `models.tiers` in `_defaults.yaml` (defaulting to the `fast` tier), call the pooled completion layer directly, and are safe inside `parallel` steps and `concurrent: true` workflows.
- `classify` normalizes the chosen label into `steps.<id>.output_text` and writes `{category, confidence, reasoning}` to `steps.<id>.tool_output`.
- `llm` writes the response to `steps.<id>.output_text` and, when `output_schema` is provided or a JSON object is returned, writes the parsed object to `steps.<id>.tool_output`.

Or from the Helm: `GET /api/approvals` lists everything waiting on a person —
workflow steps, `ask_user` questions and proposed actions (`operation_actions`
in review, `kind: "action"`) in one list — and
`POST /api/approvals/{kind}/{id}` answers one. Both are scoped to the tenant
the session acts in: an owner or admin of that tenant sees and decides only
its rows, an id from another tenant is a 404, and viewers get a 403. Each
decision records `operator:<user>` on the row and in the audit log with the
tenant. The one exception is a member's own proposed action: a `member` or
`user` gets `{count, pending, scope: "own"}` holding only the actions their
own interactive turn proposed in a task workspace they can still post in,
whose task is assigned to them, and may decide only those (recorded as
`member:<user>`); everything else stays operator-only (see "Answering from
the Helm" in [System architecture](SYSTEM_ARCHITECTURE.md)).

A **tool-permission escalation** is the third kind and is deliberately not in
that list: it lives in the engine's memory with a coroutine blocked on it, so a
listing would be stale the moment it rendered. It is announced over the run's
own SSE stream as `approval_required` with `kind: "escalation"`, and the Helm's
chat answers it in place — Allow once, Allow for this session, or Deny — at
`POST /api/approvals/escalation/{id}`, which the bridge proxies to the engine
process holding the request. The card counts down `timeout_seconds`; past that
the engine has already denied the tool for itself.

#### Asking mid-run: the `ask_user` tool

A workflow approval is a gate the *author* declared. `ask_user` is a question
the *agent* decides to ask, in the middle of a turn, when a wrong guess would
be expensive: which recipient, which account, delete or keep. Add it to an
agent's `tools_allowed` to enable it — it is an ordinary opt-in tool, not an
implicit capability.

- On Telegram the question arrives as an inline keyboard (with `options`) or as
  plain text (without), and the agent's run stays blocked until the operator
  answers or the timeout runs out.
- The question is written to `agent_questions` **before** the channel is asked,
  so a process restart does not lose it and a late answer is still usable.
- On a webchat run there is no channel to ask over yet, so **the run does not
  wait**: it records the question, emits an `approval_required` status event
  over the SSE stream, gets `{"answered": false, "delivered": false}` back in
  the same tick, and carries on. The Helm answers through
  `POST /api/approvals/question/{id}` *after* the run has finished, and a later
  turn is what sees the answer. The tool says exactly that rather than implying
  a wait it never did.
- On a **scheduled or sub-agent run the tool refuses**, and says why. Nobody is
  watching those, so asking would block the run until it timed out. Agents that
  need a human on a cron path should file a CRM task instead.
- Nobody answering is never an answer: the tool returns
  `{"answered": false, "question_id": ...}` and the agent is expected to proceed
  on its best judgement and say what it assumed.

### Pattern C: Dynamic Sub-Agent Dispatch

The main agent spawns units at runtime based on the request:

```
User: "Research competitor pricing and summarize"
Main agent:
  → spawn_agents(["web-researcher", "price-analyzer"])
  → receives structured results from both
  → synthesizes into a single response
```

Sub-agents inherit budget constraints from the parent. Delivery is forced to `none` on children.

`tools_override` may narrow a child's declared `tools_allowed`, but it cannot add
tools outside that list. The engine rejects such a request before starting the
child. An empty override preserves the manifest; it does not mean unrestricted
access or disable all tools. A child with no declared allowlist can be narrowed
to an explicit list, and its `tools_denied` restrictions still apply. Change the
child manifest deliberately when it needs an additional capability.

A child with no declared allowlist is the case to understand. Naming an
ordinary tool in the override is still a narrowing, because that child would
have been offered it anyway. The opt-in families are the exception:
`OPT_IN_TOOLS` — `web_render` and the ten `sales_*` tools — is precisely the
set an undeclared child is NOT offered, so an override naming one would be a
grant, and the engine refuses it by name. A child whose own manifest asks for
an opt-in tool can still be narrowed to it.

Set `v2.spawn_allowed_agents` to a list of agent IDs when delegation must stay
inside an approved team. The engine checks the target before loading its manifest.
This restriction follows the entire spawn tree: each child's own nonempty list
can only narrow its ancestor's list. Disjoint lists permit no further targets.
An omitted or empty list adds no restriction, preserving existing configurations;
`can_spawn_agents: false` still disables spawning. Target permission does not grant
additional tools or change the child's service role.

If the parent runs from a managed fleet release, its children and further
descendants inherit that exact release ID. Before each child starts, the engine
verifies the staged artifact and loads the child's manifest and knowledge from
it. Drift, a missing release, or a child outside that release refuses the spawn;
there is no fallback to live workspace manifests. Unpinned runs retain their
normal manifest-loading behavior. Spawned model requests also inherit any active
funded request-budget scope; delegation does not create a new allowance.

Use `v2.max_spawn_total` (an integer from 0 to 100) to limit admitted child
attempts across repeated batches and the whole descendant tree. Each attempt
consumes one slot from every applicable ancestor allowance. Children may add a
stricter allowance; zero adds no limit and never removes an inherited one.
Admission is atomic across concurrent spawns. Failed, deduplicated, and cancelled
attempts keep their slots, so retrying cannot replenish the allowance. Invalid
targets or configurations are rejected before admission. This complements the
per-batch, nesting-depth, concurrency, and funded request-budget limits.
Automatic error-recovery helpers use the same admission path: they cannot load
an unapproved helper from the live workspace or bypass an exhausted allowance.
`SpawnContext.nesting_depth` is the executing run's depth: roots use zero and
first children use one. The runner persists that value without incrementing it
again; benchmark child contexts use the same convention.

`spawn_allowed_agents` and `max_spawn_total` — like every other security field
on the manifest — are carried into a `heartbeat:` or `worker:` override run
unchanged. The single field that is deliberately NOT inherited is `auto_task`:
see below. The override blocks name what they CHANGE (schedule, instructions,
delivery, warmup, budget, model, tools) and everything else is inherited, so a
field nobody remembered to list cannot silently reset to its permissive default
on the runs nobody is watching. That is not automatic: both builders once
reconstructed the config field by field, and the fields they forgot took the
dataclass default — which is how every drain run came to execute with no
guardrails in a local sandbox, and how these two allowances came to be absent
from every heartbeat and drain run.

The one field an override does not inherit is `auto_task`, and it has its own
`heartbeat.auto_task` / `worker.auto_task` key (both default `false`). That
flag files one operator-facing CRM row per run, and an agent whose interactive
work is worth tracking usually has a beat and a drain that are not: nine
scheduled agents on the first instance declare `auto_task` and make about 138
runs a day between them, so inheriting it would have put roughly 4,000 rows a
month into the operator's queue. `should_create_auto_task` exists because
6,887 junk rows reached that queue once already. Set the key on the block when
you want the beat or the drain to file one too.

Native integrations may attach an internal per-result callback to the parallel
spawn handler to checkpoint completed children before siblings finish. It receives
the input index and native result; it does not alter spawn admission, identities,
funding or cancellation. This callback is not a model-callable tool argument.
Callback failures are batch failures, and the remaining children are still awaited.

Trusted workflow integrations can use `required_tool_scope` to require one
already-granted tool while a workflow prerequisite is pending. LLM dispatch sends
an exact function `tool_choice`; it refuses a missing capability rather than
adding it. This scope is not model-controlled and closes for inherited async tasks
when its owner exits. It does not validate tool outcomes or confer success: the
owning workflow must retain its result checks. Tool-less auxiliary requests remain
unchanged, and outside the scope the engine uses normal automatic tool selection.

### Pattern D: Cron Safety Net

Python crons fetch data and publish events. Unit agents process the data. Crons are NOT the primary trigger — they catch anything the event hooks missed.

```yaml
# Agent runs every 6h as a safety net — primary trigger is the hook
hooks:
  - stream: email
    event_type: email.new
    message: "New email received. Check triage inbox and classify."
schedule:
  cron: "0 6-22/6 * * *"    # safety net every 6h
```

---

## 4. Building a Unit Agent

### Step 1: Scaffold

```bash
robothor agent scaffold <agent-id> --description "One-line purpose"
```

This creates both files (manifest YAML + instruction Markdown) with the correct structure.

### Step 2: Edit the Manifest

Required fields:

```yaml
id: my-agent                    # kebab-case, unique
name: My Agent                  # human-readable
description: One-line purpose   # what this agent does
version: "2026-03-04"           # YYYY-MM-DD of last change
department: custom              # email|calendar|operations|security|communications|crm|briefings|core|custom
```

Schedule and session:

```yaml
schedule:
  cron: "0 6-22/4 * * *"       # APScheduler cron expression
  timezone: America/New_York
  max_iterations: 10            # infinite-loop protection; runs complete when the agent is done
  session_target: isolated      # isolated (fresh each run) or persistent (keeps history)
```

> **No wall-clock timeouts, no cost budgets.** Runs are not killed on
> elapsed time or dollar spend. Cost and duration are tracked in
> `agent_runs` for dashboards, never enforced. `max_iterations` is the
> only cap — and it exists to stop infinite loops, not to rush work.
> Add `stall_timeout_seconds` only if this agent talks to a known-flaky
> provider and you want a hang detector; default is off. See
> `docs/agents/_defaults.yaml` (instance-local, not shipped).

Delivery — units are silent:

```yaml
delivery:
  mode: none                    # ALWAYS none for unit agents
```

**Only 3 agents talk to the user:** main (via heartbeat), morning briefing, evening wind-down. All other agents use `delivery: none`.

An agent that does announce, but whose output contract is "these lines or
nothing", sets `delivery.line_filter` to a regex: only matching lines are
delivered, a run left with none is silent (`delivery_status`
`suppressed_filtered`), and a failed run's error always gets through. The
pr-reviewer uses `'^\W*PR review '` so only its digest lines reach Telegram.

Coordination — who this unit connects to:

```yaml
reports_to: main
escalates_to: main
creates_tasks_for: [email-responder]
receives_tasks_from: [email-classifier]
task_protocol: true
```

Event hooks — primary triggers:

```yaml
hooks:
  - stream: email
    event_type: email.new
    message: "New email received. Check triage inbox and classify."
```

Warmup — pre-loaded context:

```yaml
warmup:
  memory_blocks: [operational_findings, contacts_summary]
  context_files:
    - brain/memory/my-agent-status.md
  peer_agents: [related-agent]
```

**Context hooks you get for free.** Beyond what the manifest names, the
platform injects a `SITUATIONAL CONTEXT` block from the hooks registered in
`robothor/engine/warmup.py`. Nothing to configure — each hook decides for
itself whether your agent gets it:

| Hook | What it adds | Who gets it |
|------|--------------|-------------|
| `_date_context` | Today's date, weekday, upcoming US holidays | Every agent |
| `_travel_status` | The `travel_status` memory block, if non-empty | Every agent |
| `_weather_context` | The instance's weather status file, if present | Every agent |
| `_git_status_context` | Branch, working-tree status, last five commits | Agents whose `tools:` include a git tool |
| `_thread_pool_context` | The thread pool, after an auto-sweep | `main`, on cron beats only |
| `host_state_context` | Live engine uptime, platform version and last-24h model reach, headed "as of now" | `main` and any agent with a `heartbeat:` block — on **scheduled and interactive** runs alike |

`host_state_context` is what stops an agent answering "has the engine been
restarted?" or "is the fleet on fallbacks?" from a memory fact that was true
last week. It probes the host directly, says so in its own text, degrades each
fact to a one-line "unknown" rather than failing, and is memoised for 60
seconds. Workers deliberately do not get it: they act on CRM tasks, not on
platform health, and the probe is not free.

Three details worth knowing if you are writing a heartbeat agent:

- It reaches **interactive** turns too (Telegram, webchat, channel wake), not
  only scheduled ones. The other hooks in this table that target `main` are
  cron-only; this one is not, because the question it answers is one the
  operator asks in chat. `CHANNEL_EVENT` takes the interactive path for *any*
  agent, so a heartbeat agent woken by a channel event gets it there too.
- A `heartbeat:` block is by itself enough to make your agent build a warmup
  preamble. You do **not** need to declare a `warmup:` section to get this —
  live engine state counts as a reason to warm.
- It reads your manifest's `model.primary` to say whether the fleet is actually
  reaching it. If it cannot see a config it says "the busiest model was …"
  rather than claiming you have no primary configured — those are different
  facts, and only one of them is about your manifest.

To turn the section off for an instance, call
`robothor.engine.host_state.set_host_state_enabled(False)`. That is the single
switch: it gates the hook, the interactive builder and the warm decision alike.
Dropping the hook registration only disables the scheduled path.

Status file — written at end of every run:

```yaml
status_file: brain/memory/my-agent-status.md
```

v2 engine features (all optional):

```yaml
v2:
  error_feedback: true          # inject error analysis when tools fail (default ON)
  planning_enabled: false       # pre-execution planning phase
  guardrails: []                # no_destructive_writes, no_external_http, no_main_branch_push
  can_spawn_agents: false       # allow spawning sub-agents
```

### Step 3: Write the Instruction File

Every instruction file follows this contract:

```markdown
# Agent Name

You are **Agent Name**, an autonomous agent in the {{ai_name}} system.

## Your Role

2-3 sentences. What you DO and what you DON'T do. Be specific about boundaries.

## Tasks

Numbered list — what to do each run:
1. What inputs to read (task inbox, files, memory blocks)
2. What processing to perform
3. What outputs to produce (status file, tasks, notifications)

## Output

Write to `brain/memory/<agent-id>-status.md`:
- One-line summary + ISO 8601 timestamp
- Example: "Processed 3 emails, created 2 tasks. — 2026-03-04T14:00:00Z"
```

Add conditional sections when the manifest enables them:

| If manifest has... | Add section... |
|---------------------|----------------|
| `task_protocol: true` | **Task Protocol** — `list_my_tasks()` → set IN_PROGRESS → process → `resolve_task()` |
| `review_workflow: true` | **Review Workflow** — set tasks to REVIEW (not DONE) when approval needed |
| `hooks:` (event-driven) | **Trigger Context** — explain what event data is available |
| `v2.can_spawn_agents: true` | **Sub-agents** — when/how to spawn helpers |

**Anti-patterns to avoid:**
- No localhost URLs (engine's `web_fetch` blocks loopback)
- No hardcoded chat IDs (use delivery config)
- No file paths outside workspace (use instance-relative `brain/` paths)

### Step 4: Validate and Deploy

```bash
python scripts/validate_agents.py --agent <agent-id>
robothor engine run <agent-id>   # test manually first
```

A manifest the engine has not been told about does not fire. Reconcile rather
than restart:

```bash
curl -XPOST localhost:18800/api/admin/scheduler/reconcile   # needs engine:control
```

The watchdog reconciles every five minutes anyway, so a restart is never
required — it is just the impatient version of waiting.

### Shadow mode

Shadow mode is an optional way to watch what an agent would do before it acts,
for instance while you try it beside today's work. It is not a required step:
an agent with no `mode` is `live`. The top-level manifest key `mode` decides:

| `mode` | What happens |
| --- | --- |
| `live` (default) | The agent runs and acts. |
| `shadow` | The agent runs as normal: it reasons, reads, and makes internal records (CRM, memory, knowledge). A tool call that would act **outside** the platform is not executed. |
| `"off"` | The agent does not run, and nothing is delivered for it. A run or workflow step that targets it ends with "Not run: agent '…' is switched off (mode: off)", never "completed". Quote it: a bare `off` is YAML for false (which the loader also reads as off). |

Outward means a message to a person or a write in an external system: the
connected mail, calendar and chat sends, tracker and code-host writes,
`git_push`, `make_call`, `send_file`, `escalate_case`, a `create_task` or
`update_task` call that names an agent in `assignedToAgent` (it starts that
agent's run on the task), MCP and federated calls, a child
tenant's write tools, `run_workflow`, the browser and desktop input, any MCP
adapter tool not declared read-only, every plugin tool its plugin declares
`outward` ([Plugins](PLUGINS.md#a-tool-that-acts-outside-the-platform)), and
an `exec`/`execute_code` call the act/observe classifier reads as a remote
write (an HTTP POST/PUT/PATCH/DELETE, a body sent to a host). Reads,
`web_fetch` and `web_search`, and messages between agents are not outward.
A call a snippet makes through `execute_code` meets the same check.

**The run's own reply is held too.** Nothing a shadow agent says reaches a
person outside the platform. Its final text is kept on the run
(`agent_runs.output_text`) with `delivery_status = "shadow"`, and:

- announce delivery sends nothing (any `delivery.channel`), and a heartbeat
  sends no status ping;
- on a messaging platform (Telegram, Slack, any plugin channel) the sender gets
  no reply, no streamed text and no progress, and the turn is not saved to the
  conversation's history;
- a service caller on the chat API gets an empty final text and no stream.

The one place the reply is shown: a signed-in member talking to the agent in
the platform's own chat (the Helm, a `webchat` turn by a person rather than a
service account). That person is inside the platform and is the one rehearsing
the agent, so they see the run as it happens and its delivery status is the
usual one.

What shadow does not hold:

- **Telegram's `/plan` and `/deep` commands.** These operator commands send
  their result straight to the chat that gave them; use them on a shadow agent
  only from the operator's own chat.
- **The chat API's deep-reasoning endpoint.** It returns its result directly;
  a service caller should not run a shadow agent through it.
- **A messaging channel's "thinking" placeholder.** The channel may show it
  before the run starts; it carries nothing the agent wrote.
- **Every shell send.** Only the act/observe classifier judges a shell call;
  it is not a sandbox. A command that sends some other way (`git push`, `ssh`,
  a mail CLI) still runs, so give a shadow agent `exec` knowingly.
- **What a live agent does next.** A task or notification a shadow agent
  creates is an internal record; a live agent that picks it up acts on it.

A shadowed call is recorded on the run step like any other tool call, under
its own tool name, with its complete arguments (credentials redacted as
always), and returns to the model:

```json
{"shadow": true, "recorded": true, "executed": false, "tool": "<name>",
 "note": "Not executed: this agent is in shadow mode. ..."}
```

Run verification treats that step as not done, so an "I sent it" against it
is never verified. To list what an agent would have done, select its tool
steps whose `tool_output` has `"shadow": true`.

**Switching without a release.** The operator's `.robothor/config.yaml` in
the workspace has the last word, read at the start of each run through the
same project-override loader as every other key in that file (it reloads when
the file's modification time changes). An entry with no `mode`, or a blank
one, changes nothing. A file that cannot be read or is not YAML, and an entry
that is not a mapping, are ignored with a warning: every agent keeps its
manifest's mode.

```yaml
my-agent:
  mode: live      # promote it
_all:
  mode: shadow    # or hold every agent that has no entry of its own
```

An entry replaces the manifest's mode in either direction: `_all: {mode:
shadow}` also starts an agent whose manifest says `"off"`, and `_all: {mode:
live}` promotes every shadow manifest. Give such an agent its own entry.

**Down the tree.** A run started inside a shadow run (a spawned sub-agent) is
in shadow whatever its own mode says: shadow only widens, never narrows to
live. A workflow `tool` step names no agent and is never shadowed; to rehearse
a workflow, put its outward work in an agent step.

**Reading the mode later.** Every run records the mode it actually ran in,
after the operator file and the parent rule: `agent_runs.runtime_context->>'mode'`
is `live`, `shadow` or `off`. An `off` agent leaves no run row; its workflow
step carries the value instead. In a workflow, a later step reads an agent
step's mode as `{{ steps.<step_id>.mode }}`, the same three values. For
example, a closing `tool` step can pass it on so it does not act on a rehearsal:

```yaml
steps:
  - id: draft
    type: agent
    agent_id: my-agent
    message: "Answer the case"
  - id: close
    type: tool
    tool_name: update_task
    tool_args:
      id: "{{ event.payload.task_id }}"
      resolution: "draft ran in {{ steps.draft.mode }} mode"
```

An `off` agent step still ends `failed` ("Not run"), and its `mode` is `off`.
An `off` agent sends nothing anywhere: no delivery, no channel or Telegram
reply (not even its "Not run" reason), and no chat API text. Its run ends
`skipped`, which is not a failure: it touches no task and adds no failure
tag.

### Step 5 (or instead of 1–4): the Helm's agent builder

`/api/agent-manifests` is the same flow from the browser, with no ssh session
and no restart. It renders the same templates, runs the same validation, writes
the same two files, and reconciles the scheduler itself.

The bridge serves these routes to the dashboard, but the work happens in the
**engine**, the process that mounts the workspace: the bridge checks the
operator's session, validates the agent id, records the audit event and
forwards each call to the engine's `/api/admin/agent-manifests` routes
(`robothor/engine/admin_manifests.py`, which require the `engine:control`
scope). The bridge never reads or writes the instance's `docs/agents/` or `brain/`
itself, so it needs no workspace volume, and a deployment that runs several bridge
replicas against one engine sees one fleet. If the engine cannot be reached, or
refuses the bridge's credential, every route answers `502` with a `detail`
sentence; a refusal the engine decided (`404`, `409`, `422`) comes back
unchanged, the validator's codes included.

| Route | What it does |
|-------|--------------|
| `GET /api/agent-manifests` | The fleet, plus a `broken` list naming any manifest that will not load and its error type. One unreadable file lands in `broken`, never in a 500 — a fleet of twenty with one bad manifest lists nineteen |
| `GET /api/agent-manifests/{id}` | The parsed document, its raw YAML, its instruction file, and its verdict. A broken manifest answers 200 with the verdict, not 404 — "absent" and "unreadable" have different fixes |
| `POST /api/agent-manifests/validate` | Always 200 when the engine answers; the verdict is the payload (`{ok, errors, warnings}`). Send `{manifest}` or `{yaml}`. Tool names are checked against the engine's own registry; if the registry cannot be built, a `tools_unverified` warning replaces the check rather than blocking the save |
| `POST /api/agent-manifests` | Scaffold + validate + write + reconcile. `409` on a colliding id, `422` carrying the validator's own codes on refusal |
| `PATCH /api/agent-manifests/{id}` | Edits only the form-owned paths, bumps `version`, appends a changelog entry, snapshots the previous document, reconciles. Refused only on errors **this edit introduced** — see below |
| `POST /api/agent-manifests/{id}/enable` \| `/disable` | Sets `schedule.enabled`. Disabling drops the cron, heartbeat and worker jobs on the next reconcile without retiring the agent |
| `DELETE /api/agent-manifests/{id}` | Body `{"confirm": "<id>"}`. Moves the manifest to the instance's own `docs/agents/retired/` — nothing is unlinked, and the instruction file stays |
| `POST /api/agent-manifests/{id}/run` | Fires one run now, through the same in-engine function as `POST /api/agents/{id}/trigger` (`robothor/engine/manual_trigger.py`) |
| `GET` \| `PUT /api/agent-manifests/{id}/operator-instructions` | The agent's [standing instructions](#standing-instructions-from-the-operator). `PUT` body `{"text": "...", "read_stamp": "..."}` with the `read_stamp` the read answered (plus `restored_from: <stamp>` for a restore); answers `{id, text, read_stamp, updated_at, pinned}`. `409` when somebody changed the text since that read, and when the stamp is missing. The read adds `readable`, `reason` and `last_change` (the first row of the history), and answers `readable: false` rather than an error when the file cannot be read |
| `GET /api/agent-manifests/{id}/operator-instructions/history` \| `/history/{stamp}` | The kept versions, newest first (`stamp`, `actor`, `at`, `reason`, `chars`, `nothing_yet`), and one version's text. A text in force that was changed outside Genus comes first, with an empty `stamp` and `actor` |

Every write answers with a `reconcile` block, from a reconcile the engine runs
in-process right after the write. `applied: false` (with an `error`, such as
`scheduler not running`) means the file is on disk and the job set has not
picked it up yet — the watchdog will, within five minutes.

**What an edit is refused for.** Only the errors it INTRODUCED. Every edit is
validated twice — the document as it was, and as the edit leaves it — and the
difference is what decides the 422. "A save must not break a manifest" and "a
save is gated on the manifest being unbroken" are different promises, and the
second locks the operator out of the file exactly when they need it: an agent
with a bad cron, or one naming a tool a since-uninstalled plugin provided, could
not be repaired AND could not be `disable`d, and `disable` is the stop control.
A pre-existing fault comes back in `warnings` — and in `pre_existing`, so a UI
can say "saved, still broken for these reasons" without diffing two lists — so
"allowed through" does not read as "blessed". It is never a free pass for a
second fault, including one of the *same kind*: a check that finds three
unregistered tool names reports three findings, not one
(`CheckResult.faults`), so adding a fourth is refused while **removing** one is
a repair and is accepted, with the two that remain reported under
`pre_existing`.

**A save with `pre_existing` still reconciles.** The response carries
`reconcile.applied: true` and an `added`/`replaced` entry beside the carried
faults, and that is correct rather than a contradiction: the fault was already
live before the edit, and the edit did not change what it does to the agent. The
two classes differ —

| Fault class | Loads? | Schedules? | Example |
|-------------|--------|-----------|---------|
| `manifest_checks` FAIL (`check.*`) | yes | yes | an unregistered tool name, a missing instruction file — the agent runs, and the tool is simply unavailable to it |
| `bad_cron` / `not_loadable` / schema errors | no | no | an unparseable cron, a wrongly-typed block — `manifest_to_agent_config` or APScheduler refuses it, so reconcile has nothing to register |

So `reconcile.applied: true` next to a populated `pre_existing` means "the write
landed and the schedule is unchanged", not "the manifest is now clean". Read
`pre_existing` before telling an operator their agent is fixed.

**What a PATCH may change.** An edit sets only the paths the form owns
(`FORM_OWNED_PATHS` in `robothor/engine/manifest_store.py`: name, description, department,
`model.primary`/`fallbacks`, the `schedule` and `delivery` blocks,
`tools_allowed`/`tools_denied`, `instruction_file`, `version`, `changelog`).
Everything else in the document survives untouched, including keys the platform
has never heard of — a hand-written `model.temperature` or a plugin's own
`v2.*` key is not collateral for renaming an agent. List-valued paths REPLACE
rather than union, so removing a fallback model or a tool actually removes it.

#### Standing instructions from the operator

An agent's instruction file is the one it ships with, and for an agent a
plugin installed it is the plugin's: editing it in place stops it receiving
the plugin's updates. So the agent panel shows it read-only, and beneath it a
**Standing instructions** box for the operator's own words.

There are two ways to correct an agent, and both change the same text:

* **On the page.** Choose **Agents** in the menu and press **Edit** beside the
  agent. Change the text under **Standing instructions** and save.
* **In the chat.** Tell the main agent what the agent did wrong, in your own
  words: "the reporter sent the summary before the numbers were in; it should
  wait for them". The main agent looks at that run, reads the text there is,
  rewrites it as a whole, saves it and says what it changed. To undo a change,
  ask it to put the earlier text back. Its tools are described in
  [TOOLS.md](TOOLS.md#correcting-an-agent-read_agent_instructions-update_agent_instructions-restore_agent_instructions).

What holds for both:

* **Where they live.** `brain/agents/<id>.d/operator.md` in the instance
  workspace, one file per agent. Saving an empty box writes an empty file.
* **Where they sit in the prompt.** After the security preamble, the
  behavioural rules, the instruction file and every `bootstrap_files` entry,
  under the heading "Standing instructions from the operator"; the capability
  block and the skill catalogue follow as before. An empty or missing file
  adds nothing. An agent running from a pinned fleet release keeps its pinned
  prompt and does not read the file; the routes answer `pinned: true` for it
  and the panel says so instead of promising the next run.
* **Symbolic links.** Where any part of `brain/agents/<id>.d/` is reached
  through a symbolic link, the engine neither reads nor writes the file: the
  agent runs without the section, the read answers `readable: false` with the
  reason, and a save is refused with a `422` naming it, as instruction-file
  writes and plugin installs already refuse to write through a link. Make the
  directory a real one inside the workspace to use them.
* **When they apply.** From the agent's next run: the prompt cache checks the
  file's modification time, so no restart or reconcile is needed.
* **Limits.** At most 20,000 characters, and a save is refused (`422`) if it
  would push the agent's prompt past the engine's total limit
  (`BOOTSTRAP_TOTAL_MAX_CHARS`), which would otherwise stop the agent at its
  next run. Over 4,000 characters the main agent saves the text and says that it
  is long: the agent reads all of it on every run and follows a short text better.
* **Two people at once.** A save or a restore is refused when somebody changed
  the text after it was read there. The page then says who changed it and when,
  keeps what was typed and shows the new text on request. The main agent reads
  the text again and makes its change in that one.
* **History.** Every save is kept, fifty deep, in
  `brain/agents/<id>.d/.history/`: one file for each version, with the text, who
  saved it and when, and the reason for one made in the chat. The first save
  also keeps that there was nothing before, so it can be undone too. Like the
  file itself, the history is never read or written through a symbolic link. The
  panel's History list shows the person's name and compares any version with the
  current text, and Restore saves that version again as a normal save.
* **Changed outside Genus.** A text that was edited on the server or by a script
  is shown as that, on the page, in History and to the main agent: at once, with
  the time of the file and nobody's name. The next save keeps it as a version.
  Each version also holds a stamp of its text, so one that was edited in the
  history no longer stands under the name of who saved it. The stamp is not a
  signature: a script that makes a new stamp as well can put a name on a text.
  The audit log has who saved what.
* **Plugins never touch them.** A plugin may not declare
  `brain/agents/<id>.d/operator.md` or anything under
  `brain/agents/<id>.d/.history/` as a `files:` destination (install
  refuses it before pip runs), and installing, upgrading or removing a plugin
  leaves the file as it is.
* **Agents do not write them.** `write_file`, `exec` and the other tools that
  write files or run commands are refused the file and its history in the usual
  ways, for every agent and whoever asks; reading them is allowed. What gets
  through all the same, such as a script that goes through every file, is shown
  as changed outside Genus and can be undone. What a command is judged by, and
  what that does not see, is in
  [TOOLS.md](TOOLS.md#correcting-an-agent-read_agent_instructions-update_agent_instructions-restore_agent_instructions).
* **Who may change them.** A tenant owner or admin: on the page, like every
  other route here, and in the chat only while the main agent answers a message
  they sent it themselves in a chat of their own, in the dashboard, on Telegram
  or in the IDE. An owner or admin of a company above who switched in may too. A
  member is refused with the reason, and so are another agent, a sub-agent, a
  schedule, a webhook, a workflow, a benchmark, and a shared workspace or a group
  chat, where other people write too. Each save is audited as
  `helm.agent_manifest.operator_instructions` with the character count, never
  the text.

**Turning an agent off.** `schedule.enabled: false` is the switch:

```yaml
schedule:
  cron: "0 9 * * *"
  enabled: false      # default true; reconcile drops every job for this agent
```

It silences the agent's cron, heartbeat and worker together and keeps the
manifest, the instructions and the `agent_schedules` row, which is what lets the
fleet view show "off" instead of making a silenced agent look deleted.

---

## 5. Model Tiering Strategy

Models change frequently. Don't hardcode model names in templates — use **tier variables** from `_defaults.yaml` that resolve at install time.

| Tier | Use Case | Selection Criteria | Config Variable |
|------|----------|-------------------|-----------------|
| **T0: Router** | Classification, triage, simple extraction | Cheapest with reliable tool-calling | `{{ model_primary }}` |
| **T1: Worker** | Standard tool use, CRM writes, file ops | Good cost/quality balance, fast | `{{ model_primary }}` |
| **T2: Reasoning** | Analysis, composition, complex decisions | High quality, willing to pay more | `{{ model_quality }}` |
| **T3: Orchestrator** | Multi-agent coordination, synthesis, code generation | Best available for planning | `{{ model_quality }}` or override |

Current defaults (from `_defaults.yaml`):

```yaml
model_primary: "openrouter/moonshotai/kimi-k2.5"     # T0/T1
model_quality: "openrouter/anthropic/claude-sonnet-4.6"  # T2/T3
model_fallbacks:
  - "gemini/gemini-2.5-pro"
```

**Guidance:**
- Pick the cheapest tier that can do the job
- Track cost-per-run with `get_agent_stats()` — promote to a higher tier only when quality metrics (error rate, escalation rate) demand it
- Model names live in `_defaults.yaml` — update once there, all agents get the new model at next install/update
- Fallback chains are mandatory — models break, get deprecated, or change pricing

In manifest templates, use variables:

```yaml
model:
  primary: {{ model_primary }}
  fallbacks: {{ model_fallbacks }}
```

In concrete manifests (non-template), use the actual model string directly.

---

## 6. CRM-Centric Coordination

The CRM is how units talk to each other. No direct agent-to-agent calls outside of `spawn_agent`.

### Tasks as Inter-Unit Messages

Agent A creates a task for Agent B:
```
create_task(title="Analyze email from CEO", assignedToAgent="email-analyst", tags=["email", "analytical"])
```

Agent B picks it up:
```
list_my_tasks(assignedToAgent="email-analyst", status="TODO")
→ update_task(id, status="IN_PROGRESS")
→ ... work ...
→ resolve_task(id, resolution="Analysis complete: 3 action items identified")
```

**Tag vocabulary** for routing: `email`, `reply-needed`, `analytical`, `escalation`, `needs-owner`, `calendar`, `conflict`, `cancellation`, `vision`, `unknown-person`, `crm-hygiene`, `dedup`, `enrichment`, `nightwatch`, `self-improve`.

### Memory Blocks for Shared State

Persistent key-value blocks that multiple agents can read/write:

- `operational_findings` — cross-agent observations
- `contacts_summary` — CRM contact intelligence
- `performance_baselines` — agent performance metrics
- `nightwatch_log` — overnight improvement tracking
- `concierge_observations` — usage pattern analysis

### Status Files for Peer Awareness

Every agent writes a one-line status file at the end of each run:

```
Checked N URLs across M tasks. K broken. — 2026-03-04T14:00:00Z
```

The heartbeat checks for staleness. Peer agents read each other's status files via warmup context.

---

## 7. Tool Access Design

Each unit gets ONLY the tools it needs. The engine's `build_for_agent()` method strictly filters — if `tools_allowed` is set, ONLY those tools are available.

**CRITICAL:** If your agent does ANY file I/O, reads status files, or runs CLI commands, you MUST include `exec`, `read_file`, and `write_file`. Without these, agents silently fail — they hallucinate tool calls that don't exist.

### Tool Categories

| Category | Tools |
|----------|-------|
| **File I/O** | `exec`, `read_file`, `write_file`, `list_directory` |
| **Memory** | `search_memory`, `store_memory`, `get_entity`, `memory_block_read`, `memory_block_write`, `append_to_block`, `memory_block_list` |
| **CRM** | `create_task`, `update_task`, `get_task`, `list_tasks`, `list_my_tasks`, `resolve_task`, `create_note`, `list_notes`, `update_note`, `create_person`, `list_people`, `get_person`, `update_person`, `create_company`, `list_companies`, `list_company_children`, `set_affiliation`, `list_affiliations`, `find_company_by_identifier`, `find_person_by_identifier`, `get_contact_360` |
| **Web** | `web_fetch`, `web_search` |
| **Communication** | `log_interaction`, `list_conversations`, `get_conversation`, `list_messages`, `create_message` |
| **Vision** | `look`, `who_is_here`, `enroll_face`, `set_vision_mode` |
| **Voice** | `make_call` |
| **Engine** | `list_agent_runs`, `get_agent_stats`, `get_fleet_health`, `detect_anomalies` |
| **Git** | `git_status`, `git_diff`, `git_branch`, `git_commit`, `git_push`, `create_pull_request` |
| **Sub-agents** | `spawn_agent`, `spawn_agents` |
| **Vault** | `vault_get`, `vault_set`, `vault_list` |

### Common Tool Profiles

**Read-only unit** (monitors, analyzers):
```yaml
tools_allowed: [read_file, search_memory, get_entity, memory_block_read, web_fetch, list_tasks, list_my_tasks]
```

**CRM worker** (task processors):
```yaml
tools_allowed: [exec, read_file, write_file, search_memory, store_memory, list_my_tasks, update_task, resolve_task, create_task]
```

**Action unit** (responders, callers):
```yaml
tools_allowed: [exec, read_file, write_file, web_fetch, create_message, log_interaction, list_my_tasks, update_task, resolve_task]
```

### Skills per agent

Skills are one library for the whole instance (the bundled `agents/skills/`
plus the instance's `brain/skills/`). By default every agent that holds a skill
tool (`invoke_skill`, `skill_view`, `list_skills`) sees all of them, less any
whose `tools_required` it does not hold. A narrow agent usually needs two or
three. Name them with a top-level `skills:` list:

```yaml
tools_allowed: [read_file, skill_view, invoke_skill, create_task]
skills: [intake-triage, refund-policy]
```

| `skills:` | What the agent gets |
|-----------|---------------------|
| absent | every skill, exactly as before |
| a list | only those skills: in the system prompt's catalogue, and in what `list_skills`, `skill_view` and `invoke_skill` answer for it. A skill outside the list answers *not found*, and the list of available skills it returns names only the listed ones |
| `[]` | no skills: no catalogue, and every skill answers *not found* |

The list narrows, it never grants: a listed skill whose `tools_required` the
agent does not hold is still left out, and the agent still needs a skill tool.
A listed skill's `depends_on` prerequisites are still prepended when it is
invoked, listed or not. A name no skill on the instance answers to fails manifest
check `S`, the same way an unknown name in `tools_allowed` fails check `D`.
`skills:` limits what an agent sees; to carry skills inside an exported bundle,
also name them under `requires.skills` (below).

---

## 8. Template Packaging

When sharing agents as installable templates, each agent is a **5-file bundle**:

```
templates/agents/<department>/<agent-id>/
├── setup.yaml                    # Installation metadata + variable declarations
├── manifest.template.yaml        # Agent manifest with {{ variable }} placeholders
├── instructions.template.md      # Instruction file with {{ ai_name }} etc.
├── SKILL.md                      # Human-readable skill card (Agent Skills Standard)
└── programmatic.json             # Machine-readable metadata for web discovery
```

### setup.yaml — Installation Metadata

```yaml
agent_id: email-classifier
version: "2026-03-04"
instruction_file_path: brain/EMAIL_CLASSIFIER.md
variables:
  model_primary:
    type: string
    default: "openrouter/moonshotai/kimi-k2.5"
    description: "Primary LLM model"
  cron_expr:
    type: string
    default: "0 6-22/2 * * *"
    description: "Cron schedule"
    prompt: "How often should this agent run?"
```

### Variable Resolution

Variables resolve through a 5-layer priority chain (last wins):

1. `_defaults.yaml` — global fallbacks (`model_primary`, `model_quality`, `timezone`, etc.)
2. `setup.yaml` defaults — per-template values
3. `.robothor/config.yaml` — instance-wide defaults
4. `.robothor/overrides/<id>.yaml` — per-agent customization
5. CLI `--set key=value` — highest priority

**Install-time variables** use `{{ }}`: `{{ model_primary }}`, `{{ cron_expr }}`
**Runtime variables** use `${}`: `${ROBOTHOR_TELEGRAM_CHAT_ID}` — left unresolved for the engine

### SKILL.md — Agent Skills Standard

Human-readable card compatible with Claude Code, Codex, VS Code, and Copilot:

```markdown
---
name: Email Classifier
version: "2026-03-04"
description: Classifies incoming emails and routes to appropriate handlers
format: robothor-native/v1
department: email
---

# Email Classifier

Monitors the email inbox and classifies incoming messages...
```

### programmatic.json — Machine Discovery

```json
{
  "name": "Email Classifier",
  "id": "email-classifier",
  "version": "2026-03-04",
  "format": "robothor-native/v1",
  "department": "email",
  "description": "Classifies incoming emails and routes to handlers",
  "tags": ["email", "reply-needed", "analytical"]
}
```

### Installation

```bash
robothor agent install email-classifier              # from catalog
robothor agent install ./path/to/bundle/              # from local directory
robothor agent install standard --preset standard     # install a preset group
```

Preset mode installs every agent in the preset. The positional argument is
still required by the parser and is ignored when `--preset` is given.

---

## 8a. Sharing an Agent

A template bundle is what the hub publishes. An **agent bundle** is what you
hand to a person: the same files plus `bundle.yaml`, which pins every member by
SHA-256 and states what the agent needs on the far side.

### Export

```bash
genus agent export email-classifier                        # ./agent-email-classifier-<version>.tar.gz
genus agent export email-classifier --out ./shared/        # a directory instead
genus agent export email-classifier --include-adapters     # carry MCP adapter definitions too
```

`bundle.yaml`:

```yaml
kind: agent-bundle
schema: 1
id: email-classifier
name: Email Classifier
version: "2026-03-04"
exported_at: "2026-09-15T12:00:00+00:00"
platform_version: 1.89.0
requires:
  plugins: [genus-billing]        # from the manifest's requires: block
  adapters: [billing]             # adapters whose agents: list names this agent
  secrets: [BILLING_API_KEY]      # every ${NAME} the bundle references
  skills: [triage]                # from the manifest's requires: block
files:
  - path: setup.yaml
    sha256: 5f2b…
  - path: manifest.template.yaml
    sha256: a91c…
```

**What is included:** the manifest template, the instruction file, `setup.yaml`,
`SKILL.md`, `programmatic.json`, and every skill named in the manifest's
optional `requires.skills` (copied from `agents/skills/<name>/`).

**What is not:** memory, CRM rows, your instance config, your `.env`, and —
unless you pass `--include-adapters` — adapter definitions. An adapter names a
command the engine will run; carrying one is a decision worth typing.

**Two refusals, and they are hard failures — nothing is written:**

| Refused | Why |
|---------|-----|
| a credential **value** anywhere in the bundle | exit 2, naming `file:line`; the value itself is never printed. Replace it with `${NAME}` and list the name under `requires.secrets`. |
| `/home/<someone>/…`, `/Users/<someone>/…`, or this instance's workspace path | the same rule `scripts/check_instance_leak.py` enforces on a commit, applied where the file leaves. Use workspace-relative paths. |

What "a credential value" means, precisely — every member of the bundle is read
as text and checked for:

- **self-identifying token families**: `ghp_`/`gho_`/`ghs_`/`github_pat_`,
  `glpat-`, `AKIA…`/`ASIA…`, `AIza…`, `sk-`/`sk-or-`, `xox[abceprs]-`/`xapp-`,
  `npm_`, `shpat_`, and a JWT's three base64 segments
- **URL userinfo** — `https://user:password@host` — anywhere at all, including
  inside a `command:` array
- **PEM armour** — `-----BEGIN … PRIVATE KEY-----`
- a **credential word anywhere in a key name** (`api_key`, `access_key_id`,
  `client_secret`, `github_pat`) with a literal scalar value
- a credential **stated in prose** — "the billing password is hunter2hunter2" —
  where the noun is singular and determined ("*the* password is", not
  "Passwords are"), the value is twelve characters of letters and digits, and it
  is not the name of an algorithm. Prose about authentication is what operators
  write most, so this rule refuses only when the sentence carries the value.

`${NAME}` references are substituted out first, so an adapter that authenticates
correctly exports cleanly.

With `--include-adapters`: every value under `headers:` is replaced by a
`${NAME}` reference, and a value under `env:` or a top-level string is replaced
when its key names a credential, its value carries one of the shapes above, or
it reads as an issued identifier (long, unbroken, letters and digits). A plain
URL with no userinfo is never treated as one — an endpoint is the thing an
adapter must state in the clear, and versioned paths like `/v1/_mcp` would
otherwise become a secret the receiver has to invent. Every name introduced this
way is added to `requires.secrets`, so the far side supplies its own. An OAuth
`auth:` block keeps its `type` and `scope`; its `token_url`, `client_id` and
`client_secret` are always replaced, because the far side registers its own
client. `command:` is **never** rewritten — an argv element cannot be parameterised
without breaking the command — so a credential there refuses the export instead.

**Reproducible.** The same agent exports to the same bytes: members are written
in sorted order with fixed mode, ownership and mtime, and the gzip header's
timestamp is zeroed. The only field that changes between two exports of an
unchanged agent is `exported_at` — pin it with `--exported-at`:

```bash
genus agent export email-classifier --exported-at 2026-09-15T00:00:00+00:00
```

### Declaring requirements

Skills are a workspace-wide library and plugins are a process-wide seam, so
neither can be derived from the agent alone. Say so in the manifest:

```yaml
requires:
  plugins: [genus-billing]
  skills: [triage]
```

Adapters and `${NAME}` references are derived automatically and merged with
anything you declare.

### Install

```bash
genus agent install ./agent-email-classifier-2026-03-04.tar.gz          # print the plan
genus agent install ./agent-email-classifier-2026-03-04.tar.gz --yes    # install it
genus agent install ./shared/email-classifier --yes                     # a bundle directory
genus agent install https://example.org/agent.tar.gz --sha256 <hex> --yes
```

Without `--yes` nothing is written — you get a plan:

```
Agent:    Email Classifier (email-classifier) v2026-03-04
Source:   ./agent-email-classifier-2026-03-04.tar.gz
SHA-256:  9c1f…

Files this would write:
  docs/agents/email-classifier.yaml
  brain/agents/email-classifier.md
  agents/skills/triage/

What this agent would be allowed to do:
  tools:        read_file, web_fetch (!), gws_gmail_send (!)
  delivery:     none
  schedule:     0 6-22/4 * * * (America/New_York)
  instructions: brain/agents/email-classifier.md (2104 bytes)
      # Email Classifier
      Triage the inbox and route each message.

Scan:     review
  - tools that act on the world: gws_gmail_send, web_fetch

Requirements:
        ok  secret BILLING_API_KEY
   MISSING  plugin genus-billing — not installed; 'genus plugin install genus-billing'
```

The capability block is the point of the preview. A bundle is a prompt plus a
tool grant plus a schedule. Every tool is listed; `(!)` marks the ones that
raise the scan verdict. The values shown are the ones that will be **written** —
`--set` overrides are applied before the plan is rendered. An **absent or empty
`tools_allowed`** reads as *every tool this fleet has* — which is what the engine
does with it — never as "none".

A tool is flagged when it can do something the receiving instance cannot take
back:

| Flagged | Not flagged on its own |
|---------|------------------------|
| execution — `exec`, `shell`, `bash`, `run_command` | workspace writes — `write_file`, `edit_file`, `append_file`, `create_file` |
| starting another agent — `spawn_agent`, `dispatch_agent` | reads — `read_file`, `search_files`, `list_directory`, `search_memory`, `get_*`, `list_*` |
| the network — `web_fetch`, `http_request`, `browser` | mailbox and calendar reads — `gws_gmail_get`, `gws_gmail_search`, `gws_calendar_list` |
| sending outside — `gws_gmail_send`, `telegram_send`, `slack_post_message`, `make_call` | `web_search` — a query returns results, it does not choose a destination |
| mutating a record — `create_person`, `update_task`, `resolve_task`, `gws_calendar_create` | instance-local memory — `store_memory`, `append_to_block` |
| destroying workspace state — `delete_file` | |

There is no per-agent host allowlist yet, so **every** `web_fetch` counts: a GET
whose URL carries the data is exfiltration with no write tool involved. When an
allowlist exists, this is where it plugs in.

| Flag | Effect |
|------|--------|
| `--yes` | actually write. Without it, plan only. |
| `--sha256 HEX` | pin the archive's bytes. **Required** for a URL — no signed index vouches for a file you name yourself. |
| `--id NEW_ID` | install under a different id. Renames the manifest id, `instruction_file` and the brain file together. |
| `--strict` | refuse unless every requirement is already satisfied. Without it, a missing one is listed and the install proceeds. |
| `--index URL` | resolve the name through that signed index instead of the hub. |
| `--accept-review` | install a bundle the scan marked `review`. Never one it `blocked`. |

**The scan.** Every bundle is scanned on install, the way a plugin wheel is —
on the staged copy, not on whatever a publisher's index claimed.

| Verdict | Means | What happens |
|---------|-------|--------------|
| `safe` | nothing to flag | installs |
| `review` | a capability grant a human should see: a tool that acts on the world, no `tools_allowed` list, or `can_spawn_agents` | refused until `--accept-review` |
| `blocked` | a credential literal or a foreign home path — something no `genus agent export` would have produced | refused, always; `--accept-review` does not cover it |

**Never overwrites anything.** Not just the manifest: **every** file the install
would write is checked, and one that already exists refuses the install and is
named in the plan with its owner. `--id` installs alongside. A skill the bundle
carries that you already have is **kept**, not replaced — your `triage` may be
three months of tuning.

**A bundle only ever writes its own files.** The instruction path is *derived*
from the agent's id, never taken from the manifest verbatim. Say a bundle
declares `instruction_file: brain/agents/main.md` (an instance-local path) for
an agent called `helpful-bot`. What it gets instead is
`brain/agents/helpful-bot.md` — instance-local, and named after the agent that
asked. The bundle chooses the directory; the filename is the platform's.
Underneath that, `installer.install` refuses outright to write an instruction
file another agent's manifest claims.

**Verified before anything is read.** `files[]` hashes must match *and* the
bundle must carry nothing `files[]` does not list; the archive is extracted by
the same bounded extractor the hub client uses (no traversal, no symlinks,
bounded members and size).

### From a signed catalogue

A signed plugin index (`docs/PLUGINS.md`) can publish agent bundles too — an
entry with `kind: agent-bundle` and a `bundle` artifact. Resolution for a bare
name is: local catalog, then a signed index **if you have configured one**, then
the hub. Only "no index publishes that name" falls through; a signature failure
stops there rather than quietly fetching an unsigned copy from the hub.

`genus plugin install` refuses an agent bundle and `genus agent install` refuses
a plugin wheel — each naming the verb that takes it.

### From the Helm

`POST /api/installed-agents/{id}/export` downloads the same bundle (operator
only, audited with the id alone; a credential literal is a 409 naming the file).
`GET /api/installed-agents/{id}/export/plan` returns what *would* be exported,
so a Share dialog can show it first. Adapters are never carried over HTTP, and
install-from-a-path or a URL is CLI-only.

---

## 9. Complete Example: Email Pipeline

Agents returning machine-consumed objects can declare `model.response_format:
json_object`. The runner requests JSON mode for both streaming and non-streaming
calls, including model fallbacks, and asks for one final object without Markdown
or trailing commentary. OpenAI refuses JSON mode unless an input message names
JSON (system text does not count), so when no user message contains the word the
engine adds "Respond with a single JSON object." to the last one; the same
applies to the planner, verifier, compaction and workflow LLM steps. The default
is `text`; concurrent agents keep their own format. Choose primary and fallback models that support the provider's JSON mode.
Tool calls remain available. JSON mode controls syntax, not business correctness:
validate the result against the workflow's schema and evidence rules before
accepting it. A truncated or unsupported response still fails validation.

Native workflows can additionally apply a trusted `response_schema_scope` from
`robothor.engine.response_schema`. Its JSON Schema overrides the session's generic
JSON-object mode only while that scope is active and its readiness predicate is
true. This is an internal workflow contract, not a model-supplied schema or a tool
permission. Streaming and non-streaming request builders share it. Budgeted
OpenRouter requests require endpoint `structured_outputs` support in addition to
`response_format`; callers must still validate output and domain evidence locally.

For domain checks beyond JSON shape, a workflow can apply
`output_validation_scope` from `robothor.engine.output_validation`. Its trusted
synchronous validator receives the run identity and proposed final text, returning
`None` or a short, safe correction reason. Do not return raw untrusted page text or
sensitive values in feedback. Native completion can request at most two repairs;
these consume the existing run iterations, deadline and shared request budget.
The validator also checks finalization output before marking a run complete.
Validators must be deterministic and side-effect-free. The scope closes for
inherited tasks when its owner exits and does not affect other concurrent runs.

A workflow whose native tool already computes its final result can install a
trusted `workflow_completion_scope` from `robothor.engine.workflow_completion`.
After the complete tool turn, its owning tenant/agent can resolve to final text
or a failure. A success records a `workflow_completion` checkpoint with
`origin=trusted_workflow`; it does not fabricate an LLM call. Ordinary final
output validation remains active. This is an internal callback, not a tool
argument, and it cannot complete child runs or survive the scope's exit.

For a model whose backends have different reliability or tool support, set
`model.provider_order` to a mapping from its exact LiteLLM OpenRouter path to an
ordered, nonempty list of provider slugs. Base slugs include endpoint variants;
use an endpoint slug to pin a variant. These lists are also allowlists: unlisted
backends are refused. Models absent from the mapping retain their usual routing,
including fallback models. Existing engine compatibility requirements still apply.
See [OpenRouter provider selection](https://openrouter.ai/docs/guides/routing/provider-selection)
for provider slug syntax.

```yaml
model:
  primary: openrouter/example/model
  provider_order:
    openrouter/example/model: [preferred/fp8, backup]
```

Within a bounded operation, Genus chooses the first eligible listed provider,
then the least expensive endpoint within that preference. Tool/JSON support,
price constraints, failed-route exclusions and full-context spending admission
still apply. Each attempt pins one endpoint with SDK retries and unlisted
provider fallback disabled. Provider preferences do not increase the job budget
or guarantee a response within the agent deadline. They apply to the session's
main streaming/non-streaming calls; independently invoked auxiliary model calls
keep their own routing.

Context compaction summarises with the agent's own chain. To have it try the chain's small/fast model first, name that
member as `model.compaction`; a value that is not the primary or one of the
fallbacks is ignored, so compaction never dials a model the chain does not
already authorise.

```yaml
model:
  primary: openrouter/example/large-model
  fallbacks:
    - openrouter/example/small-model
  compaction: openrouter/example/small-model
```

A 3-unit pipeline: **classifier** → **analyst** → **responder**, connected via CRM tasks and event hooks.

### Unit 1: Email Classifier

**Manifest** (`docs/agents/email-classifier.yaml` — an instance manifest, not shipped):

```yaml
id: email-classifier
name: Email Classifier
description: Triage incoming emails and route to appropriate handlers
version: "2026-03-04"
department: email

reports_to: main
escalates_to: main
creates_tasks_for: [email-analyst, email-responder]

model:
  primary: openrouter/moonshotai/kimi-k2.5     # T0: router — cheap, fast
  fallbacks:
    - openrouter/minimax/minimax-m2.5
    - gemini/gemini-2.5-pro
  reasoning_effort: medium                      # low | medium | high — thinking budget
  service_tier: default                         # default | priority — the provider's faster lane, where it sells one

schedule:
  cron: "0 6-22/2 * * *"       # safety net every 2h
  timezone: America/New_York
  max_iterations: 10
  session_target: isolated

delivery:
  mode: none

hooks:
  - stream: email
    event_type: email.new
    message: "New email received. Check triage inbox and classify."

tools_allowed:
  - exec
  - read_file
  - write_file
  - search_memory
  - get_entity
  - store_memory
  - list_conversations
  - create_person
  - list_people
  - get_person
  - list_tasks
  - create_task
  - list_my_tasks
  - update_task
  - resolve_task

task_protocol: true
status_file: brain/memory/email-classifier-status.md
tags_produced: [email, reply-needed, analytical, escalation, needs-owner]

warmup:
  memory_blocks: [operational_findings, contacts_summary]
  context_files:
    - brain/memory/email-classifier-status.md
    - brain/memory/triage-inbox.json

v2:
  error_feedback: true
```

**Instruction** (`brain/EMAIL_CLASSIFIER.md`, instance-local) — excerpt:

```markdown
# Email Classifier

You are **Email Classifier**, an autonomous agent in the {{ai_name}} system.

## Your Role

Read the email triage inbox and classify each message. Route to the right handler
via CRM tasks. You do NOT reply to emails — you create tasks for downstream units.

## Tasks

1. Read `brain/memory/triage-inbox.json` (instance state) for unprocessed emails.
2. For each email, classify: reply-needed, analytical, escalation, or noise.
3. Create a CRM task for the appropriate handler:
   - `reply-needed` → assignedToAgent="email-responder"
   - `analytical` → assignedToAgent="email-analyst"
   - `escalation` / `needs-owner` → assignedToAgent="main"
4. Write status file.
```

### Unit 2: Email Analyst

**Manifest** (`docs/agents/email-analyst.yaml` — an instance manifest, not shipped):

```yaml
id: email-analyst
name: Email Analyst
description: Deep analysis of complex emails requiring research or context
version: "2026-03-04"
department: email

reports_to: main
escalates_to: main
receives_tasks_from: [email-classifier]
creates_tasks_for: [email-responder]

model:
  primary: openrouter/moonshotai/kimi-k2.5     # T1: worker
  fallbacks:
    - openrouter/minimax/minimax-m2.5

schedule:
  cron: "30 8-20/6 * * *"      # safety net every 6h
  timezone: America/New_York
  max_iterations: 10
  session_target: isolated

delivery:
  mode: none

tools_allowed:
  - exec
  - read_file
  - write_file
  - search_memory
  - store_memory
  - web_fetch
  - web_search
  - list_my_tasks
  - update_task
  - resolve_task
  - create_task

task_protocol: true
notification_inbox: true
status_file: brain/memory/email-analyst-status.md
tags_consumed: [email, analytical]

v2:
  error_feedback: true
```

### Unit 3: Email Responder

**Manifest** (`docs/agents/email-responder.yaml` — an instance manifest, not shipped):

```yaml
id: email-responder
name: Email Responder
description: Draft and send email replies for tasks in queue
version: "2026-03-04"
department: email

reports_to: main
escalates_to: main
receives_tasks_from: [email-classifier, email-analyst]

model:
  primary: openrouter/anthropic/claude-sonnet-4.6  # T2: reasoning — quality-critical
  fallbacks:
    - openrouter/moonshotai/kimi-k2.5
    - gemini/gemini-2.5-pro

schedule:
  cron: "0 8-20/2 * * *"
  timezone: America/New_York
  max_iterations: 15
  session_target: isolated

delivery:
  mode: none

tools_allowed:
  - exec
  - read_file
  - write_file
  - search_memory
  - store_memory
  - get_entity
  - web_fetch
  - list_my_tasks
  - update_task
  - resolve_task
  - create_task
  - log_interaction
  - list_conversations
  - get_conversation
  - list_messages
  - create_message

task_protocol: true
review_workflow: true
notification_inbox: true
status_file: brain/memory/email-responder-status.md
tags_consumed: [email, reply-needed]

warmup:
  memory_blocks: [operational_findings]

v2:
  error_feedback: true
```

### The Workflow (Event-Driven)

No workflow YAML needed for event-driven pipelines. The connection is implicit:

1. `email_sync.py` (cron `*/10`) fetches new emails → publishes `email.new` to Redis
2. Hook fires `email-classifier` → classifier reads inbox, creates tasks with tags
3. `email-analyst` picks up `analytical` tasks on its next run (hook or cron safety net)
4. `email-responder` picks up `reply-needed` tasks on its next run
5. Each unit resolves its tasks and writes its status file

For sequential dependencies (analyst MUST run before responder), use a workflow YAML like the nightwatch example in Section 3.

---

## Validation Checklist

Before deploying any unit agent:

- [ ] `python scripts/validate_agents.py --agent <id>` passes
- [ ] `tools_allowed` includes `exec`, `read_file`, `write_file` if agent does file I/O
- [ ] `delivery.mode` is `none` for all unit agents
- [ ] Instruction file exists at the path specified in the manifest
- [ ] Status file path is under the instance's `brain/memory/`
- [ ] If `task_protocol: true`, instruction file mentions `list_my_tasks`, `IN_PROGRESS`, `resolve_task`
- [ ] Model tier matches the unit's complexity (don't use T2 for classification)
- [ ] Version date is today's date
- [ ] Department matches the agent's function

### Required-tool provider compatibility

For bounded OpenRouter requests, a named function can also use an endpoint that
explicitly supports `tool_choice=required` plus tools, even if it lacks named
function choice. Genus narrows that request's tool schemas to the single already
available named function and sends `required`. It never substitutes `auto`, adds
a tool, or grants permission. Missing or duplicate target schemas are refused.
Subsequent ordinary requests retain their normal tool list. Native dispatch and
domain result validation remain authoritative if a provider disobeys the request.
