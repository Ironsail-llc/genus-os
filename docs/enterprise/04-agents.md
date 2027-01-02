# 4. Agents, skills and plugins

Goal: a fleet you chose, on schedules you chose, built from parts whose
provenance you can name.

## Three fields, in the browser

The fastest honest way to create an agent is the Helm's agent builder. Name,
description and department are the three fields; everything else has a default
you can change later, and the advanced drawer is where you change it now:

| Advanced field | What it decides |
|---|---|
| `model.primary` and `model.fallbacks` | Which model runs it, and what it falls back to. An ordered list, replaced wholesale when you edit it |
| `schedule` | Cron, heartbeat or worker. `schedule.enabled: false` is the stop switch |
| `delivery` | Which channel the agent reports on, and to whom. `none` is right for most workers — `delivery.line_filter` (a regex) delivers only matching lines, so an agent whose output is "these lines or nothing" never sends its narration |
| `tools_allowed` / `tools_denied` | The agent's tool surface. Start narrow |
| `instruction_file` | The markdown file that is the agent's actual instructions |

The builder scaffolds, validates, writes both files and calls the engine's
reconcile in one operation. A write answers with a `reconcile` block;
`applied: false` means the file is on disk and the engine has not picked it up
yet — the watchdog will, within five minutes.

All of this happens in the engine, the one component that mounts the
workspace; the Helm's API forwards to it, so no other component needs the
workspace volume. If the engine cannot be reached, the builder answers with an
error naming that, not an empty fleet.

**An edit is refused only for the errors it introduced.** Every edit is
validated twice, as the document was and as the edit leaves it, and the
difference decides the refusal. "A save must not break a manifest" and "a save
is gated on the manifest being unbroken" are different promises, and the second
locks you out exactly when you need in: an agent with a bad cron could
otherwise neither be repaired nor disabled, and disable is the stop control. A
pre-existing fault comes back in `pre_existing`, so "allowed through" never
reads as "blessed".

## Standing instructions

An agent's instruction file is the one it ships with, and for an agent a plugin
installed it is the plugin's: edit it in place and the next plugin update
either overwrites your change or stops reaching the agent. So the agent panel
shows it read-only, labelled as the instructions the agent ships with, and
gives you a **Standing instructions** box beneath it for your own words. To open
the panel, choose **Agents** in the menu and press **Edit** beside the agent.

You can also correct an agent without opening its panel: tell the main agent in
the chat what the agent did wrong. It looks at that run, rewrites the standing
instructions and says what it changed. If the change was wrong, ask for the
earlier text back or press Restore in the panel's History.

- They are kept per agent in `<workspace>/brain/agents/<id>.d/operator.md`.
- The engine adds them to the agent's prompt after the instruction file and
  every bootstrap file, under the heading "Standing instructions from the
  operator", from the agent's next run. Saving an empty box removes the
  section. An agent pinned to a fleet release keeps its pinned prompt, and
  the panel says so instead of promising the next run.
