# Durable engine execution

Interactive Telegram and dashboard runs, plans, deep work, and goal attempts use
one execution context for identity, deadlines, cancellation, and provider budgets.
Interrupted actions retain durable evidence. Recovery reads that evidence before
attempting another mutation; an unknown outcome is never reported as verified.

Apply the canonical database migrations before restarting the engine. This change
adds runtime context, provider reservations, goal task controls, chat approval
receipts, and effect records. Existing model choices, feature switches, operator
permissions, and goal spending ceilings remain in effect. Paused goals stay paused.

A saved plan can be approved once. Dashboard clients can recover an interrupted
reply and record a stop request without resubmitting the original action. A tenant
owner or administrator can resolve a terminal interactive action's uncertainty
through authenticated `POST /chat/reconcile-effect`, supplying `session_key`,
`request_id`, `effect_id`, and an audit `note`. This records an explicitly
unverified operator reconciliation; it does not assert that the action succeeded.
Goal-family uncertainty uses the goal reconciliation control instead.

## How long an unknown outcome blocks a tool

An uncertain action always blocks a repeat of the same call, and any other
write in the same request, until it is reconciled. Whether it also blocks a
reworded call of the same tool in a later request depends on the tool:

- **CRM tasks and notes** have a readback verifier, which settles the action
  by reading the stored record, so the block lasts until that happens.
- **Shell commands, code runs, the browser and file writes** do not block
  later calls. The agent can usually check their result itself, but they are
  not confined to the host: a shell command or a browser form can reach the
  outside world. Accepting a possible duplicate here is a deliberate trade-off
  that keeps the assistant's basic tools usable.
- **Every other tool** (mail, calendar, messages, other CRM writes) cannot be
  read back. A reworded "send that again" waits for reconciliation, but for
  24 hours at most. After that, housekeeping releases the action as
  `expired`. Chat shows it as released automatically, never as an operator's
  reconciliation, and its outcome stays unverified.

Keep a database backup and the previous application revision for cutover. A code
rollback leaves the additive runtime tables in place; do not delete effect or
approval receipts to retry an action. The runtime drill helpers exercise populated
upgrades, repeated migration application, daemon restarts, and interrupted goals
against a private database. Generated logs and acceptance archives are not shipped.

## Workflow runs cut off by a restart

A workflow run started by a hook or cron trigger survives an engine stop or crash. After
the restart it resumes as the same run, from the first step that had not completed. A
live replica also resumes it once the replica that was running it is gone: its owner
renews a lease on the run at every step and about every minute, and another replica
takes the run over only once that lease has lapsed (three minutes) and the owner's lock
is free. After a graceful stop the lease is dropped, so a restart resumes at once; after
a crash, resuming waits for the lease to lapse. An owner that finds another replica took
its run stops it. Completed
steps keep their stored output and never run again. The step that was in flight runs
again from its start, so a workflow's tool steps must be safe to repeat: a second call
with the same arguments must give the same outcome. An agent step that was in flight
runs as one new agent run. The interrupted agent run is cancelled and never resumed on
its own. A run keeps its place: a later event of the same workflow, or of the same
`concurrency_key`, waits for it. A run is resumed at most three times; interrupted once
more, it fails with an error naming the steps that were in flight. Manual runs are still
closed as cancelled, and a run waiting on an approval resumes at its gate.

Starting sub-agents (`spawn_agent`, `spawn_agents`) is the engine's own orchestration, not a
write to an outside system, so it is never recorded as an action with an outcome to settle:
a restart inside a spawn cannot block later spawns. Each spawned agent's own outward actions
are recorded and fenced as usual. When a workflow resume replaces an interrupted agent run,
any spawn that run left open is recorded as not applied. A real outward write the run left
with an unknown outcome stays unknown. If its tool declares a target, it blocks a repeat of
that tool on that target only; without a declared target it blocks every later call of that
tool by the same identity, and every run of one workflow acts as the same identity.

## The task a run was started for

When a run started for a CRM task completes, the engine closes the task
(`Run completed: …`) unless the agent left it open or closed it itself. The task
stays as the agent left it when:

- the task is already `DONE` or `CANCELLED`: the agent's own resolution stands,
  and nothing more is written onto it;
- the run is a sub-agent's: the task it carries is its parent's, and the
  parent's run decides;
- the agent's checklist (`todo_write`) still has pending items; the next one
  becomes the task's next action;
- the task has a follow-up time (`follow_up_at`) still in the future when the
  run ends, however it was set: the agent is waiting, and the task comes back
  when the time passes.

Nothing else holds it. A status the agent set (`TODO`, `REVIEW`,
`IN_PROGRESS`) does not: an agent that is waiting sets a follow-up time, and a
follow-up cleared or passed by the end of the run does not count. A task still
in `TODO` (assigned, or re-opened by a failed run, and never touched) is moved
to `IN_PROGRESS` and then closed, since only an `IN_PROGRESS` or `REVIEW` task
can be resolved. A `TODO` task that requires a human is not moved: the engine
cannot resolve it, so it stays `TODO`. If the task cannot be read, it is closed
as before.

A failed or timed-out run re-opens the task to `TODO`; a failed, timed-out or
cancelled run merges its outcome tags (the agent id and `failed`, `timeout` or
`cancelled`) into the task's own tags. The next run on
that task that completes removes those tags together (`failed`, `timeout`,
`cancelled`, `agent-failed`, and the completing agent's id), whatever started
it; every other tag, a `case:` key included, stays. A task with no failure tag
is not rewritten.
