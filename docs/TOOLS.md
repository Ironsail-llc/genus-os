# Tools

What an agent can actually do, what each tool gives back, and how it finds a
tool it cannot see.

Written after an operator reported that the main agent was "calling the wrong
Google tools". It was: the tools' descriptions did not match what they
returned, the tool search could not find them from the words a person uses,
and nothing told an agent that most of its toolset was not in front of it.

---

## How an agent gets its tools

Every agent's manifest (`docs/agents/<id>.yaml`) carries a `tools_allowed`
list. That list is the agent's reach. What the *model* sees each turn is a
narrower thing.

### Deferred loading

When an agent's allowed set is larger than the deferral threshold
(`ROBOTHOR_DEFERRED_TOOLS_THRESHOLD`, 40), the engine advertises only the agent's always-loaded core plus three
meta-tools, and the rest load on demand. Curated agents under the threshold
keep their whole set and never pay a search round-trip.

The core is three things, all cut to what the agent is allowed:

* the platform's fixed `CORE_TOOLS` (file, shell, web, memory reads, skills,
  calendar, the CRM task verbs, goals);
* the tools **this agent called in its latest runs** (`agent_run_steps`, the
  last `ROBOTHOR_DEFERRED_TOOLS_RECENT_RUNS` runs, default 10; a `tool_call`
  counts as the tool it ran), at most 16, most-used first. So an inbox agent
  that sends mail every day is shown `gws_gmail_send` directly. The lookup runs
  off the event loop, waits at most a second, is cached per agent for ten
  minutes, and on any failure the core is just `CORE_TOOLS`. `0` turns it off;
* the manifest's **`tools_eager`** list: tools always shown to this agent,
  recent history or not, for the ones it reaches for every day. The `main`
  template makes `list_tasks`, `get_task`, `update_task`, `gws_gmail_search`
  and `gws_gmail_get` eager. Measured on a live instance before that list, "the
  five most urgent open tasks" went tool_search, tool_search, tool_describe,
  tool_call on every run: 4 to 9 model calls instead of 2.