- If the instance folder `<workspace>/brain/agents` (or the agent's `<id>.d` folder) is a symbolic link, the
  engine does not read or write through it: the agent runs without them, and
  the panel says why and offers no save. Make it a real directory inside the
  workspace to use them.
- They hold up to 20,000 characters, and a save that would take the agent's
  whole prompt past the engine's limit is refused with the reason.
- Every save is kept, fifty deep, with who saved it and when. History shows the
  person's name and compares any version with the current text, and Restore
  saves it again. The first save can be undone too.
- If somebody saves while you have a draft open, the panel keeps your draft
  and refuses to overwrite the newer revision. This also applies if the other
  editor clears the text or restores the wording you started with. Check who
  saved it and when, then reread the latest revision before saving again.
- A text that was edited on the server or by a script is shown as changed
  outside Genus, with the time and without a name, and Restore undoes it.
- Plugin installs, updates and removals never touch them: a plugin that
  declares that path is refused before anything is installed. An agent's file
  tools and commands are refused them in the usual ways; what gets through all
  the same is shown as changed outside Genus.
- Owners and admins of the tenant may change them, on the page or by asking the
  main agent in a chat of their own. A member who asks is refused with the
  reason, and so is a request in a shared workspace or a group chat.
  Each save is in the audit log as
  `helm.agent_manifest.operator_instructions`, without the text.

For guidance that agents may find in a shared document when they search,
use [Workspace › Knowledge](07-operate.md#team-knowledge). The full file and
version details are in [Agent Builder](../AGENT_BUILDER.md#standing-instructions-from-the-operator).

## Skills in the agent panel

The agent panel lists the skills available to that agent and labels each one's
source. An instance skill can be edited there with a reason for the change;
History shows earlier text, author, date and reason, and Restore puts an earlier
version back after a comparison. A change takes effect when the agent next
reads the skill. The same instance skill may be used by other agents in the
tenant, so its panel says that the change can affect them too.

Bundled, plugin and managed skills are read-only in the panel. To correct one
agent's behavior, use its **Standing instructions** box above the skills; that
text is specific to the agent and survives plugin updates. The panel keeps a
draft when another operator saves first, shows the newer text, and requires a
review before saving from it. Skill text is limited to 10,000 characters, and
each edit or restore needs a short reason.
Switching skills or restoring over unsaved skill text asks before discarding
the draft; cancelling keeps the text, reason and comparison in place.

An agent pinned to a fleet release may keep its pinned prompt. The panel says
when a skill edit will apply through the current registry. Update the plugin's
source for a change to every consumer of a plugin skill. Use this agent's
standing instructions for a correction specific to it. Use
[Workspace › Knowledge](07-operate.md#team-knowledge) for shared documents
that agents can find when they search.

## Manifests are the source of truth

The browser is a convenience over files. What the engine runs is
`<workspace>/docs/agents/<id>.yaml` and the instruction file it names — both
instance data, both gitignored, both surviving every platform upgrade.

```bash
genus agent list
genus agent catalog
genus agent scaffold reporter --description "Weekly rollup for the leadership team"
genus agent install --preset standard
```

`minimal` is three agents with almost nothing scheduled; `standard` adds email
triage, calendar watch and briefings; `full` is the whole catalogue. The wizard
installs one of these, and so can you afterwards — the same code path either
way.

A hand edit still needs a reconcile before the new schedule fires: the Helm's
route does it for you, and the scheduler watchdog does it within five minutes
regardless. To check a manifest before you wait, the doctor's `manifests`
category reads every manifest in the workspace and reports the ones that will
not parse, break the schema, or use a deprecated key:

```bash
genus doctor --category manifests
```

(`python scripts/validate_agents.py --agent reporter` is the sharper tool, but
`scripts/` ships in the repository, not in the wheel — it is there for a
checkout, not for the install this guide describes.)

One agent can run differently per trigger. A `when:` clause names a trigger
type and the manifest fragment a run of that type gets on top of everything
else; any other run keeps the manifest and the fleet defaults as they are:

```yaml
when:
  - trigger_type: webchat
    overrides:
      model:
        primary: openai/gpt-6.2-sol
        service_tier: priority
```

The trigger types are `cron` (scheduled, heartbeat, worker and ambient runs),
`hook`, `event`, `manual`, `telegram`, `webchat`, `slack`, `workflow`,
`sub_agent`, `federation`, `webhook`, `ide`, `channel_event` and `channel`.

The manifest schema, the instruction-file contract, the model-tiering strategy
and worked multi-agent examples are in `docs/AGENT_BUILDER.md` in the
repository. It is not on this site yet: it still quotes one deployment's own
instance files as its examples.

## Schedules and run truth

An agent can be triggered three ways — cron, the heartbeat, or a worker queue —
and `schedule.enabled: false` silences all three at once while keeping the
manifest, the instructions and the schedule row. That is what lets the fleet
view show "off" rather than making a silenced agent look deleted.

Three different questions get three different answers, and confusing them is
the classic operational mistake:

| Question | Where it is answered |
|---|---|
| Did it **run**? | The run row exists |
| Did it **deliver**? | `delivery_status` on that run |
| Did it **complete** the objective? | The goal or task the run was for |

A run that errored still ran. A run that delivered still may have achieved
nothing. [Observability](../OBSERVABILITY.md) has the full distinction and the
Helm's Automations view, which shows one card per scheduled agent with its last
result.

## Pausing, running and rescheduling a workflow

Under **Automations**, each row of **Workflows** has buttons for an owner or
admin. A member does not see them, and the bridge and the engine refuse anyone
else's request.

- **Pause**: nothing starts the workflow until it is resumed, whether an event,
  its schedule, a chat, a button or the command line. A run that is going
  finishes. Events that arrive are kept, however many and however long. The row
  says who paused it and when, how many events wait and since when.
- **Resume**: each event that waited runs once, in the order they arrived, at
  the workflow's usual rate; events that arrive meanwhile run after them. A
  scheduled time that passed during the pause is not made up.
- **Run now**: starts one run. It runs as the workflow, exactly as on its
  schedule or for an event, not as you; **Runs** says who started it. There is
  no event behind it: a step that reads one finds it empty, so a workflow made
  for an event may fail. A paused workflow is not started, and neither is one
  that is already running and runs once at a time. The row says why in each
  case.
- **Schedule**: another cron expression and time zone for a workflow that has a
  schedule. It is checked before it is saved and holds at once: the workflow
  fires at the new time and no longer at the old one. **Back to the shipped
  schedule** removes it. A workflow whose file has no schedule cannot be given
  one here, and a schedule the deployment sets is only shown. If somebody
  changed the schedule while you had the form open, yours is not saved over
  it: the row says what it is now.

For a queued event, the engine records the run before it claims the event
or starts any step. If the database cannot confirm the new run, the event
stays in the queue. The worker releases its reservation and waits five
seconds before trying again. Check the workflow and run IDs in the engine
log if the queue stops moving. A lost database acknowledgement can leave
a pending run record even though no step started. This check only covers
the start of a queued run.

You can also ask for it in your chat with the main agent: "pause the order-flow
workflow", "run the nightly report at 7 in London time".

What you set is kept in `<workspace>/brain/workflows/`, apart from the
workflow's own file, so it survives a restart and a plugin update. Each change
is in the audit log, as `workflow.pause`, `workflow.resume`, `workflow.run`,
`workflow.reschedule` or `workflow.use_shipped_schedule`.

## Checking a workflow after approval

Run `robothor engine workflow pending` to see open questions and, separately,
decisions held for review. Each list shows up to 100 entries. A recorded
answer confirms the decision. Check **Runs** to see how far the work got.

Genus saves the question with the waiting step. A worker can continue the
run from that step, even after a restart. A failed attempt that succeeded
on retry stays in the history without making the run fail.

If a previous worker might already have acted, or the waiting step is
missing, Genus can hold the decision. Match the run and step IDs to the
recorded steps. Check whether the destination actually received any action.
Do not approve again or restart the whole workflow to clear the hold.
Escalate uncertain work to the operator responsible for that action.

**Upgrading.** Apply migration 208 before the new engines start. For each
workspace, stop the old engine and any command-line approval workers
before allowing a new one to pick up work. Older processes ignore the
claim. Keep the same separation on rollback. Review held decisions before
running an older version, which lacks this check.

**If a worker stops.** The engine records when a worker takes a decision.
It writes a second marker before continuing. At startup a new worker can
take over a decision that has only the first marker. The original worker
then loses the right to continue. Once the second marker is present,
inspect the actual effects even if no later step appears in **Runs**.
A cancelled continuation can appear under held decisions immediately.
If the worker died, the run can still show as running until the cleanup
pass times it out after two hours. Check held decisions again then.

For waits longer than the duration field can represent, use the start and
finish times.

**Scheduled actions.** For local hook and cron workflows, a direct tool
step now records a protected write under the workflow's service identity.
An unconfirmed dispatch can block the same action in a later run. Check
the destination and reconcile that action before trying again. A
confirmed write does not block the next scheduled interval. For two
overlapping intervals with identical work, the second waits within its
tool deadline for the first to settle. If the outcome is still unknown,
it cannot send the action again.

A sweep is different. When a plugin's step names no person, message or
record (no arguments, or only on/off switches and a `limit`), each tick
finds its own work, so a tick that a timeout or a restart cut short does
not hold the next one. The next tick closes the interrupted one's record as
`superseded`. The plugin must keep its own
record of what it already did. A write the step makes through
another tool is recorded and protected on its own.

A configured retry after a command reports failure runs the command
again. A deliberate return to a browser step also gets a fresh response.
An interrupted command or browser action may already have changed the
destination, so check that outcome before repeating it. The built-in
review worker, intake poll and sales queue driver keep their own records
of pending work. Each tick checks the queue again instead of relying on
the previous tick's tool reply.

**Who acts after approval.** When a workflow starts under its own
service account, Genus keeps that account and its recorded service role
across the wait. Genus checks current grants when it calls a tool.
Revoking a grant while the workflow waits takes effect even if the
operator approves. The person who approves grants no additional permissions.

A direct caller may lack a recorded service role. Older manual, agent and
fleet runs can also lack an account record. A simple sequence of local
transforms or no-ops can still finish. If the next step needs a tool, an
agent or a routing decision, check the run and any earlier actions before
starting a replacement.

**When a source changes while you decide.** Before using saved results
after approval, Genus checks the memory rows, team articles, standing
instructions and skills used in completed steps against their current
versions. This includes results read by an agent in a manual, API or
fleet run. Genus does not repeat the completed search or agent step.

A changed fact, a withdrawn article or a missing skill can stop the run.
If a saved fact now conflicts with another current fact the workflow can
read, the workflow stops even if the original text has stayed the same.
Resolve the dispute and check earlier actions before restarting.
An edit followed by a restore can also change the recorded version.
A change in a fact's confidence alone does not count as a correction.
Some saved results lack enough evidence to check. An empty search,
a child agent's answer, a read from an external provider or an older
step without a source version can all stop a continuation.

**Rejection and expiry.** A rejection or expiry that ends the workflow
can finish even if the evidence changed. A branch that sends a message
or reads a previous step still needs valid evidence. An expiry configured
to approve follows the same rules as an explicit approval.

**Removed checkpoint values.** For any trigger, a step that could use a
secret removed from the checkpoint cannot safely continue. This applies
even when the missing value looks unrelated to the action. A sequence
of fixed acknowledgements or no-ops can finish after rejection. It
can also finish on manual, API and fleet runs when it needs no saved
values. Local hook and cron approvals keep the stricter check even for
a fixed reply.

Check **Runs** for the failure and review the latest sources. Confirm
which actions already reached their destinations before starting a
replacement.

**Upgrade and rollback.** Run `robothor engine workflow pending` and
review pending decisions first. Stop older workers from picking up
approvals before allowing new workers to continue them. An older
worker can still act on a withdrawn fact even when a newer worker
saved the checkpoint. If you roll back, reconcile open decisions before
turning approval processing back on.

## Changing a workflow

A workflow is a text: what starts it, its steps, and what each step tells an
agent. An owner or admin changes that text from the workflow's row under
**Automations**. The file it ships with stays as it is, and a member sees none
of this.

- **Edit** opens the text, and **Save** puts it in use from the next run. A run
  in progress finishes on the text it began with. The row then says who edited
  the workflow and when.
- A text that would not run, or not as it says, is not saved: a colon is missing,
  for example, or a step it goes to is not there. The page says why and goes to
  the line, where there is one to name; the workflow keeps running as it was. An
  event from a stream the engine does not read yet is refused as well, because
  that needs a restart. What may be right is saved and named beside the text: a
  tool that is not installed, for example, or steps that go round in a circle.
- **History** lists the versions, fifty at most, with who saved each one, when,
  and what they asked for if they did it in the chat. **Compare** shows what
  going back to a version would change, and **Restore this version** does it.
- **Compare with the shipped version** shows what giving up your edit would
  change, and **Use the shipped version** does it. An update never replaces an
  edit: the row says that a newer shipped version has come, and you decide. It
  goes on saying so when you restore a version from before that update.
- If somebody else saved while you had the text open, nothing is saved over
  theirs: the page says who it was and shows both texts. What you typed stays
  in the box then, as it does after a refusal, after a lost connection and when
  you close the text and open it again. Reloading the page drops it.
- A text that no longer loads, because its file was changed by hand or by a
  newer release, holds the workflow: nothing starts it and its events wait. The
  row says why and offers **Edit** until the text is put right.
- A workflow the deployment sets has **Show text** in place of **Edit**.

You can also ask the main agent for a change in your own chat; it is in the
history under your name. Where an edited workflow has another schedule set on
its row, the form there offers **Back to the schedule in its text**.

The edits and their history are kept in `<workspace>/brain/workflows/`. The
audit log has each change as `workflow.edit`, `workflow.restore` or
`workflow.use_shipped`, without the text.

## What an agent knows about where it is

Every interactive turn, and every scheduled run that builds a preamble, carries
an `--- ORGANISATION ---` block: this tenant's id and display name, its parent,
each child tenant the conversation may reach, and one line on what it may do
there. An owner or admin reaches the children; a member sees only their own
tenant. The display name is the tenant's `displayName`, so give the tenant a
real one (`genus doctor` warns under `identity.tenant_name` when it is still a
placeholder). The operator-facing `main` agent also starts a conversation with a
`--- FLEET ROSTER ---`: each agent with its schedule state (enabled, cron, last
status).

## Skills

A skill is a markdown instruction bundle an agent can load on demand: the
procedure for one recurring job, written once, in the agent's own workspace.
Skills travel with the agent when you export it. Keep them small and specific —
a skill that tries to cover three jobs is one an agent applies to the wrong
one.

## Sharing an agent as a bundle

An agent is portable. `genus agent export` writes a bundle carrying the
manifest, the instruction file, every skill it references, and a `bundle.yaml`
naming what the agent *requires*: plugins, adapters, secrets and skills, each
file with its sha256.

```bash
genus agent export reporter --out ./reporter.tar.gz
genus agent install ./reporter.tar.gz
genus agent install https://example.com/reporter.tar.gz --sha256 abcdef --yes
genus agent install ./reporter.tar.gz --id reporter-eu --strict
```

Two properties make this safe enough to send to another company:

- **A credential literal anywhere in an export is a hard failure.** Not a
  warning — the export exits non-zero, names the file and line, and writes
  nothing. Adapter values are collapsed to `${NAME}` and listed under
  `requires.secrets`, so the recipient is told what to supply rather than
  handed what you had.
- **Install previews before it installs.** You see the plan — what it needs,
  what is missing, what it will write — and `--yes` is the separate decision.
  `--strict` refuses unless every requirement is already satisfied.

A URL install requires `--sha256`. The Helm offers the same export as a Share
button. The bundle format and what `requires` checks are in section 8a of
`docs/AGENT_BUILDER.md` in the repository.

## Plugins

Everything that is not the deterministic core is a plugin: tools, models,
scheduled jobs, operator commands, sandboxes, channels, named services. In an
enterprise, three mechanisms matter more than the extension points.

**The registry is signed.** An index is Ed25519-signed over canonical JSON,
publisher keys are pinned in the platform or supplied per instance, and a
tampered byte, an unpinned key, a stale or future-dated index, a redirect off
its origin, or a name published by two publishers are each refused with a
sentence rather than a stack trace.

**The installer looks before it installs.** The wheel is streamed under a byte
cap and checked against its sha256 before anything opens it; the archive is read
under bounds — member count, total size, no links, path containment, no
duplicates; the manifest must match the index. A static scan then produces a
verdict:

| Verdict | What happens |
|---|---|
| `safe` | Installs |
| `review` | Installs only with your explicit acceptance of that exact plan |
| `blocked` | Never installs |

```bash
genus plugin install genus-hostinfo --dry-run
genus plugin install genus-hostinfo
genus plugin list
genus plugin info genus-hostinfo
genus plugin disable genus-hostinfo
genus plugin remove genus-hostinfo
```

**The lockfile is your record of the decision.** One row per distribution:
name, version, manifest sha256, verdict, enabled, groups, when it was recorded.
The loader consults it before it imports anything — a disabled row never runs
its module body, and a manifest whose digest no longer matches is refused until
you `genus plugin sync`. A distribution with no row loads as it always did, so
the lockfile is opt-in until the first sync.

```bash
genus plugin sync
genus plugin doctor
```

A damaged lockfile never blocks boot. It is reported, damage is counted, and
the rows that are still readable still govern — but understand what that
means: while the file is damaged, **every plugin you switched off is loading
again**. The Helm's Settings › Plugins page says exactly that rather than
implying something still governs.

The full extension-point reference, what the scanner can and cannot see, and
the Helm's install flow are in [Plugins](../PLUGINS.md).

Next: [Secrets](05-secrets.md) — the credentials all of this runs on.
