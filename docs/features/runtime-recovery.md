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
reply and record a stop request without resubmitting the original action. In a
room, the saved request retains its writer after another person approves the plan
or the engine reloads or interrupts the turn. Plan responses omit this storage
marker.

Adding an instruction with `POST /chat/inject` or clearing a session with
`POST /chat/clear` waits for the ordered write to finish before returning.
A following history request can then read the change from storage. The
storage layer logs failed writes. A response alone cannot confirm persistence.

A tenant owner or administrator can resolve uncertainty about a terminal
interactive action through authenticated `POST /chat/reconcile-effect`,
supplying `session_key`, `request_id`, `effect_id`, and an audit `note`.
This records an explicitly unverified operator reconciliation. It does
not assert that the action succeeded.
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

## Reading an older workflow run

The workflow run detail view limits how much saved context it returns.
It masks recognized credentials and their repeated values across the event,
errors and step details. Older runs can show shorter results.

These protections apply to the display copy. They leave the stored data
intact. Treat the view as sensitive and inspect it before sharing. A
masked value or a missing field does not tell you whether an action ran.
