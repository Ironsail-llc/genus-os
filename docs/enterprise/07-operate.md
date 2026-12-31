# 7. Operate it

Goal: know which page answers which question before you need one at three in
the morning.

## The doctor first, always

```bash
genus doctor
genus doctor --category database
genus doctor --only db.migrations
genus doctor --json
```

It is the single answer to "is this instance actually working?", and it is the
first thing to run for any report that starts with "something is wrong". `✗` is
a failure, `·` is a check that could not run, and **a skip is never a pass**.
Exit 1 means a `required` check failed; exit 2 means the doctor itself could
not run, which is a different problem.

The Helm's Health view serves the same report from the Bridge, offline and
memoised for thirty seconds behind a single-flight lock. That memoisation is
not laziness: online, every refresh would make a paid completion, a channel
call and a fork of a host script, so two operator tabs at thirty-second
intervals would be thousands of provider calls a day caused by a dashboard. The
three checks that cost money, leave the box or fork report themselves `skip`
with the reason. **Run the CLI when you need an answer taken just now.**

## Who can teach an agent

The dashboard checks your current owner or admin role each time you open,
change or restore standing instructions, skills, team knowledge or memory facts. Viewing an
earlier version requires the same access. When you work in another organization,
the Bridge checks that your home organization can still administer it.

An open draft does not preserve earlier permissions. If the Bridge cannot
confirm your current access, it refuses the request before sending anything
to the engine. Ask an administrator to check your role and the selected
organization before trying again.

## Team knowledge

An owner or admin opens **Workspace › Knowledge** to search the team's taught
documents, add or edit one, remove it, or restore an earlier version. A change
asks for a reason and shows who last changed the document, when and from which
surface. The page shows which agents the provider lists as consumers of this
collection, when that information is available. Matching documents can be
retrieved on those agents' next search. If somebody changed a document since
you opened it, the page shows its current title, body and audience beside
your draft. Unchanged draft fields adopt the latest values when you choose to
edit against that version. Restoring over an unsaved draft needs confirmation.
If the service is not configured, the page offers a refresh instead of editing
controls; a temporary load failure remains a retryable error. External
articles are read-only links to their source settings page. The Bridge checks
the role and acting tenant on every request; the sidebar alone is not the gate.

Genus provides a built-in collection when a plugin does not own it. Leave
**Staff only** off to share a document with agents. Staff-only and removed
documents stay out of agent searches. Use a distinctive title and put the
rule and its exceptions together. Keep the document short enough to fit in
the agent's recall budget. An article that cannot fit in full is skipped.

For the built-in collection, use **Check agent search**. Try the title
and then a question in your own words. The check uses saved shared text.
It shows the matching version and whether the whole article fits. When
there is no direct match, it checks a document search with room for three
suggestions. Asking for a single result can leave an ambiguous match out.
Give documents distinct titles if several have the same name.

An agent that searches remembered facts may see one direct match. When
it looks for team documents by topic, it can see up to three related
references. A reference
may cover a similar topic without answering the question. Check the wording
and version. Saving an article does not force an agent to search for it.

If the embedding service is busy, the save can succeed with only keyword
and title search. The engine periodically retries missing vectors for
current shared articles in its configured workspace. Restoring an earlier
version makes that text searchable again. A separately stored fact or
quotation stays in its own place until you correct it there.