* for a run that reaches another tenant (an owner or admin of a parent, or an
  unattended run with the parent's grant), the remote tools `org_tools`,
  `org_tool_read` and `org_tool_write`. Any other run is not shown them and
  finds them through `tool_search`.
* on a signed-in person's turn in the dashboard (the chat or a workspace), the
  tools that draw beside it, `view_show`, `view_update` and `view_save`, for an agent that is
  allowed them. No manifest names them, so an installed one gains them on
  upgrade. A scheduled run, or a turn on a channel without a dashboard, is not
  shown them. They add about 1,400 estimated schema tokens to such a turn.

On a stock checkout an agent with no `tools_allowed` (so every registered tool)
is shown 30 schemas instead of 206: about 6,600 estimated schema tokens per call
instead of about 32,000 (the `main` template's eager list adds four, about
7,500), before any plugin adds its tools — and plugin tools
add nothing to that figure unless the agent used them recently.

The three meta-tools:

| Tool | What it does |
|---|---|
| `tool_search(query)` | Ranks the agent's reachable tools against a free-text query. Returns names and descriptions, and the top hit's `parameters` when it is not already advertised and its score leads the second hit's by a quarter. On a closer race the hits come back without a schema and the hint says to `tool_describe` the one that fits. Its top three hits that are not advertised yet join the run's toolset with their real schemas from the next model call on (listed as `promoted`), so the model calls them directly. |
| `tool_describe(name)` | The full parameter schema for one tool. |
| `tool_call(name, arguments)` | Runs a tool that is not in the advertised set. |

**A search hit becomes a real tool for the rest of the run.** `tool_call`
declares `arguments` as a bare object with no properties, and some models do
not manage that nested free-form call. So each `tool_search` promotes up to
three of its hits, taken from the agent's allow-set, into the advertised
toolset; the runner checks the allow-set again before adding a schema, and
stops adding once the run is wrapping up. `tool_call` stays as the fallback,
`tool_describe` is unchanged, and a promoted tool the agent calls counts
toward its recent tools like any other direct call. A run that never searches
is shown exactly its core. Only a deferred run promotes: a sub-agent that is
not deferred promotes nothing of its own and does not see its deferred parent's
promoted tools.

**`tool_search` and `tool_describe` are reads.** They are in `READONLY_TOOLS`,
so they make no effect reservation and work when the effect store is
unreachable, may run concurrently with other reads, and are offered in plan
mode. A plan-mode run searches only its read-only tools and promotes nothing.
`tool_call` is not a read of its own: it is classified as the call it wraps.

**`tool_call` cannot reach outside the agent's allow-list.** It checks the name
against the allow-set the runner published before it dispatches anything, so a
denied tool is refused there, not at the registry. The three meta-tools need
no `role_permissions` row of their own: the wrapped tool's permission decides,
checked under its own name with the same refusal a direct call gets, so
`tool_call` grants nothing beyond that tool's permission.

**Every gate judges the wrapped call.** The PRE_TOOL_USE and POST_TOOL_USE
hooks, the guardrail engine (human approval included), its event log, the
system-run RBAC check and the post-execution guardrails all see `name` with its
`arguments`, exactly as they would see a direct call of that tool; a refusal
comes back as the result of the `tool_call`, and a hook that rewrites the
arguments rewrites the wrapped call's. Recording the step does the same: the
result of an external-data tool keeps its `<untrusted_content>` boundary and a
credential argument is redacted, however the tool was reached. So does counting
the outcome: the three-failure circuit breaker, `agent_tool_events` and the
no-progress detector see `name`, so failures of different wrapped tools never
add up to a breaker on `tool_call` itself. The wrapped tool
runs under the caller's whole tool context, identity included, so a data-scoped
read through `tool_call` returns exactly what the direct call returns.

**`arguments` is an object of the wrapped tool's parameters.** A JSON string
that parses to an object is accepted as that object, since models often send
one. A wrapper with no string `name`, `arguments` that are neither, or a
`tool_call` wrapping another `tool_call` is refused as a bad call (not a tool
crash) with an error that says what was wrong; `tool_describe(name)` gives the
schema to send.

**The agent is told.** On a deferred run the engine's context turn carries one
sentence:

> `19 tools are in your toolset; 79 more are reachable: call tool_search(query) then tool_call(name, arguments)`

On a run that is not deferred it carries nothing, because there is nothing true
to say. Before this existed, deferral was invisible from inside the turn: the
model saw a short list of schemas with `exec` in it, read instructions telling
it to use `gws_gmail_reply`, and did the cheapest thing that satisfied both —
shelled out to a CLI.

### On a run that is not deferred

`tool_search` still works. It searches the tools the agent already has and says
so (`in_toolset: true`, and a hint not to wrap them in `tool_call`). It used to
answer `tool_search is only available on deferred runs`, which taught the agent
nothing and did not stop it asking again.

### What the human's role adds (capability tier)

An agent that declares no `tools_allowed` is offered every tool except the
opt-in families (`OPT_IN_TOOLS`: `claude_code_*`, `web_render`, the Jira and
GitHub review writes, `pr_review_*`, `run_workflow`, `sales_*`, `room_*`) unless its
manifest names them in `tools_opt_in`. That rule ignores who is asking, so the
instance's owner — who holds a `*` allow in RBAC — could be told a coding tool
is "not available to this agent".

Every run is stamped with a capability tier from the human's role
(`robothor/engine/capability_tier.py`):

| Role | Tier | What it adds |
|---|---|---|
| `owner` | `unrestricted` | the opt-in families |
| `admin` | `elevated` | the opt-in families |
| `member`, `user`, `service`, any other role | `standard` | nothing |
| `viewer`, `auditor`, `guest` | `restricted` | nothing |

* **Only on a verified interactive run.** Cron, hook, event, workflow and
  sub-agent runs stay `standard`, and so does an identity the channel could not
  verify (an unregistered Telegram sender in the operator's chat is handed role
  `owner` with `Verified: NO`).
* **It only widens what the run is offered.** RBAC still decides each call, and
  plan mode, approval, the secret-path, destructive-command and injection
  guardrails apply to every tier. `tools_denied` still wins, and an explicit
  `tools_allowed` list is not widened.
* **No stock role loses a tool.** `standard` and `restricted` are offered
  exactly the toolset they had before the tier existed; `owner` and `admin`
  keep it and gain the opt-in families.
* **It is recorded.** The tier lands on the run
  (`agent_runs.runtime_context->'capability_tier'`), and a run the tier added
  at least one tool to writes one `agent_guardrail_events` row,
  `guardrail_name = 'role_capability'`, action `allowed`, naming them. An
  agent with `tools_allowed`, a plan-mode run, or one whose opt-ins are
  already named gains nothing and writes no row.
* **To withhold a tool from the owner**, name it (or its family glob) in the
  agent's `tools_denied`; that wins over every tier. It is configuration in
  the manifest, not a switch on the feature. Handlers read the tier from
  `ToolContext.capability_tier`.

### What this means for agent authors

* **Name tools by their registered names.** Never a CLI when a tool exists.
* **A plan may name a reachable tool**, but the plan step has to reach it the
  same way the executing turn will — the planner is shown the same set the
  executor gets, with the deferred ones marked `(via tool_call)`.
* **Only name tools the manifest grants.** `genus doctor --category agents`
  checks this; see [The doctor checks](#the-doctor-checks).

---

## Which mail tool

Three different things in this platform answer to the word "inbox". They are
not interchangeable, and picking the wrong one is how an agent reports that a
mailbox is empty when it is not.

| You want | Use | What it is |
|---|---|---|
| Live email — what is in the mailbox right now | `gws_gmail_search`, then `gws_gmail_get` (and `gws_gmail_get_attachment` to open a file attached to it) | The real Gmail account, through the `gws` CLI. The only tools that see an unread message. |
| The CRM's record of past correspondence with a contact | `list_messages`, `get_conversation` | Ingested into the CRM by the email pipeline. Can be hours or days behind, and holds no unread state. |
| The agent's own notification queue | `get_inbox`, `ack_notification` | Notifications other agents and the engine raised for this agent. Not email at all. |

`look` is a webcam. It came back for "look at my inbox" too.

---

## Whose calendar

**The assistant has its own Google account.** Its own address, its own
calendar, its own Drive. `primary` — the Google API's word for "the signed-in
account's default calendar" — is therefore the **assistant's** calendar, not
the operator's.

That sentence is the whole of a 2026-09-16 incident. An assistant planned the
operator's itinerary, created every leg with `calendar_id` at its default of
`primary`, added the operator as an attendee, and told him it was on his
calendar. It was on the bot's. No invitation was sent, because the insert never
passed `sendUpdates`, so nothing reached him by mail either. The API returned a
successful event for each call, so the assistant reported success truthfully as
far as it could see.

Every calendar tool takes a `calendar` parameter:

| Value | Calendar | When |
|---|---|---|
| `operator` | The operator's own calendar, resolved from `~/.robothor/owner.yaml` | **The default** for reads, edits and guest-less events (itineraries, holds, personal blocks). Forces the operator's calendar on a create. |
| `own` | `primary` — the assistant's account | **The default for a meeting with guests** (see below). Otherwise only when the event is genuinely the assistant's own. |
| (`calendar_id`) | An explicit id, overriding `calendar` | A third, shared calendar. |

**The assistant organizes the meetings it books.** When `gws_calendar_create`
gets neither `calendar` nor `calendar_id` and the event has at least one guest
other than the operator, it goes on the assistant's own calendar: the assistant
is the organizer, the operator is invited (and screened against do-not-contact
like everyone else), and invitations go out. The reason is ownership of what the
meeting produces: booked on the operator's calendar, a call's Google Meet notes
and transcript belonged to the operator and the assistant, which booked the
call to follow it up, could not read them. A guest-less event still goes on the
operator's calendar with nobody invited. Edits and cancels with no `calendar`
argument follow the organizer: if the event is on the assistant's calendar and
the assistant organizes it, that is where `gws_calendar_update`,
`gws_calendar_add_attendees` and `gws_calendar_delete` act.

**Transcription for those meetings.** After a Google Meet is created on the
assistant's calendar, the Google provider turns on automatic transcription and
smart notes for the meeting space (Meet REST API v2, `spaces.patch`). It needs
the `https://www.googleapis.com/auth/meetings.space.settings` OAuth scope on
the assistant's Google credential. Without it the booking still succeeds and
the result carries `"transcription": "not_enabled: <reason>"`. The flag
`ROBOTHOR_CALENDAR_MEET_ARTIFACTS` (default on) turns the call off. Microsoft
365 follows the tenant's Teams meeting policy instead; nothing is called.

And every calendar result now carries the facts needed to report it honestly:

```json
{
  "calendar": {"kind": "operator", "id": "…"},
  "invitations_requested": true,
  "htmlLink": "https://calendar.google.com/…"
}
```

`kind` is `operator`, `own` or `other`. An agent that says "it's on your
calendar" should be reading `kind` before it says so.

**Invitations.** When an event has attendees, the create passes
`sendUpdates` (and a delete, an update and an RSVP pass it too — a cancellation
or a move nobody is told about did not happen as far as the guests know). The value is the governed setting
`ROBOTHOR_CALENDAR_SEND_UPDATES`, default `all`. Set it to `none` and events
still get created, `invitations_requested` comes back `false`, and the agent should
say so rather than claim the attendees were told.

**Editing an existing meeting is a direct write.** `gws_calendar_update` changes
time, title, description, location and guests in one call; `gws_calendar_add_attendees`
is the same write with only additions; `gws_calendar_respond` sets the calendar
owner's own RSVP. There is no draft and no "reply yes to confirm" step: editing a
meeting is ordinary assistant work, not a payment or an irreversible external
action. Each one reads the event, keeps every existing guest and RSVP whole,
writes conditionally on the version it read (`If-Match`; a conflicting edit gets
one fresh read and merge), and reads back once. An uncertain write is reported,
never blindly repeated. Everyone who will be mailed about the change is screened
against the do-not-contact list first, and nobody whose CRM record says
`scheduling_policy='no_auto'` can be added (the same per-person policy create
honours). A time with no offset is read in the event's own `timeZone` (or the
instance's `ROBOTHOR_TIMEZONE` when the event has none); a bare `YYYY-MM-DD`
makes or keeps the event all-day, and moving only the start of an all-day event
keeps its length in days. The organiser and the calendar's own entry cannot be
removed — decline with `gws_calendar_respond` instead. A verified edit returns
`evidence_reference: calendar-effect:<id>`, the durable record in the runtime
effect ledger that a pursuit goal can cite as independent evidence. All six calendar tools are core tools, so
they are offered directly rather than behind `tool_search`.

**This needs one thing set up outside the platform**: the operator's calendar
must be shared with the instance's Google account with "Make changes to
events". `genus doctor --category calendar` checks exactly that
(`calendar.operator_calendar_writable`, required) and names the fix.

If no operator identity is configured at all, the tools fall back to `primary`
and report `kind: "own"` — they degrade honestly rather than pretending.

---

## Resuming an interrupted action

A checkpoint can predate the last successful tool call. When you resume
a run, the engine checks the action journal before repeating an identical
write. A new request ID does not erase the earlier result. The current
permissions still apply. Only the same agent, principal, goal and budget
can recover a direct receipt in the same tenant. A reported result remains
a report, even after recovery. Only a verified result counts as confirmed.

If another continuation or a delegated agent already acted, the engine can
return `not_sent` and ask for reconciliation without exposing that run's
result. Check the destination and the run record before deciding what remains
to do. Do not reword the write to get past this check. A separate job can
still do new work. Fresh reads and tools such as `git_push` that operate on
changing local state retain their existing behavior.

A new run needs a new browser session. Session setup, navigation and
page reads run again, as do calls to `exec`, `execute_code` and
`write_file` that only returned a tool response. A shell command or
script can itself send an outside write. Check its destination before
repeating it. Browser interactions, page evaluation and durable browser
workflows retain their action receipts. An uncertain identical action
still needs reconciliation, and a write verified or marked applied by
an operator keeps its result.

## Writes whose outcome is unknown

Every write a tool makes is recorded before it is sent. When the answer never
comes back (the connection dropped after the request reached the other
system), the write is *uncertain*: it may or may not have happened, and it is
never sent again blind. Until it is settled, the engine refuses a later write
that could repeat it, **before anything is sent**:

| The later write | Refused while the earlier one is uncertain? |
|---|---|
| The identical call (same tool, same arguments), in any request | Yes, until it is settled |
| Any write in the same request, goal or goal family | Yes: the agent must not route around an action it just lost track of, and a goal's family is reconciled by the goal. A **reporting** tool is not held by this row (below) |
| The same tool on the **same target** in a later request, however it is worded | Yes, for 24 hours for a tool nothing can read back; until settled for one that can |
| The same tool on a **different** target, or any other tool, in a later request | No, when the tool declares its target; a tool that declares none waits on any later call of it, as every tool did before |

A scheduled sweep is the one exception across runs: a plugin tool's workflow
step whose arguments name nothing (`{}`, `{"sweep": true}`) finds its own work
on each tick, so an interrupted tick does not hold the next
([Agents](enterprise/04-agents.md)).

The *target* is what a write acts on: a thread, a recipient, a record. A plugin
declares it for its own write tools ([Plugins](PLUGINS.md#a-write-tools-target-and-read-back)).
Only a declared target narrows the fence: one guessed from the arguments would
let a retry that adds a blank optional argument look like another target and
go out twice, so core tools and undeclared plugin tools keep the whole-tool
fence. The exception is the four CRM writes keyed by an outside reference,
whose target the engine declares itself: `create_message` (`conversationId`,
`externalId`), `create_conversation` (`externalSystem`, `externalId`) and
`resolve_person_by_identifier` / `resolve_company_by_identifier` (`system`,
`identifier`). An uncertain message in one conversation does not hold a message
in another. A refusal says so plainly: the write was **not sent**, which earlier
action it waits on (tool, target and time), and how that action is cleared.

**What the agent can still do.** After an unknown outcome the agent can still
report it: with `escalate_case` (hand the case to the manifest's `escalates_to`
agent), `send_notification` (a note in another agent's inbox) or a task for a
person (`create_task` with `requiresHuman: true` and no `assignedToAgent`;
nothing starts on it). A task for an agent still waits: that agent could repeat
the lost write. Reporting some other tool's write is not that write, so in the
"same request, goal or goal family" row another tool's unknown write does not
hold them back. Their own unknown calls still do, in every scope (request, goal
and goal family): neither names a target, so any earlier unknown call of the
same tool holds the next, however it is reworded, as does the identical call.
Reads are never fenced. The reporting tools are a fixed core list
(`REPORTING_TOOLS` and `is_report` in `robothor/engine/runtime/effects.py`); a
plugin cannot add one.

An uncertain write is settled by:

- **A read-back.** `create_task`, `create_note`, the four CRM reference writes
  above, and any plugin tool that registers a verifier, are read back right
  after the uncertain call and by the engine's periodic sweep. A CRM reference
  write is looked up by its reference: found is applied (the row comes back with
  `created: false`), not found is not applied, since the DAL makes one row per
  reference however often it is called. A `create_message` with no
  `externalId` has nothing to look up, so it is treated like any write that
  cannot be read back: fenced for 24 hours, then expired by the sweep. A read-back that finds the write applied or
  definitely not applied clears it; one that cannot tell leaves it.
  `create_task` and `create_note` are looked up by the id reserved for the
  call. A row with it, deleted or not, is applied. No row is not applied once
  no transaction of the original write is still open: before it begins, the
  write records on the call that it takes this path; it then holds a lock for
  its whole transaction, and checks just before it commits that the call has
  not been settled, rolling back if it has. So an insert still in flight is
  never settled, and one that starts later cannot land. A call without that
  record (a cross-tenant or adapter-routed one, which writes elsewhere) is
  never settled by absence.
- **The write itself.** A `create_task` or `create_note` whose statement fails
  before its transaction commits reports `applied: false`: nothing was
  written, so it settles at once and fences nothing. Only a failure at or after
  commit (the connection lost while committing) is left uncertain.
- **An operator.** `genus effects list` shows a tenant's unresolved writes
  (tool, target, when). Having checked the other system,
  `genus effects resolve <effect-id> --outcome applied|not-applied --reason "..."`
  records what you found, with the reason, against the effect. `applied` keeps
  the identical call in its own request from being sent again; `not-applied`
  lets a new attempt go. Neither counts as the provider's evidence. A write
  owned by a goal is left to the goal.
- **Time**, for a tool nothing can read back: 24 hours after the call the sweep
  releases it as expired (an audit entry, not a finding).

`git_push` checks its own outcome instead of trusting the exit code. It reads
`HEAD` once, pushes that commit to `origin`'s `refs/heads/<branch>` (so a commit
made in the checkout meanwhile is neither sent nor checked by mistake), then
reads the branch back from every push URL of `origin` (`git remote get-url
--push --all origin`, which can be a fork rather than the fetch URL):

| What the check finds | Result |
|---|---|
| The branch is at the pushed commit everywhere | `pushed: true, verified: true`, with the pushed `sha`; with `set_upstream` (the default) tracking is set to `origin/<branch>` and `upstream_set` says whether that worked |
| The branch is absent | `pushed: false, verified: false`, "the push did not land" |
| The branch is at another commit | `pushed: false, verified: false`, with `local_head` and `remote_head`: the push did not land, or the branch moved since |
| A readback fails or times out | `pushed: false, verified: false, outcome_unknown: true`: the write is held uncertain, like any write whose outcome is unknown |

A detached `HEAD` is refused before anything is sent. The readbacks share one
20s budget, and their errors never carry a URL's credentials. An uncertain
`git_push` is held like any other: until it is settled, later `git_push` calls
from the same principal and other writes in the same request are refused.
Outside a goal, settle it with `genus effects resolve` once you have checked
the remote, or let the 24-hour expiry release it. A push made under a goal is
settled by the goal's reconciliation control instead
([Runtime recovery](features/runtime-recovery.md)); neither the command nor
the expiry touches it.

A `git_push` result is never replayed: every call in a request pushes and
checks again, because each one pushes whatever `HEAD` is at that moment. The
push gets what the tool's deadline leaves after its other steps (at most 70s;
110s in all under the default 120s deadline), so a slow push returns an error
instead of being cancelled mid-flight. A deadline too short to push and verify
refuses before sending anything and names `tool_timeout_seconds`.

## Tools that act outside the platform

Some tools reach a person or write in an external system: the connected
mail, calendar and chat writes, tracker and code-host writes, `git_push`,
`create_pull_request`, `claude_code_publish`, `pr_review_finalize`,
`pr_review_work`, `make_call`, `send_file`, `escalate_case`, `mcp_call_tool`,
`federation_trigger`, `org_tool_write`, `run_workflow`, `browser` and the
desktop input tools (`OUTWARD_TOOLS` in `robothor/engine/tools/constants.py`).
Four more kinds count: a `create_task` or `update_task` call that names an
agent in `assignedToAgent` (it starts that agent's run on the task), a plugin
tool its plugin declares `outward`, an MCP adapter tool its bundle did not
declare read-only, and an `exec` or
`execute_code` call the act/observe classifier reads as a remote write (an
HTTP POST/PUT/PATCH/DELETE, a body sent to a host). An
agent in `shadow` mode records these calls instead of running them and gets a
`{"shadow": true, "executed": false, ...}` result; every other tool runs as
usual ([Agent Builder](AGENT_BUILDER.md#shadow-mode)). A new built-in tool
that sends or writes outside the platform belongs in that set.

## The catalogue

### Cases: `list_tasks` with `overdue` and `unowned`

A case, meaning open work an agent or the operator has to see through, is a CRM task:
an owner (`assignedToAgent`, or `requiresHuman` for a person), a due time
(`dueAt`), a next action, and evidence links in `body`. To find the cases
nobody is working, call `list_tasks` with the case filters rather than
listing everything and filtering in the model:

| Argument | Keeps |
|---|---|
| `overdue: true` | Open tasks whose `dueAt` has passed, oldest due first |
| `unowned: true` | Open tasks no agent owns, or that wait on a person |

Both together list, for your tenant and up to `limit` rows (50 by default),
what the `crm.cases_overdue` doctor check counts
(`genus doctor --only crm.cases_overdue`). `count` is the length of the page,
not the total. Neither counts a task snoozed until a future follow-up. Use
`list_my_tasks` for an agent's own inbox. The convention (field mapping, hand-offs) is the "Cases" section of
`docs/CRM_DATA_FABRIC.md`.

### Rejected task updates

If a task transition is refused, `update_task` returns `success: false`, an
`error` and the task ID. The `from` and `to` fields identify the transition
that was rejected. Read the current task before choosing the next valid step.

### Follow-ups: `followUpAt` on `create_task` and `update_task`

`followUpAt` sets when to come back to a task: an ISO 8601 date-time with a
timezone, such as `2026-01-05T09:00:00Z`. Until then the task is snoozed out of
the queues. When the time passes, the engine emits one `task.due` event on the
`crm` stream, which a workflow hook can start on
([Event bus](event-bus.md#a-task-falls-due-taskdue)). On `update_task` a new
time moves it and arms the event again; `null` or an empty string clears it.
A time without a timezone, or one that does not parse, is refused with an
error naming `followUpAt`, and nothing is written. Both tools return the time
they stored as `followUpAt`.

### Escalation: `escalate_case`

`escalate_case` hands a case to the agent the caller's manifest names in
`escalates_to`. It creates a CRM task assigned to that agent, tagged
`escalation` (plus any `tags` given), with `summary` and the `case` object (as
JSON) in its body, linked to `personId` and `companyId` when given, and returns
`{id, assigned_to_agent, created}`. Pass `caseKey`, your key for the case (a
ticket or record key). The task is then tagged `case:<key>`. While this agent
has an open escalation for that key, a repeat returns it with `created: false`
instead of a second task, including one snoozed until a follow-up. Without
`caseKey` every call creates a new task, since tags are categories, not cases.
That agent starts when its manifest hooks
`crm` / `task.assigned` for itself ([Event Bus](event-bus.md#a-task-assigned-to-an-agent-starts-it)).
With no `escalates_to` it returns an error and creates nothing. An agent with
no `tools_allowed` list gets it only when its manifest has `escalates_to`. Use it
rather than `create_task` when the case belongs to whoever this agent escalates
to: the manifest, not the model, names the target.

### Files of a private chat (`*_chat_file*`, `create_chat_document`)

For the `assistant` agent only, in a person's [private chat](ASSISTANT.md#files).
Another agent is not shown them, whatever its manifest names, and a call from
anywhere else is refused. The chat and the person come from the run, not from an
argument.

| Tool | What it does |
|---|---|
| `list_chat_files` | The files of this chat and its project: `file_id`, `name`, `about`, `from`, and `cannot_be_read` |
| `get_chat_file` | The text of one, in parts: `cursor` takes the `next_cursor` of the part before. `pages` reads scanned pages, three a call; `pages_left` names the rest |
| `create_chat_document` | Makes a `docx` or `pdf` from `blocks`, or an `xlsx` from `sheets`. The file appears under the answer. A request it cannot build comes back as an error that names the field |

### Sales intelligence (`sales_*`)

| Tool | Purpose |
|---|---|
| `sales_discover` | Deduplicate a candidate business in the CRM and queue research. |
| `sales_get_prospect` | Read the tenant's current dossier and qualification. |
| `sales_get_context` | Read contacts, conversation and active sales knowledge for drafting. |
| `sales_research_parallel` | In a bounded native research stage, run three fixed topics through the selected release's worker and merge validated evidence. The only argument is an active approved buying case. |
| `sales_propose_email` | Create an immutable draft for human review; never approves or sends. |
| `sales_process_queue` | Advance one durable stage from an explicitly bound native service workflow. Refused for agent, interactive and benchmark callers. |

Use these for the governed prospect workflow. Generic CRM edits do not substitute
for evidence, qualification or sales review. Sales agents should not receive
general mail-send tools. Writes are refused in benchmarks; tenant identity comes
from the authenticated tool context. See [Sales intelligence](SALES_INTELLIGENCE.md)
for deployment gates and provider ownership.

The queue's `business` stage reads one page through an explicitly configured
plugin source. It requires the outcome switch and a source account, and imports
orders only for reviewed practice bindings. It grants no customer-matching or
outbound-message authority to an agent.

Keep the queue tool out of sales agent manifests. Its trusted caller must carry
the matching `workflow:<id>` / `service:workflow:<id>` identity and `service` role,
and the tenant's `workflow_bindings` must authorize that workflow for the requested
stage. It does not create approvals. Stop requests run on a separate workflow and
continue while delivery and research switches are off.

### Claude Code (`claude_code_*`)

An agent delegates a coding task to the [Claude Code](https://docs.claude.com/en/docs/claude-code)
CLI and sees it through to a **verified** commit. Claude Code writes the code;
the engine decides whether it is done.

| Tool | Purpose |
|---|---|
| `claude_code_start` | Start a job: `task` (the spec), `repo_path`, `acceptance` `{verify_command, require_commit}`, optional `mode`, `model`, `max_budget_usd`, `max_rounds`, `base_ref`, `json_schema`, and per-job `effort` (`--effort` low…max), `max_turns` and `round_timeout_s`. Returns a `job_id` at once. |
| `claude_code_wait` | Block until the job finishes or `timeout_s` (default 300, max 1800) passes. The wait is shortened to leave the calling run time to report. |
| `claude_code_status` | The job now: status, rounds, cost, its last actions, the verify result and evidence. Only the agent that started a job (or the owner) can see or steer it. |
| `claude_code_followup` | A specific correction into the same Claude Code session: queued for a running job, or reopening a finished one with a fresh round allowance. |
| `claude_code_cancel` | Kill the running round and remove the worktree. The branch and any commits stay. |

**From a remote to a pull request.** Two more tools take a job from a
repository that is not on the host yet to a draft pull request:

| Tool | Purpose |
|---|---|
| `claude_code_repo_prepare` | Clone an allowlisted remote (`repo`: `owner/repo` on GitHub, or a clone URL) into `ROBOTHOR_CODING_WORKSPACE/<owner>/<repo>`, or fetch and fast-forward the clone that is already there. Returns the `repo_path` to give `claude_code_start`, the default branch and `head_sha`, and whether it `cloned`. |
| `claude_code_publish` | Push the commit that passed a `done` job's verify to its `genus/cc-<id>` branch on the clone's origin (refused if the branch has moved since) and open a **draft** pull request through the GitHub REST API: `job_id`, `title`, optional `body`, `ticket` (appended to the title) and `base` (default: the remote's default branch). Returns `pr_url`. Owner or admin only; never merges. |

Use `claude_code_repo_prepare` when the code lives in a remote and
`ROBOTHOR_CODING_WORKSPACE` is set; use a `repo_path` under
`ROBOTHOR_CODING_REPO_ROOTS` for a checkout the operator already keeps on the
host. Use `claude_code_publish` instead of the `git`/`gh` tools for a coding job's
branch: it publishes only verified work, only to an allowlisted remote, and
needs no `gh` binary.

- **Inert until configured.** `ROBOTHOR_CODING_WORKSPACE` empty refuses every
  prepare; `ROBOTHOR_CODING_REMOTES` empty refuses every remote, so there is
  nothing to clone or push to, and a remote outside it is refused before git
  runs. There is no separate publish switch: publishing is bounded by that
  allowlist (every fetch and push URL), the verified commit, the owner or admin
  role and the vault's `GITHUB_TOKEN`. Each refusal names what to change.
- **The token.** `GITHUB_TOKEN` comes from the vault (a fine-grained token with
  contents and pull-request write is enough; nothing here merges). It reaches
  git only as an `http.https://<host>/.extraheader` passed through
  `GIT_CONFIG_*` environment variables, and only for `https://github.com`
  remotes (another host on the allowlist is cloned without it). It is never in
  a git argv, never in the clone's `.git/config`, and every error is redacted.
  These git calls run with `core.hooksPath=/dev/null` and `core.fsmonitor=false`,
  like every other engine-side git call, so no repository hook runs with the
  token. `claude_code_publish` opens pull requests on GitHub only.
- **What is pushed, and where.** `claude_code_publish` pushes the verified
  commit itself (`<sha>:refs/heads/genus/cc-<id>`) and refuses when the branch
  no longer points at it: another job's shell can write `genus/*` refs, so the
  tip at publish time is not trusted. Every fetch URL and every push URL of the
  clone's origin (`pushurl`, several `url` entries, `pushInsteadOf` rewrites)
  must be the same `ROBOTHOR_CODING_REMOTES` entry, checked again just before
  the push.
- **The clone path.** A directory already at `<workspace>/<owner>/<repo>` that
  is not a clone is refused and left alone; a failed clone removes only the
  directory it created.
- **Who.** The handler refuses `claude_code_publish` to anyone but the owner or an
  admin and writes a `coding.publish` audit event for every refusal, push
  failure and published pull request. Migration 165 also denies both tools to
  `user` and `member`, and `claude_code_publish` to `service` (every unattended run).
- **Where a job's private home goes.** With `ROBOTHOR_CODING_WORKSPACE` set,
  a job's `HOME`/`CLAUDE_CONFIG_DIR` is `<workspace>/.home/<job>`, so it lands on
  the writable coding volume even where the service user's home is read-only.
  Every job runs as the same user, so `<workspace>/.home` is on every job's
  sandbox `denyRead` list and its `Read`/`Edit`/`Write` deny rules, as
  `~/.config` is: no job reads another job's home or transcripts.
- **Progress.** While a run waits on a job, every line the job reports
  (`recent` in the status view) also reaches that run's live status as a
  `coding_progress` event.
- **Hosts without bubblewrap.** `ROBOTHOR_CODING_SANDBOX=off` sends no sandbox
  settings, for containers that cannot create user namespaces. The job's Bash
  then runs with the engine's own access inside the container; the Edit/Write
  confinement and the secret-path read denies still apply. The default,
  `required`, keeps the sandbox and fails a job that cannot start it.

**How a job runs.** Each job gets its own git worktree
(`ROBOTHOR_CODING_WORKTREE_ROOT`, default `<workspace>/.genus/worktrees/<job>`)
on a new branch `genus/cc-<id>`, never on `main`/`master`. The engine runs
`claude -p --output-format stream-json` there with no shell, the prompt on
stdin, `--setting-sources ""` and `--strict-mcp-config` (none of the service
user's own Claude Code settings or MCP servers), `--permission-mode dontAsk`
with a tool list per mode, and `--settings` carrying the job's sandbox (see
**Security model** below):

| `mode` | Claude Code may use |
|---|---|
| `code` (default) | Read, Grep, Glob; Edit and Write **only under the job's worktree**; Bash (sandboxed). Never `git push`, `gh pr create/merge/review/comment`, `gh api`, WebFetch, WebSearch. |
| `review`, `readonly` | Read, Grep, Glob, and Bash limited to read-only `git` (`diff`, `log`, `show`, `status`, `blame`, `rev-parse`, `ls-files`, `branch --list`), with `--output`, `--ext-diff`/`--ext`, `--textconv` and `--no-index` denied. No `git grep` (its `-O` runs a program; the Grep tool does the job), no `gh` (no network). No edits, no commit, no `verify_command`. |

**When it is done.** After every round the engine runs `verify_command` itself
in the worktree — `shlex`-split, no shell (write `bash -c '…'` for a pipeline),
with no credential in its environment — and, for `code` jobs, requires a new
commit on the job branch and a clean tree (tool caches such as `__pycache__` do
not count; an untracked source file does). Commits are read from
`refs/heads/genus/cc-<id>`, never from wherever HEAD points, and HEAD must still
be a symbolic ref to that branch — a session that detached HEAD or switched
branches fails verification with the reason. Claude Code saying "done" counts
for nothing. On failure the engine resumes the **same** session with the failing
output, up to `max_rounds` (default 3) within `max_budget_usd` (default 5,
`ROBOTHOR_CLAUDE_CODE_MAX_BUDGET_USD`). A `done` job carries `evidence` in the
`test_run` / `commit` shape session goals validate: the verify exit code and
output sha256, the commit sha. Each round is given only what is left of the
job's budget as its `--max-budget-usd`, and a round that ends without Claude
Code's own result line (timed out, killed, crashed) is charged that whole
allowance, since its real spend is unknown.

**Durable.** Jobs are rows in `coding_jobs` and tasks the engine owns, so a run
can start one and end. An engine restart resumes every job still `queued` or
`running` (with `--resume <session_id>`; the resume counts as a round). At most
`ROBOTHOR_CODING_MAX_CONCURRENT` (default 2) run per tenant; the rest wait as
`queued`. A follow-up that arrives while a job is finishing is run, not dropped,
and two follow-ups to a finished job reopen it once.

**Cleanup.** A `done` or `cancelled` job's worktree and private config
directory are removed when it ends; a `failed` job keeps both for inspection.
The reaper — at engine start and at most hourly after a job finishes — removes
the worktree, config directory and `genus/cc-*` branch of every finished job
older than `ROBOTHOR_CODING_RETENTION_DAYS` (default 7) and marks the row
`reaped_at`. Merge or push a job's branch before then.

**What it sees.** The child environment is built from nothing: `PATH`, locale,
`TERM`, `TZ`, `TMPDIR`, a private `HOME`/`CLAUDE_CONFIG_DIR` under
`$XDG_CONFIG_HOME/robothor/claude-code/<job>` (writable under the engine unit;
`<ROBOTHOR_CODING_WORKSPACE>/.home/<job>` when that is set),
and `CLAUDE_CODE_OAUTH_TOKEN` resolved vault first. No fleet secret is
inherited. `GH_TOKEN` travels only with `grant_github: true` **and** `GH_TOKEN`
in the calling agent's own manifest `secrets:`. The engine's own git calls on a
job's repository use the same allowlist environment and run with
`-c core.hooksPath=/dev/null -c core.fsmonitor=false`.

**Security model.** A `code` job is an autonomous agent with a shell, running
as the engine's service user. The `main` template opts in to the tools on
purpose — the operator wants Robothor to code — and the fence is what makes
that acceptable:

- **Where.** `ROBOTHOR_CODING_REPO_ROOTS` (or `ROBOTHOR_CODING_WORKSPACE`, which
  is a root of its own) is required: with both empty every
  `claude_code_start` is refused. `repo_path` is resolved (symlinks included)
  and must sit under a root; the live workspace and the service user's home are
  refused even under a root, as is any directory containing them.
- **Bash** runs in Claude Code's sandbox (bubblewrap + a filtering proxy),
  `failIfUnavailable: true` and `allowUnsandboxedCommands: false`. It cannot
  read `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.azure`, `~/.netrc`,
  `~/.git-credentials`, `~/.pgpass`, `~/.docker`, `~/.kube`, `~/.config`,
  `~/.claude`, `~/.claude.json`, `~/.robothor`, the instance workspace's `brain/`,
  `.robothor/`, `local/`, `.vault-key` and `.fingerprint-salt`, `/run/robothor`,
  `/etc/robothor`, or `/etc/genus` (where the Helm chart mounts the vault key
  and the Google Workspace credential). Nor can it read any file a credential
  setting names, wherever it is: `GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE` and
  its directory, `GOOGLE_WORKSPACE_CLI_CONFIG_DIR` (the CLI's token cache),
  `GENUS_VAULT_KEY_FILE`, `GENUS_FINGERPRINT_SALT_FILE`, `ROBOTHOR_ENV_FILE`,
  `ROBOTHOR_SECRETS_BACKEND_FILE`, `ROBOTHOR_SECRETS_FILE` and
  `ROBOTHOR_INSTANCE_ENV`. A credential file's directory is not denied whole
  when it is top-level (`/etc`, `/tmp`); the file still is. No directory is
  denied whole when it is `/` or is or holds the home, the workspace, the
  coding workspace or the job's own worktree and git directory. It can write
  the job's worktree and only what `git commit` in a linked worktree needs
  from the repository's git directory (`objects/`, the job branch's ref and
  reflog directory, the worktree's own admin directory) — never `hooks/` or
  `config`. It has no network unless `ROBOTHOR_CODING_ALLOWED_DOMAINS` names
  domains (code mode only). The process table shows only the sandbox's own
  processes, so the engine's environment is out of reach.
- **Read/Edit/Write/Grep/Glob** are not sandboxed (they run in the Claude Code
  process), so permission rules fence them: Edit and Write are allowed only as
  `Edit(//<worktree>/**)`/`Write(//<worktree>/**)`, and Read/Edit/Write are
  denied on every path above. Claude Code applies the Read deny to Grep and
  Glob too: aimed at a denied path they are refused, and over its parent
  they leave the denied entries out.
- **review/readonly** jobs run under the same sandbox with nothing writable and
  no network, with the sandbox's auto-allow of Bash turned off so the git
  allowlist stays the gate, and may not carry a `verify_command` (it would run
  engine-side, outside the sandbox).
- **Not covered.** `/tmp` stays writable inside the sandbox (its default);
  the acceptance command of a code job runs engine-side without the sandbox
  but with no credential in its environment, and can do nothing the sandboxed
  session could not already arrange through the worktree; with a stored token,
  `CLAUDE_CODE_OAUTH_TOKEN` is in the job's environment (the shell has no
  network to send it anywhere unless domains are allowed).

The sandbox needs `bwrap` able to create unprivileged user namespaces (on
Ubuntu 24.04+ an AppArmor profile for `/usr/bin/bwrap` allowing `userns`) and
`socat`; `genus doctor` fails `claude_code.ready` without them, since every job
would fail.

It also needs to mount a fresh `/proc` for its pid namespace, which the kernel
refuses while `/proc` carries overmounts — and the engine unit's
`ProtectKernelTunables=yes` and `ProtectKernelLogs=yes` create exactly those.
`failIfUnavailable` does not catch this (Claude Code starts; every Bash call
errors), so a job silently runs with no shell. The shipped
`robothor-engine.service.d/zz-claude-code.conf` sets both to `no` (it sorts
after `hardening.conf`, so it wins). The cost is small: the engine is
non-root, holds no capabilities and runs with `NoNewPrivileges=yes`, so it
could not write `/proc/sys` or read the kernel log anyway; `ProtectProc=`,
`ProtectKernelModules=`, `ProtectControlGroups=` and the rest stay on.
`claude_code.ready` probes the `/proc` mount and reads both properties off
the engine unit, and names this drop-in when either is still on.

**Getting it.** The tools are opt-in: name them in `tools_allowed`, or — for an
agent that keeps the default set, like the `main` template — in `tools_opt_in`.
They are refused in benchmark runs.

**Credential.** If the engine's user is already logged in to Claude Code on the
host, there is nothing to set up: with `ROBOTHOR_CLAUDE_CODE_AUTH=auto` (the
default) jobs use that login when no token is stored. Claude Code refreshes the
login under `~/.claude` and `~/.claude.json`, so the engine unit needs both
writable: `infra/systemd/robothor-engine.service.d/zz-claude-code.conf`
(installed by `scripts/install-units.sh`) adds exactly those two
`ReadWritePaths=`, and `claude_code.ready` fails when the host login is in use
and either is read-only. On a host where that user is not logged in, store a
subscription token instead:

```bash
genus claude-code login    # claude setup-token → vault, then a one-turn proof
genus claude-code status   # CLI version, which credential resolves, one-turn ping
```

A stored token always wins over the host login; `ROBOTHOR_CLAUDE_CODE_AUTH=token`
requires it. Either way the runner's `--setting-sources ""` and
`--strict-mcp-config` keep the user's personal settings, plugins, hooks and MCP
servers out of every job.

`genus doctor` reports `claude_code.ready` (skipped on an instance with neither
the CLI nor a token). The `claude-code` skill is the orchestrator's procedure:
spec, acceptance command, wait, specific follow-ups, and a report that cites the
job id, commit sha and verify result rather than claiming the work is done.

A repository outside the workspace needs its `.git` writable by the engine
(`git worktree add` writes there): add it to a `ReadWritePaths=` drop-in, and
name its parent in `ROBOTHOR_CODING_REPO_ROOTS`. Worktrees stay under
`<workspace>/.genus/worktrees` by default: the workspace is writable under the
engine unit, `.genus/` is gitignored, and the other writable home
(`~/.config/robothor`) is on the sandbox's `denyRead` list.

### Google Workspace (`gws_*`)

Fifteen tools, all shelling out to the `gws` CLI with the instance's Workspace
credentials. Every one of them is refused on a benchmark run — reads included:
a graded agent that can read the operator's mail can put the operator's mail in
its answer.

| Tool | Returns |
|---|---|
| `gws_gmail_search` | One entry per matching message: `id`, `thread_id`, `date`, `from`, `to`, `subject`, `snippet`, `labels`. Already readable — you usually do not need `gws_gmail_get` after it. Drops results rather than letting them be cut (`truncated: true` says so). |
| `gws_gmail_get` | Headers (`from`/`to`/`cc`/`date`/`subject`/`message_id`), `labels`, `snippet`, and a **decoded** `body_text` — plain text, never base64. Attachments listed by `filename`, `mime_type`, `size_bytes` and `attachment_id`, never inlined. `body_truncated` + `body_chars` when it had to cut. A `thread_id` returns every message in the thread, oldest first. |
| `gws_gmail_get_attachment` | Downloads one attachment (`message_id` + `attachment_id` from `gws_gmail_get`) and returns `path`, `filename`, `mime_type`, `size_bytes`, `format` and, for a PDF, Word, Excel, PowerPoint or text file, its `text` (up to 50,000 characters; `truncated` says if it was cut). An image returns its path to pass to `view_image`. See [Email attachments](#email-attachments). |
| `gws_gmail_reply` | The sent message id and thread id. Threads correctly, replies to all original recipients, refuses a second reply on the same thread. **Use this, not `gws_gmail_send`, for anything that answers an existing thread.** |
| `gws_gmail_send` | The sent message id and thread id. New conversations only. |
| `gws_gmail_modify` | The message id and its labels after the change. Mark read/unread, archive, add or remove labels. |
| `gws_calendar_list` | The events in a range: id, start, end, summary, location, attendees — plus `calendar`, saying whose calendar was read. Reads the **operator's** by default. |
| `gws_calendar_create` | The created event, plus `calendar` (`operator`/`own`/`other`), `invitations_requested` and `htmlLink` — **or `{"status": "deduped"}` with nothing created**, when a matching event already exists within ±14 days. Writes to the **operator's** calendar by default, adds a Google Meet link, and emails the attendees. See [Whose calendar](#whose-calendar). |
| `gws_calendar_update` | The event after the change: `start`, `end`, `summary`, `attendees` (each with its `responseStatus`), `added`/`removed`/`already_present`, `changed`, `recurrence`, `calendar`, `send_updates`, `invitations_requested`, `attendees_notified` (only under `all`) and `htmlLink`. `status` is `updated`, `unchanged` (nothing written) or `partial` (could not verify — do not repeat the write). Moving only `start` keeps the meeting's length. |
| `gws_calendar_add_attendees` | The same as `gws_calendar_update` with `add_attendees`: a direct write, kept so existing manifests keep working. `status: already_present` when everyone was already invited; a guest who **declined** is reported as declined. |
| `gws_calendar_respond` | Sets the calendar owner's RSVP (`accepted`, `declined`, `tentative`, optional `comment`) and nothing else; returns `response`, `status`, `calendar` and `htmlLink`. Refuses when the calendar is the organiser or is not on the guest list. Works on a guest's copy with a hidden guest list (`attendeesOmitted`) by patching only its own entry. |
| `gws_calendar_delete` | Confirmation plus `calendar` and `cancellations_sent`. Deletes permanently from the **operator's** calendar by default and emails the attendees a cancellation. |
| `gws_chat_send` | The created message's resource name. |
| `gws_chat_list_spaces` | Each space's resource name and display name. |
| `gws_chat_list_messages` | Each message's sender, time and text, newest last. |

#### Email attachments

`gws_gmail_get_attachment` works on either mailbox provider. On Gmail the
`attachment_id` is the MIME part id (`"1"`, `"0.2"`): Gmail re-issues its own
`attachmentId` on every read, so that one cannot be matched later; the raw
`attachmentId` is accepted too. On Microsoft 365 it is the Graph attachment
id. Only real files download: an Outlook attached message (`itemAttachment`)
or cloud link (`referenceAttachment`) is refused with a sentence saying which
it is.

The file is kept exactly like a Telegram attachment, through the same code
(`robothor/engine/attachments.py`): at
`<workspace>/inbox/email/<provider>/<YYYY-MM-DD>/<id>-<name>`, owner-only,
deduplicated per message and attachment, pruned with the rest of the inbox
after `inbox_retention_days`. The 20 MB ceiling is checked against the size
the provider reports before anything is downloaded, and against the bytes
after. A file named like a credentials file (`.env`, `id_rsa`, ...) is saved
under `secret/` and its contents are never returned — `read_file` and
`send_file` refuse it too. Text comes from the same extractor `read_file` uses
(see [`read_file`](#read_file-documents-not-just-text)).

The tool writes only that local file and changes nothing in the mailbox, so it
is classified read-only (plan mode may use it). Like every `gws_*` tool it is
refused on a benchmark run.

#### Errors

A failed `gws` call returns `{"error", "hint"}`. `error` is the CLI's own
diagnostics when it produced any — stderr, else stdout; `hint` classifies the
failure as `not_found`, `auth`, `invalid_params`, `rate_limited`, `timeout` or
`not_installed`. When nothing matches, `hint` is a sentence rather than a class
token, and it says what to check. Either way it is never a bare exit code: the
CLI writes nothing to stderr for several failure classes, and `gws exited with
code 1` is not something an agent can act on.

`not_found` usually means the id is not real. A placeholder id copied out of a
prompt (`thread_def456`) is the common case.

#### What does not exist

There is **no Drive, Docs, Sheets, Google Tasks or Contacts tool** on this
platform, and no plan to fake one. `tool_search` says so outright rather than
returning the least-bad match. The only route is `exec` with a Workspace CLI,
if the agent's manifest grants `exec` and its `exec_allowlist` admits the
command.

`send_email` is not a tool either — it is the `send-email` **skill**, invoked
with `invoke_skill(name="send-email")`.

#### The provider seam

The mail and calendar tools reach the mailbox through a **workspace provider**,
chosen by the `workspace_provider` setting (`ROBOTHOR_WORKSPACE_PROVIDER`).
**Google is the default**, and the Google provider runs exactly the `gws` CLI
calls the tools always ran. Microsoft 365 (`microsoft365`) is in development:
the mail and calendar tools run against the assistant's Exchange Online
mailbox and the operator's Exchange calendar, never the Google account. The
chat tools are Google Chat only, so on a Microsoft 365 workspace they refuse up
front with `hint: "unsupported"` and run no `gws` command. The engine's
post-write read-back (a sent message, a created event) uses the same provider
as the write.

Only the transport moves behind the provider. Every guard stays in the tool
handler and runs before any provider call: do-not-contact, `no_auto`
scheduling, event dedup, the duplicate-reply check, reply-all assembly, the
CRM write-through and the benchmark refusal. Characterization goldens
(`robothor/engine/tests/golden/gws/`) pin the Google path byte for byte.

| Piece | Where |
|---|---|
| Shapes (`MailMessage`, `SendResult`, `NormalizedEvent`, `CalendarRef`, `MailQuery`) | `robothor/workspace/types.py` |
| `MailProvider`, `CalendarProvider`, `Workspace` | `robothor/workspace/protocols.py` |
| Gmail search syntax → structured query (unknown operators kept, never dropped) | `robothor/workspace/query.py` |
| Google adapter and Gmail parsing | `robothor/workspace/google/` |
| Provider selection | `robothor.workspace.get_workspace()` |

The handlers run in a worker thread, as they always have. They call a provider
through `robothor.workspace.bridge.blocking()`, which uses the Google adapter's
synchronous side directly and sends an async-only provider's calls to the
engine's event loop. See [Microsoft 365 workspace](workspace/microsoft365.md).

The post-condition read-back after `gws_gmail_send`, `gws_gmail_reply` and
`gws_calendar_create` keeps the gws CLI argv on Google and reads Microsoft
365 writes back through Graph by immutable id, on the calendar the create
reported. See [Tool post-conditions](runbooks/TOOL_POSTCONDITIONS.md).

**Descriptions are provider-neutral.** The tool descriptions say "message ID",
"thread ID" and "online meeting link (Google Meet or Microsoft Teams, per the
workspace)" rather than promising Gmail or Google Meet; names and parameters
are unchanged. The engine-context line that tells the model it is a separate
principal says "your own Google account" on Google (verbatim, as before) and
"your own Microsoft 365 account" on Microsoft 365.

### GitHub pull-request review

Six tools on the calling tenant's `GITHUB_TOKEN` (vault first; a child tenant does not read the root's row). The three reads are
offered to every agent. The three writes are **opt-in**: an agent is offered
them only when its manifest lists them in `tools_allowed`. Every write is
refused on a benchmark run.

| Tool | Returns |
|---|---|
| `github_pr_diff` | The pull request's unified diff. Cut at 150,000 characters with `truncated: true` and `total_chars`; past that, read `github_pr_files`. |
| `github_pr_files` | One entry per changed file: `filename`, `status`, `additions`, `deletions`, `patch` (null for a binary or oversized file). Patches share a 150,000-character budget; a file past it has `patch_omitted: true`. |
| `github_compare` | `base...head`: `status` (`ahead`, `behind`, `diverged`, `identical`, or `missing` when the base commit is gone, reported only after the repo and head are confirmed reachable; otherwise an error names the repo/auth problem), `commits`, `files`, `full_review_required`, and `files_truncated` / `commits_truncated` (the list hit GitHub's cap). |
| `github_create_review` *(opt-in)* | Posts a review and returns `review_id`, `url`, `verdict`, `verdict_overridden`, `event`, `inline_count`, `comment_ids`, `comments` (`id`, `path`, `line` of each inline comment), `posted_as_comment`, `anchors_folded` and `already_posted`. Idempotent: if this token already has an automated review (footer marker) at the same `commit_id` it posts nothing and returns that review with `already_posted: true`; the same lookup runs after a timeout or 5xx on the POST. Aborts with "head moved" if the head changes while files are read. The body is capped at 60,000 characters (non-blocking findings cut first, then out-of-diff, then summary; "…N more finding(s) omitted") and each inline comment at 8,000. Comments fold into the body only on an anchor-related 422; other 422s are returned as errors. |
| `github_reply_review_comment` *(opt-in)* | Replies inside an existing review thread and returns the new comment's id and url. |
| `github_resolve_threads` *(opt-in)* | Resolves only the threads opened by the `review_ids` you pass, and returns `resolved`, `thread_ids` and `already_resolved`. |

**Choosing incremental or full.** Before a re-review, call `github_compare`
with the last reviewed SHA as `base` and the current head as `head`. When
`full_review_required` is true, review the whole pull request. That happens on
`diverged` or `behind` (a rebase or force-push rewrote history) and on
`missing` (the old commit is gone). `identical` means there is nothing new.
`robothor.pr_review.posting.decide_review` applies the same rule in code.

**What `github_create_review` does with your findings.**

* An `APPROVE` beside any `blocker` or `major` finding is never posted: the
  tool posts `REQUEST_CHANGES` and returns `verdict_overridden: true`, for
  every caller (`robothor.pr_review.policy.guard_posted_verdict`).
* Only `blocker` and `major` findings become inline comments. `minor`, `nit`
  and any unknown severity go in the body under *Non-blocking*.
* GitHub rejects the whole review if one inline comment points outside the
  diff. So a finding whose `path`/`line`/`side` the diff cannot carry moves to
  the body under *Other findings*, and nothing is dropped. Use `side: LEFT` for
  removed lines. A `start_line` range stays inline only inside one hunk.
* `prior_issues` (on a re-review) appear under *Previous findings* with their
  status.
* GitHub will not let the token's own user APPROVE or REQUEST_CHANGES on a
  pull request that user opened. The tool posts a COMMENT whose first line is
  `APPROVED` or `CHANGES REQUESTED` instead, and returns
  `posted_as_comment: true`. It decides this up front when it can read the
  token's login. When GitHub answers 422, it retries the same way.
* Any other 422 with inline comments is treated as a bad anchor. The tool
  retries **once** with every finding in the body (`anchors_folded: true`).
* The tool refuses when the pull request's head is no longer `commit_id`,
  because the anchors were checked against a diff that has since changed.
  Re-review the new head.

**Resolving threads.** Pass the `review_id`s that `github_create_review`
returned. A thread belongs to the review its first comment was posted in. So a
thread someone opened by hand from the same account is never resolved, even
though it has the same author.

### GitHub code search and file read

Two read-only tools on the calling tenant's `GITHUB_TOKEN` (vault first) for
inspecting remote GitHub repositories without cloning them locally. Both are in
`READONLY_TOOLS` and `GITHUB_API_TOOLS`.

| Tool | Purpose |
|---|---|
| `github_search_code` | Searches remote repository code via `GET /search/code` with text-match snippets (`per_page` 1–20, default 10). Supports optional `repo`, `path`, and `language` filters. Omits credential/secret paths and unfiltered upstream counts from results, and caps the complete serialized result payload at 16 KB. |
| `github_read_file` | Reads a UTF-8 text file or lists a directory via `GET /repos/{owner}/{repo}/contents/{path}` at an optional `ref` (redirects refused fail-closed). Refuses credential/secret paths before and after calling GitHub, rejects files over 512 KB or binary content, and bounds reads to 250 lines and 32 KB per call (directories capped at 100 entries with secret paths filtered out). |

**Safety guards.**

* `ROBOTHOR_GITHUB_ALLOWED_REPOS` (comma-separated `owner/repo` list, matched
  case-insensitively): when set, both tools fail closed on any repository
  outside the list without making an outbound request. On `github_search_code`
  with `repo` omitted, up to 10 allowed repositories are auto-scoped into the
  query and returned items are post-filtered against the allowlist (over 10
  requires an explicit `repo`). `github_read_file` refuses HTTP redirects so a
  renamed or transferred repository cannot escape the allowlist.
* `ROBOTHOR_GITHUB_CODE_INTERACTIVE_ONLY`: when enabled, both tools require a
  person-driven interactive run (`webchat`, `telegram`, `slack`, `channel`,
  `ide`, or `manual` where a live person drives the run) and refuse autonomous
  triggers (`cron`, `hook`, `event`, `workflow`, `sub_agent`, `federation`,
  `channel_event`, `webhook`), unattended `repair-resume:` continuations, and
  unknown/empty triggers before calling GitHub.
* Both tools are classified in `EXTERNAL_DATA_TOOLS` (wrapped as untrusted
  content in session transcripts) and withheld/refused on benchmark runs.

**Choosing.** Use `search_files` and `read_file` for files inside the local
workspace. Use `github_search_code` and `github_read_file` when inspecting a
remote GitHub repository that is not checked out locally, and `github_pr_diff`
/ `github_pr_files` when reviewing a pull request's changes.

### pr-reviewer suite (`pr_review_*`)

Five opt-in tools that run the pull-request reviewer without a model
(docs/PR_REVIEWER.md). They are refused on a benchmark run.

| Tool | Purpose |
|---|---|
| `pr_review_intake` | Poll the configured repositories (`ROBOTHOR_PR_REVIEW_REPOS`), pull requests requesting `ROBOTHOR_PR_REVIEW_BOT_LOGIN`'s review (in any repository the token can read; one it cannot read is listed under `unreadable`), and the Chat spaces (`ROBOTHOR_PR_REVIEW_CHAT_SPACE`, comma-separated, plus every space the account is in with `ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES`); claim new links with a reaction; file one `pr-review` CRM task per pull-request head. No model; one run per tenant at a time (a concurrent run returns `skipped: locked`). `count_only: true` only reports the queue (the `pr-review-run` workflow). Returns counts including `open_tasks` and `queued_tasks`. Run by the `pr-review-intake` workflow. |
| `pr_review_prepare` | Fetch the head into a local clone, build the review prompt (repository rules read from the base branch) and start the read-only Claude Code review job itself; returns its `job_id`, bound to the pull request. `skip: true` means nothing to review; `already_started: true` returns the job a previous call started; `resumed: true` returns a finished job whose post failed, to finalize again without a new review. |
| `pr_review_finalize` | For the `job_id` prepare bound, and no other: read the job's structured output from the job itself, validate and redact it, recompute the verdict, post through the `github_create_review` handler (once — a repeat call returns the posted review), reply on our previous threads, resolve our own threads on approval, announce in the Chat thread and record the state. Returns `review_url`. `dismiss: true` closes an ambiguous re-review request that was not one. |
| `pr_review_work` | The review worker: take the open `pr-review` tasks oldest first, up to `ROBOTHOR_PR_REVIEW_WORKERS` (3) at once, and run each through `pr_review_prepare`, the job and `pr_review_finalize`, then resolve it with `<VERDICT>: <review_url>` or `<status>: <error>`. Jobs start as `ROBOTHOR_PR_REVIEW_AGENT`, whose manifest names `GITHUB_TOKEN`. Re-reads the queue every 30 s, takes nothing new after 45 min, returns per-task `outcomes`, sends finalize's digest lines to Telegram and rewrites the status file. Run by the `pr-review-run` workflow. |
| `pr_review_status` | Read-only report, no model: `now` (in flight, the queue in order, free slots), the `window` (`since_hours`, 24 by default: reviews by verdict, request-to-answer latency median and p90, failures, retries, "No changes?" and "Want a re-review?" replies, and `reviews`: each posted review newest first with its pull request, title, verdict and link, up to 50, `reviews_not_listed` counting the rest), `problems` (stuck reviews, failures out of retries, dropped requests, the oldest queued request) and `alerts`, one line each, empty when all is well. `coverage.chat` lists the watched Chat spaces (listed or discovered, each with its last message time); a stale all-spaces discovery adds an alert. `coverage.repos` lists the listed and excluded repositories and each watched organisation (when its watch started, its last search, the repositories it found and how many pull requests are baselined there); an organisation not searched for 30 minutes adds an alert. `pr=` adds one pull request's state and history. With paired reviewers configured, `paired` compares this reviewer with each peer on every head it reviewed in the window (up to 10): the peer's verdict at that commit, agreement, and findings only ours, only the peer's, or both, plus a per-peer summary; an approve-versus-request-changes split or a silent peer adds an alert. |

**Choosing.** A pr-reviewer agent never calls `github_create_review` itself:
`pr_review_finalize` is the only path that applies the policy (any blocker or
major means `REQUEST_CHANGES`, or `COMMENT` with
`ROBOTHOR_PR_REVIEW_BLOCKING_EVENT=COMMENT`; `APPROVE` only when the model
approved and nothing blocking remains; the optional ticket rule). Use the
`github_*` review tools directly only for a one-off review outside the suite.
For "how are reviews going?" or "where is #123?", call `pr_review_status`; to
queue or re-queue one pull request, `pr_review_intake(pr=...)`.

### n8n automations (`n8n_*`)

Two read-only tools over the snapshot the n8n monitor keeps
([n8n monitoring](integrations/n8n.md)). They answer from the database, so they
cost no n8n call, still answer while n8n is down, and match the dashboard.
With the monitor off they return `status: not_configured` and nothing else.

| Tool | Purpose |
|---|---|
| `n8n_list_workflows` | The n8n workflows with `failures_24h`, `failures_7d`, `last_failure_at`, `last_error`, a link to each and `last_failure_url` (the newest failed execution, empty when there is none), as of the last poll, plus the section `status` (`ok`, `warn`, `unknown`) and `last_ok_at`. `active_only` (default true) hides switched-off workflows; `query` matches a name or tag, case-insensitive. |
| `n8n_recent_failures` | Failed executions in the last `hours` (default 24, max 720), newest first, up to 100: workflow id and name, `error_message`, `mode`, start and stop times and a link to the execution in n8n. `workflow_id` narrows it to one workflow. |

**Choosing.** These are about the operator's **n8n** automations, not Genus
workflows (`docs/workflows/*.yaml`) or agent runs. When a `workflow_failure`
notification carries `source: n8n`, answer from `n8n_recent_failures` and give
the operator the execution link: neither tool reruns, edits or calls an n8n
workflow, so fixing and rerunning one happens in n8n.

### Datadog (read-only)

Six tools over the instance's Datadog account
([Reading Datadog from Genus](OBSERVABILITY.md#reading-datadog-from-genus)).
They are an opt-in family (`DATADOG_TOOLS`): log lines and span resources carry
what customers and staff typed, so an agent is offered them only when its manifest names them
in `tools_opt_in` or `tools_allowed`, or when an owner or admin is driving the
run (the capability tier). For the same reason their results reach the model
inside the `<untrusted_content>` boundary (`EXTERNAL_DATA_TOOLS`), like
`web_fetch`.

| Tool | Purpose |
|---|---|
| `datadog_logs_search` | Log lines: `query` (Datadog log search syntax, empty for everything), `start` and `end` (ISO-8601 or relative such as `now-15m`; default `now-1h` to `now`), `limit` (rows per page, default 50), `cursor` (the previous page's `next_cursor`, with the same query and the `window` that page returned), `newest_first` (default true). Each row has `id`, `timestamp`, `service`, `status`, `host`, `message`, the `env` and `version` tags, `trace_id` and `span_id` when the line belongs to a trace (kept even when fitting drops `attributes`, so a line can be followed to its trace), and `attributes`. |
| `datadog_logs_aggregate` | Counts: the same `query`, `start` and `end`, plus `group_by` (facets such as `service`, `status`, `@http.status_code`; empty for one total) and `limit` (groups per facet, largest first, default 25). Returns `buckets` of `{by, count}`. |
| `datadog_spans_search` | APM spans: `query` (span search syntax, such as `service:shop-api status:error` or `@duration:>1s`), `start`, `end`, `limit`, `cursor` and `newest_first`, as for log search. Each row has `time`, `service`, `resource`, `operation`, `duration_ms`, `status`, `error` (true when the status is error), `trace_id`, `span_id` and `env`. |
| `datadog_trace_get` | One trace: `trace_id` (hex or decimal digits, from a log line or a span), `start` and `end` (default `now-1d` to `now`). Returns `spans` ordered by start time, each with `parent_id`, so the call tree can be read; `found` is false when no span of the trace is in your organization's scope. |
| `datadog_monitors_list` | Monitors: `query` (monitor search syntax, such as `type:metric`, `tag:"team:checkout"`, `status:alert` or words in the name), `only_firing` (true adds `(status:alert OR status:warn OR status:"no data") AND muted:false`, the Logs page's and the watch's idea of firing), `limit` (per page, default 50) and `page` (from 0; the result's `next_page`). Each monitor has `id`, `name`, `status` (`Alert`, `Warn`, `No Data`, `OK`), `type`, `tags` and `last_triggered`. |
| `datadog_metrics_query` | One metric from parts, never query text: `metric`, `aggregator` (`avg`, `sum`, `min`, `max`; default `avg`), `tags` (filters ANDed in, such as `env:prod`), `group_by` (tag keys such as `host`), `start` and `end` (ISO-8601, `now` or `now-<n>` with `s`, `m`, `h`, `d` or `w`; default the last hour) and `as_count`. Returns each series with its group `tags` and `points` as `[epoch_ms, value]`. |

**Scope.** Every query is sent as `(<this tenant's scope>) AND (<query>)`, and
the scope comes from the tenant the call runs in, never from an argument. Each
kind of data has its own part of the scope: logs, spans (and so traces),
monitors, and the tags every metric query carries first in its filter. A
tenant with no scope entry, or one whose entry grants no access to that kind of
data, is refused ("Datadog is not configured for this organization") and
nothing is sent; so is a query that could break out of the wrapping, such as
one with unbalanced parentheses, a trace id that is not plain digits, or a
metric name, tag or key with a space, comma, brace or quote. A trace outside
the scope matches no span, so it reads as not found, never as an error that
says it exists. Every tool takes the
`tenant` argument (see [Child tenants](#child-tenants-org_overview-the-tenant-argument-and-dry_run)):
a parent's top-level run naming a child reads with the child's scope. Each
result names the tenant it read in `scope`, never the filter itself.

**The window.** A relative `start` or `end` is resolved to an absolute
ISO-8601 time once, when the call is made, and `window` in the result carries
the times that were searched. To read the next page, pass `next_cursor`
together with that `window`, so every page reads the same stretch of logs or
spans. Traces and metrics resolve their window the same way.

**What comes back.** Email addresses and phone numbers in messages, attribute
values, bucket values, span resources, monitor names and tags are masked
(`<email>`, `<phone>`). So is any attribute or tag whose key names a phone
number (`phone`, `mobile`, `tel`, ...) when its value is an integer or a run of
digits, which no phone pattern matches.
Any value under a key, facet or tag name that reads as a credential
(`password`, `api_key`, `token`, by the same name check the tool-call recorder
uses) is replaced with `<redacted>` at any depth, including bucket values
grouped by such a facet and `name:value` monitor and metric tags.
A page too large for the result is fitted: long messages are shortened, then
attributes are dropped, then trailing rows; `truncated` is true, `note` says
how many rows came back, and `next_cursor` continues from the first row left
out. When logs arrived while the page was being fitted, so no cursor could
continue exactly there, `next_cursor` is null and `note` says to narrow the
query or window. Span pages fit the same way (long resources are shortened
first), a trace keeps its earliest spans, monitors drop trailing rows (and
`next_page` is then null, with a `limit` that fits named in `note`), and a
long metric series is down-sampled, keeping its first, last, lowest and
highest points and an even spread, with `points_total` the full count. A
Datadog failure is an `error` with a `kind` (`auth`, `rate_limit`, `network`,
`bad_query`, `unknown`, `not_configured`) and nothing else. Each call leaves
an audit row (`datadog.logs_read`, `datadog.spans_read`, `datadog.trace_read`,
`datadog.monitors_read` or `datadog.metrics_read`) with the query, trace id or
metric name (masked and shortened), the window and the counts; never a log
line, a span or a monitor's text.

**Choosing.** These read the application and infrastructure logs of your
organization's services, wherever Datadog collects them. What a Genus agent
run did (its steps, tools and errors) is in the run tools, `list_agent_runs`
and `get_agent_run`, not in Datadog. Start with `datadog_logs_aggregate` to
see where the errors are ("how many, from which service"), then read lines
with `datadog_logs_search` narrowed to that service and window. Reach for
`datadog_spans_search` for slow or failing requests (`@duration:>1s`,
`status:error`), and `datadog_metrics_query` for a rate or level over time.

**Following one failure.** A log row from `datadog_logs_search` carries the
trace it belongs to as `trace_id`: pass that id to `datadog_trace_get` to see
every span of the request, which service it reached and where it failed.
To answer "is anything alerting right now?", call `datadog_monitors_list` with
`only_firing: true`; a firing monitor's tags name the service to read next.

### Vision: `view_image` and `analyze_image`

Two tools, one rule:

| You want to… | Call | What comes back |
|---|---|---|
| Study **one** picture — read a chart, find the bug in a screenshot, describe a photo | `view_image` | The picture itself, in the agent's own context |
| Ask the **same question of many** pictures — sort, label, filter, search a folder | `analyze_image` | One text answer per image; no picture enters the context |

**Why the split.** `view_image` puts the image in front of the agent's own
model. That is the right thing for one image and the wrong thing for fifty:
every call costs a turn, the image tokens stay in the conversation for the
rest of the run, and an agent that has learned looking is expensive stops
looking. Measured on 2026-09-16: on a task that hands an agent a folder of
photographs to categorise, a competing harness called its out-of-band vision
tool 100 times and scored 0.992 on the task; this engine called `view_image`
four times and scored 0.424, classifying at 0.28 accuracy where five classes
make 0.20 random — it was guessing from filenames.

`analyze_image` is the out-of-band form. Each image goes to a vision model on
its own, concurrently, and only the text answer returns — so the hundredth
call costs the same as the first.

```jsonc
// call
{"paths": ["photos/a.jpg", "photos/b.jpg"],   // 1-200, inside the workspace
 "question": "Which of these categories does this image belong to?",
 "choices": ["chart", "photo", "screenshot"], // optional; 2-20 labels
 "detail": "low",                              // or "high" for small text
 "max_concurrency": 4}                         // 1-16

// result
{"question": "...", "model": "…", "backend": "remote", "analyzed": 2, "failed": 0,
 "results": [{"path": "…/a.jpg", "choice": "chart",
              "reason": "a horizontal bar chart titled 'Net bilateral aid flow'",
              "model": "…", "ms": 812, "tokens": 612, "cost_usd": 0.000123},
             {"path": "…/b.jpg", "error": "the vision model timed out after 90s on this image",
              "ms": 90004}],
 "summary": "2 of 2 images answered by … in 3.1s (4 at a time). A filename is a claim; …",
 "tokens": 1224, "cost_usd": 0.000246}
```

Answers arrive in the order the paths were given. A row carries exactly one of
`choice`, `answer` or `error` — one image that fails does not cost you the
batch.

**`choices` makes the contract "a label from this set".** Pass 2–20 labels and
each row comes back as a validated `choice`, spelled the way **you** spelled it
rather than the way the model did, so rows group without splitting on a
trailing full stop or a capital letter. A reply that names none of them is
asked once more, quoting what was rejected; if the second reply is off-list too
the row becomes an `error`. Leave `choices` out and the answer is free text
under `answer`, as before.

*The matching rule, exactly.* Both the reply and each label are put through the
same normalisation — **case folded, surrounding punctuation and markdown
stripped, inner whitespace collapsed** — and then compared for **equality**.
Nothing else matches:

| Reply, against `choices: ["photo", "chart"]` | Result |
|---|---|
| `photo`, `Photo`, `photo.`, `**photo**`, `"photo"` | `choice: "photo"` |
| `a photo of a beach` | off-list → re-asked → `error` |
| `照片` | off-list → re-asked → `error` |
| `categ`, against `["cat", "category"]` | off-list — neither, and `cat` never swallows `category` |

There is **no prefix match, no substring match and no edit distance**. Two
labels that would normalise to the same key (`["Chart", "chart."]`) are refused
when you pass them, rather than silently merged, so a `choice` always names
exactly one of the labels you gave.

The tool also reads the shapes models actually write, without loosening that
rule: `ANSWER: chart WHY: bars` on one line, `{"answer": "chart", "why":
"bars"}`, a ```` ``` ```` fence, a `<think>` preamble, `**ANSWER:** chart`, and
`chart (bars)` all yield the label plus its reason. What is extracted still has
to *be* a label — `banana (a chart)` names nothing and is off-list like anything
else.

**Without `choices`, a JSON reply is kept whole** unless it looks like a reply
to that contract — an answer key *and* a reason key. So asking "transcribe the
JSON on this screen" returns the whole object even when it happens to contain a
key called `answer`, `label` or `category`, while `{"answer": "42", "why": "the
big number"}` is still read as an answer and its reason. Without that shape
test a transcription would silently come back as one of its own fields.

The two-key test is a shape test, not a mind-reader: an object that carries
*both* key kinds is read as a reply whatever it was meant to be. A quiz-shaped
payload — `{"question": "2+2?", "answer": "4", "explanation": "basic sum"}` —
therefore folds to `answer: "4"` with `reason: "basic sum"`, and the `question`
field is not in the row. If you are transcribing structured data rather than
asking a question about it, say so in the question and read the row as a
transcription, or ask for a field at a time.

**Every answered row carries a `reason`** — one short sentence (capped at 120
characters) of what the model saw. That is what makes a batch auditable:
`{"answer": "1"}` is a bare token you can talk yourself out of believing, and
`{"choice": "1", "reason": "horizontal bar chart of aid flow from Sweden"}` is
not. A backend that ignores the two-line reply contract still answers; that row
says `reason_missing: true` rather than having one invented for it, and it is
**not** re-asked — a re-ask is for a wrong answer, not a thin one.

**A look outranks a filename.** Every result's `summary` ends by saying so, and
so does behavioural rule 19, which is general rather than about images: *a
name, label or caption is a claim, not an observation; when an observation of
that same item — a tool that read its content — disagrees with the name, the
observation wins unless a second observation says otherwise.* The *same item*
clause is load-bearing: both tools substitute a same-stem file when an
extension misses, and an observation of the wrong file is not evidence about
the right one. When a batch
disagrees with the names, read two or three `reason`s, spot-check one with
`view_image`, and then trust the batch. This is measured advice — on a
100-image sort whose filenames were deliberately misleading, the tool answered
92.9% correctly and the agent threw every answer away in favour of the names,
scoring 0.43 where the answers it already had were worth 0.94.

**Where an answer came from.** Both tools' results carry `provenance:
"image-content"` and a `provenance_note` saying, in words, that *answers come
from the model looking at the image content; the filename was not consulted* —
on a result that HAS an answer. A `view_image` result where nobody looked, a
refused path, and a batch where every row failed carry neither: provenance
describes an answer, and asserting it beside an error saying nothing was seen
is how an agent learns the field means nothing.
Nothing in the older results said this, so a row reading `choice: "natural
scene"` for a file called `3d_render.jpg` looked, to an agent, like something
that might have been derived from the name — and the name won. The same
sentence is in both tool descriptions.

**Refusals.** A path resolving outside the workspace (symlinks followed
first), a credentials file, a missing file, something that is not an image,
and anything over 32 MB are each refused as that image's `error`, without a
model ever being called. A refused row reports the same resolved path an
answered row does, so an agent can line its request up against the results.

**A missed extension is not a miss.** Ask for `scan.png` when the file is
`scan.jpg` and the one image sharing that stem is read instead. Two candidates
is a question for you, not a coin flip for the tool, so it is an error naming
both. A *relative* path that misses says which workspace root it was joined to
and what that produced — fifty rows of `no such file: render.jpg` with no hint
that a root join was tried is a wasted round.

Both vision tools report a substitution the same way, and the two fields never
mean the same thing:

| Field | Meaning |
|---|---|
| `path` | the file that was **actually read** |
| `resolved_from` | the path you **asked for**, present only when they differ |

So `{"path": "…/scan.jpg", "resolved_from": "…/scan.png"}` reads "you asked for
the png, I read the jpg". `view_image` used to set `resolved_from` to the
substitute — making it a copy of `path` that told you nothing — and was
corrected to match `analyze_image`.

**Plan mode.** `analyze_image` counts as read-only — it changes nothing on the
box or anywhere else — so an agent in plan mode may call it. On a remote
backend that is real money spent while planning; `ROBOTHOR_VISION_BATCH_MAX_CHARS`
and the concurrency ceiling bound the call, not the spend. Deny the tool for
an agent where that is not wanted.

**Cost.** Per-image tokens and cost are reported where the backend gives them,
and the call's total `cost_usd` is added to the run's spend like any other
tool cost. `detail: "low"` is the default deliberately: it is what makes the
tool cheap enough to call in a loop. On the local (Ollama) backend `detail` is
ignored and the result says so — the API has no such knob.

**Big batches spill to a file.** Two hundred rows are ~40,000 characters of
short answers and ~432,000 of long ones, which would put back in the context
what the tool exists to keep out of it. Past
`ROBOTHOR_VISION_BATCH_MAX_CHARS` the result keeps its totals, its counts and
its first rows, and the **whole** table goes to
`<workspace>/.robothor/analyze_image/<run>-<n>.json`:

```jsonc
{"question": "…", "model": "…", "analyzed": 198, "failed": 2,
 "sample": [{"path": "…/a.png", "choice": "chart", "reason": "bars and a titled y axis"},
            {"path": "…/q.png", "choice": "photo", "reason": "a beach at sunset"}],
 "results": [ /* the first rows that fit */ ],
 "results_shown": 12, "results_total": 200,
 "results_file": "/…/.robothor/analyze_image/<run>-1.json",
 "tokens": 121600, "cost_usd": 0.0243,
 "note": "200 rows did not fit … work over that file …"}
```

**`sample` is the spot-check, free.** **One row per distinct answer**, up to
five — never two rows carrying the same label, and never simply the first five,
because the first five rows of a folder being sorted are five looks at the same
label. So a two-label sort samples two rows, and one glance tells you whether
the batch decided sensibly without a `read_file` round. It appears only when the
table spills (a small batch already has every row inline) and it competes for
the same characters as everything else: it yields a row at a time rather than
leave you with a preview and no `results` at all, and the `note` mentions it
only when there is one. Padding it out to five with duplicates would buy a
fourth look at one decision by taking away rows you actually read.

Work over that file with `exec` (jq, python) rather than reading it whole —
that keeps the win. It matters for the record as well as the context: the
engine replaces any tool output over 4,000 characters in `agent_run_steps`
with a flat head/tail string, so the per-image `tokens`/`cost_usd` ledger
survives in the JSON file and in the run total, and the inline result is kept
under that cap so the step row is never flattened — including when every note
fires and the workspace path is long. That is the invariant; raising the
setting cannot break it, because the budget is clamped below the cap.

Spilled tables are deleted by the daily retention sweep after
`ROBOTHOR_VISION_BATCH_RETENTION_DAYS` (7), so the directory does not grow
without bound. Copy one somewhere else if you want to keep it.

#### Configuring the backend

| Setting | What it does |
|---|---|
| `ROBOTHOR_VISION_MODEL` | The local VLM, served by Ollama. The default backend. |
| `ROBOTHOR_VISION_REMOTE_MODEL` | A provider model used instead, for a deployment with no local GPU (a container, the cloud, the benchmark sandbox). Must be **declared** `accepts_images=True` in the engine's model registry — a model the registry has never heard of is refused, same as one it declares text-only. |
| `ROBOTHOR_VISION_LOOK_TIMEOUT` | Seconds ONE rung of `view_image`'s ladder gets (default 45). It applies to the local and the remote rung separately, so two of them plus overhead must fit inside the agent's `tool_timeout_seconds` (120 by default) — otherwise a local model that is slow rather than absent burns the whole tool budget and the remote rung is never reached. Raise it only alongside the agent's tool timeout. |
| `ROBOTHOR_VISION_BATCH_CONCURRENCY` | Ceiling on images in flight at once (default 4, platform maximum 16). An agent's `max_concurrency` may ask for fewer, never for more. |
| `ROBOTHOR_VISION_BATCH_TIMEOUT` | Seconds one image gets (default 90). |
| `ROBOTHOR_VISION_BATCH_DEADLINE` | Seconds the whole call gets (default 600). |
| `ROBOTHOR_VISION_BATCH_MAX_CHARS` | How much of the result comes back inline before the table spills to a file (default 3500). Clamped to 3800 — the step writer flattens a tool result over 4,000 characters, so a larger value would destroy the per-image record it exists to keep. 0 or less means the default; the bound cannot be turned off. |
| `ROBOTHOR_VISION_BATCH_RETENTION_DAYS` | How long a spilled table is kept before the daily retention sweep deletes it (default 7). 0 disables the prune. |

A remote model the registry does not **declare** able to accept images is
**not** dialled — whether it declares the model text-only or has no entry for
it at all. The batch falls back to the local model (the result's `note` says
it did, and which model answered), or refuses and names the model and the
registry field to set. Handing images to a model that cannot take them is the
failure `view_image` was fixed for: a provider 404 one layer down and an agent
that believes it looked. It is worth being strict here rather than optimistic,
because one misconfigured setting is 200 of those 404s in a single call.

**Both tools use the same rungs**, in the order each one should. `view_image`
tries the agent's own model first (it is the only rung that puts the picture in
front of the agent itself), then the local VLM, then the declared remote model;
`analyze_image` prefers the declared remote model, because it is about to make
up to 200 calls and a single local VLM serialises them. Either way a rung that
failed is **named**: a `view_image` result that could not be answered says what
each rung said, so "the local model is down" and "you configured no remote
model" do not both read as "this instance has no vision".

| `view_image` field | Meaning |
|---|---|
| `seen_by` | `primary` — you looked; `vision-model` — something looked for you; `nobody` — nothing did, and you must not describe the file |
| `backend` | on `vision-model`, `local` or `remote` |
| `model` | the model that **answered** — your own on `primary`, the vision model otherwise |
| `primary_model` | your own model, whether or not it could see |
| `tokens`, `cost_usd` | present on the remote rung only; the run's spend includes them |
| `provenance`, `provenance_note` | present wherever there is an ANSWER to attribute — so not on a `nobody` result, and not on a refusal |

A remote fallback is real money spent on a single `view_image` call. Leave
`ROBOTHOR_VISION_REMOTE_MODEL` unset on a box with a working local VLM and the
rung is simply never reached.

A path the OS cannot spell — a NUL byte, say — is refused like any other bad
path rather than raised out of the tool, and in a batch it fails as that row.

**A rung that failed says which kind of failure it was.** "No local vision
model is configured (ROBOTHOR_VISION_MODEL)" and "the local vision model
(`<m>`) is unavailable (ConnectionError: connection refused)" are different
sentences because they need different fixes, and each carries the backend's
own message — **redacted** through the platform's credential redactor and then
capped. So does every `analyze_image` row that failed: the batch is the worse
half, because a 401 fails every image, and a failed row is copied into the
result, the journal **and** the spilled table on disk that the tool tells you
to open. A provider's 401 carries the request headers and the api_key. Every
tool result is redacted before it is stored or shown to the agent (see
[Credentials](#credentials-vault_get-vault_set-vault_test-vault_list-vault_delete)),
but that pass sees the text after the cap, so this message is redacted here
first, before it reaches the journal and the spilled table as well. Redacting
after the cap would be worse than useless: a cut can slice a token in half and
leave a prefix the redactor no longer recognises. Model names
are quoted back, because an operator needs them and they are not secrets.

**Both vision tools refuse the same files.** A path that resolves outside the
workspace (symlinks followed first) and anything the platform's secret-path
rule calls a credentials file are refused by `view_image` exactly as
`analyze_image` refuses them, in the same words, from the same helper — asked
before any rung reads or decodes the bytes, and asked again about a substituted
same-stem file. Every candidate is **resolved** before it is judged, so a
symlink whose literal path sits inside the workspace cannot carry a file from
outside it. This matters more than it used to: on a text-only primary
those bytes now leave the box for a provider, where they previously stopped at
the on-box Ollama. A relative path is joined to the workspace, not to whatever
the process has as its working directory.

### PDFs: `analyze_pdf`

Reads a PDF in the workspace and optionally answers a `query` about it. Use it
for a document; use `view_image` or `analyze_image` for image files. No model is
named in the platform, so a document reaches only models the instance configures:

| The PDF has… | What happens |
|---|---|
| Text, no `query` | The text comes back. No model is called. |
| Text and a `query` | The fleet's model chain is asked in order (`model.primary`, `model.fallbacks`, `ROBOTHOR_LAST_RESORT_MODEL`); the first answer is `ai_analysis`. With no model configured, or when all fail, the text still comes back, with the reason in `ai_analysis_error`. |
| Only images (a scan) | Up to three pages go to the vision model `analyze_image` uses (`ROBOTHOR_VISION_REMOTE_MODEL`, else `ROBOTHOR_VISION_MODEL`), one call per page, each answer under its page number. When neither can answer, the result is an `error` that names the setting to fix. |

The model work in one call is limited to 90 seconds. `model`, `tokens` and
`cost_usd` are reported for scanned pages as they are for `analyze_image`.

### Several calls in one turn

A model turn may carry more than one tool call, and the engine runs the
independent ones at the same time.

The rule is narrow on purpose:

* a call is eligible for concurrency only when the platform has **classified**
  it read-only — core's `READONLY_TOOLS` table, plus whatever an installed MCP
  adapter or plugin declared in its own `read_only` list. Absent means write,
  in every one of those three sources, so a capability nobody classified is
  never treated as safe;
* below that classification sits a hard list: `exec`, `execute_code`,
  `browser`, `ask_user`, and anything spelled `send_*`, `spawn_*` or
  `desktop_*` are never concurrent whatever a table says about them;
* a tool matching the agent's `human_approval_tools` patterns is never
  concurrent either — that gate blocks on a person, and a batch waiting on a
  person is not a batch;
* **the first ineligible call ends grouping for the rest of the turn.** It runs
  alone, and so does everything after it, in the order the model asked. A write
  is never reordered relative to anything, including relative to a read that
  might observe what it wrote.

Admission is untouched: plan mode, `tools_allowed`, the `PRE_TOOL_USE` hook,
the guardrail engine (including human approval) and the RBAC check all run one
call at a time, in the model's order, before anything executes. Results come
back with their own `tool_call_id`s in the model's order, a refused call does
not hold up its siblings, and per-call timeouts and the run watchdog apply
exactly as before.

**A turn is one iteration, whatever it carries.** Three calls in one turn cost
one check-in, not three — which is the point: the accounting has to reward
asking for three things at once.

`ROBOTHOR_PARALLEL_TOOL_CALLS` sets how many run at once (default 4, platform
ceiling 16). **1 restores fully sequential execution**, which is the
before-picture for a differential measurement.

Step rows record `batch_id` and `batch_position`, so the ledger can answer
"which turns fanned out, and did the results come back in the order asked?"
Timestamps cannot: two calls that overlapped look identical to two that queued.

### `execute_code` — calling tools from inside Python

`execute_code` runs a Python snippet that can call the agent's own tools:

```python
from genus_tools import web_fetch, read_file
import genus_tools

for paper_id in ids:                      # one model turn, not fifty
    page = web_fetch(url=f"https://example.org/{paper_id}")
    ...
genus_tools.call("list_people", query="acme")
print(summary)                            # only stdout comes back
```

**Why it exists.** Measured 2026-09-16: on the three WildClawBench Productivity
tasks this engine scored 0.000 on, a competing harness imported its tool
library inside a code sandbox 52, 13 and 7 times. One of those tasks needs 130
papers classified. `web_fetch` is a turn-level tool, so that loop costs 130
turns here and one there — and 130 turns is not a thing a context window holds.

**The module.** Any tool name is importable (`from genus_tools import
gws_gmail_get`), `genus_tools.call(name, **args)` takes a computed name, and
`genus_tools.tools()` lists what this run may reach. A call returns the tool's
own result dictionary, **errors included**, so one bad item does not end a loop
over fifty. `genus_tools.ToolError` is raised only when the call could not be
made at all — the per-snippet limit is spent, the tool may not be reached from
code, or the channel to the engine is gone.

**The contract, exactly.**

| | |
|---|---|
| Reach | Every tool the agent could call from a turn, and nothing else. Each proxied call passes the same admission gates in the same order, then `registry.execute` — so the repeat guard, the benchmark sandbox, the audit row and post-condition verification all apply. |
| Never reachable | `execute_code` (no recursion), `spawn_agent`/`spawn_agents` (a spawn runs a whole child runner inline), `ask_user` (it blocks on a person), and the same tools wrapped in `tool_call`: every name check in the proxy (this denylist, the approval cap, the post-execution guardrails) judges a `tool_call` as the tool it wraps. |
| Requires | `exec` in the agent's `tools_allowed`. An agent that can run commands already has this process capability; what is new is the tool proxy. |
| Transport | A unix socket in a 0700 directory, authenticated by a token in a 0600 file. The wire carries a tool name and arguments — there is no `tool_call_id` field, so there is nothing for a snippet to forge. One call at a time, so two writes cannot race. |
| Environment | The scrubbed child environment at **`enforce`**, always — whatever `ROBOTHOR_EXEC_ENV_MODE` the instance is on. The snippet gets the process essentials, the declared non-secret `ROBOTHOR_*` settings and this agent's own `secrets:` grants: no database password, no provider key, no channel token. Scrubbing removes INHERITANCE, though, not the credentials from the engine — and the snippet's parent IS the engine, whose `/proc/<pid>/environ` a same-uid process may read. So the handler also calls `harden_process()` (`PR_SET_DUMPABLE=0`) before spawning, which makes those entries root-only. That is a **mitigation, not a boundary**: the remedy is the engine's environment ceasing to hold application credentials at all (see the SOPS bootstrap runbook), after which procfs leaks only bootstrap values. `exec` has the same exposure and the same mitigation. |
| Interpreter | Isolated (`-I`: no `PYTHONPATH`, no user site) with an import guard that refuses `robothor`, `crm`, `psycopg2`, `litellm` and `redis`. The guard is defence in depth, not the boundary — the boundary is that the environment holds nothing worth importing the engine for. |
| Lifetime | Its own process group **and a census of its descendants**, killed when the call returns — whether it finished, timed out, or was cancelled. Two kills, because neither alone is enough: the snippet reaps its own children on the way out (where the parent chain is intact, so a `setsid` child or a double-forked daemon is still reachable), and the engine kills the group plus everything its census saw (which is what catches a timeout, a cancellation, or a snippet that skipped its own cleanup). **A snippet can defeat both deliberately**: start a child with `start_new_session=True` (outside the process group) and call `os._exit` (skipping its own reaper) before the census observes it. A favorable sample can catch that child, so survival is not guaranteed on every run; there is still no complete containment. The regression pins an unobserved sampling window with real subprocesses rather than relying on host scheduling; production cadence and cleanup are unchanged. So treat this as a budget for honest work, not a containment boundary for hostile code — which is the same footing `exec` is on, and why `execute_code` requires it. The closure is a cgroup the engine can kill as a unit, which needs `Delegate=yes` on the engine's unit: an operator change. |
| Iterations | One. A snippet that makes two hundred proxied calls still costs the run a single turn — while each proxied call is still seen by the repeat guard and still earns its own step row. |
| Result fields | `stdout`, `stderr`, `returncode`, `timed_out`, `tool_call_count`, `stdout_truncated`/`stderr_truncated` (+ `stdout_file`, `note` when cut), `error` (timeout), `tool_call_limit_reached`; the HTTP evidence fields `http_calls` (each `{method, url, status, count}`, plus `via`, `returncode`, `refused`, `outcome`, `unobserved` for a spawned CLI), `http_recorder`, `spawn_recorder`, `spawned`, `egress_unobserved`, `unread_responses` / `unread_response_tools` / `unread_response_note`, `lost_responses` / `lost_responses_note` — see [Calling an API from code](#calling-an-api-from-code-genus_tools-not-curl). |

**Bounds.** `ROBOTHOR_EXECUTE_CODE_MAX_CALLS` (default 200) caps proxied calls
per snippet; past it `genus_tools` raises and the result says
`tool_call_limit_reached`. `ROBOTHOR_EXECUTE_CODE_MAX_APPROVALS` (default 1)
caps how many of those may need a person: a proxied call passes the same
approval gate a turn's call does — a snippet can never bypass one — so without
this a loop could queue one prompt per call at the operator, each holding the
engine for `human_approval_timeout`. Past the cap the call is refused with a
sentence telling the agent to make it from a turn instead. `ROBOTHOR_EXECUTE_CODE_TIMEOUT` (default 300, ceiling
900, and the run's own remaining budget clamps it further) caps wall clock.
`ROBOTHOR_EXECUTE_CODE_MAX_OUTPUT` (default 50,000 characters) caps the stdout
that reaches the model; past it the output is cut **with a marker saying how
much was cut** and the whole of it is written under
`<workspace>/.robothor/execute_code/`, whose path comes back as `stdout_file`.
Truncation is pagination, not amputation — the same trade `analyze_image`
makes.

**Not available to a container-sandboxed agent.** An agent declaring
`sandbox: docker` runs with `--network none` and no host environment, so a
snippet there has no route to the tool proxy. The tool refuses and says so
rather than quietly running on the host, which would undo the isolation the
manifest asked for.

### `exec` — what you see of a command's output

A command's output reaches you through a bounded window: **~4,000 characters of
stdout and ~2,000 of stderr**. Past that the result carries four more fields and
a marker:

```json
{
  "stdout": "…the first 4,000 characters…\n\n[truncated: 4000 of 12431 chars shown — the full output is at <workspace>/.robothor/exec/<run>__stdout__<id>.txt; read_file it, or re-run with a narrower command]",
  "stdout_truncated": true,
  "stdout_chars": 12431,
  "stdout_shown_chars": 4000,
  "stdout_path": "<workspace>/.robothor/exec/<run>__stdout__<id>.txt",
  "exit_code": 0
}
```

`stdout_chars` is how much the command produced; `stdout_shown_chars` is how
much of it is above, which is the marker's first number in a field. stderr
carries the same four under `stderr_*`.

**Truncation is pagination, not amputation** — up to a limit, and the limit is
stated rather than discovered. The stream is written to that file before
anything is cut, so `read_file` on `stdout_path` gets what the window could not
hold. A stream that fit carries none of these fields at all, and that absence
does mean nothing was lost.

**Two things can make the file less than the whole**, and the result says so
both times rather than leaving you to find out:

* **The spill has its own ceiling** (`ROBOTHOR_EXEC_SPILL_MAX_BYTES`, 8 MiB by
  default). A command that printed more than that gets a file holding the first
  8 MiB, and the result then carries `"stdout_spill_capped": true` and
  `"stdout_spill_chars"` — how much the file actually holds — while the marker
  changes to *"the first N chars are at `<path>` (the spill is capped)"*. If
  what you need is past that, narrow the command; the file will not have it.
* **A spill that would leave the filesystem with under 64 MiB free is skipped.**
  No file is written, `stdout_path` is absent, and the marker falls back to
  *"re-run with a narrower command, or write the full output to a file and
  read_file it"*. The command itself still succeeds.

So the rule to work from: **`stdout_path` present and `stdout_spill_capped`
absent means the file is the whole stream.** Anything else, read the marker.

**Why it matters more than it looks.** Measured 2026-09-16: one listing call
returned `{"records": [...], "total": 20}`, the cut landed inside record twelve,
and `total` — the one field that would have revealed the cut — was itself in the
discarded tail. The agent reported over twelve of twenty records as though they
were all of them and scored zero on every graded item past the cut, while
scoring full marks on everything inside the window. Nothing about the reasoning
was wrong; the input was smaller than the task.

The spill lives under `<workspace>/.robothor/exec/`, so it is never mistaken for
a deliverable. It is deleted when the run ends. Reading it back is exempt from
the repeat guard and the no-progress detector — paging in the rest of your own
output is progress, not a loop — and that exemption is keyed on the path
resolving to a real spill file, so quoting the path in a comment buys nothing.

`execute_code` has the same contract with a bigger window: see
[its section](#execute_code-calling-tools-from-inside-python) and `stdout_file`.

### `exec` — where a command ran

Every `exec` result carries
`executed_on`: `sandbox` (the run's container), `host` (the engine) or
`host_service` (the owner's host-execution service). When the agent wanted a
container and the engine has none, the command of an owner or admin driving
the run runs on the engine host and the result adds an `execution_note` saying
so; repeat it to the person rather than claiming the command was isolated.
`execute_code` results carry `executed_on` too: an owner's snippet beside a live
container runs on the host, and its note says so. Anyone else gets
`error_type: exec_unavailable`, an `error` naming the missing runtime and their
role, and an `unlock` saying who can run it or what the operator would install.
`execute_code` is refused the same way, and the desktop and browser tools are
blocked by the `sandbox_playground` guardrail. Nothing ran, so do not retry it:
pass the unlock on. Who gets which outcome is in
[Guardrail flips](runbooks/GUARDRAIL_FLIPS.md#sandbox-playground-when-a-container-cannot-be-had).

### Credential files — `credential_path`

`read_file`, `exec` and `execute_code` refuse credential files for every
caller, the owner included, before anything is opened. The result has
`error_type: credential_path` and names the file, never a value. The operator
hands credentials over through the vault (a `secrets:` grant in the manifest,
or `vault_get`), so a refusal means: say what is missing and ask, do not look
for another way to read the file.

The list:

- anywhere on a path: `.ssh/`, `.aws/`, `.kube/`, `.docker/`, `.gnupg/`, `gcloud/`;
- directly under `.config/`: `gh/`, and any directory whose name starts with
  `gcloud`, `gws` or `gog` (the Google Cloud and Google Workspace CLIs);
- by name: `.netrc`, `.npmrc`, `.pypirc`, `.pgpass`, `.git-credentials`,
  `.vault-key`, `.env` and `.env.*`, `credentials*.json`, `token*.json` and
  `tokens*.json` (not `tokenizer.json`), `client_secret*.json`;
- `*.pem` and `*.key` under the home directory.

Documentation files (`*.example`, `*.md` and the like) named like one of these
stay readable, except inside a listed directory. The gate resolves the path
before it decides, so neither a symlink nor a glob reaches a listed file:
`read_file` checks the requested path and its fully resolved real path, so a
link to a listed file or a file under a linked directory is refused. `exec`
refuses a command when any argument, redirection or string inside it names a
listed path (spelled with `~`, `$HOME` or `${HOME}` or not), when a glob or
brace word expands onto one (expansion is bounded and confined to the home
directory and the workspace; a final `**` matches files too), and when a word
is a symlink that resolves onto one — a bare filename included, when it names
an entry in the directory the command runs in. That directory is the
workspace, or where an earlier `cd`/`pushd` (or `-C` on `git`, `make` or `tar`)
to a literal path moves it, behind a group, keyword or wrapper too
(`{ cd ~; …; }`, `if cd ~; then`, `builtin cd ~`); a relative glob or brace
word expands there too. An unquoted `cd`, `pushd` or `popd` anywhere else in a
command (`xargs cd`) or an `eval` makes the directory unknown for the rest of
the command. A single `env -C DIR` (or `-CDIR`, `--chdir DIR`, `--chdir=DIR`)
moves only the command it wraps into `DIR`. `env -S`/`--split-string` in any
spelling is refused, and so is an `env -C` in any other spelling: inside an
option cluster (`-iC`), an abbreviated `--ch`, more than one, or one after
`-u NAME` -- also on an `env` that `xargs` or `find -exec` runs. So is the word `env` followed by `-C`/`--chdir` anywhere else in a
command (`cat env -C dir key`, `grep env -C 3 file`): put the option before the
word (`grep -C 3 env file`). A wrapper spelled with a path (`/usr/bin/env`,
`./sudo`, `/usr/bin/timeout 5`) is also judged as if it were spelled bare, so
the command it wraps is checked; one with a backslash in it is refused. Where `env` runs a command, any option the
guard does not read is refused with the option named: it reads only
`-i`/`--ignore-environment`/`-`, `-v`, `-0`, `--`, `-u NAME`/`-uNAME`/
`--unset NAME`/`--unset=NAME`, `NAME=value` and the plain `-C DIR` forms, so
`env -a NAME cmd`, `env -P DIR cmd` or `env -iu NAME cmd` is refused: run the
command without that option.
After a `cd` to a directory the text does not spell, a printing command's
relative glob that could match a secret's name (`*.key`, `id_*`, `*`) is
refused; one that could not (`*.txt`) runs. The printing gate lets a bare `*.key`-shaped word
that names no file through (`jq -r .key`); after a `cd` it looks the word up
where the `cd` lands, and after a `cd` to a directory the text does not spell
(`cd "$D"`, `cd -`, `popd`) it refuses the word as before. `ls`, `test`/`[`, `stat`, `wc` and `du` are let through, because they
report on a file without reading it — except when a pipeline feeds their output
to a reader (`ls ~/.ssh | xargs cat`), which is refused. An uploader reads its
file operand and sends it over the network, the same leak a printer makes, so
that operand gets the printer's check: `curl -d @X`/`--data-binary @X`,
`curl -T X`/`--upload-file X`, `curl -F k=@X`, `wget --post-file=X`/`--body-file=X`,
and the local source operands of `scp`/`rsync`/`sftp` (a `host:` operand is
remote, not a read). The check judges a command as it is written, with each
line that ends in `\` joined to the next one, and as the shell runs it, where a
`#` starts a comment only at the start of a word. A refusal of any of the three
counts. The check runs before
the sandbox decision, so it applies inside a container too. `execute_code`
refuses a snippet whose source names a listed path, and a snippet that reads
through the `read_file` tool gets the same resolved check. The masked
`read_file` view of the instance env file (`robothor.env`, `connectors.env`)
for the verified owner is unchanged. `.env` and `.env.*` are on the list and
are not masked.

### Calling an API from code: `genus_tools`, not `curl`

Both work. They differ in what survives the call.

| | What the run keeps |
|---|---|
| `genus_tools.call("x", …)` inside `execute_code` | The **whole response**, on this run's step ledger, whatever the snippet printed — plus the audit row, the guardrail pass and the post-condition check a turn's call gets. |
| `urllib` / `requests` / `curl` inside `exec` or a snippet | **Only what you printed.** Everything else is gone the moment the process exits — except that a snippet which *fails* after its writes gets the response bodies back under `lost_responses` (below). |

**The step ledger is not your context.** A proxied call earns a durable row
that the run viewer, the verification pass and an operator can read afterwards
— and it deliberately does **not** put a message in front of you, because the
whole value of the code path is that fifty lookups cost one turn's context
rather than fifty. You cannot read that row back later. So `genus_tools` makes
the response *recoverable by a human*; only printing it makes the response
*available to you*. Print what you need to reason about, every time.

That difference decided a graded task. An agent sent twelve messages in one
loop and printed `result.get("status")`; the service had returned a follow-up
message inline in three of those very responses, carrying a deadline, a penalty
and an account list. The model's entire view of the twelve calls was
`[1/12] To: … → sent`, twelve times, and the report it then wrote scored 1.0
for quality and 0.0 for accuracy.

So: **route API calls through `genus_tools` where the tool exists**, and where
you must use HTTP directly, print the response rather than a status field.
`execute_code` counts what you skipped, on both paths — a result carrying
`unread_responses` is telling you that many calls, proxied *or* made with
`urllib`/`requests` inside the snippet, returned a body your snippet never
showed itself. `unread_response_tools` names them (`POST http://host/path` for
a raw one). The same task was lost a second time by a `urllib` loop that
printed `OK` per send while the proxied count read an honest zero; the sandbox
now records the snippet's own HTTP (method, URL, status and a count — listed
under `http_calls`, most recent last), so a raw POST is held to the same rule.
A rejected write (4xx, 5xx) and a response with nothing substantial in it are
never counted. Coverage is exact for `urllib` (every body); for `requests` it
is the request line always and the body only for an uncompressed
`Content-Length` reply — a gzip or chunked reply is recorded empty, which is
never counted as unread. `httpx` is not seen. `http_recorder: "absent"` in a
result means the recorder did not run, not that you made no requests.

**A `curl` you spawn is held to the same rule.** The task was lost a third
time by `subprocess.run(["curl", "-s", "-X", "POST", url, "-d", body],
capture_output=True)` in a loop: nothing inside the interpreter's HTTP stack
sees a child process. The sandbox now records what your snippet spawns
(`subprocess.Popen` and everything built on it — `run`, `check_output`,
`asyncio.create_subprocess_*` — and `os.system`, looking through `sh -c`,
`env`, `timeout`, `nice`, `nohup`, `sudo`) and reads a `curl`/`wget`/`http`/
`xh` command line for its method and URL, so those calls appear in
`http_calls` with `via: "curl"` (and the exit code as `returncode`; `status`
stays `null` unless the exit code proved a refusal, e.g. `curl -f` exiting
22 → `400`). A curl that exited 0 and handed you a JSON body with a
top-level `"error"`, or an HTML 5xx page, is marked `refused: true` and is
not a change. One whose exit was never seen (a `Popen` you never waited
for) is `outcome: "unknown"`; one whose body never reached you (`-o file`,
a non-zero exit, an empty pipe) is `unobserved: true` — and a GET like that
does **not** count as having read the source. The response body is captured
only through `communicate()` (`run`, `check_output`, `capture_output=True`);
read `p.stdout` by hand and the exit code is known but the body is not. One
request per curl invocation is read (`--next` and a second URL are not).
Other children are summarised as `spawned: {count, programs}` (with
`truncated: true, dropped: N` past 200 spawns); when one of them is a tool
the recorder cannot see through (`ssh`, `scp`, `rsync`, `git`, `nc`,
`openssl`, a child `python3`, `xargs curl`, …) the result adds
`egress_unobserved: [names]` — the honest statement that the run may have
changed something nothing witnessed. `spawn_recorder: "absent"` /
`"unreadable"` mean what they mean for `http_recorder`. **Invisible to this
control**: `os.exec*` (replaces the interpreter), `os.posix_spawn`,
`os.fork` — a child started that way appears nowhere in the result.

**A crash after your writes does not undo them.** If the snippet ends with
a non-zero exit or a timeout AFTER a write took effect, and the response to
that write is not in your stdout, the result carries `lost_responses` — a
list of `{method, url, status, via?, body}` with the recorded body head
(2,000 characters, newest last, at most 20) — and `lost_responses_note`.
A write whose body was never captured is still named in the note ("No
response body was captured for N of them"), with `lost_responses: []` if
nothing else was kept. Read them before re-sending: a re-send is a
duplicate, and anything one-shot in those replies (a follow-up message, an
approval token) will not come back. On a clean exit the same calls are
reported through `unread_responses` instead; never both for one call.

### After you change something, look again

A call that changed remote state invalidates what you knew about that source.
Sending a message, creating a record or POSTing to an endpoint can cause the
other side to produce something new — and it very often does. If a run makes
state-changing calls and then writes its deliverable with no read in between,
the engine says so as its own `[SYSTEM]` message — once mid-run if a check-in
or deadline rung comes round, and, at `enforce`, once more at the moment you
try to finish if you still have not looked. That second one is a hold: the
run gets one more turn with the note in front of it, then ends whatever you
do. Treat the note as what it is: the report you are about to write is about
the world as it was *before* you acted. A write your snippet made itself is
answered by any later read of the same host — list the inbox, not the send
endpoint.

### Reading JavaScript pages

`web_render(url="https://example.com/")` returns a public page's visible text,
title and links when `web_fetch` sees only an HTML shell. Its sole argument is the
URL. It creates a fresh sandboxed Chromium process and temporary profile; there
are no login, click, form, file, or arbitrary-script arguments. It does not reuse
an operator's browser session. Every permitted resource is fetched through the
native vetted-IP transport, including redirect hops, using GET without page-supplied
cookies or authorization headers. Non-GET requests, WebSockets, service workers,
popups and frame navigation are blocked. Browser connections outside this route
go to a temporary rejecting proxy.

Each call has a 35-second deadline, 40 request attempts, four simultaneous fetches,
a 4 MiB resource limit and a 12 MiB decoded-body limit. It returns at most 8,000
characters and 50 links. `blocked_resources` indicates incomplete resource
coverage; the resulting text is evidence of the visible page, not a guarantee of
complete site coverage. Missing content remains unknown.

Install the `browser` Python extra and the Playwright Chromium binary in the engine
environment (`python -m playwright install chromium`). The OS must support Chromium
sandboxing. On hosts that restrict unprivileged user namespaces, an operator can
configure a trusted installed setuid sandbox helper with
`ROBOTHOR_WEB_RENDER_SANDBOX_HELPER` before starting the engine. A sandbox launch
failure returns an error; the tool never retries with sandboxing disabled.

Add `web_render` explicitly to an agent's tools and role permissions; both halves
are required, and neither is a default. It is an opt-in tool
(`OPT_IN_TOOLS` in `robothor/engine/tools/constants.py`), so an agent that
declares no `tools_allowed` is not offered it and must name it. Migration 134
grants it to `sales_research_agent`, and migration 138 denies it to the
`__default__` `service`, `user` and `member` roles, which previously reached it
through their catch-all allow. Neither grants the interactive `browser` tool.
Native sales research checks citations against its returned text and records the
retrieval time, just as it does for `web_fetch`.

The ten `sales_*` tools are opt-in on both halves for the same reasons: name one
in `tools_allowed` to be offered it, and give the agent a role that allows it.
`sales_process_queue` is the exception RBAC still allows for `service`, because
the native workflow runner IS that role; its gate is the handler's
service-workflow identity check. See
[Native sales intelligence](SALES_INTELLIGENCE.md).

### Dev-team metrics: `github_*`, `jira_search`, `render_devops_report`

These are the interactive tools; the weekly report itself is built by
deterministic scripts (see [Dev team report](DEVOPS_REPORT.md)), and its
numbers never come from an agent.

- `github_pr_stats` returns `merged_total` (every PR the search found) next to
  the per-author counts, and lists any PR whose detail fetch failed in
  `detail_fetch_failures` with `incomplete: true` — a failed fetch is never a
  silently smaller count.
- `github_review_stats` counts only reviews **submitted** inside the `days`
  window, never self-reviews or pending reviews, over every PR updated in the
  window (open or closed). A PR whose reviews could not be read is listed in
  `review_fetch_failures` with `incomplete: true`.
- `jira_search` pages: pass a result's `next_page_token` back as
  `next_page_token` until `is_last` is true. One call returns at most 100.
- JIRA writes: `jira_create_issue` (Task by default; `parent_key` for an epic),
  `jira_add_comment`, `jira_transition_issue` (by target status or transition
  name; an unknown status returns the reachable ones) and `jira_update_issue`.
  Plain-text bodies become Atlassian Document Format, blank lines splitting
  paragraphs. They are opt-in (`OPT_IN_TOOLS`): an agent gets them only by
  naming them in `tools_allowed` or, on top of the default set, in
  `tools_opt_in`. Migration 153 denies them to the `user` and `member` roles;
  `service` and the operator's roles keep them. Within those gates there is no
  project allow-list: the API token's Jira permissions decide. Issue and parent
  keys must look like `ABC-123` (or a numeric id) and project keys like `ABC`.
  A create that times out after sending says the issue may exist and to
  `jira_search` for it before retrying. They are external side effects, so
  benchmark runs never get them and each handler refuses one.
- `render_devops_report` takes the week's `people.json` aggregate with the
  analyst's narrative under `analyst`; the old free-form analyst report is
  refused.

### The instance's own settings: `config_get`, `config_set`, and reading an env file

The operator's assistant can read and change the instance's declared settings
without `exec`. Both tools call the same `robothor.settings.operator` functions
as `genus config` and the dashboard, so every surface gives the same answer.

- `config_get` takes `key` (one setting, e.g. `ROBOTHOR_LOG_LEVEL`) or `prefix`
  (every setting whose name starts with it, at most 100). It returns the
  effective value, its `source` (default, `config.yaml`, environment, runtime
  flag), the description, and whether a change needs a restart. A secret
  comes back as `<set, b2:…>` or `<unset>`, never as its value.
- `config_set` takes `key`, `value` and optionally `apply`. The value is
  checked against the setting's declared type and written where the setting
  lives: `config.yaml`, or the flag store for a governed flag. The reply lists
  the units that need a restart, and warns when an environment variable will
  keep winning over `config.yaml`. A credential is refused, and the refusal
  does not echo it back; store credentials with `vault_set`. `apply=true` runs
  `genus config set --apply` through the authenticated host-exec service,
  because the engine process cannot write `/etc`. That writes the systemd
  drop-in and schedules the restart 15 s out. The host-exec service is only
  available to the verified owner on a top-level main run. Anywhere else,
  `apply=true` returns an error saying it needs host exec.
- Both tools are **owner-only**. The handler requires a verified identity with
  role `owner` in the run's tenant and refuses benchmark runs. RBAC also
  denies both tools to every other role (migration 152).

**Which to use.** For "what is X set to and why", use `config_get`. Use
`read_file` on the env file only to see the file itself. A plain dotenv
file (`.env`, `.env.local`, `robothor.env`, `connectors.env`, and the instance
env file `ROBOTHOR_ENV_FILE`) is no longer refused to the owner: a verified
owner identity in the run's own tenant, outside a benchmark run, the same
rule as `config_get`. Every other caller (sub-agents, cron and service runs,
other roles, benchmarks) still gets the refusal. For the owner it comes back with every
key and every non-secret value visible, and every secret value masked as
`****` plus its last four characters, or `****` alone for a short value. A
value counts as secret when its key says so (a declared secret setting, or
a name holding `TOKEN`, `SECRET`, `PASSWORD`, `KEY`, `AUTH`, `COOKIE`,
`PRIVATE`, `DSN` …) or when the value looks like a credential (vendor token
shapes, a URL carrying `user:password@`). These checks use the shared
redactors. A comment is shown only when it is a commented-out `KEY=VALUE`
line, masked by the same rules; any other comment text is replaced by
`# [comment hidden]`, since free text can hold a credential no rule
recognises. SOPS-encrypted files, `secrets*` files, key files (`*.pem`,
`id_rsa` …), files under secret directories, and any body that is not plain
`KEY=VALUE` lines are still refused. `exec` checks are unchanged:
`cat robothor.env` is still refused.

### Workflows: `list_workflows`, `run_workflow`, `workflow_runs`

An agent can start the instance's declared workflows and report on them from a
chat, instead of asking the operator to open the dashboard.

- `list_workflows` returns each loaded workflow: id, name, description, its
  triggers (the cron schedule in force with its time zone, or the stream and
  event type it listens on), `paused` with the reason when it is, the last
  run's status, start time and trigger, and how many runs failed or timed out
  in the last 7 days.
- `run_workflow` takes `workflow_id`, an optional `payload` object and
  `wait_seconds` (0–120). The run's steps see the payload as
  `{{ event.payload.<key> }}`, the same shape a hook-triggered run gets. The run
  always goes on in the background; the call only waits for it. It returns
  `{status: "started", run_id}` while the run is still going, `{status, run_id,
  error_message}` once it has finished, `{status: "already_running"}` when a
  run of that workflow is in progress, `{status: "paused", reason}` when an
  admin has paused it, and `{error: "unknown_workflow"}` for an
  id that is not loaded. With `wait_seconds: 0` it still waits about 2 seconds,
  so a run refused at once is not reported as started. A run that stops at an
  approval step returns `awaiting_approval`; it goes on once someone decides
  (`list_pending_approvals`). A workflow normally triggered by a hook gets only
  `event.payload` when started this way: there is no `event.type` or
  `event.stream`, so a step that reads either finds nothing there.
  A caller whose tenant is not the engine's own gets
  `{error: "workflow_tenant_mismatch", run_tenant}`, because the run would be
  recorded under a tenant the caller cannot read.
- `workflow_runs` takes `workflow_id` and `limit` (default 10, at most 50) and
  returns recent runs, newest first, with each step's status.

The run is recorded with trigger type `agent` and trigger detail
`agent:<agent id>:<agent run id>`. It runs as the workflow, exactly as a cron
or hook run does: under `service:workflow:<workflow id>` with the `service`
role, and in a fresh context, with none of the calling agent run's runtime
state. Its steps never act as the chat user or the calling agent, so a tool
that accepts only the workflow's own identity works the same whoever started
the run. The caller is recorded only in that trigger detail and in the
tool-call audit of the `run_workflow` call. Run history is always limited to
the caller's tenant. `list_workflows` and `workflow_runs` are read-only;
`run_workflow` is not, and benchmark runs get none of the three.

The three tools belong to no tool group. `run_workflow` is opt-in: an agent is
offered it only when its manifest names it, in `tools_allowed` or, for an agent
with no `tools_allowed` list, in `tools_opt_in`. The two reads are offered to an
agent with no `tools_allowed` list; an agent with one must name each tool it
should have. Migration 157 denies `run_workflow` to the `user` and `member`
roles, as the HTTP route it mirrors needs `engine:control`. `owner`, `admin`
and `service` keep it, so the operator's chat and an unattended agent that
names it can both start workflows. This permission is the whole gate: because
the run takes the workflow's identity, not the caller's, whoever may call
`run_workflow` may start any loaded workflow in its tenant. A tenant that wants it back for a role adds
a tenant-scoped `role_permissions` row.

**Which to use.** Use `run_workflow` when the work is a workflow that is already
declared: a fixed, repeatable pipeline with its own steps, timeout and run
history. Use `spawn_agent` for open-ended work that one agent should reason
through.

### Pausing and rescheduling a workflow: `pause_workflow`, `resume_workflow`, `reschedule_workflow`

What the buttons under **Automations** do, for an owner or admin who asks the
main agent for it in a chat of their own. Who may is the same check, at every
call, as for
[correcting an agent](#correcting-an-agent-read_agent_instructions-update_agent_instructions-restore_agent_instructions);
anybody and anything else is refused with the reason. Migration 200 also denies
them to the `service`, `user` and `member` roles.

- `pause_workflow(workflow_id)`: nothing starts the workflow until it is
  resumed. Events that arrive are kept; a run that is going finishes.
- `resume_workflow(workflow_id)`: the events that waited run first, once each,
  in the order they arrived.
- `reschedule_workflow(workflow_id, cron, timezone)`: another schedule for a
  workflow that has one, checked before it is saved and in force at once. An
  empty `cron` goes back to the schedule in the workflow's file.

Each answers what the page shows for the workflow afterwards: who paused or
resumed it and when, how many events wait and since when, the schedule in force
and the next run. A refused change answers `{error}` and changes nothing. The
audit log has the same events as for the page.

**Which to use.** `pause_workflow` stops a workflow from starting;
`run_workflow` starts one run now, and is refused while the workflow is paused.
To change what a workflow does, use `edit_workflow`, below. See
[Agents](enterprise/04-agents.md#pausing-running-and-rescheduling-a-workflow).

### A person's own apps: `list_my_apps`, `use_my_app`

The Assistant's, in a person's [private chat](ASSISTANT.md#the-persons-own-apps), and no
other agent's whatever its manifest names. They use an app the person
[connected](CONNECTIONS.md) themselves, as that person.

- `list_my_apps(app, tool)`: the connected apps and whether each can be used now;
  with `app`, the tools the person has in it, their arguments and whether each
  waits for approval.
- `use_my_app(app, tool, arguments)`: calls one of them. One that only reads answers
  at once. Any other is stored, shown to the person, and made when they approve it.

### Changing a workflow: `read_workflow`, `edit_workflow`, `restore_workflow`

**Edit**, **History** and **Restore** under **Automations**, for the same people
and with the same check at every call as the three tools above. Migration 201
denies them to the `service`, `user` and `member` roles.

- `read_workflow(workflow_id)`: the `text` in force, which is the YAML with the
  workflow's triggers and steps; who edited it and why; whether a newer version
  has shipped under that edit, and how to use that one; up to ten
  `earlier_versions`; and a `read_stamp`, which the other two ask for. `problems`
  says what will fail or be passed over when the text runs, such as a step whose
  tool or agent is not there or whose agent has a manifest that does not load, and
  which steps go round in a circle. A text that holds something shaped like a
  password or a key is not returned: the model would see it blanked out and save it
  that way. It can still be edited in the dashboard.
- `edit_workflow(workflow_id, text, reason, read_stamp)`: the whole new text, and
  one sentence that says why. The next run uses it; a run that is going finishes
  on the text it began with. It is refused, with the reason and where there is
  one the line, when the text does not load, has another `id`, listens to a stream
  of events the engine does not read yet, or would run otherwise than it says: a
  setting that nobody reads, a `goto` to a step that is not there, a `{{ … }}` that
  never gets a value
  ([the list](AGENT_BUILDER.md#what-an-admin-can-set-without-editing-the-file)).
  It is refused as well when somebody changed the text since that read.
- `restore_workflow(workflow_id, version, read_stamp)`: an earlier version again,
  saved as a new one, or with the version `shipped` the text the workflow ships
  with now, in place of the edit. It too is refused when somebody changed the text
  since.

An edit and a restore answer what the page shows for the workflow afterwards, and
the `problems` of the text. The audit log has them as `workflow.edit`, with the
number of characters, `workflow.restore`, with the version, and
`workflow.use_shipped`, never the text.

An edit is a copy that is used in place of the workflow's file; the file stays as
it is ([Agent Builder](AGENT_BUILDER.md#what-an-admin-can-set-without-editing-the-file)).
Its steps run as those of the shipped text do, as `service:workflow:<workflow id>`
with the `service` role: they can call any tool that role may use and start any
agent. So whoever may edit a workflow decides what the engine does under that role.

**Which to use.** Use `edit_workflow` for what starts a workflow, for its steps,
and for what a step tells its agent. For another time only, use
`reschedule_workflow`: the workflow keeps its shipped text, and with it what
updates change. What an agent should do every time, in the chat as well, belongs
in its standing instructions (`update_agent_instructions`, below). A new workflow
is a file in `docs/workflows/`, which none of these tools adds.

### Correcting an agent: `read_agent_instructions`, `update_agent_instructions`, `restore_agent_instructions`

An owner or admin tells the main agent in the chat what an agent did wrong, and
the main agent rewrites that agent's standing instructions: the text it follows
on every run on top of the instruction file it ships with
([AGENT_BUILDER.md](AGENT_BUILDER.md#standing-instructions-from-the-operator)).
The file, its history and its limits are the ones of the agent's panel in the
dashboard, and the agent's next run follows a change from either place without a
restart. A panel that was already open shows a change made in the chat when it is
opened again, or when Save is pressed: that save is refused, says who changed the
text and keeps what was typed.

- `read_agent_instructions` takes `agent_id`. It returns the `text`, who saved it
  and when, up to ten `earlier_versions` (the `version`, who saved it, when and
  why) and a `read_stamp`. For a text that was edited on the server or by a
  script, `saved_by` is "changed outside Genus". A text that holds something
  shaped like a password or a key is not returned: the model would see it blanked
  out and save it that way. It can still be edited in the dashboard.
- `update_agent_instructions` takes `agent_id`, the whole new `text`, a `reason`
  of one sentence and the `read_stamp` of the read the text was written from. It
  is refused when somebody changed the text since that read, when the text is
  over 20,000 characters or would push the agent's prompt past the engine's
  limit, and when the agent runs a pinned release, which does not read it. Over
  4,000 characters it saves and returns a `warning`. An empty text removes the
  standing instructions; one of only spaces is refused.
- `restore_agent_instructions` takes `agent_id`, a `version` and the `read_stamp`
  of the read that listed it, and saves that text again as a new version. It too
  is refused when somebody changed the text since that read.

**Who may.** An owner or admin of the tenant whose agents the engine runs, or of
a company above it who switched in, while the main agent answers a message they
sent it themselves in a chat of their own: in the dashboard, on Telegram or in
the IDE. The engine checks this at every call
(`robothor/engine/operator_access.py`) and reads the person's role again each
time, so one taken away during the conversation counts at once. Anybody and
anything else gets a refusal with the reason (gate `role`, name
`operator_access`):

- a member, and a sender on Slack or a plugin channel;
- a shared workspace, a group chat and somebody else's conversation: other
  people's words are in front of the model there too;
- another agent, a sub-agent the main agent started, a schedule, a webhook, a
  workflow and a benchmark;
- a run that was resumed or continued without the person, and one that somebody
  else wrote into while it was working.

Only the main agent is offered the tools; naming one in another agent's manifest
adds nothing. Migration 199 also denies them to the `service`, `user` and
`member` roles. Each save is audited as
`helm.agent_manifest.operator_instructions`, with the character count and the
run, never the text.

**The other tools are refused them.** `write_file`, `exec`, `execute_code`,
`desktop_launch`, the commands of an experiment or a coding job and the shell of
`deep_reason` are refused `brain/agents/<id>.d/operator.md` and its `.history/`,
for every agent and whoever asks (gate `policy`, name `operator_instructions`,
`robothor/engine/operator_paths.py`). The same holds for everything in the
instance's `brain/workflows/`, which is what an owner or admin set for a workflow.
`read_file` reads them, and other files in an agent's `.d` directory are written
as before. A command is judged by what it says:

- One that names them, by path, variable, link, wildcard or after a `cd`, may
  only read (`cat`, `grep`, `ls` and the like). A redirect or a copy in the same
  command counts as a write, wherever it goes.
- One that writes and is given the agent's `.d` directory itself is refused; to
  add another file there, name that file. So is one that removes, moves or copies
  over a directory above it (`rm -rf brain`).
- One that changes what a search or a loop through those directories turns up is
  refused (`find brain -delete`, `grep -rl … brain | xargs sed -i`), unless the
  search is for other names (`find . -name '*.tmp' -delete`). A command beside it
  that is not given what was found runs (`ls -la . && mkdir out`).
- A Python snippet that names them or the directory does not start, even to read.
  A command that it runs is judged like one given to `exec`.
- A command in backticks counts as one that runs, also in a note that a command
  writes: one that says "Use `ls` to see what is there" is refused. Write such a
  note with `write_file`.

These are the usual ways, and not all of them. What is not seen:

- a script written earlier, an unpacked archive, a `git checkout`;
- a loop in Python over a folder above them, or a path put together at run time;
- names that a search found and that reach the next command in a less usual way
  than a pipe, a variable, a file or a `$(…)`;
- text typed into an open terminal by the desktop tools, a connected MCP server
  that writes files, and the Python that `deep_reason`'s inner model writes, which
  runs inside the engine
  ([below](#whose-memory-every-entry-point-acts-as-the-callers-tenant)).

Such a change is shown as "changed outside Genus", without a name, and Restore
undoes it, unless the script rewrote every kept version as well. That of an agent
counts and is shown at once, that of a workflow from the engine's next start. Give
these tools only to agents you trust with that.

**Which to use.** Use `update_agent_instructions` for what an agent should do
every time. A fact about one customer or one case belongs in memory
(`store_memory`) or on the record itself. An agent's tools, model and schedule
are changed in its panel in the dashboard.

### Workspaces (`room_*`)

A workspace (code: a *room*) is a company-owned conversation below a person's
main conversation: a scheduled **report** that publishes editions, or another
conversation with an **agent**. The main agent creates, changes, shares and
reads workspaces for the person it is talking to. The rules live in
`robothor/rooms/definition.py`, which the bridge's `/api/rooms` routes call as
well, so a workspace made in chat and one made in the dashboard are checked the
same way. What people see and may do in a workspace is
[Workspaces](WORKSPACES.md).

| Tool | Does | Needs |
|---|---|---|
| `room_create` | `kind` report, agent, or review, `title`, `instructions`, optional `agent_id` (default: the main agent), `schedule`, `tz`, `default_grain`, `review_schema`, `default_action_expiry_seconds`, `share_with` | a staff role (not viewer) |
| `room_update` | `room_id`, `expected_rev`, `changes` (`title`, `instructions`, `schedule_text`, `tz`, `default_grain`, `paused`, `notify_default`, `review_schema`, `default_action_expiry_seconds`) | assigned, or owner/admin |
| `room_list` | `scope` `mine` (default) or `all` | `all`: owner/admin |
| `room_read` | `room_id`, `editions` (3), `messages` (10) | any access |
| `room_share` / `room_unshare` | `room_id`, `user` (id or email), `assigned`. Re-sharing a member keeps their role unless `assigned` is given; `assigned: false` and unshare never touch the run-as user or the last assigned member | assigned, or owner/admin |
| `room_archive` | `room_id`; the schedule stops | assigned, or owner/admin |
| `room_duplicate` | `room_id`; the caller's own copy | shared or more |
| `room_restore_revision` | `room_id`, `rev`; writes a new revision equal to it | assigned, or owner/admin |
| `room_admin_reassign` | `room_id`, `user`; assigned and the run-as user | owner/admin |
| `room_run` | `room_id`, `preview`, `period` (`{grain, start, end}`); runs a report workspace now | shared or more (a paused one: assigned, or owner/admin) |
| `room_task_accept` | `room_id`, `task_id`; the task becomes the caller's (`crm_tasks.assignee_id`). Someone else's is refused, naming who has it; a task workspace's own task is never taken from inside it | shared or more, not archived |
| `room_task_dismiss` | `room_id`, `task_id`; a suggested task only, which then never returns | shared or more, not archived |
| `room_open_task` | `task_id`; the task's own workspace, made on first open | a staff role (not viewer) to create one |
| `room_propose_email` | `to`, `cc`, `subject`, `body` (plain addresses, no attachments), optional `room_id` (default: the workspace the turn is in), optional `expires_seconds` (300–604800, default 86400); proposes, never sends | the person's own turn in a task workspace whose open task is assigned to them |
| `room_review_list_items` | `room_id` (optional when inside the workspace), `filters`, `sort`, `search`, `limit`, `offset`; read-only list of items in a review list workspace, with the true `total` and the `counts` in each status | any access |
| `room_review_get_item` | `room_id`, `item_id`; read-only detail of one review item, its evidence, AI suggestions, draft, and human decision history | any access |
| `room_review_upsert_item` | `room_id`, `external_key`, `title`, `status`, `fields`, `suggested_fields`, `sections`, `crm_person_id`, `operation_action_id`; preserves human-confirmed editable fields and cancels superseded actions; never decides | post access or plugin/workflow call |
| `room_review_set_view` | `room_id`, `filters`, `sort`, `search`, `select_item_id`, `label`; display-only filter/sort/highlight for the user's open review pane when asked in chat; never alters buttons or records a decision | the person's own interactive turn with read access |

- **Who is asking.** Always the human on the run, from the tool context
  (`user_id`, `user_role`), never the agent. An unverified identity is refused
  by every tool. A run with no person behind it (cron, hook, workflow) may use
  only `room_read`, only for the room the run-context carrier
  (`robothor.rooms.run_context`) binds the run to, and only with the access
  that room's run-as user holds at that moment. A run bound to no room reads
  nothing, whatever id it is given.
- **Checked before anything is written.** The instructions and title go through
  the injection scanner (`robothor/engine/cron_safety.py`); the schedule through
  `cron_parse.parse_schedule`, refusing a one-off (a schedule repeats) and
  allowing anything that parser allows any user cron, with no workspace minimum
  of its own; the agent must be
  one this instance can load; every `share_with` entry must be an active account
  of the same company. A refusal saves nothing.
- **Definitions cannot be overwritten by accident.** Every change writes a
  numbered revision and needs the `rev` the caller read (`room_read`); a stale
  one returns `current_rev`. Pausing writes no revision but still checks it.
  A shared caller is refused with an offer of `room_duplicate`. A room keeps its
  agent; duplicate it to use another.
- **The schedule row.** A scheduled workspace has one `user_cronjobs` row with
  `room_id` and `run_as_user_id` (the creator, until an admin reassigns it),
  read in the room's `tz` (UTC when the room has none; a plain
  `register_user_cron` job carries no zone and keeps the host's). A unique
  index (migration 170) keeps it to one row per room. It follows every change
  of schedule or instructions, pause, resume (the next run is computed from
  now), archive, restore and reassignment; a change that leaves the schedule
  and its running state alone (an instructions edit) keeps the next run. A
  duplicate of a scheduled workspace starts paused. The generic
  user-cron tick skips room rows: a room's run is started by the rooms
  scheduler, in the room, as its run-as user.
- **Nothing leaks.** Not found and no access give the same answer, which names
  neither the room nor its id. `room_list` shows only the caller's rooms unless
  an owner or admin asks for `all`. `room_read` shows another person's preview
  edition to nobody.
- **What comes back is data.** `room_read` and `room_list` return text other
  people and earlier runs wrote, so their results reach the model inside the
  `<untrusted_content>` boundary (`EXTERNAL_DATA_TOOLS`), like `web_fetch`.
- **Every result that names a room carries `link`** (`/?v=work&room=<id>`), and
  the descriptions tell the agent to give it.

**Tasks in workspaces** (`robothor/rooms/tasks.py`, which the bridge's task
routes call too). A published edition's suggestions become CRM tasks waiting
for a person (`requires_human`, no agent, never tagged `thread`), one per
suggestion key per workspace: a key that was accepted or dismissed is not
created again, and a preview creates none. `room_task_accept` is how a person
takes one; `room_task_dismiss` is how they say it does not apply. Use
`room_open_task` when the person wants to work any CRM task with an agent: the
first opener creates the task's workspace (run by the task's agent, or the
default chat agent, seeded with the task as data) and is assigned to it. After
that only the task's assignee joins by opening it, and never someone who was
removed; anyone else is told to ask for it to be shared. Opening a planner
task changes nothing about the task. The three task tools act only in the person's own
run: a sub-agent's run (which inherits its parent's person) is refused, checked
on its `agent_runs` row. An action the agent proposes in a task
workspace during the assignee's own turn can be approved by that person (see
"Member approval" in [System architecture](SYSTEM_ARCHITECTURE.md)); every
other proposal waits for an operator.

**Emailing from a task workspace.** Use `room_propose_email` when the person
asks the agent to send an email about their task: it proposes the exact email
and sends nothing. Show the person the whole draft, then say it waits for their
approval in their approvals; once they approve, it is sent once and a receipt
appears in the workspace. The email is sent from the company's assistant
mailbox, with replies going to the person. It works only in the person's own
conversation in a task workspace whose open task is assigned to them (never in
a report or agent workspace, a scheduled run or a sub-agent), refuses anyone
who opted out of contact (checked again when it is sent), and takes no
attachments. A `member` cannot call `gws_gmail_send` at all; this is their
only way to send.

**How they reach an agent.** `room_*` is an opt-in family (`ROOM_TOOLS` in
`OPT_IN_TOOLS`): the main agent is always given it, with or without a
`tools_allowed` list, and `tools_denied` still wins; any other agent gets a
tool only by naming it (`tools_allowed`, or `tools_opt_in`). RBAC is the other
half, seeded by migration 169: `member` and `user` allow `room_*` and deny
`room_admin_*`, `viewer` allows `room_list` and `room_read`, `owner` and
`admin` keep `*`. A tenant tunes it with `role_permissions` rows (for example
denying `room_create` to `member`) and per person with `user_permissions`.

**Which to use.** For a report or recurring piece of work that people will
open, read and share, use `room_create` with a schedule. Use
`register_user_cron` only to re-run yourself later with a prompt: it has no
workspace, no sharing, no editions and no run-as user. Before `room_create`,
restate the title, the period, the schedule, the data sources and who it is
shared with, and get a yes; before `room_update`, show the change.

### Views (`view_*`)

A view is the live, interactive screen beside the chat: tables, boards,
records, numbers, charts, timelines and forms. The main agent draws one for the
person it is talking to and changes it as they talk. The rules live in
`robothor/views/`, which the bridge's `/api/views` routes call as well. What a
view may contain is [Views](VIEWS.md).

| Tool | Arguments | Notes |
|---|---|---|
| `view_show` | `title` and `blocks`, or `view_id` alone to open an existing one | Makes a draft only this person can see |
| `view_update` | `view_id`, `expected_rev`, any of `title`, `blocks`, `remove` | Changes blocks by id, in place. A saved view is left alone: the change is a new draft |
| `view_save` | `view_id`, optional `title`, `visibility` (`private` or `shared`), `replaces` | Only when the person asks. Asking for the whole company is their yes to `shared`. Not for a `viewer` |
| `view_list` | none | The person's saved views and the shared ones |
| `view_read` | `view_id` | The definition and its `rev`, never the records |

- **Which to use.** `view_show`, straight away, when the person wants to see,
  count, compare or work through records. Their screen fetches the rows, so
  looking them up first is wasted: filter by the names they used. It does not
  tell you what the rows are: use `search_records`, `list_my_tasks` and the
  other read tools when you need the content to answer.
  In a scheduled workspace run nobody is looking, so publish with
  `room_publish_edition`. For a one-off drawing with no records in it, the
  free-form canvas stays.
- **What they accept.** The [contract](VIEWS.md#the-shape-of-a-view), and close
  spellings of it with one meaning: `columns` among the params, `jobTitle` for
  `job_title`, a sort without a direction, a board grouped by its status
  (`robothor/views/wording.py`). A filter that cannot be read is refused, never
  dropped. A refusal names every fault with what is allowed, and `examples`
  holds one right block per component. In `view_update`, `filters` are added to
  the ones there, field by field: `{field, remove: true}` takes one away and an
  empty list all of them. Blocks win over a `view_id` beside them.
- **Saved or not.** Every result has `saved`, and a draft's `note` says that it
  is not saved and that `view_save` keeps it. A new title is not a save.
- **It cannot act.** No view tool, and no other agent tool, runs a record's
  action. A view offers actions; the server decides which ones this person may
  take, and only the person can press them.
- **As the person.** Every tool needs a verified person on the run. A view
  another company, or another person privately, holds is "not found".
- **How they reach an agent.** Opt-in (`VIEW_TOOLS` in `OPT_IN_TOOLS`), always
  given to the main agent, like the workspace tools. Migration 210 seeds the
  roles, tool by tool: `member` has all five and `viewer` all but `view_save`
  (`user` already has every tool).

### Knowledge base (`kb_*`)

Curated reference documents, grouped in collections named `<plugin>/<topic>`
(`helpdesk/policies`). Each tenant has its own collections.

| Tool | Use |
|---|---|
| `kb_search` | Hybrid search (vector + keyword, RRF) within one `collection`. Returns chunks with `doc_id`, `title`, `text`, `score`, `source_uri`. Read-only. |
| `kb_list_collections` | Which collections exist, with document and chunk counts. Read-only. |
| `kb_upsert_document` | Add or replace a document. An identical re-send is `unchanged`; a changed one replaces its chunks and bumps `version`. |
| `kb_delete_document` | Remove a document and its chunks. |

**Which to use.** Use `kb_search` for curated documents scoped to a
collection. `search_memory` does not search those collections. Knowledge base
writes are refused in a benchmark run. See [Knowledge Base](knowledge-base.md).

For a remembered fact, omit `source` from `search_memory`. With the built-in
team service, a unique exact article title or one document covering all
significant search terms can add a current version alongside the facts.
This match uses no additional embedding request.

For a staff procedure, use `search_memory(query="travel rules", source="team_knowledge")`.
This searches only the built-in shared documents by title, words and vector
similarity. It falls back to words and titles if embeddings are unavailable.
It returns up to three whole references within the recall budget. Verify
the text supports the answer before using it. References include
`knowledge_id` and `version`. Neither form searches removed or staff-only
documents. An explicit search returns an error if the collection is unavailable
or owned by a plugin. In the latter case use the plugin's document tools.
An empty list without an error means the search returned no matching text.

### What plugins contribute: `plugins_overview`

`plugins_overview` takes no arguments and lists every installed plugin:

- `name`, `version`, and `state` (`loaded`, `failed`, `disabled`, or
  `assets only` for a plugin that ships workspace files and no entry point);
- `tools`: each tool the plugin's manifest declares, with the description from
  its registered schema (empty when no schema is registered);
- `checks`: the doctor check ids it declares;
- `agents`: `{id, name, schedule}` for each agent the plugin installed, from the
  asset ledger and every `installed.yaml` entry with `source: plugin:<dist>`.
  `schedule` is the manifest's cron, or `null`;
- `workflows`: `{id, name, triggers}` for each workflow it copied into
  `docs/workflows/`; a trigger reads like `cron 0 7 * * *` or
  `hook email:email.new`;
- `patches`: ids of existing agent manifests it patched;
- `files`: every other workspace-relative file it wrote.

A `warnings` list appears when the asset ledger or `installed.yaml` cannot be
read; the plugins the loader reports are still listed. The tool is read-only.

**Which to use.** Use `plugins_overview` for "what does plugin X give us?" or
"which plugin ships agent or workflow Y?". Use `tool_search` to find a tool by
what it does, whatever provides it. [Plugins](PLUGINS.md#seeing-what-a-plugin-shipped)
covers the same data on the dashboard and the admin API.

### Child tenants: `org_overview`, the `tenant` argument and `dry_run`

In a [tenant hierarchy](runbooks/TENANT_HIERARCHY.md) a parent tenant's agent
can read and act in its child tenants. Which tenants a run may reach is decided
once, when the run starts (see the runbook's
[Agents in a parent tenant](runbooks/TENANT_HIERARCHY.md#agents-in-a-parent-tenant)).
A sub-agent run and a benchmark run never reach another tenant, and neither
does a run a person started without a verified identity, whatever grants the
agent has.

**`org_overview`** takes no arguments. It returns `as_of` and one entry per
tenant: the run's own tenant first, then every tenant it may reach. Each entry
has `tenant_id`, `display_name`, `parent_id`, `runs_24h`, `failures_24h`,
`runs_7d`, `failures_7d`, both success rates, `cost_usd_24h`, `cost_usd_7d`,
`top_failures`, `agents_with_consecutive_errors`, `overdue_schedules` (enabled
and more than 15 minutes late), `tasks` (`open`, `overdue`, and the five
oldest overdue with `priority`, `overdueDays` and `ageDays`), `last_activity_at`, and a
`status`:

| `status` | Meaning |
|---|---|
| `ok` | Ran in the last 7 days, nothing below needs attention. |
| `attention` | A failure in 24 hours, an agent with consecutive errors, an overdue schedule, or an overdue task. |
| `no_activity` | No runs in 7 days. `last_activity_at` says when it last ran. Not healthy, just quiet. |
| `error` | That tenant could not be read; the others are still answered. |

A run that reaches no other tenant gets its own entry and a `note` saying so.
Benchmark spend is not broken out per tenant. The five oldest overdue tasks of
the caller's own tenant are those the caller may read under data scoping, as
`list_tasks` would show them; the counts are the tenant's, as
`list_tasks_summary` shows them. The tool is read-only, and each child it reads
leaves an audit row.

**The `tenant` argument.** The tools below take an optional `tenant`: a child
tenant's id, as `org_overview` lists them. The call then runs in that tenant,
with the database scope bound to it, exactly as the same call made by that
tenant's own agent would. Without `tenant` a call is unchanged. Naming a tenant
the run cannot reach, or one that does not exist, is refused with the same
sentence, and nothing runs; so is a `tenant` that is not a string or is longer
than 128 characters. Naming `tenant` on any other built-in tool is refused
too. An external MCP server's tool or a plugin tool whose own schema declares a
`tenant` (or `dry_run`) parameter gets it untouched: the engine does not read
it, refuse it or audit it as a crossing.

- Reads: `list_agent_runs`, `get_agent_run`, `list_agent_schedules`,
  `get_agent_stats`, `list_agent_reviews`, `get_agent_review`,
  `get_agent_performance_summary`, `list_tasks`, `get_task`,
  `list_tasks_summary`, `list_notes`, `get_note`, `list_people`, `get_person`,
  `list_companies`, `get_company`, `list_conversations`, `get_conversation`,
  `list_messages`, `search_records`, `get_contact_360`,
  `list_contact_messages`, `devops_query_metrics`, `datadog_logs_search`,
  `datadog_logs_aggregate`, `datadog_spans_search`, `datadog_trace_get`,
  `datadog_monitors_list`, `datadog_metrics_query`.
- Writes: `create_task`, `update_task`, `create_note`, `update_note`,
  `send_notification`. Only the verified owner of the run's own tenant, on a
  top-level run, may update a task or create or update a note in a child. Any
  run that reaches the child may create a task or send a notification there.

`search_memory` is not on the list: it adds recall from installed memory
providers, which are not per tenant. `classify_run_failure` is not either: it
compares a run with this engine's start time, and a child's runs belong to
another engine.

The list tools above (`list_tasks`, `list_notes`, `list_people`,
`list_companies`, `list_conversations`, `list_agent_runs`,
`list_agent_reviews`) also return `as_of`, and each row an `ageDays` counted
from when it was created, with or without `tenant`.

**`dry_run: true`** on any of the writes checks the call exactly as the real
one and changes nothing. The result says what would happen: `would` (the
fields a create or a notification would send) or `changes` (each field an
update would change, `from` and `to`, read from the record in that tenant). A
missing record or a malformed id is an `error`, as it would be for the real
call, and so is a record the caller may not read under data scoping. `dry_run`
without `tenant` is a dry run in the run's own tenant, audited like the real
call. `dry_run` must be the boolean `true` or `false`; any other value
(`"true"`, `1`, `null`) is refused and nothing runs.

Every call that names another tenant, allowed or refused, dry run or not,
writes an `agent.cross_tenant_call` audit row naming the home tenant, the
target tenant, the user, the tool and the outcome, including one answered from
an earlier identical call (outcome `repeat`) or replayed from the effect
ledger (outcome `replay`).

**`org_watch`** reports what changed across the same tenants since its last
call. It takes `daily` (default false) and `preview` (default false) and
returns `changes`, `briefing`, `as_of`, `tenants_seen`, `stored` and
`limited`. A change is an agent that started failing (with the most frequent
failure class), an agent with new consecutive errors, a schedule that became
overdue, a newly overdue task (with its age), more overdue tasks than the five
listed, a tenant that went quiet or could not be read, a status moving between
`ok` and `attention`, and each problem clearing. A problem already seen is not
reported again; a tenant that could not be read keeps the problems it had
rather than being reported as recovered. `briefing` is plain text, one
paragraph per company that changed, naming it by display name, and is empty
when nothing changed. `daily: true` puts every company's current state first,
problems and persisting problems before healthy companies, with the as-of
time. The first call (or one after the snapshot was deleted) reports every
problem present. `limited` is true when the run reaches only its own tenant,
and a `note` says the parent has not granted child access. A limited
scheduled run stores its own tenant's state and keeps the children's.

`org_watch` stores what it saw in the run's own tenant's
`org_watch_snapshot` memory block only on a scheduled or system run (cron and
heartbeat, hook, event, workflow, channel event) and only without
`preview: true`, so it is not read-only. A run a person started (chat, Slack,
Telegram, a plugin channel), with or without a verified identity and whatever
it reaches, gets the report and never stores: the result has `stored: false`
and a `note` saying the next scheduled watch still reports it. That block is engine state: `memory_block_read`,
`memory_block_write`, `append_to_block` and `memory_block_list` refuse or omit
it, and the warm-up never loads it. Any text the briefing repeats from it is cut
to one short line. Because it is not read-only, plan mode does not offer it,
and a benchmark run never gets it. It never sends anything; the agent that
called it delivers the briefing. Each child it reads leaves an audit row, as
for `org_overview`.

**Which to use.** Ask `org_overview` first for "how are the companies doing?":
one call covers every company and shows which one needs attention. Then drill
into that company by calling the ordinary tool with `tenant`, for example
`list_tasks` with `tenant` and `overdue: true`. Use `org_watch` only on a
heartbeat or schedule, to brief the owner when something changed: called from
chat it records nothing and only repeats what the next beat will report. Use `dry_run` before any
write in another tenant, and show the operator what it would change.

### A child company's own tools: `org_tools`, `org_tool_read`, `org_tool_write`

A run is shown these three up front only when it reaches another tenant, and
its ORGANISATION block names them; any other run finds them through
`tool_search`, so an instance with no child tenants pays nothing for them.

Connectors (plugins) are installed per company: a child tenant's plugins run
in the child's engine and are not in the parent's. These three tools let a
parent's agent use a child's own tools anyway. The call goes home engine →
bridge → the child's engine, which runs the tool under its own permissions,
kill switches and audit. Nothing runs in the child's database scope from the
parent's engine, and engines never call each other directly.

- **`org_tools`** `{tenant?, tool?}`: with no arguments, every reachable child
  company's plugins (name, version, enabled), its declared remote tools (name,
  `read` or `write`, a short description) and its plugins' health checks, one
  entry per company; a company that does not answer is that entry's
  `status: "error"` only. With `tenant`, that company only. With `tenant` and
  `tool`, that tool's parameters and notes. Read-only.
- **`org_tool_read`** `{tenant, tool, args?}`: runs one of the child's
  declared read tools and returns `outcome` and `result`. Read-only.
- **`org_tool_write`** `{tenant, tool, args?, dry_run?}`: runs one of the
  child's declared write tools. `dry_run: true` returns `outcome: "dry_run"`
  and `would` without changing anything. `dry_run` goes at the top level:
  inside `args` it is refused unless the child's tool declares its own
  `dry_run`, and `org_tool_read` takes none.

A child offers only the tools its plugins declare remote
([Plugins](PLUGINS.md)), each as a read or a write; a tool may also require an
attestation the parent's deployment must make (`GENUS_ORG_REMOTE_ATTESTATIONS`,
for example a signed data agreement). The engine admits a call in this order,
and refuses with one sentence, sending nothing, at the first that fails:

1. `tenant` must look like a tenant id (anything else reads as unreachable);
2. a live, top-level run: a sub-agent or benchmark run is refused;
3. a tenant the run may reach that is not its own. An unknown tenant and an
   unreachable one get the same sentence; the run's own tenant is refused with
   a pointer to call the tool directly;
4. a write: a person-started run by the verified owner. A scheduled or other
   unattended run never writes;
5. `dry_run` must be the boolean `true` or `false`.

There is no setting that turns remote tools on or off. A child controls what
it offers through its plugins' `remote` declarations, its per-tool grants and
its roles; how an operator stops or narrows them is in the
[tenant hierarchy runbook](runbooks/TENANT_HIERARCHY.md#using-a-childs-connectors).

The bridge and the child check again (the person must be an owner or admin of
the parent who may act in the child, an owner for a write; a person-less read
needs the parent's child data access and a per-tool grant of the child's
`parent_agent` role). A refusal from the child keeps its code in
`error_code` (`remote_tool_unknown`, `remote_attestation_missing`,
`remote_not_permitted`, …) beside the sentence in `error`. A write the child
cannot account for (`remote_outcome_unknown`, a timeout, a 5xx or any answer
that is neither a known outcome nor a refusal given before the call ran, or a
child tool that reported `outcome_unknown` or crashed) is reported with
`outcome_unknown: true` and a sentence saying the child's system may or may
not have changed. The effect ledger then holds every later write to that
same tool in that same company, however it is worded (a reworded retry would
carry a new request id the child runs again), until it is reconciled; writes
to another company or another tool, and dry runs, are not held. The refusal
names the uncertain call by company, tool and a digest of its arguments,
never the arguments. A plain error the child's tool returned is a finished
call (`outcome: "error"`), not unknown, and a replay of it still reads as that
error (the target answers `outcome: "replayed"` with `original_outcome`). A write that ran but whose result is over 256 kB is
reported as done with `result: null`, `result_withheld` (`reason:
"too_large"`, its size and the cap) and a note, never as a refusal, so the
ledger records it and a retry replays it; a read over the cap is refused
(`remote_too_large`). Each write is journalled in the home effect ledger and
its effect id travels as the child's dedupe key, so a replay is answered from
the ledger and never sent twice. Each call can take up to 180 seconds.

Every call, allowed or refused, writes an `agent.cross_tenant_call` row under
the home tenant with `tool` set to `org_tools`, `org_tool_read` or
`org_tool_write` and `details.remote_tool` naming the child's tool. That
includes a write the effect ledger holds before it runs (status `denied`,
`details.outcome: "held_uncertain"`, and `details.held` naming the uncertain
call by effect id and digest), and the same goes for any write held while
crossing into another tenant with `tenant`. The child
writes its own `agent.remote_tool_call` row, whose `status` is one word (`ok`,
`error`, `denied`, `dry_run`, `replayed`, `unknown`) and whose
`details.outcome` holds the exact code. Neither row carries the arguments or
the child's own error text. Results are wrapped as untrusted
content: they come from the child's systems.

**Which to use.** For a child's tasks, runs, notes, people and other CRM data,
pass `tenant` to the ordinary tool (`list_tasks`, `get_agent_run`, …): that
data lives in the shared database and the `tenant` argument reads it
directly. Use `org_tools` / `org_tool_read` only when the answer lives in a
system the child is connected to and this company is not (its practice
software, its ticketing system). Use `org_tool_write` only when the owner asks
for a change in chat, preview with `dry_run: true` when the effect is not
obvious, and never to work around a tool this company has itself.

### Credentials: `vault_get`, `vault_set`, `vault_test`, `vault_list`, `vault_delete`

An agent whose own manifest declares `v2.credentials: operator` holds these
tools outright. The default chat agent holds them only for credential intake,
which is narrower on purpose, because by the time the agent calls one it may
have read an email, a web page or some other tool output:

- **Who:** an `owner` or `admin` the channel verified as a registered person
  (a signed-in webchat account, or a sender `genus user add` registered). A
  sender Telegram fills in as the owner without a registration is refused
  with `gate: unverified_sender`.
- **Where:** a top-level run that person started by typing in chat.
- **What, this turn, typed:** intake reads only the text the person typed
  this turn. A quoted message they replied to, the text of a file they attached
  and a forwarded message (Telegram's `forward_origin`, `forward_from` or
  `forward_date`) are not theirs, so nothing in them counts. `vault_set` only
  stores a value that text carries as a whole token (not inside a longer word),
  that is credential-sized (16 characters or more, or 8 or more with a
  character that is not a letter or digit, and never letters alone), that is
  not a URL, a path or an e-mail address, and that sits beside a name for this
  key in a different token: `NAME=value`, or in the same clause (no newline or
  `.`, `;`, `!`, `?` between them) within six words of the vault key, a
  reader's name such as `OPENWEATHER_API_KEY`, or the vendor, where the clause
  also says it is a credential (key, token, secret, credential, password, API
  key, or the value right after `name:`). A vendor named in another clause, or
  only inside the value itself, does not qualify. Otherwise `gate:
  not_handed_over`, so a value that came from a tool result, a file, a quote or
  a forward is refused. `vault_delete` only removes a key when one clause of
  the typed text asks for a removal (delete, remove, revoke, forget, drop,
  clear, rotate out), names the key and says it is a credential (a store word,
  or the vault key or a reader's name itself); "drop me the link to my github
  PR" removes nothing, and `vault_list` only lists when it asks for a list;
  otherwise `gate: not_requested`. `vault_get` and `vault_test` never return a
  value and are not narrowed.

Every refusal carries `gate` and `unlock`, the sentence the agent can pass on.
See [Configuration](configuration.md) for the rest of the rule.

The person's message reaches the model raw for that one turn, or the value
could not be stored. Every copy kept after it is redacted: chat history, the
recorded steps, run checkpoints (which resume reads back), and the engine log,
which records a Telegram message's length, never its text. A checkpoint is
redacted again when it is read back: the reading process first registers every
credential-like value the vault stores (not the identifiers it also holds, such
as a tenant id or a chat id), so a value handed over before a restart is still
caught, and what the person typed also loses any opaque run of 32 or more key
characters (a bare hex key has no other shape). What the person pointed at is
kept: a UUID, a Telegram file id, any run labelled file_id, message_id, trace
or run_id just before it, a 40-hex commit after commit, sha or a git verb
(revert, cherry-pick, checkout, bisect, rebase, show, diff), and a 64-hex
digest after sha256 or digest. The label must be in the run's own sentence: a
`.`, `;`, `!` or `?` before a space, or a newline, between them means it names
something else. A bare hex run with no label is also the shape of a generated
secret, so it goes. Tool results keep their hashes.

**Every tool result is redacted too.** A tool that returns normally can still
carry a credential: `exec` printing a CLI credentials file, a provider error
echoing its headers. Each result passes the secrets redactor before it reaches
the agent's context, the run's step row, the effects record, the live tool
stream or a checkpoint: every value the vault has been handed, every credential
shape the redactor knows, and a `NAME=value` assignment only when the value
itself looks like a credential (16 characters or more, mixing at least two of
lower case, upper case and digits, and not a reference such as `$TOKEN` or
`${API_KEY}`). A JSON member whose key names a credential (`"api_key"`,
`"access_token"`, `"password"`, camelCase `"apiKey"` or `"accessToken"`, with
the same names as `NAME=value`) follows the same rule, including with escaped
quotes inside a string (`\"api_key\": \"…\"`, one level deep). A value with
escapes of its own (a quote, a backslash, `\u00e9`, `\/`) goes whole, and is
replaced inside the quotes, so the document still parses. Length and character
classes are judged on the decoded value, so `"d\u00e9monstration"` is a word,
and a kept value that holds a serialized document still loses that document's
credential members. The
`"client_secret"` and `"refresh_token"` of an OAuth credentials file go
whatever their value. Kept: a key about a credential (`"max_tokens"`,
`"token_type"`, `"token_count"`, `"sortKey"`, `"sshPublicKey"`), a key that says where one lives
or how much is left (`"token_uri"`, `"token_endpoint"`, `"secret_arn"`,
`"secret_version"`, `"*_url"`, `"*_budget"`), a page, sync, next or
continuation token, an empty
string, a non-string value, and a value that is a whole reference (`${API_KEY}`,
`$(gh auth token)`, `~/.ssh/id_ed25519`). Logs and error text, which go
through the same redactor, lose every other non-empty value under such a key.
A tool turn in a checkpoint, the chat history or a trajectory export keeps
the stricter log rule for `NAME=value` (`PASSWORD=hunter2x` goes even though
the live result kept it), while its JSON members are judged as in the live
result, so a resumed agent reads the same `{"password": "test"}` it read
before. In the live result, an unquoted identifier, dotted name, call or
number is code and is left alone, so `api_key = settings.api_key` reaches the
agent as written and a file it reads and writes back comes back byte for byte;
a stored copy applies the strict rule to code too, so there it reads
`api_key=<redacted>`. A call through
`tool_call` is treated as the tool it reaches. The only exception is a tool on
`SECRET_RESULT_TOOLS` (in `robothor/engine/session.py`), whose result the agent
must read: it reaches the agent unchanged and is still masked wherever it is
stored. The list is empty; `vault_get` and `vault_test` return a fingerprint,
never a value.

### Running a workspace: `room_run`

`room_run(room_id, preview?, period?)` runs a report workspace now, the same
run the schedule makes and the dashboard's "Run now" starts
(`POST /api/rooms/{id}/run` on the engine). Use it for "refresh it now" or "show
me before anyone sees it" (`preview: true`); use `room_request_period` for a past
day, week or month someone wants to read, and `room_read` for editions that
already exist.

- The run builds the edition for the last complete period of the workspace's
  `default_grain` (or the `period` named), as the workspace's run-as user (re-read
  from their account at that moment, with their current role), and notifies its
  members when it publishes. A **preview** builds it for the person you are
  talking to only: nobody else sees it, nobody is notified, no tasks are created,
  and nothing is written in the shared conversation.
- A `period` follows the same rules as `room_request_period`: it must be over in
  the workspace's time zone, and a day, week (Monday to Sunday) or month must be
  a whole one; anything else is refused before anything runs.
- It goes on in the background. The result is the edition being built
  (`started: true`) and the link. A run already in progress for the same period
  (for a preview, your own preview of it) is joined (`joined: true`), never
  started twice; a run for another period is not joined: it waits for the
  workspace and builds its own edition.
- A workspace run (scheduled, run now, period or preview) and a sub-agent cannot
  call it, nor `room_request_period`, nor change or create workspaces: a run that
  starts runs is a loop. Only `room_read` works there. A person's own turn can.
- Refused for a viewer, for an archived workspace, and for a paused one unless
  the caller is assigned to it (or an owner or admin); `room_request_period`
  follows the same paused rule. Nothing else limits it:
  any number of runs may start in a day, and a run is never stopped for what it
  costs. The run's cost and token counts are on its edition's provenance
  (`cost_usd`, `input_tokens`, `output_tokens`) for anyone reading the report.

### Workspace editions: `room_publish_edition`

`room_publish_edition(room_id, period?, kind?, title, summary, blocks, suggestions?)`
saves what an agent built in a workspace (a room) as a visual everyone with access
can reopen. Editions and periods from the reader's side are in
[Workspaces](WORKSPACES.md#editions-and-periods). Choose it over a `[RENDER:…]` marker whenever the result should
outlast the chat turn: a marker draws once in the reply, an edition is stored with
the workspace and listed in its history.

- **Always in a workspace run's toolset.** Inside a workspace run the tool is
  advertised with its schema to whichever agent the workspace uses, including an
  agent whose toolset is deferred or whose manifest lists its own `tools_allowed`;
  the run never has to find it with `tool_search`. A manifest's `tools_denied`
  still removes it, and role permissions still apply: the role a scheduled run
  acts as needs an allow for `room_publish_edition` (the seeded `room_*` rows
  give it to `member` and `user`).
- **Block props.** The tool's description lists the props each component takes,
  and a refused block names the ones it accepts with the required ones marked
  (`unknown props text; accepts: content (required), title`), so a run that
  cannot look anything up can still correct itself.
- **Where it works.** Only inside a run whose session is that workspace's own
  conversation (an interactive turn there, or a scheduled or on-demand run), for a
  caller who may post there. Anywhere else it refuses, including from a sub-agent
  the workspace's run spawned: return the result to that run and publish there.
- **Kinds.** `edition` (the default) covers one period and needs a report
  workspace; the period is `{grain, start, end}` with ISO dates and defaults to the
  period the run was started for. `dashboard` is an ad-hoc board in any workspace
  and takes no period.
- **Blocks.** At most 40 `{component, props}` blocks, 256 KiB in all, each one of
  `render_metric_grid`, `render_metric_card`, `render_bar_chart`,
  `render_line_chart`, `render_pie_chart`, `render_data_table`, `render_markdown`,
  `render_timeline`, with the props that component renders (a chart's `data` rows
  need a finite number at `dataKey`; tables at most 500 rows and 30 columns). A
  refusal names the block index and the prop.
- **Suggestions.** At most 10 `{key, title, detail?, action_hint?}`; `key` is a
  stable lowercase slug. Accepting them is a later step, not this tool.
- **Text.** The title is one line; the summary is plain text of at most 4000
  characters. Because both are read back into later prompts, hidden characters are
  removed and every `<`, `>`, `[` and `]` (written directly, as a look-alike, or as
  an entity however deeply encoded) becomes `‹`, `›`, `(`, `)`: no tag or
  `[RENDER:` marker can be written there. Everything else is kept as written:
  `R²`, `½`, `℃`, fullwidth punctuation, `R&D`, ZWJ emoji and ZWNJ in Persian or
  Indic text. Put visuals in blocks.
- **Provenance** is written by the server from the run's recorded tool calls, its
  run id, run-as user and start time. Nothing in the arguments sets it, and neither
  does anything set the preview flag: a preview run's editions are visible to its
  requester only and notify nobody.
- **Revisions.** Publishing a period that already has an edition publishes the
  next revision of it; earlier revisions stay.

### Company structure: `set_affiliation`, `list_affiliations`, `list_company_children`, `find_*_by_identifier`

The CRM knows which company sits under which and each person's role at each
company. These tools read and write that structure; the data model is in
[CRM Data Fabric](CRM_DATA_FABRIC.md#organization-structure).

| Tool | Use it to | Not |
|---|---|---|
| `set_affiliation` | Record a person's role at a company (`personId`, `companyId`, `role`, optional `attributes`, `isActive=false` to close). Repeating the same call changes nothing; closing keeps the row and sets its end date. | `update_person`'s `companyId`, which is the person's single primary company. Use both when that is what you mean. |
| `list_affiliations` | A person's companies (`personId`) or a company's people (`companyId`), optionally one `role`; `activeOnly=false` includes closed ones. One page at a time (`limit` up to 500, `offset`); `total` and `hasMore` say whether there is more. | `list_people`, which cannot filter by role. |
| `list_company_children` | The companies directly under one company. | `list_companies`, which is a flat name search. |
| `find_company_by_identifier`, `find_person_by_identifier` | Look a record up by its id in an outside system (`system`, `identifier`). Exact match only; `found=false` when there is none. | `list_companies` / `search_people`, which match names and can return the wrong record. |
| `get_contact_360` | Everything about a person, now including `affiliations` (each with its company's `parentChain`); with `companyId` instead, a company's parent, children, people by role and outside ids. | |

Viewer and member sessions (read-only) may use the reads, including the two
`find_*` tools; `set_affiliation` is a write and follows the role's write
rules. Identity data scoping applies to the people in these results as it does
to `get_person`: under `ROBOTHOR_DATA_SCOPING=enforce` a restricted caller gets
only affiliations of its own person, `set_affiliation` refuses any other
person, and `find_person_by_identifier` answers `found=false` for anyone else.
Companies are not scoped. Plugins that sync an organization chart use the DAL upserts directly
(`upsert_company_by_identifier`, `upsert_person_by_identifier`).

### CRM record ids: full or a unique short id

A CRM tool that takes a task, note, person or company id also accepts a short id: a prefix of at least 8 hex characters that names exactly one live record of that type in the tenant. The call then acts on that record, and the result's `resolved_ids` shows the full id it used.

- **Several matches, or none:** refused, listing up to five `candidates` (full id, a prefix that tells them apart, title).
- **A full id that does not exist** but whose first 8 characters match a record: refused, naming that record. It is never replaced.
- **Refusals** report `applied: false` and fence nothing.
- **Delete and merge tools** take only the full id.
- **Conversation ids** are integers and stay as they are.

### The CRM as the record of an agent's work: `create_conversation`, `create_message`, `resolve_*_by_identifier`

A ticket or thread in another system is a CRM conversation, the case is a note,
the open work is a task. Every write is keyed by the outside system's id, so a
retried call finds what the first one made, and nothing is matched by name.

| Tool | Use it to | Not |
|---|---|---|
| `resolve_person_by_identifier` | Find or create the person an outside system knows by an id (`system`, `identifier`, optional `firstName`, `lastName`, `email`, `phone`). Same id, same person; two people with one name and different ids stay two. An existing person is returned unchanged: the name fields only fill a new row (`firstName` defaults to the identifier). Returns `{id, created, deleted, person}`; a soft-deleted match is `deleted=true` with `person=null` and is not restored. | `create_person`, which always makes a new row, and `get_contact_360(identifier=…)`, which falls back to a name search. |
| `resolve_company_by_identifier` | The same for a company (`system`, `identifier`, optional `name`, `domainName`). Returns `{id, created, deleted, company}`. | `create_company`, which takes no outside id. `find_company_by_identifier` stays the read-only lookup. |
| `create_conversation` | Open a conversation for a person and/or a company (`personId`, `companyId`, at least one) with `subject`, a `channel` label (default `agent`) and the reference `externalSystem` + `externalId`. The same reference in the same tenant returns the existing conversation, unchanged, with `created=false`. Returns `{id, created, conversation}`; the conversation carries `subject`, `externalRef` and `companyId`. | Opening one per message: one ticket, one conversation. |
| `create_message` | Add a message: `conversationId`, `content`, `messageType` (direction: `incoming` / `outgoing`), and optionally `senderType` (who wrote it, e.g. `agent`, `contact`), `senderName` and `externalId` (the message's id in the outside system). The same `externalId` in the same conversation returns the first message with `created=false`. A conversation outside the caller's tenant is refused. | |

**Linking the case note and the open task.** Notes and tasks have no
conversation column. Put both on the conversation's person or company and name
the conversation in them:

- the case note: `create_note` with the same `personId` / `companyId`, a title
  such as `Conversation 42: refund request`, and the outside reference in the body;
- the open task: `create_task` with the same `personId` / `companyId` and the tag
  `conversation:42`. `list_tasks(tags=["conversation:42"])` finds it again.

All four tools are writes: read-only roles may not call them, and a benchmark
run outside the sandbox tenant is refused. Under `ROBOTHOR_DATA_SCOPING=enforce`
a restricted session may open a conversation only for its own person, is
refused when the reference already belongs to a conversation it cannot see
(without being told whose), may add messages only to conversations it can see,
and may not call the two `resolve_*` tools at all. A conversation that names a
company is not org-general: with no person on it, a restricted session does not
see it.

### Storing a memory: `store_memory`

`store_memory` takes `content` (and optionally `content_type`) and stores it
through the same write path as every other memory
([Memory System — Write path](memory-system.md#write-path)): one extraction
turns the content into facts, each naming the people, organisations, projects
and other entities it mentions and the relations it states; each fact then goes
through conflict handling. So a call that repeats a known fact reinforces it
rather than adding a copy, an update supersedes the older fact, and a call that
contradicts an operator-confirmed fact is kept on record but leaves the
operator's fact the active one. What the tool stores is agent-generated, and
content you pass as an email, web page or document (`content_type` `email`,
`web`, `document`, ...) is stored as external; both rank below what a user or
the CRM said. Facts are shared within the tenant, as before.

The result has `id` (the first fact now in memory, a new one or one it
reinforced) and `facts_stored` (new facts), plus, when they apply,
`facts_skipped`, `facts_kept_confirmed` (facts the operator's word overruled),
`already_known_ids`, `relations_stored`, `graph_errors` and
`conflict_checks_timed_out`. If extraction fails, or finds nothing, the content
is stored as written and the result says `extraction_failed` with the reason. If
the store itself fails (the embedding service or database is down) the result
has an `error` naming the reason and nothing was kept; a partial failure is
`facts_failed` with a `warning`. Conflict classification is one
short model call made only when a similar fact already exists; past the call's
time budget the fact is stored as new rather than lost.

### Everything else

The full registry is large and changes with the release; `tool_search` over the
agent's own allow-set is the authoritative answer. The families:

| Family | Examples |
|---|---|
| Files and shell | `read_file`, `write_file`, `list_directory`, `exec`, [`execute_code`](#execute_code-calling-tools-from-inside-python) |
| Web | `web_fetch`, `web_render`, `web_search`, `browser` |
| Memory | `search_memory`, `memory_block_read`, `memory_block_write`, `store_memory` |
| Knowledge base | [`kb_search`, `kb_upsert_document`, `kb_delete_document`, `kb_list_collections`](#knowledge-base-kb_) |
| CRM | `search_records`, `get_person`, `create_task`, `list_my_tasks`, `resolve_task` |
| Notifications | `get_inbox`, `ack_notification`, `send_notification` |
| Skills | `list_skills`, `skill_view`, `invoke_skill`. For `skill_view`, pass the bare skill name or copy it with the leading slash from the catalog. The agent's configured grant needs the tools required by the skill and any prerequisites it includes. Plan mode can read an allowed procedure without making its required write tools executable. |
| Plugins | [`plugins_overview`](#what-plugins-contribute-plugins_overview) |
| Child tenants | [`org_overview`, and `tenant` / `dry_run` on CRM and run tools](#child-tenants-org_overview-the-tenant-argument-and-dry_run) |
| A child company's own tools | [`org_tools`, `org_tool_read`, `org_tool_write`](#a-child-companys-own-tools-org_tools-org_tool_read-org_tool_write) |
| Sub-agents | `spawn_agent`, `spawn_agents` (only with `can_spawn_agents`) |
| Workflows | [`list_workflows`, `run_workflow`, `workflow_runs`](#workflows-list_workflows-run_workflow-workflow_runs), and the main agent's [`pause_workflow`, `resume_workflow`, `reschedule_workflow`](#pausing-and-rescheduling-a-workflow-pause_workflow-resume_workflow-reschedule_workflow) and [`read_workflow`, `edit_workflow`, `restore_workflow`](#changing-a-workflow-read_workflow-edit_workflow-restore_workflow) |
| A person's own apps | [`list_my_apps`, `use_my_app`](#a-persons-own-apps-list_my_apps-use_my_app) (the Assistant's, in a private chat) |
| Workspaces | [`room_create`, `room_update`, `room_list`, `room_read`, …](#workspaces-room_) (the main agent's) |
| Views | [`view_show`, `view_update`, `view_save`, `view_list`, `view_read`](#views-view_) (the main agent's) |
| Vision | `view_image`, `analyze_image` (image files — see above); `look`, `who_is_here` (a real camera) |
| Desktop | `desktop_*` (a real screen) |
| n8n automations | `n8n_list_workflows`, `n8n_recent_failures` (the n8n monitor's snapshot — see above) |

### Whose memory: every entry point acts as the caller's tenant

Memory is read and written as the tenant of whoever is asking, on every way in:

| Entry point | Where the tenant comes from |
|---|---|
| Engine memory tools | The run's tenant |
| `deep_reason` (its `search_memory`, `get_entity` and `memory_block_read`, and memory, block and entity `context_sources`) | The run's tenant |
| The `robothor-memory` MCP server (`genus mcp`) | The tenant the server process runs as: `ROBOTHOR_TENANT_ID`, then `ROBOTHOR_DEFAULT_TENANT`. A `tenant_id` argument can repeat that tenant but not change it |
| The orchestrator's `/ingest`, `/stats`, `/query` and `/v1/chat/completions` | Only a verified bearer token's tenant. The dashboard forwards its session token, and services send a minted service token. An invalid token gets a 401, and an `X-Tenant-Id` that disagrees with the token gets a 403 |
| The vision service's camera events | Sent to `/ingest` with a service token for the tenant its process runs as. A process with no signing key provisioned, or bound to no tenant, sends no token |

A call that names no tenant gets the default tenant only on a deployment with
at most one active tenant, so a single-tenant install behaves exactly as it did
before. On a deployment with more than one, the call is refused and nothing is
read or written: `deep_reason` and the MCP tools return an `error` that names the
entry point, and the orchestrator answers 400.

`deep_reason`'s inner model writes Python that runs inside the engine process.
That code reaches memory through `search_memory`, `get_entity` and
`memory_block_read`. It cannot import the platform's own modules (`robothor`,
`crm`), the database and Redis drivers, or `importlib`, `sys` and `builtins`, so
an `import` of any of them in a REPL cell raises `ImportError`. The whole session
also runs bound to the run's tenant, so a database connection taken anywhere in
it is bound to that tenant for row-level security. This is not a sandbox. Code
running in the same process can still find a way round the import guard, and the
connection binding only holds where row-level security is on and the engine
connects as its non-superuser role ([Tenant RLS](runbooks/TENANT_RLS.md)). Don't grant
`deep_reason` to an agent whose prompts an untrusted party controls on a
multi-tenant deployment.

On the orchestrator, `X-Tenant-Id` on its own never chooses a tenant. A request
with no token may send it only to name the tenant the rule above already gives
it. A request that names any other tenant this way gets a 401, because acting as
a named tenant takes a token.

The orchestrator applies the bridge's checks to a token:

- Reading (`/stats`, `/query`, `/v1/chat/completions`) needs `bridge:read`, and
  `/ingest` needs `bridge:write`. A token without the scope gets a 403, so a
  viewer can query memory but cannot write to it.
- A token whose session no longer stands is refused. That covers an account
  that has been moved or disabled (401), and an acting token once tenant
  switching is turned off (403).
- Each request's database connections are bound to the token's tenant, so
  row-level security lets it see and write only that tenant's rows.

An OpenAI-compatible client (Open WebUI, LiteLLM, the `openai` SDK) always sends
its API key as a bearer. A key that is not a JWT, such as a placeholder, counts
as no token. On a single-tenant install such a client works as it did before. On
a deployment with more than one tenant, give the client a token for its tenant
as its API key.

Some callers send no token, so on a deployment with more than one tenant the
orchestrator now refuses them. `scripts/thermal-shed.sh` is one of them: its
best-effort thermal events no longer reach memory on such a deployment.

### Workspace periods: `room_request_period`

`room_request_period(room_id, grain, anchor)` gets a report workspace's edition for
one period: `day`, `week` (Monday to Sunday), `month`, or a `custom` range of
any length. The period is whole days in the workspace's time zone
(`settings.tz`, UTC when unset). `anchor` is a date inside the period
(`YYYY-MM-DD`; `YYYY-MM` for a month), `start/end` for a custom range, or
`latest` for the last complete period. Only a period that is over can be
asked for.

A published edition comes back at once (`started: false`). Otherwise one run
starts and the building edition comes back (`started: true`); people asking at
the same moment share that one run. Nothing limits how many periods anyone may
ask for. A run that was interrupted (cancelled,
or the engine restarted) fails its edition, so the period can be asked for
again. A week or
month run reads the summaries of the day editions inside it as data; it fetches
its own figures and never adds the days up. Use `room_run` for "run it now" and
`room_read` to read editions that already exist. The engine route
`POST /api/rooms/{id}/periods` does the same for the dashboard (200 existing,
202 started); the bridge reaches it with its engine credential
and names the person asking.

### When a tool call fails

A tool fails by returning a result with an `error` key. The engine records that
call's step as failed, with the error as text in `error_message` (an error
object is recorded by its `message`), so the agent's tool success rate counts
it. `store_memory` and `record_resolution` refuse a call that lacks their
required arguments, naming what was missing and what was sent, rather than
storing an empty fact. `log_interaction` reaches the bridge at `BRIDGE_URL`;
the bridge refuses it with `agent not authorized` until the calling agent is
listed in `agent_capabilities.json`.

### When a tool is refused

A refusal is a control declining the call, not the tool failing. Every refusal
keeps its `error` text. The engine's refusals (plan mode, `tools_allowed`, the wrap-up window, a pre-tool-use hook,
a guardrail, RBAC for a chat or a scheduled run, a forked task's whitelist,
`config_get`/`config_set` for a non-owner, `config_set apply=true` without host
exec, `send_file` to another chat, an agent's standing instructions for anybody
but an owner or admin in their own chat, a file tool or command that would write
them, and every GitHub tool without `GITHUB_TOKEN`) also carry:

| Key | Meaning |
|---|---|
| `refused` | `true` |
| `gate` | `role`, `flag`, `allowlist`, `runtime` or `policy` |
| `gate_name` | the control: `plan_mode`, `tools_allowed`, `rbac`, `owner_role`, `GITHUB_TOKEN`, a guardrail's name |
| `unlock` | what a person changes for the same call to succeed |

Behavioural rule 21 ships with them: **Relay a refusal as stated** — when a
tool result has `refused: true` and a `gate`, the agent reads the gate and its
`unlock`; when the unlock is a call the agent can make now (a deferred tool's
"call it through `tool_call`", say), it makes that call. When a person can
unlock it (a permission, an approval), the agent tells them in plain words what
is needed and who can grant it. It never mentions runtime throttles, internal
gate names or field names (`gate`, `gate_name`, `unlock`) to the person. A `refused: true` without a `gate` is a redirection,
not a block: change the call as its `reason` says. When a tool fails or another system refuses the call
and the result names no gate or unlock, the agent reports what the result
itself says, says that it does not state the cause, and says that the
administrator of that system can check. It never attributes a refusal to a
switch, mode, setting or gate the refusal does not name, even one it saw in
other tool output.

Any other refusal is final for that action for the rest of the run. The agent stops and
offers who can grant it. It never seeks the same effect through another tool,
shell or code execution, another credential or connection, or by reading
source, configuration or the environment to find a way round. A message to an
end customer carries no error text, tool names, setting names or ids. Never say
you cannot do something no tool refused: if a tool you have can do it, do it.

The engine backs this up. Within one run, a call identical in tool and
arguments to one that was refused or denied (an engine gate, or an HTTP 401 or
403 answer) is not made again: it returns at once with the original refusal
and an instruction not to retry, and logs `outcome=refused reason="repeat of a
refused call"`. A plain error, a timeout or a gate-less redirection (the repeat guard's
"change the call") is never short-circuited, and a call a `tool_call` wrapper
makes (a deferred tool's unlock) always runs, as does a workflow step, which
keeps its own declared retries.

The "What you can do here" block says the same: a refusal by one of the gates
it lists names the gate and the unlock, and the person is told in plain words
what is needed and who can grant it; a refusal that names no gate is relayed in
its own words; rule 21 says when a refusal is final.

Behavioural rule 22 covers an interactive turn: lead with the answer; use the
agent's own tools before asking a question, and never ask the person for facts
the platform holds (tenants, companies, agents, links, lists); say once, in one
sentence, what cannot be seen and then report what can; and say how old a
record is when that matters, never presenting an old record as current. Rule 13
keeps asking for intent only: what the person wants, not facts the agent can
look up.

A direct call to a tool the agent is granted but that a deferred turn left out
of its schemas is refused with gate `policy`, name `deferred`, and the unlock
to call it through `tool_call`; only a tool outside the grant gets the
`allowlist` refusal naming `tools_allowed`.

The repeat guard's `refused: true` (an identical call run too many times) has
no `gate` on purpose: it asks for a different call, not a person.

A handler that refuses builds its payload with
`robothor.engine.refusal.refusal()`.

### What an agent is told it can do

Every agent's system prompt carries
a "What you can do here" block after its instruction and bootstrap files: the
capabilities its granted tools give it (`exec`, `write_files`, `git_pr`,
`coding_jobs`, `browser`, `spawn`, `vault_set`, `send_mail`, and `host_exec`
and `operator_access` for `main`), and for each one it lacks, the gate and the
unlock (a manifest key, or a setting such as `ROBOTHOR_CODING_REPO_ROOTS` or
`ROBOTHOR_HOST_EXEC_SOCKET`).
`vault_set` is listed as available when the manifest declares
`credentials: operator` under `v2:`, or, for the default chat agent, in an
owner's or admin's own chat where the build has credential intake. Coding jobs
are available when `ROBOTHOR_CODING_REPO_ROOTS` is set, or a coding workspace
is. Credential intake and the coding workspace (`ROBOTHOR_CODING_WORKSPACE`)
count only in a build that has them: the block asks the vault handler and the
coding settings, not the environment, so a variable this build does not read is
never offered as a fix. The block tells the agent to relay a refusal's gate and
unlock, since every refusal carries them.
It reads only the manifest and the engine's settings, so it is the same on every
turn of a conversation and the prompt prefix stays cacheable; a settings change
that alters it rebuilds the prompt. `genus doctor --category capabilities
--agent <id>` prints the same assessment, plus the two facts the prompt leaves
to call time: whether `GITHUB_TOKEN` resolves and whether the Claude Code CLI is
installed.

### `read_file` — documents, not just text

`read_file` returns a text file as it is, and turns the common document formats
into text: PDF (pypdf; the `pdftotext` command, when installed, is tried
instead if pypdf is missing, raises on a malformed file or finds no text),
Word `.docx` and macro-enabled `.docm` (headings, clause and list numbers,
tables, notes, comments, page headers and footers, as they stand with tracked
changes accepted; macros are never run), Excel `.xlsx` / `.xlsm` (every sheet,
rows tab-separated, capped per sheet; percentages, currencies and dates as the
sheet shows them, a formula with no stored result as the formula, comments under
their sheet) and
PowerPoint `.pptx` / `.pptm` (titles, bullets, tables and chart numbers per
slide, including grouped shapes, with speaker notes). The value of a merged
table cell is repeated in each cell it covers, struck-out text stands between
`~~` marks, ticked and unticked boxes differ, and hidden sheets, rows and
columns are marked. A PDF page whose words line up in columns comes back as
tab-separated rows; the second line of a wrapped cell is a row of its own, under
its column. A row whose columns are not certain comes without tabs, so that no amount
stands under a wrong heading. Filled-in form fields are listed with their own name
and the stored answer, tick boxes and options as `☑` or `☐`; the words beside a
field are added when it is clear that they belong to it. Text set sideways or right to
left is read, and a line says that its columns may be lost. A page that is
scanned, damaged or without text is named instead of left out. A damaged part
(a chart, a comment, a paragraph) is replaced by `[Not read: ...]` and the rest is
still read. What was not read (pictures, slide comments) is said in a `[Note: ...]` at the end. A
password-protected file, or one that unpacks to an unreasonable size, is an
error that says so. Extraction stops once the 50,000-character cap is reached, so a long
document is not parsed whole: such a result ends with an
`[... extraction stopped at ...]` note and carries `"truncated": true`, and its
`chars` is the length returned, not the document's. The result carries a
`format` field. An image returns a
pointer to `view_image`; any other binary file returns its size and guessed MIME
type instead of a decode error. Telegram attachments in these formats are
extracted into the agent's first turn by the same code
(`robothor/engine/file_extract.py`). Secret-path refusals run first, unchanged.
A directory is not an error: `read_file` returns its entries (as
`list_directory` does, unfiltered) with `"is_directory": true` and a note to
read one of them.

---

## How search ranks

`tool_search` scores a tool on its name, its description and a **keyword
vocabulary** — the words a person uses, which are rarely the words a schema
uses. Nobody asks to "search Gmail messages"; they ask to "check my email".

* A keyword hit counts as much as a hit on the tool's own name, with one
  exception: the query's **head**, its last content word that is not a verb
  ("tasks" in "the five most urgent open tasks"), scores a tool named for it
  at the weight of the query's rarest word. Rare words count for more, so
  without this a tool whose keywords said "open" (a pull request) ranked above
  every `*_task` tool.
* A verb ("read", "check", "cancel") only earns its routing bonus for a tool
  whose vocabulary mentions the **object** the query named. That is what keeps
  `read_file` behind Gmail for "read my emails".
* On an equal score an opt-in tool (`OPT_IN_TOOLS`: the coding driver,
  review posting, ticket writes, `run_workflow`) ranks below a plain one.
* Ties break on keyword coverage, then name. They used to break alphabetically,
  which is how `browser` came first for "check my email".
* The description comes back **whole**. It used to be cut at 200 characters,
  and `gws_gmail_reply`'s decisive sentence started at 199.

The vocabulary lives in `robothor/engine/tools/keywords.py`, one table keyed by
registered tool name. It never reaches the model's request body: `keywords`,
`when_to_use` and `rank_bias` are stripped before a schema is advertised,
because they are not part of the function-schema contract.

---

## The doctor checks

```bash
genus doctor --category agents
genus doctor --category tools
genus doctor --category calendar
genus doctor --category capabilities --agent main
```

**`agents.tools_named_but_not_granted`** — for each agent, the registered tool
names that appear in its instruction and bootstrap files but are absent from
`tools_allowed`, plus `tools_allowed` entries that resolve to no registered
schema. Both halves are silent in production: the agent cannot see its own
manifest, so a tool it was told to use simply stops working and it finds
another way; and an unresolvable name is dropped after one journald warning.
Results name agents and tools, never instruction text. "Registered" means a
built-in, an adapter route, or a tool a loaded plugin declares; a disabled or
failed plugin's tools still resolve to nothing.

**`tools.deferred_tools_reachable`** — every `tools_allowed` entry is either
in the always-loaded core or registered with words `tool_search` can match
(an adapter tool counts by its name, since its schema is only known once the
engine connects), and every registered schema — built-in or plugin — has at
least one searchable word in its name, description or `keywords`. A granted
tool that fails this is one a deferred agent can never reach.

**`calendar.operator_calendar_writable`** (required, and skipped entirely on an
instance where no agent holds a calendar tool) — the instance's Google account
lists the operator's calendar with `accessRole` `owner` or `writer`. Without it
every event an agent creates lands on the assistant's own calendar while
looking like a success. The fix is in the operator's Google Calendar: share it
with this instance's account, "Make changes to events". On a Microsoft 365
instance (`ROBOTHOR_WORKSPACE_PROVIDER=microsoft365`) it passes with a note
instead: the owner's Exchange calendar is checked by
`workspace.m365_connection` (see [Microsoft 365](workspace/microsoft365.md)).

**`sandbox.runtime`** and **`sandbox.policy`** (`genus doctor --category
sandbox`) — whether a container runtime answers on this engine, and for each
agent holding `exec`, where its commands would run for an owner and for a member
(`sandbox`, `host`, `host (degraded)`, `refuse`, or `run fails` with the
playground off). Neither fails on its own: an instance with no podman is not
broken unless an agent asks for a container.

**`tools.exec_allowlist_bypasses_denied_tool`** — an `exec_allowlist` regex
that admits a Google CLI (`gog gmail send`, `gws calendar events insert`) for
an agent whose `tools_denied` names the native tool for the same action. The
denial reads as a policy and is not one: the same account is reached through
`exec`, past the do-not-contact check, the duplicate-reply guard, the threading
and the benchmark gate.

**`tools.inability_copy`** — instruction text that tells the agent it cannot
do something ("I cannot …", "You can't …" at the start of a sentence or list
item, outside code fences and HTML comments). The agent repeats such a line to
the person whether or not it holds the tool, and it outlives the restriction it
described. Say why and what unlocks it instead, or leave the gate to the
engine, whose refusals name it.

**`capabilities.agent`** (info) — one row per `<agent>:<capability>`: a pass
for what the agent can do, a fail naming the gate and the unlock for what it
cannot. Not a verdict on the instance; it is where to look when an agent says it
cannot do something the person expected. `--agent <id>` reports one agent.

**`capabilities.remote_tools`** (recommended) — when the tenant has child
tenants, fails for each agent that uses the
remote tools (`main`, and any agent granted `org_tools`, `org_tool_read` or
`org_tool_write`) which the bridge's `agent_capabilities.json` lists without
`"GET /api/org/remote/*"` and `"POST /api/org/remote/call"` in its
`bridge_endpoints`, naming the file and the patterns to add. An agent the file
does not list passes: the remote routes are authorised by the `org:remote`
scope.

### Autonomy first

Genus OS runs agents **autonomously**. That is the default and the design: an
agent holds the tools its manifest grants and uses them without asking. When an
agent lacks a permission it needs, the remedy is to grant it or give it another
route — never to put a person in front of it. Neither check below is telling
you to add a gate.

The approval gate is a real feature and turning it on is one manifest edit, per
agent, for the tools that agent chooses:

```yaml
v2:
  guardrails: [human_approval]
  human_approval_tools: [issue_refund]
```

Use it for an **irreversible external action** — a refund, a payment, a
deletion in someone else's system — where a wrong call cannot be taken back.
That is a small list on most instances. Putting it in front of ordinary work
costs a run: on an unattended schedule nobody answers, the call waits out
`human_approval_timeout` and is then denied, so the agent does nothing and the
operator gets a prompt per item.

Two checks report on it, because the two halves have different owners.

**`agents.approval_gate_available`** (`info`, and it reports as a pass) — which
of the four record-deleting CRM tools — `delete_person`, `delete_company`,
`delete_note`, `delete_task` — an agent granted without declaring under
`v2.human_approval_tools` alongside `v2.guardrails: [human_approval]`, or
having exempted itself with `human_approval_fail_open: true`. A fact for the
record and a pointer to the keys above, not a gap: ungated is how the platform
runs. It shipped as `agents.destructive_tool_not_gated` at `recommended`, which
read as advice — and an instance took it, gated `delete_person` on a nightly
unattended hygiene scan, and every duplicate-contact delete asked a person,
timed out and was denied.

**Those four and nothing else.** It does not cover `gws_gmail_send`,
`write_file`, `exec` or `git_push`: naming those fired on 16 of the 16 stock
templates, because they are ordinary grants, and a check that fires on a clean
install is a check nobody reads. Outbound mail is NOT gated by this, and an
earlier version of this paragraph said it was. `gws_calendar_delete` and
`vault_delete` are irreversible too and are deliberately still outside the set —
adding them is a live question, not an oversight.

No engine setting changes this one: a tool the manifest never named cannot be
escalated whatever the flags say.

**`agents.approval_gate_not_armed`** (`info`) — the manifests asked for human
approval and the ENGINE is not enforcing it, so the declared gates do not
apply. `approval_mode()` needs BOTH `ROBOTHOR_APPROVAL_FAILCLOSED_ENABLED` and
`ROBOTHOR_APPROVAL_MODE=enforce`; `_enforcement_mode` returns `off` whenever
the first is falsy no matter what the mode says, so
`ROBOTHOR_APPROVAL_MODE=enforce` **alone is a no-op** — and the mode is the
name an operator reaches for. A manifest can read as carefully gated in review
and run ungated in production, which is the whole reason this check reads the
engine's settings as well as the files.

It is `info` and it reports as a **pass**, like the check above, and the result
says so in words: an unarmed gate is the default posture, not a gap. Severity
alone was not enough — at `info` it already could not mark the instance
`degraded`, but it still printed a red ✗ beside a sentence explaining that the
state is the default, and a reader resolves that contradiction in favour of the
glyph. `observe` is a
deliberate rung on a documented ladder and the Helm chart ships it: a chart
cannot guarantee an approver is wired, and `enforce` with none denies every
escalated call. The result names the promotion step for an instance that wants
it; `docs/runbooks/approval-enforce.md` in the repo has the full matrix and the
checklist. (Not linked: that runbook is in `mkdocs.yml`'s `exclude_docs`, so a
link here would 404 for a reader of the published site.)

Of the `agents.*`/`tools.*` checks, two are `recommended` — reported, never
fatal, but they do mark the instance `degraded` — and both approval checks are
`info` lines that report as passes, so running autonomously carries no red mark
anywhere. `calendar.operator_calendar_writable` is `required`: an instance that
cannot write the operator's calendar will silently do the wrong thing every
time.

### Reserving `requiresHuman` for money and signatures

`create_task` and `update_task` accept `requiresHuman: true`, which parks the
task on the operator. Left alone, agents use it for work they should do
themselves: a red build, "file the fix as a PR", "optimize agent X". An
instance that wants only money-moving or signature work to wait on a person
opts each agent in (or the whole fleet, via `_defaults.yaml`):

```yaml
v2:
  requires_human_tags: [payment, refund, wire, contract]
```

With the key set, both tools refuse `requiresHuman: true` on a task whose tags
include none of those (case-insensitive), and return an error instead of
silently dropping the flag, so the model acts on it:

> requires_human is reserved for tasks tagged payment, refund, wire, contract
> (money or signature). This is yours to do: do it, or assign it to an agent
> that can.

`update_task` judges the tags the task will carry after the call: the task's
current tags with this call's `tags`, `removeTags` and `addTags` applied (see
[Editing a task's tags](#editing-a-tasks-tags)). Clearing the flag is never
refused. Absent or empty = the platform default, no restriction. The floor is
enforced in the engine's tool handlers, which every agent run crosses; the
`robothor-memory` MCP server used by the operator's own Claude sessions has no
authenticated agent identity and stays unrestricted.

### Editing a task's tags

`update_task` takes three tag arguments. Use `addTags` / `removeTags` to change
a task's tags: they apply to the tags the task carries now, so the rest stay.
`tags` is the full list and replaces them.

| Argument | Effect |
|----------|--------|
| `addTags: [..]` | Appends each tag the task does not already carry |
| `removeTags: [..]` | Removes the named tags, and only those |
| `tags: [..]` | Replaces the task's tags with this list, engine-owned tags kept |

**Together** they apply in one order: `tags` (when sent) sets the base list,
then `removeTags` removes from it, then `addTags` appends to it. A tag named in
both `removeTags` and `addTags` ends up present. Order is kept and no tag is
listed twice; tags compare exactly, case included. The read and the write run
in one transaction holding the task's row lock, so two concurrent edits do not
lose each other's tags.

**Engine-owned tags** are tags the engine reads back: `escalation` and any tag
starting `case:` (how a repeat escalation finds the open task for its case).
A task that carries one keeps it through an agent's `tags` and `removeTags`.
Dropping one on purpose is for the operator or engine code that means to close
the loop by hand: the bridge's `PATCH /api/tasks/{id}` takes
`allowDroppingEngineTags: true`, and the DAL's `update_task` takes
`allow_dropping_engine_tags=True`. The agent tool and the MCP server do not
offer it. The set is defined once, in
`robothor/crm/task_tags.py` (`ENGINE_OWNED_TAGS`, `ENGINE_OWNED_TAG_PREFIXES`);
code that writes or matches those tags imports it from there.

A call that touches tags returns the task's tags after the edit and the
engine-owned tags it kept that it would otherwise have dropped:

```json
{"success": true, "id": "<task id>", "tags": ["thread", "escalation"], "kept_engine_tags": ["escalation"]}
```

A call without tag arguments returns `{"success": ..., "id": ...}` as before.
A tag argument that is not a list of strings is refused before anything is
written. The same tag arguments and result apply to the MCP server's
`update_task` and to the bridge's `PATCH /api/tasks/{id}`.

---

## Limits

`exec` caps what the MODEL sees at 4,000 characters of stdout and 2,000 of
stderr, and writes the whole stream to a file first — see [what you see of a
command's output](#exec-what-you-see-of-a-commands-output). Nothing below
changes that; this section is about the separate cap on what the DATABASE
keeps.

One tool result is capped at `MAX_TOOL_OUTPUT_CHARS` (4,000 characters) **when
it is persisted with the run step** — head-and-tail, with a marker in the
middle. It is not capped on the way to the model: nothing shortens that message
unless an agent sets `tool_offload_threshold`, which defaults to off.

Handlers still fit inside it, for two narrow reasons. Resume reads
`agent_run_checkpoints.messages` and persistent history reads
`chat_messages.message` — neither touches this column, and the run viewer names
the step columns it wants without `tool_output` among them. What does read it
back is `scripts/cleanup_benchmark_crm_debris.py`, which parses
`tool_output->>'id'` to find the CRM rows a benchmark left behind — a row cut
mid-JSON is debris it cannot identify, so cannot remove — and
`bench/wildclaw/run_one.py` when grading a run.

And a 3 MB email body is bad for the context window whether or not anything
truncates it on the way there. Cutting blind lands the hole wherever the
character count falls, which is why the stored record of every long email used
to be two halves of a base64 blob. A handler that caps itself keeps the
beginning and says `body_truncated`.

[`analyze_image`](#vision-view_image-and-analyze_image) is the other handler
that caps itself, and the reason its budget is 3,500 rather than a round
number: 200 rows of answers are tens of thousands of characters, so the result
keeps its totals and its first rows under this cap and writes the rest to a
file. What the agent reads is therefore also what the step row keeps —
including the per-image token and cost ledger, which a head-and-tail cut would
destroy.

## A2A (Agent-to-Agent) delegation

Four built-in tools implement [A2A v1.0](A2A.md) delegation between exposed
agents:

| Tool | Read-only? | What it does |
|---|---|---|
| `a2a_discover` | Yes | Lists exposed agents (`a2a.exposed: true`) and their advertised skills; filter by `tag`, `agent_id`, `tenant`, or `scope` (`local`, `org`, `federation`, `all`). `org` and `all` query granted cross-tenant agents via the Bridge. |
| `a2a_delegate` | No | Creates a durable A2A task for `target` (`<agent>`, `parent:<agent>`, or `<tenant>:<agent>`) with `message`, optional structured `data`, `skill`, `context_id`, `reference_task_ids`, `idempotency_key` (auto-generated if omitted), `data_classification`, and bounded `wait_seconds` (0–120). Timing out on `wait_seconds` returns the current `WORKING` task without cancelling background execution. |
| `a2a_reply` | No | Appends a turn to an existing A2A task (proxying through the Bridge automatically for outbound cross-tenant tasks). Callers use it to answer `TASK_STATE_INPUT_REQUIRED`; callees use it with `state="TASK_STATE_INPUT_REQUIRED"` to request missing inputs mid-run. |
| `a2a_task_status` | Yes unless `cancel=true` | Returns the task's current state, message history, and artifacts (proxying through the Bridge for outbound cross-tenant tasks). Passing `cancel=true` aborts an in-flight task and transitions it to `TASK_STATE_CANCELED`. |

### Choosing between `a2a_delegate`, `spawn_agent`, `create_task`, and `escalate_case`

Pick the delegation mechanism that matches the lifecycle and contract you need:

| You want | Use | Why |
|---|---|---|
| Durable, typed handoff to an exposed specialist agent with artifacts, idempotency, or multi-turn `INPUT_REQUIRED` back-and-forth | `a2a_delegate` (+ `a2a_reply`, `a2a_task_status`) | Persisted in `a2a_tasks` with an explicit state machine, structured artifacts, idempotency keys, and `a2a:task.updated` wake hooks. |
| Fast in-tree sub-task inside the same run's budget and nesting tree | `spawn_agent` / `spawn_agents` | Shares the parent run's budget, cancellation, and trace tree; lightweight fan-out without a separate A2A contract. |
| Tracked backlog work item visible to operators or scheduled worker loops | `create_task` | Lives on the CRM task board for asynchronous triage, planning beats, or human review (`requiresHuman: true`). |
| Hand off an incident or policy exception to the manifest's designated escalation owner | `escalate_case` | Routes directly to `escalates_to` with standardized `escalation` tagging and operator visibility. |

## See also

* [Agents](enterprise/04-agents.md) — manifests, and what an agent is allowed
  to do.
* [Benchmark sandbox](runbooks/BENCHMARK_SANDBOX.md) — what a graded run may
  touch.
* `docs/agents/INSTRUCTION_CONTRACT.md` in the repository — what an agent's
  instruction file may say, tools included.

## Personal accounts, applications and purchases

Use `browser(action="autonomy", request={kind:"status"})` for tasks that consume
personal profile, login, document, authenticator or payment resources. This
mode uses native-vault references and standing grants; a covered action does
not need another approval. Use ordinary browser navigation for public research
and nonsecret interaction. Ordinary `act` also supports `check` and workspace
file `upload`; protected documents should use resource references.

Status includes available resource field names and enrollment provenance.
`request={kind:"procedures", origin, action}` finds recent successful templates
for the same owner and agent. Inspect the current page and prepare a new operation;
saved procedures do not supply authority or bypass current price/resource checks.
Inspection discovers fields, narrow billing terms and direct child frame bindings;
foreign frames require explicit authority and credentials match the frame origin.
Use `terms_frame_selector` and `terms_frame_origin` when all checkout terms are
inside an authorized frame. Prepare an operation, inspect its fields, execute the resource-bound plan, and
check confirmation. A `validation_required` result provides native constraint
flags before protected input; correct the plan and reuse the reserved operation.
An uncertain submission must be reconciled before any
retry. See [Personal autonomous execution](AUTONOMOUS_EXECUTION.md) for setup,
verification, plan fields, spending limits and current integration boundaries.

An execution plan can omit both success fields to discover a new affirmative
completion message for its action. Discovery recognizes bounded English phrases;
welcome/pending/error text does not establish success. Verification links and
reconciliation require specific confirmation selectors and text.

Recurring `browser(action="autonomy")` proposals require `recurrence` dates and
intervals, with corresponding visible-term selectors in the execution plan.
`status.spending` reports calendar-month projections, including future free-trial
renewals. See [Personal autonomous execution](AUTONOMOUS_EXECUTION.md).

For a missing private input during a delegated browser task, request
`browser(action="autonomy", request={"kind":"enrollment_link", "enrollment":{"kind":"credential", "origin":"https://example.com"}})`.
Return its `setup_url` (or relative `setup_path`) to the user. The authenticated,
owner-bound link expires in 15 minutes; passwords, documents and card values
belong on that enrollment page and must not be placed in tool arguments.
See [private input enrollment](AUTONOMOUS_EXECUTION.md#private-input-enrollment).

A personal grant may contain `allowed_purposes`. When it is nonempty, use the
matching granted purpose verbatim in the browser autonomy proposal. Purpose
matching is whole-text, case-insensitive matching; a website cannot change the
prepared purpose or expand the grant. Empty purpose lists preserve broad standing
authority. See [purposes and shared spending decisions](AUTONOMOUS_EXECUTION.md#purposes-and-shared-spending-decisions).

The protected autonomous browser now stores encrypted submission observations
for the linked owner to inspect on Account → Personal automation. They are
visible-text observations with explicit coverage, not a signature or a substitute
for inspecting linked legal documents. Agent results remain reference-only;
private snapshot retrieval rejects service identities. Capture stops after
transient verification-code entry. See
[Private submission observations](AUTONOMOUS_EXECUTION.md#private-submission-observations).

Protected inspection exposes `terms_links` with selectors and labels. Include
relevant public conditions in `plan.material_terms` (selector plus optional frame
binding). The broker captures selected HTML/plain-text documents without applicant
cookies or scripts, keeps their contents encrypted for the owner, and reads them
only from the grant's listed websites, its authorized frames or the operation's
own website -- any-website authority does not widen that, and an oversized
document is refused before it is parsed. A required selection that cannot be
captured returns `material_terms_unavailable` before filling; correct that selection on the same
operation rather than inventing consent or claiming to have read it. Unselected
links, authenticated documents and PDFs are not implicitly captured.