Use [standing instructions](04-agents.md#standing-instructions) for words that
belong in one agent's prompt. Use [skills in the agent panel](04-agents.md#skills-in-the-agent-panel)
for an editable instance skill with history and restore.

## The Observe pages

Four screens over the Bridge, tabs of the Helm's **Admin** place, behind the
operator gate. (A member sees that place as **Status**, with Runs, Fleet and
Health.) The browser's
navigation is a convenience; the Bridge checks the caller's role on every
request regardless of what the page shows.

| Page | Answers | Who sees it |
|---|---|---|
| **Runs** and **Fleet** | What ran, when, what it delivered, which agents are scheduled and which are off | owner, admin |
| **Memory** | What the instance believes, what a forget would actually do, and corrections | owner, admin |
| **Audit** | Every audited event, plus the guardrail change log, with a CSV export | owner, admin, **auditor** |
| **Logs** | The organization's logs, error traces, monitors and recorded Datadog activity; for the root operator at home, also every organization's errors and firing monitors, and a unit's journal (**Server**), redacted | owner, admin, **auditor** (Organizations and Server: root owner, admin) |

**Memory.** Search, an entity filter, and an active/inactive/all switch.
Browsing pages with a cursor; searching does not, because a relevance ranking
has no place to resume from.

**Forget shows its consequences first.** The preview counts the named fact,
linked summaries, active episodes and insights. It shows how many other
archived inputs it can trace directly to the affected summaries. A nested
summary may have more inputs. The preview also lists memory blocks that
quote the text. A fact under twelve characters is too short for that
check. The page tells you when the check was skipped.

To withdraw an earlier value, choose **Inactive** or **All**. A replaced
fact can still have a **Forget** action. Check the preview before confirming.
The original keeps its end date. An independent replacement stays active.
Once the earlier value has been forgotten, the action disappears.

The counts describe the time of the preview. If a new summary appears
before confirmation, Genus also withdraws it when it depends on the same
fact. A change to the fact itself requires a new preview.

Forgetting sets an end date and retires linked generated content. A recorded
input to an insight counts even if the model left it out of the citations.
This can withdraw an insight that other facts still support. The page reports
how many linked summaries became inactive. Separately active facts and
original history remain. Earlier inputs folded into a withdrawn summary may
stop appearing in current recall. Genus rebuilds the generated part of
working context for shared facts. Manual notes and other blocks may still
quote the old text. Check them separately. Genus sets aside older notes with an
unclear source for [operator review](../memory-system.md#memory-blocks)
and keeps the current snapshot available. The audit record includes your
reason for the change.

**Edit corrects a fact and keeps the original.** Change the text, the entities
or both, and give a reason. The original goes into the fact's history before
the change, the audit record carries the fact id and your reason (never the
text), and the fact shows **Operator-confirmed** afterwards. An edit that would
duplicate another active fact is refused, and so is a text under 15
characters for most facts, because the nightly quality prune would retire it.
Changing the text or entities also retires linked generated content under
the same rules as forgetting.

The Memory page checks the version shown when you opened an edit or a Forget
preview. If someone changes that decision, refresh the list, compare the
current fact with your draft and select **Review current fact** before
retrying. Forget requires a new preview. Older clients that omit the version
can still make unconditional changes.

Changing the text refreshes the fact's search vector when the bridge can reach
the embedding provider; when it cannot, the card says **search index pending**
and search ranks the fact by its previous wording until it is re-indexed.

**Audit** has the audit log and the guardrail change log, and **Export CSV**
carries the same filters the table is showing, up to five thousand rows. Two
things to know before you hand one to a regulator: the export is
**appliance-wide**, because the audit table has no tenant column, so the tenant
in the filename names who exported it and not what is inside; and every cell is
sanitised, redacted and prefixed where a spreadsheet would evaluate it, so an
audit detail cannot become a formula or carry a credential off the box.

**Logs open on Datadog.** Each organization searches only its own lines in
the shared account, with personal data masked and every search audited; until
the keys and the organization's scope are set, the page says Datadog is not
connected yet. Tabs beside the search show the organization's error traces
(each opens as a tree of its spans), its monitors (firing only by default), and
the Datadog alerts and watch findings Genus recorded, each marked recorded, not
sent. A run's drawer links to its log lines, and the root operator at home sees
every organization's errors and firing monitors above the tabs. See
[the Logs page](../OBSERVABILITY.md#for-people-the-logs-page).

**The Server source needs journald**, and a container does not have it. Both routes answer
"not available on this deployment" with a 200 and a reason, and the page says
that in the Bridge's own words rather than showing an error — nothing is
broken. The page says the deployment writes its logs to standard output, to be
read with your cluster's log tool, and when `GENUS_LOGS_URL` (Helm value
`logs.url`) is set it offers **Open logs**, a link to where this deployment's
logs are viewed. Auto-refresh is hidden while journald is unavailable, and
Refresh asks again whether it is. Where journald is
present, the unit list is derived from the units the installer wrote, so a new
unit appears without a code change. Auto-refresh is off by default and beats
every ten seconds when on, because each read is one process on the box. The
filter applies to the **redacted** message — the pane cannot be used to confirm
a value it will not show you.

## Flags, and the observe-to-enforce ladder

**Settings › Flags** is every governed flag, its rungs, and the verdict: what
the control has done, and when it last did it. A change is live within seconds,
needs no restart, and records the reason you type beside it — that reason is
the row you will want in six weeks. The Bridge refuses a change whose reason
is blank or over 500 characters, and writes each change to the audit log as
`control.set`, with who made it, the flag, the new value and the reason.

If your session has ended, the page says so and offers **Sign in** instead of
showing flags it cannot read or change; it retries once first, so a refresh
that was already under way does not sign you out. A reload that fails clears
the flags from the screen rather than leaving the last good read beside the
error.

Every guardrail worth having goes up the same ladder:

| Rung | What it does | Leave it here until |
|---|---|---|
| `off` | Nothing | — |
| `observe` | Evaluates and records; changes no outcome | The evidence table has rows, and you have read what it would have done |
| `alert` | Records **and** pages, still without blocking | You believe the page is one an operator should act on |
| `enforce` | Acts | — |

**The rungs are per flag, and the Flags page is where you read them, not this
table.** Four rungs is the default shape; a few controls have three (no
`alert`, because they block nothing there would be anything to page about) and
a couple have two (`ROBOTHOR_DNC_MODE` is a compliance opt-out, so it has no
`off` at all). Setting a rung a flag does not honour is worse than being
refused — you would see it stored and get different behaviour — which is why
the platform keeps one list, `valid_values_for` in `robothor/flags/store.py`,
and the page renders that rather than a table someone typed.

Two rules learned the expensive way, and they are why this page exists:

1. **A quiet evidence table is not a passing control.** It is at least as
   likely to be a control that is not reaching its target at all. Before you
   promote anything, fire a real violation and watch it get caught. A green
   test suite has certified an inert control more than once here.
2. **Never verify a control from a log line it prints itself.** The line proves
   the code ran, not that it did anything. Look for the side effect.

Some controls ship a positive control of their own — a doctor check that
exercises the real path and fails against the old behaviour. Use it. That is
what it is for.

## Alerting

Alerts reach an operator over a channel, so they inherit everything on
[Channels](03-channels.md) — including the fact that a channel reporting
"configured" is not a channel that has delivered anything. Prove the path with
`genus channel verify` on the channel your pages go to, and do it again after
any credential change.

Two failure modes to design against, because both have happened:

- **On-box alerting is silent when the box is the problem.** Something outside
  the deployment has to notice that the deployment stopped speaking.
- **A delivery that returned an error is not a delivery.** Check the recorded
  `delivery_status`, not that the alerting code ran.

`genus doctor` in a scheduled job, with its exit code treated as the signal, is
the cheapest useful external check you can build.

## The benchmark rotation as a regression gate

If agent quality matters to you, measure it on a schedule rather than
noticing a regression through a complaint. Two rules:

- **Run it in the sandbox.** The harness runs real agents with real tools; run
  it against production data and it will take real actions. The
  [benchmark sandbox](../runbooks/BENCHMARK_SANDBOX.md) is the isolation that
  makes a benchmark safe to run at all, and it is not optional.
- **Compare like with like.** A harness that gives one system a longer budget,
  a different tool surface or a different prompt is measuring the harness.
  `docs/runbooks/BENCHMARK_HARNESS_FAIRNESS.md` in the repository is the
  fairness checklist, and the single most common cause of a surprising result
  is that the comparison was not fair.

Treat a single run as noise. Run-to-run variance is wide enough that one run
settles nothing, so it is the trend across runs that is the signal.

## Traces

Set the OTLP endpoint and the platform emits spans for agent runs, tool calls
and model calls into whatever you already run.
[Observability](../OBSERVABILITY.md) has what is emitted, the failure-mode
detectors, and — the section to read first — the difference between a run that
**ran**, a run that **delivered**, and a run that **completed** its objective.
Those are three different questions and a dashboard that conflates them will
tell you everything is fine.

## Where to look when something is wrong

For governed prospect research and outreach, open **Sales** and follow
[Sales intelligence](../SALES_INTELLIGENCE.md). Its deployment gates distinguish
automated contract tests from a verified live sales pilot.

In Sales, **Review imported practices** confirms customer identity matches;
**Inspect provider reads** shows failed imports and message reads, with a reason
required before retrying a repaired read. Each outbound message still has its
own approval.

Use **Repair customer match** for incorrect practice ownership. It requires a
separate review and holds both affected conversations while their corrected
context is reviewed.

| Symptom | Start here |
|---|---|
| Anything at all, first response | `genus doctor` |
| Nobody can sign in | `genus doctor --category secrets`, then [Identity](02-identity.md) — the classic cause is a sign-in secret present in one place and absent where the process reads |
| An agent is not running | Its `schedule.enabled`, then the Automations view, then Admin › Runs |
| An agent ran and nothing arrived | The run's `delivery_status`, then `genus channel verify <channel>` |
| A plugin stopped loading | `genus plugin doctor`, then the lockfile — a damaged one means every disable is off |
| The schema looks wrong | `genus migrate --status`. Read it; do not force anything |
| An agent lost a credential | `genus doctor --category secrets`, then [Secrets](05-secrets.md) |
| Answers got worse | The flags page: what changed, and when. Then the benchmark rotation |

The repository's own [Reading Guide](../READING_GUIDE.md) is the wider map, for
when the answer is in code rather than in a page.

You have now done the whole guide. Back to [the overview](00-overview.md).

Sales also accepts bounded research requests and provides **Review integration setup**
for credential-name readiness and reviewed mailbox/source configuration. Measured
reports keep incomplete or immature customer retention windows explicitly unknown.
