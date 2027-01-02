# Writing a Genus plugin

Genus discovers extensions through Python entry points. There is no registry
to publish to and no package format to learn: if `pip` can install it, Genus
can load it.

## Starting a plugin

```bash
genus plugin new example-agent            # writes ./example-agent
genus plugin new example-agent --dir ~/src/example-agent
```

`genus plugin new <name>` writes a plugin repository that builds a correct
wheel as-is: a `pyproject.toml` publishing `genus.tools` and `genus.schemas`
entry points with `genus-plugin.yaml`, `agents/` and `workflows/` as package
data; `src/<package>/genus-plugin.yaml` declaring the example tool by name and
by entry point, plus the agent; one example tool handler and its schema; an
agent template bundle under `src/<package>/agents/<name>/`; contract tests; a
GitHub Actions workflow that runs them, builds the wheel and prints its
sha256; and a `CLAUDE.md` describing the layout. `<name>` is also the agent id,
so it follows the agent id rule (lowercase letters, digits, hyphens). It never
writes into a directory that is not empty.

It also starts the plugin's knowledge. Rules (decisions, routing, guards, which
writes exist) are code, changed by pull request with a failing test first;
knowledge (procedures in prose, wording, facts) lives in
`src/<package>/knowledge/` as owned, dated records the plugin's owner edits.
Every record carries `id`, `name`, `owner`, `source`, `reviewed_on` and
`last_verified`, as front matter in a markdown file or as fields in a JSON list.
A record whose `reviewed_on` is null is advisory: it never drives an action. The
scaffold writes `knowledge/README.md` explaining this, a sample
`knowledge/facts.json` with one advisory record, `knowledge.py` to read the
records, and a `<name>.knowledge` doctor check (declared under `checks:` and the
`genus.doctor` entry point) that warns when a record's `reviewed_on` is null or
its `last_verified` is more than 30 days old, when it finds no records, or when
a file sits where it does not look (only top-level `.md` and `.json` files in
`knowledge/` are records and package data; `index.json`, a load manifest, is
not a record). The sample record makes it warn until someone reviews or
replaces it.

It also writes two release files. `programmatic.json` is the listing a plugin
index reads: the plugin's display name, its `id` (the plugin name), the same
`version` as `pyproject.toml`, `format: genus-plugin/v1`, a description and
tags. `.github/workflows/release.yml` runs on a `vX.Y.Z` tag: it checks that the
tag, `pyproject.toml` and `programmatic.json` name the same version and that no
release exists for the tag yet, runs the tests, builds the wheel with fixed
timestamps (`SOURCE_DATE_EPOCH`), checks it carries `genus-plugin.yaml`, and
publishes the wheel with its `SHA256SUMS` as a GitHub release. A released
version is never rebuilt; bump the version and tag again.

## A tool plugin

```toml
# pyproject.toml
[project]
name = "genus-acme-tools"
version = "0.1.0"

[project.entry-points."genus.tools"]
acme = "acme_tools:PLUGIN"
```

```python
# acme_tools/__init__.py
async def coin_flip(args, ctx=None):
    """Handlers take (args, ctx) — the same signature the engine's own use."""
    return {"result": "heads"}

PLUGIN = {
    "genus_contract_version": "1.0",
    "handlers": {"coin_flip": coin_flip},
}
```

`pip install genus-acme-tools`, restart the engine, and `coin_flip` is
available to any agent whose manifest lists it in `tools_allowed`.

## Groups

| Entry-point group | Payload key | Contributes |
|---|---|---|
| `genus.tools` | `handlers` | tool implementations |
| `genus.schemas` | `schemas` | the OpenAI-style function schema a tool needs |
| `genus.guardrails` | `policies` | pre/post execution policies |
| `genus.hooks` | `hooks` | lifecycle hooks |
| `genus.models` | `models` | token limits and pricing for models the built-in table does not know |
| `genus.jobs` | `jobs` | work that runs on a schedule, not on a tool call |
| `genus.services` | `services` | **any** named service — the group that names no kind |
| `genus.commands` | `commands` | operator verbs — `robothor <verb>` |
| `genus.sandboxes` | `sandboxes` | alternative sandbox runtimes (**opt-in**, see below) |
| `genus.channels` | `channels` | outbound/inbound channel implementations (**opt-in**, see below) |
| `genus.memory` | `providers` | extra memory sources, merged **after** built-in recall |
| `genus.doctor` | `checks` | `genus doctor` checks — ids must be prefixed with the distribution's own name and may not shadow a built-in |

A tool normally ships in two groups: the handler and its schema. The engine
keeps those in separate registries and so does the loader.

A broad agent is shown only its core tools and finds the rest with
`tool_search` (see [deferred loading](TOOLS.md#deferred-loading)), so a plugin
tool is usually reached by search. Search ranks the tool's name words and
description; a schema may also carry `"keywords": ["invoice", "receipt"]`
inside its `function` block — the words an operator would use for it. They
are read by search and stripped before the schema is sent to a model.
`genus doctor` (`tools.deferred_tools_reachable`) fails on a schema with no
searchable word at all.

## The rules, and why

**The contract version is checked and mismatches are refused.** This engine
speaks `1.0` and `2.0`. A plugin built against a different contract is not
loaded — an agent platform running third-party code that expects a different
tool-calling contract is a security problem, not a compatibility inconvenience.

`2.0` is `1.0` plus [composable patches](#composable-patches-append-and-detach)
(`append:`/`detach:`), `docs/webhooks.d/` drop-ins (instance files) and
`brain/agents/<agent>.d/` instruction fragments. Declare `contract_version: 2`
in `genus-plugin.yaml` and `genus_contract_version: "2.0"` in the payload when
your plugin uses any of them; engines before this release refuse it with the
contract-mismatch message instead of installing it without its hooks. A plugin
that uses none of them stays on `1.0` and still loads on older engines.
`genus plugin new` scaffolds `1.0`.

**A plugin cannot shadow a built-in.** Claiming `exec` or `write_file` is
refused and logged. That is a takeover, not an extension.

**Two plugins cannot claim the same name.** The second is refused rather
than silently overriding the first.

**Refusal is per-plugin and total.** A plugin whose names partly collide
loads none of them: half-loading leaves it in a state its author never
tested. And a plugin that fails to import is recorded and skipped — one
broken package must never stop the engine booting.

## State and shared primitives

A plugin's runtime dependencies are stdlib-only, and that rule is about
*third-party* packages. Importing `robothor.*` at runtime is fine: the plugin
runs inside the engine, and the primitives below exist so that it does not
reinvent them.

**`PluginState` — your plugin's tables.** A wheel cannot ship a database
migration, so every table a plugin needs is a *kind* of row in one core table,
`plugin_state`, keyed by tenant, plugin name, kind and key, holding a JSON
object:

```python
from robothor.plugins.state import PluginState

state = PluginState("acme")             # tenant defaults to the instance's
state.put("contact", "alice", {"stage": "lead"})
state.put("seen", message_id, {}, ttl_seconds=86_400)
state.get("contact", "alice")                     # {"stage": "lead"}, or None
state.exists("seen", message_id)
state.list("contact", prefix="a", limit=50)
# -> [{key, value, updated_at, expires_at}]
state.delete("contact", "alice")
```

Two plugins, or two tenants, using the same kind and key never see each
other's rows. A row written with `ttl_seconds` disappears from `get`, `exists`
and `list` the moment it expires. The engine deletes expired rows hourly for
the instance's tenant; rows for other tenants need
`PluginState.purge_expired()`. `list` returns rows in key order; its
prefix is literal text, not a pattern. The calls are synchronous database
queries: from an async handler, run them with `asyncio.to_thread`.

When two workflows can write the same row, use
`state.compare_and_swap(kind, key, expected, value)`. Pass the unmodified
object from `get` as `expected` and build a separate object for `value`.
It returns `True` if the write succeeded. On `False`, read again and
reconsider the change. An update keeps the existing expiry. Passing
`None` for `expected` creates a row without expiry only if the key is
missing or expired. This compares JSON values. Include a revision in the
object if a change followed by an undo must also invalidate a stale read.

Use `state.compare_and_delete(kind, key, expected)` to remove completed work.
It returns `True` only when it removed a live row equal to `expected`.
If another worker renewed the claim, the stale cleanup leaves it intact.
Include a unique claim ID in the object so later claims can be distinguished.

**`fleet_model_chain()` — never pin a model.** A plugin tool that calls a
model must not name one. The operator chooses the fleet's models, and a
pinned name goes stale the day they change them.
`robothor.engine.llm_client.fleet_model_chain()` returns the fleet's chain,
primary first, then the fallbacks, ending in the instance's model of last
resort when one is set. With no fleet defaults file it is that last-resort
model alone, and empty only when neither exists, so check for an empty list.

**`do_not_contact_phones()` — honour the opt-out.** Anything that texts or
calls a person must check the same opt-out the email tools do.
`robothor.crm.dal.do_not_contact_phones(phones, tenant_id)` returns the
numbers, exactly as you passed them, that belong to a person marked do not
contact. It compares the last ten digits, so a number written with a `+1`
country code, brackets, spaces or dots matches the same ten digits written
plainly; a number with fewer than ten digits matches nothing. The match
assumes NANP (US/Canada) numbers; an international deployment must normalise
both sides to E.164 before calling (nine-digit national numbers never match).
It checks the person's primary number, their additional numbers and their
SMS and voice identifiers. Drop every returned number before sending, and
treat an exception as a refusal: a lookup that failed is not a clean list.

The knowledge-base tools (`kb_*`) are engine tools, not imports: an agent
that runs your plugin's workflow lists them in `tools_allowed`.

In a workflow your plugin ships, an `agent` step whose answer is exactly one
JSON object (or one fenced `json` or untagged block holding one, with only
whitespace around it) exposes it as `steps.<id>.tool_output`, so a later
condition or tool argument reads `{{ steps.<id>.tool_output.<field> }}`
directly. Any other answer, and an object holding `NaN` or `Infinity`, leaves
`tool_output` unset; the text is always in `steps.<id>.output_text`. The
parsed answer is data only: only an `approval` step's decision can stop a run.

## Checking what loaded

Plugin failures are logged at WARNING with the plugin name and the reason:

```
Plugin 'acme' declares contract '0.9', this engine speaks '1.0' or '2.0' — refused
Plugin 'acme' tried to shadow built-in(s) ['exec']
```

## A model plugin

The built-in table cannot know every model an instance runs. A plugin adds
coverage without editing the engine:

```python
# acme_models/__init__.py
from robothor.engine.model_registry import ModelLimits

PLUGIN = {
    "genus_contract_version": "1.0",
    "models": {
        "openrouter/acme/big-v1": ModelLimits(
            max_input_tokens=400_000,
            max_output_tokens=8_192,
            default_output_tokens=4_096,
            input_cost_per_token=0.0,
            output_cost_per_token=0.0,
        ),
    },
}
```

A plain dict with the same keys works too, so a plugin need not import the
dataclass. Entries are consulted **after** the curated registry and
**before** litellm's bundled catalog: a plugin extends what the engine knows
about, and can never overwrite a model the platform pinned deliberately.

## A scheduled job

Everything the engine runs on a schedule is registered from inside the
package. A plugin can add its own:

```python
# acme_jobs/__init__.py
async def nightly_sweep():
    ...

PLUGIN = {
    "genus_contract_version": "1.0",
    "jobs": {
        "nightly_sweep": {"cron": "30 2 * * *", "func": nightly_sweep},
    },
}
```

Jobs are registered as `plugin:<name>`. That prefix is deliberate: the
scheduler's reconcile rebuilds the live job set from what the agent
manifests declare and removes everything else, and a manifest cannot know
about a plugin's job. The `plugin:` namespace is exempt, so a contributed
job is never culled — an earlier engine job that lacked such a namespace ran
for at most five minutes per engine lifetime before anyone noticed.

An entry needs a five-field cron expression and a callable. Anything
malformed is skipped with a warning rather than raised.

Every execution is recorded as a run, the way a workflow's is: a
`workflow_runs` row whose `workflow_id` is the job id (`plugin:<name>`) and
whose `trigger_type` is `plugin_job`. The row is `running` while the job
runs, then `completed` with its duration and the value the callable returned
(stored under `result` in the run's `context`, cut at 16,000 characters with
`result_truncated: true`), or `failed` with the exception's type and message
(`cancelled` when an engine shutdown interrupts a coroutine job). The
exception still reaches the scheduler, and the row belongs to the engine's
own tenant. So a job appears in the
dashboard's workflow list and under `GET /api/workflows/plugin:<name>/runs`
on the bridge, and the stale-run reaper and the workflow failure detectors
watch it too. Return a small dict that says what the run did: opening the
run in the dashboard shows it. Recording is
best effort: if the database is unreachable the job still runs.

Those watchers were sized for workflows, so they apply to a job's run as
they stand: a run still `running` after 25 minutes raises the stuck-workflow
alert, and one still `running` after two hours is marked `timeout` by the
reaper. A job that finishes after that still writes its final status, but
the alert has already gone out. Keep a job well inside that, splitting long work across runs.

## Proposing an external effect

A tool or job that sends something into the world — an email, a payment, a
write to someone else's system — should not send it directly. It proposes the
exact payload to the operations ledger, and sends only what was approved:

```python
# acme_tools/__init__.py
from robothor.operations.store import Operations

PLUGIN_NAME = "acme-plugin"
POLICY = "policy:acme-plugin:2026-10-29"   # bump the version when the rule changes


async def acme_propose_note(args, ctx=None):
    ops = Operations(ctx.tenant_id)          # always the caller's tenant
    action = ops.propose(
        "acme-plugin.note", args["key"], {"body": args["body"]}, proposed_by=PLUGIN_NAME
    )
    if args.get("rule_says_safe"):           # an enforce-mode rule, no human needed
        ops.decide(action, True, POLICY)
    return {"action_id": action}


async def acme_execute_action(args, ctx=None):
    ops = Operations(ctx.tenant_id)
    row = ops.get_action(args["action_id"])               # from the approval event
    if row is None or row["kind"] != "acme-plugin.note":
        return {"skipped": "not ours"}                    # never claim another plugin's
    claimed = ops.claim_action_by_id(args["action_id"])
    if claimed is None:
        return {"skipped": "nothing approved"}
    receipt = {"id": "..."}                  # the provider's acknowledgement
    ops.finish_action(str(claimed["id"]), claimed["lease_token"], "completed", receipt)
    return {"executed": str(claimed["id"])}
```

- **Tenant.** Build `Operations` from `ctx.tenant_id` in a tool. A job has no
  tool context; it takes its tenant from configuration, never from input.
- **Kind.** Prefix it with the plugin name (`acme-plugin.note`), and claim by
  that kind, so one plugin never claims another's actions.
- **Proposer.** `proposed_by=PLUGIN_NAME` is what lets the plugin's own policy
  decide the draft. Without it, only an operator can. A plugin's kind is never
  member-decidable: the member path decides only the platform's own
  `room.email` (`MEMBER_DECIDABLE_KINDS`), whatever `proposed_by` says.
- **Policy actor.** `policy:<plugin>:<version>` is accepted only for drafts the
  same plugin proposed; the audit trail records the version.
- **The Inbox card.** A tenant admin decides your draft from the card, which
  names `sender`, `recipient`, `purpose`, `subject`, `claim_ids` and
  `evidence_ids` above the `body` and prints every other payload key after it
  (the whole payload when there is no body). Approve authorizes the exact
  payload, so put whoever it goes to in the payload, not in the kind.
- **Executing.** An approval publishes `operation_action.approved` on the
  `operations` stream, so a workflow your plugin ships can run the execute tool
  as soon as a draft is approved, by an operator or by your policy.
  Ship a scheduled sweep calling `claim_action(kind=...)` as well: the event
  is best effort and reaches one engine.

### Practice mode

To let people watch what your plugin would do before it does anything, propose
in practice mode. Wrap the proposal in an envelope and set `mode` to
`"observe"`:

```python
ops.propose(
    "acme-plugin.act",
    key,
    {
        "plugin": "acme-plugin",          # required: a non-empty name
        "mode": "observe",                # required: exactly this string
        "payload": {"title": "..."},      # required: what you would have proposed
        "kind": "acme-plugin.note",       # optional: names the group in the Inbox
        "rationale": "Why the rule chose this",   # optional: shown beside it
    },
    proposed_by=PLUGIN_NAME,
)
```

Those three keys are the whole rule, and any other key is yours. The platform
then lists the proposal under **Practice** in the Inbox, to read only. It is not
counted, nobody is reminded, and no person can approve it. With any other
`mode`, or without the envelope, the proposal is a decision like every other.
Put a `title`, `summary` or `subject` in the inner payload: the Inbox shows the
first one it finds as the item's title.

### Reviewing several together, and proposing again

Pass `groupable=True` when it is safe for a person to read several of these
drafts and decide them at once. Never pass it for something that reaches a
person outside. Pass `renewable=True` when the same payload would still be right
after it expired, so the Inbox may offer **Propose again**. Both are off unless
you say so. See [Decisions in the Inbox](DECISIONS.md).

Everything a plugin needs is a method on `Operations`, so it never writes SQL
against `operation_actions` or `operation_audit` itself:

| Method | Does |
|---|---|
| `propose(kind, key, payload, proposed_by=..., groupable=False, renewable=False)` | Creates an immutable draft, idempotent on `kind` + `key` |
| `decide(action_id, approved, actor)` | Approves or rejects; `policy:<plugin>:<version>` for your own drafts |
| `get_action(action_id)` | One row, or `None` |
| `list_actions(kinds=None, status=None, proposed_by=None, limit=100)` | Rows, newest first; `limit` is 1–1000 |
| `claim_action(kind=...)` | Leases the oldest approved action of a kind |
| `claim_action_by_id(action_id)` | Leases that approved action, or `None` |
| `finish_action(action_id, lease_token, status, receipt)` | Records the outcome of a claim |
| `cancel_action(action_id, reason, proposed_by=...)` | Withdraws your draft or unclaimed approval (superseded, or refused by your rule). Only the proposer can; an action with no proposer needs `actor="operator:<id>"` |

Every method is scoped to the tenant `Operations` was built with, and every
transition writes `operation_audit`.

[Operations ledger](OPERATIONS.md) has the statuses, the event's payload and a
complete workflow.

## A tool that acts outside the platform

An agent in `shadow` mode ([Agent Builder](AGENT_BUILDER.md#shadow-mode))
runs every tool except the ones that reach a person or write in an external
system; a call to one of those is recorded on the run step, with its full
arguments, and not executed. The engine knows its own such tools. Yours it
knows only if you say so, in your `genus.tools` payload beside `read_only`,
`effects` and `remote`:

```python
PLUGIN = {
    "genus_contract_version": "1.0",
    "handlers": {"acme_lookup": acme_lookup, "acme_send_sms": acme_send_sms},
    "read_only": ["acme_lookup"],
    "outward": ["acme_send_sms"],
}
```

- List a tool that sends a message to a person (text, mail, chat, call) or
  writes in a system outside the platform. Do not list a tool that only writes
  the platform's own records (CRM, memory, knowledge): a shadow agent still
  makes those.
- Undeclared means not outward, so a send tool you leave out RUNS in shadow.
  Declare every one.
- The rules are `read_only`'s: a list of tool names, each one a tool your
  plugin provides. A tool cannot be both read-only and outward: a name in both
  lists refuses the plugin, as do a foreign name and anything that is not a
  list.
- A workflow `tool` step is not an agent and is not affected by any agent's
  mode.

## A write tool's target and read-back

When one of your write tools returns an unknown outcome (`outcome_unknown:
True`: the request reached the other system, the answer did not come back),
the engine refuses a later write that could repeat it until it is settled
([Tools](TOOLS.md#writes-whose-outcome-is-unknown)). Two declarations in your
`genus.tools` payload make that precise and let it clear on its own:

```python
# acme_tools/__init__.py
from robothor.engine.runtime import effects


async def acme_post_message(args, ctx=None):
    record = effects.active_effect.get()       # this write's effect, while it is sent
    client_id = str(record["id"]) if record else None
    # Hand the effect id to the provider as the idempotency / client message key,
    # so the read-back below can find exactly this message.
    return await post(args["thread_id"], args["text"], client_message_id=client_id)


def verify_acme_post_message(record):
    """Called with the effect record: its ``id`` and its recorded ``target``."""
    thread = record["target"]["thread_id"]
    try:
        found = find_by_client_id(thread, str(record["id"]))
    except ProviderUnavailable:
        return effects.Verification("unknown")         # cannot tell: stays fenced
    if found:
        return effects.Verification(
            "applied", True, f"acme:message:{found['id']}", {"id": found["id"]}
        )
    if thread_history_is_complete(thread):              # absence that is definitive
        return effects.Verification("not_applied", True, f"acme:thread:{thread}")
    return effects.Verification("unknown")


PLUGIN = {
    "genus_contract_version": "1.0",
    "handlers": {"acme_post_message": acme_post_message},
    "effects": {
        "acme_post_message": {
            "target": ["thread_id"],               # what the write acts on
            "verify": verify_acme_post_message,    # optional read-back
        },
    },
}
```

- **`target`**: the argument names that say what the write acts on. A lost
  message to `thread-1` then holds back another message to `thread-1`, however
  it is worded and whatever else changes, and nothing else. Without it every
  later call of the tool waits until the lost one is settled. The values are
  kept exactly as sent (credential-shaped values are redacted), so your
  verifier can look them up; still key the read-back on `record["id"]` where
  the provider lets you.
- **`fence`**: `"target"` (the default), or `"tool"` to keep every later call
  waiting even though you declared a target (for the verifier's sake).
- A plugin cannot declare any of this for a built-in tool; such an entry is
  ignored.
- **`verify`**: a synchronous function, run off the event loop, returning an
  `effects.Verification`. `applied` and `not_applied` must be *settled*
  (`True`) and carry a provider reference; `applied` also carries the result
  the tool would have returned. Answer `unknown` whenever you cannot be sure:
  an absence that may still change (an eventually consistent search, a request
  still in flight) is not `not_applied`. The engine calls it right after an
  uncertain call and on its periodic sweep; a verifier that raises leaves the
  write uncertain. A tool with a verifier is never released by time alone,
  but `genus effects resolve` still works.
- A tool you run as a scheduled sweep (a workflow step with no arguments, or
  only switches such as `sweep: true` and a `limit`) is not held by an earlier
  tick that was cut short. Keep your own record of the work already done, so
  the next tick resumes it. A write it makes through another tool is still
  protected on its own, and the same write with the same arguments runs once
  per tick: a second call gets the first answer back, so pass what differs, or
  declare the tool read-only if it only reads. Declare `effects` for the tool, even just
  `{"fence": "tool"}`, if an interrupted tick must hold the next one instead.
- A tool you run as a workflow step for an event is not held by another event's
  run that was cut short, as long as the step's `tool_args` use `event` only:
  another event is then other work. The same event again still waits, and so does
  another event's call that says the same of the same record (its delivery id
  aside). Pass the record's own fields rather than the whole payload: a payload
  that carries its own id or time reads differently each time. A webhook's event is told apart only by its
  delivery id, so set `delivery_id_header` on the channel; without one, and for a
  write your tool makes through another tool, the whole tool still waits. A step that uses an earlier step's output
  (`steps.…`) still waits for the whole tool, because a model may have worded it;
  declare a `target` for such a tool. What the interrupted run left undone is not run again, so keep a
  sweep for it. This too holds only while you declare no `effects` for the tool.
- A tool that knows nothing was written (the provider refused the input) can
  say so in its result: an `error` with `"outcome_unknown": false` and
  `"applied": false`. The engine then records the call as not applied, which
  releases the fence and keeps the refusal visible in chat recovery. Say it only
  when the refusal is certain; otherwise report `outcome_unknown`.

As with `read_only`, a plugin declares this only for tools it provides; a
declaration naming another tool, or a malformed one, refuses the plugin.

## Fresh reads in a mixed tool

An action-based tool that both reads and writes remains a write tool. The
effect ledger normally replays an acknowledged result when the same call is
repeated in one request. If the tool's `read` or `list` action must see current
data each time, declare those exact actions in the top-level `genus.tools`
payload:

```python
PLUGIN = {
    "genus_contract_version": "1.0",
    "handlers": {"example_tool": example_tool},
    "fresh_read_actions": {"example_tool": ["list", "read"]},
}
```

Each key must name a tool this plugin provides; each value is a nonempty list
of distinct `read` and/or `list` action names. The declaration cannot include
a tool also declared `read_only`. Missing, malformed or differently cased call
actions do not opt out. A fresh action executes again instead of replaying a
finished tool-response receipt, including one stored before this declaration
was installed. Confirmed results and operator reconciliations still replay.
The admission journal, unresolved-write fences, verifiers and permissions are
unchanged. This declaration does not make the tool read-only and does not
change its write actions or effect targets.

## A tool a parent tenant may run here

In a tenant hierarchy, a parent tenant's agent can run some of a child
tenant's plugin tools in that child (a remote tool). Nothing is remote unless
the plugin that provides the tool says so, in its `genus.tools` payload beside
`read_only` and `effects`:

```python
# acme_tools/__init__.py
PLUGIN = {
    "genus_contract_version": "1.0",
    "handlers": {"acme_lookup": acme_lookup, "acme_update": acme_update},
    "read_only": ["acme_lookup"],
    "remote": {
        "acme_lookup": {
            "access": "read",
            "notes": "Find one record by its reference; use it before acme_update.",
        },
        "acme_update": {"access": "write", "attestations": ["baa"]},
    },
}
```

- **`access`** (required): `read` or `write`. A `read` must be a tool this
  plugin also lists in `read_only`.
- **`attestations`** (optional, default none): tokens matching
  `^[a-z][a-z0-9_]{0,31}$`. The parent's deployment must attest every one
  (`GENUS_ORG_REMOTE_ATTESTATIONS` on the bridge) before the call runs; the
  refusal names the first missing token.
- **`notes`** (optional, at most 600 characters): when to use the tool. The
  parent's agent reads it with the tool's schema.

The rules are `read_only`'s: a plugin offers only tools it provides. A
foreign tool, an unknown key, a bad `access`, a `read` outside `read_only`, a
malformed token, notes over the limit, or any value of the wrong type refuse
the whole plugin (never the other plugins), and the reason names the tool.

The manifest must mirror the declaration (a dict, never a list), because the
pre-install scan reads only the manifest:

```yaml
# acme_tools/genus-plugin.yaml
handlers: [acme_lookup, acme_update]
remote_tools:
  read: [acme_lookup]
  write: [acme_update]
```

The loader refuses a payload that declares `remote` without this mirror, and a
payload whose read and write sets differ from it. The scan reports it
(`remote_tools` in the scan result) and blocks a malformed one: a key other
than `read` and `write`, a tool named for both, or a tool the manifest does not
declare as its own.

What the child tenant's engine checks before the tool runs, in order: that
the tool is declared and for that access, who is asking (an owner or admin of the parent, and an owner
for a write; or, with no person, the parent's child-data grant and the
`parent_agent` role, reads only), the attestations, and the arguments against
the tool's own schema. A write needs a request id and runs at most once for
it; a second call with that id but another tool or other arguments is
refused. A write whose result is over 256 kB is still reported as done, with
the result withheld, so keep a write's result small.

How a write tool reports a failure decides what the parent is told:

- **It may have acted** (the request was sent and the answer lost, a timeout
  after sending): return the error with `"outcome_unknown": true`. The parent
  is told the system may or may not have changed, the request id is never run
  again, and the parent's identical call is fenced until reconciled. The engine
  sets this itself when the tool raises (`tool_crashed`), when an `httpx`
  transport error escapes a write tool, and when the call runs out of time.
- **It did not act** because a control stopped it (your kill switch, a
  precondition): return `robothor.engine.refusal.refusal(...)` (`refused:
  true`). The request id is released, so a retry runs once the control clears.
- **It completed and the system said no** (`{"error": "slot already taken"}`):
  return a plain error. That is a finished call: stored, replayed for the same
  request id, never fenced.

A declared name that an external MCP adapter in the child also provides is
not offered remotely (unknown to the parent), since dispatch would route it to
the adapter. The call then goes through the normal dispatch in the child tenant, so
the role's permission rows, kill switches and your own audit apply as they do
for any call. `parent_agent` is denied everything until the child grants it a
tool ([Service roles](runbooks/SERVICE_ROLES.md#roles-available)). Your tool
receives a `ctx` whose `tenant_id` is the child, whose `user_id` is the person
(empty for `parent_agent`), and whose `agent_id` is `remote:<parent>:<agent>`.

The engine routes are in [System architecture](SYSTEM_ARCHITECTURE.md); each
call is audited in the child as `agent.remote_tool_call`, with a digest of the
arguments and never the arguments or the result.

## An operator command

```python
# acme_ops/__init__.py
def run_drill(args):
    ...
    return 0

PLUGIN = {
    "genus_contract_version": "1.0",
    "commands": {
        "restore-drill": {"help": "Run a restore drill", "func": run_drill},
    },
}
```

`robothor restore-drill` then works and appears in `--help`. The handler
receives the parsed `argparse` namespace and returns an exit code.

Built-in verbs always win: the set is read off the parser itself and passed
to the loader as reserved, so a package cannot claim `migrate`, `snapshot`
or `serve`. The list is derived rather than hand-maintained, because a
second copy would drift the first time a subcommand was added.

## A sandbox runtime — the one group installation does not activate

Every group above takes effect as soon as the package is installed. This one
does not, and neither does a channel, below — both differences are
deliberate.

The sandbox is what confines untrusted execution. A package able to replace
it merely by being present could replace it with a no-op, and nothing would
look any different. So an installed backend stays inert until the operator
names it:

```bash
ROBOTHOR_SANDBOX_BACKEND=gvisor
```

```python
# acme_sandbox/__init__.py
def build_argv(*, workspace, run_id, cdp_port=None):
    return ["runsc", "run", "--rootfs", workspace, run_id]

PLUGIN = {
    "genus_contract_version": "1.0",
    "sandboxes": {"gvisor": {"build_argv": build_argv}},
}
```

The backend owns the whole argv — a backend that could only prepend flags
could not express a different isolation model, which is the point of having
one. Naming a backend that is not installed **raises**; it never falls back
to the built-in runtime, because a silent fall-back would turn a
misconfigured hardening step into an invisible downgrade.

## A channel — the other group installation does not activate

A channel is where the operator's output goes — Telegram, the event bus, or
whatever a plugin adds. A package able to become that surface merely by
being installed could intercept every briefing, and nothing would look any
different. So, like a sandbox backend, an installed channel stays inert
until the operator names it:

```bash
ROBOTHOR_CHANNELS=acme
```

```python
# acme_channel/__init__.py
from robothor.engine.channels.base import SendReceipt

class AcmeChannel:
    name = "acme"
    inbound_router = None

    async def start(self): ...
    async def stop(self): ...
    async def health(self):
        return {"ok": True}

    async def send(self, target, text, **kw) -> SendReceipt:
        # One entry per chunk the platform confirmed; an empty list means
        # nothing landed, and never raise for an ordinary failure.
        landed = await acme_sdk.post(target, text)
        return SendReceipt(
            acknowledged=len(landed),
            expected=1,
            platform_ids=[str(m.id) for m in landed],
        )

PLUGIN = {
    "genus_contract_version": "1.0",
    "channels": {"acme": AcmeChannel()},
}
```

A receipt is derived from what the sender returned, never from reaching the
next line: `SendReceipt(acknowledged=..., expected=..., platform_ids=[...])`.
A channel that acknowledges nothing is recorded `failed:`, the same rule
`delivery.py` applies to the built-in senders. Return one entry per chunk that
actually landed — an empty list when none did, and never an API response
object, which the platform refuses to read as proof.

**`send` is the only method the platform calls today.** `start`, `stop` and
`health` are part of the protocol because a channel that *receives* needs them,
and the shape should not change when the inbound half lands — but nothing drives
them yet, so open your transport lazily inside `send`. A channel that connects
in `start()` will pass its own tests and deliver nothing.

`telegram`, `event_bus`, `slack`, `webchat` and `email` are built in and
reserved — a plugin claiming one of those names is refused by the loader, the
same as claiming a built-in tool. `slack` is reserved even on an instance that
has never configured it: the name resolves to the built-in channel, which
answers `failed:slack_not_configured` rather than leaving the operator to guess
whether the platform has Slack support at all. See
[the Slack channel page](channels/slack.md) for setting it up. `webchat` is
reserved for a stronger reason — it writes into a member's own chat session and
inbox, so a plugin able to claim the name could redirect every member-facing
delivery while the session it wrote to still looked like the member's. See
[the web chat page](channels/webchat.md). `email` is reserved on that same
stronger footing: a plugin able to claim it would become the surface the
`crm_people.do_not_contact` guard runs inside, and an opt-out control a package
can replace merely by being installed is not a control. See
[the email channel page](channels/email.md).

Naming a channel that is not installed does not fall back to Telegram:
delivery records `failed:no_channel:<name>` instead.

**The reference channel plugin is [`genus-teams`](channels/teams.md)** — the
first channel to ship outside the engine, and the reason this group is no longer
a socket with nothing plugged into it. It is worth reading before you write your
own, because it exercises the parts of this page that an outbound-only channel
never touches: it contributes an authenticated FastAPI router through
`Channel.inbound_router` (the engine mounts it under `/api/channels/<name>`, and
only for an armed channel), it takes the runner through `bind_runtime` rather
than reaching into the engine for it, it runs inbound messages through the same
`channels.inbound` pipeline Slack uses instead of copying it, it implements
`ask` over an Adaptive Card bound to one conversation and one person (reached
through the platform's `ask_user` tool, which finds a plugin channel from the
`channel:<name>:<target>` trigger detail the shared pipeline records — no table
of channel names anywhere), and it contributes two `genus.doctor` checks. Its install verdict is `review` rather
than `safe`, which is the correct verdict for a channel: it reaches off the box
and it runs without a tool call, and an operator should see both before
accepting it.

**A receiving channel authenticates every request itself.** The engine skips
its own bearer for a `POST` to `/api/channels/<name>` or any path below it, and
only while that channel's router is mounted, because the senders such a route
exists for (a storefront, an SMS provider's webhook, a support form, Microsoft's
Bot Framework) never hold an engine token. Every other method on the channel's
path, and any name that is not mounted, still needs the engine bearer. So a
channel's `POST` handler must check its own credential (an HMAC over the raw
body, a shared token, a signed JWT) before it reads anything else, and refuse
with its own `401` or `403`. There is no flag that asks the engine to keep the
bearer in front of a channel: a `POST` route that cannot authenticate its
sender should not be in the router.

**Let the pipeline own ordering and memory.** `channels.inbound.handle_message`
serialises messages that share a `session_key`, runs different keys
concurrently up to `ROBOTHOR_CHANNEL_MAX_CONCURRENT_RUNS`, and records each
successful exchange in the session's history and the chat store, so it is
remembered across restarts. Ordering and the cap are per engine process. So pick a `session_key` per
conversation (per visitor, for a public chat) and call it from as many
concurrent handlers as you like. Pass `record_turn=False` for a message that
should not be remembered, and `history_limit=N` to hand the run only the last
N turns — a cheap bound on prompt size for a chat that can run long.

**Stream if your surface can show it.** Pass `stream=<async callable>` and it
is called with the run's cumulative text as the model writes it, including
interim text from a tool turn. The text can restart shorter (a new model call, or a stream retried once on the same
model after a transient failure), so render it by replacing what you showed,
never by appending. The returned `reply` is still the complete answer. With
no callback, the run does not stream.

**Declare your chunk size if you split.** `register_platform_sender(...,
chunk_size=N)` is how the platform tells a truncated send from a complete one.
Without it, two answers are recorded `failed:<name>_unproven`, because neither
can be read: more than one message back for the one body you were handed (you
split, so "landed all five" and "landed two of five" look identical), and one
message back for a body longer than 4,000 characters — the shortest limit any
surface here has, and the case where a sender that split into five and landed
*one* is indistinguishable from an honest single send.

## A named service — the group that names no kind

Every group above names a kind the platform already knows about. This one
does not, deliberately.

```python
# acme_vectors/__init__.py
class VectorStore:
    def search(self, q): ...

PLUGIN = {
    "genus_contract_version": "1.0",
    "services": {"vector_store": VectorStore()},
}
```

Anything can then reach it:

```python
from robothor.engine.services import get_service
store = get_service("vector_store")      # None if nothing provides it
```

and a tool handler gets it from its context: `ctx.get_service("vector_store")`.

Core owns a reserved set — `memory`, `scheduler`, `runner`, `session`, `llm`,
`sandbox`, `guardrails`, `tools`, `config`, `db`. Registering one is a
takeover, not an extension, and **the refusal is all-or-nothing**: a package
declaring one reserved name loses every service it registered. A package
reaching for `memory` has shown what it is willing to do.

### Team knowledge

The built-in `team_knowledge_v1` service operates when no installed provider
owns the collection. An installed provider takes priority. If a service fails
or is disabled, the engine checks its declared service names. It withholds the
built-in collection and logs a warning if the service could own it or its
declarations cannot be established. An unrelated service with reliable
declarations does not block the editor.

The service exposes documents to owners and admins in the agent's tenant. It
is a synchronous callable. The engine calls it off the event loop, using the
verified `tenant_id`, the human `actor`, one `action` and a `params` dictionary.
A provider must reject a tenant it does not serve. Give the service the
same backing store and version history as any existing teaching tool.

| Action | Parameters | Successful response body |
|---|---|---|
| `list` | `q`, `include_removed`, `cursor`, `limit` | `items` and nullable `next_cursor` |
| `read`, `history` | `id` | Full `item`, or `versions` newest first |
| `create` | `title`, `body`, `staff_only`, `reason` | Saved `item` |
| `update` | Create fields plus `id`, `expected_version` | Saved `item` |
| `remove`, `restore` | `id`, `expected_version`, `reason`, plus `version` for restore | Saved `item` |

On the first page of `list`, the provider may return `consumer_agents`, an
array of agent ID strings for the agents that search this collection in the
acting tenant. Keep the list the same for filtered searches. Omit the field
when the consumers are unknown. Return `[]` only when no agents search the
collection. The dashboard reads the first page only for this field.

A list may include `warnings` for the whole collection even when the results
are filtered or paged. Each warning carries an `id` and a `reason`. Use
`ambiguous` for conflicting records and `untracked` for a document without
history. Keep affected entries available for inspection. The service must
reject conflicting writes until the records have been reconciled.

Return a dictionary with `status` and `body`. Use 200, or 201 for a new
entry. For reads and successful writes, return a full `item`. The engine
checks these fields before acknowledging a change.

| Field | Value |
| --- | --- |
| `id` | Nonempty string, identical to the requested ID for an existing document |
| `kind` | `taught` |
| `version` | Integer from 1 through 9,007,199,254,740,991 |
| `title` and `body` | Strings with the title and full text |
| `staff_only` and `removed` | Booleans for audience and removal state |

For attribution include `updated_by` (stable actor ID), `updated_at`
(ISO 8601 timestamp) and `source` (`knowledge_page` or `chat`). The
dashboard shows unknown values when a legacy record lacks attribution.
History rows carry the version, title, body, both booleans, attribution
and the editor's `reason`. List summaries include an `excerpt` in place
of the full body. For entries maintained elsewhere return a list
summary with `kind: external` and a `source_url`
pointing to their own editor. Do not mirror personal conversation history
or allow local writes to an external source. A conflicting version returns
409. A refusal returns 403. A failed or incomplete receipt is never retried
by the bridge. Check the current version before attempting another save.

With the built-in service, `search_memory` and deep reason memory searches can
return one matching current shared document with its full body and version.
The agent must run a search. The built-in search excludes removed and
`staff_only` documents from general recall. Removing a document withdraws
that source on the next search, and restoring a version makes its saved text
available again. Independently stored facts and copied text remain in their
own stores. Installed providers define their own recall behavior.

## Reloading without a restart

`systemctl reload robothor-engine` (SIGHUP) re-reads installed plugins in
place. Tools, schemas, guardrails, hooks and models all pick up the change
on their next use; runs already in flight are not disturbed. A plugin that
has been uninstalled is withdrawn by the same reload.

## Declaring what you contribute

Ship a `genus-plugin.yaml` inside your package and list it as package data:

```yaml
# genus_acme/genus-plugin.yaml
name: genus-acme-tools
contract_version: 1
handlers:
  - coin_flip
# Optional, and worth adding: the ENTRY-POINT names you publish into each
# group. An entry-point name is not a contribution name — genus-hostinfo
# publishes `hostinfo` and contributes `host_state` — so the two are declared
# separately. Declaring this is what lets `genus plugin install` compare your
# wheel's actual surface to your declaration exactly, before importing
# anything. Omit it and the comparison is only at group granularity, which
# caps the install verdict at `review`.
entry_points:
  genus.tools:
    - acme
```

```toml
[tool.setuptools.package-data]
genus_acme = ["genus-plugin.yaml"]
```

Genus reads this from the **packaging layer** — the installed distribution's
file list — *before* importing your module. Every other check (contract
version, reserved names, clashes) necessarily runs after `ep.load()`, which has
already executed your module body inside the daemon. The manifest is the only
one that can refuse a plugin without running it.

Controlled by `ROBOTHOR_PLUGIN_MANIFEST_MODE`:

| mode | behaviour |
|---|---|
| `off` | no manifest check |
| `observe` (default) | logs distributions that ship none, **still imports them** |
| `enforce` | refuses an unmanifested distribution before import |

`observe` is the default because requiring a manifest is a breaking change for
plugins published before it existed. **It does not protect** — it still imports,
it only says so. The pre-execution guarantee exists solely in `enforce`.

**One exception, and it is deliberate.** A distribution `genus plugin install`
put there — one with a `source` on its lockfile row — is held to its declared
contribution names **whatever the mode says**. That grandfathering exists for
plugins published before manifests did, and a plugin that arrived through the
installer could not have been installed at all without a manifest the index had
pinned; letting it through `observe` would mean nothing compared declared names
to actual surface at any stage.

> **Editable installs (`pip install -e .`).** Their file list carries no
> package files, only a path shim, so the manifest beside the package is not in
> it. For a distribution whose `direct_url.json` says `editable`, and only for
> one, Genus locates the package through its import spec
> (`importlib.util.find_spec` on the entry point's top-level package, which
> finds the directory without executing anything) and reads the manifest from
> there. This is a development convenience; test under `enforce` with a real
> wheel before you publish.

## Shipping agents, workflows and workspace files

A plugin can carry agents, workflows, edits to an existing agent, and a few
other workspace files. They are declared in the same `genus-plugin.yaml` — so
`manifest_sha256` covers them, and a registry reads them without importing
anything — as paths **relative to the directory that holds
`genus-plugin.yaml`**, shipped as package data:

```yaml
# example_agent/genus-plugin.yaml
name: example-agent
contract_version: 1
handlers:
  - example_probe
entry_points:
  genus.tools:
    - example
agents:            # agent template bundles
  - agents/desk-monitor
workflows:         # copied to <workspace>/docs/workflows/<basename>
  - workflows/example-pass.yaml
patches:           # edit an EXISTING agent the plugin does not own
  - agent: main
    file: patches/main.patch.yaml
skills:            # skill directories, each with a SKILL.md
  - skills/desk-triage
files:             # other workspace files, inside an allowlist
  - src: extra/webhooks.yaml
    dest: docs/webhooks.yaml
    mode: overwrite          # or if_missing
```

```toml
[tool.setuptools.package-data]
example_agent = ["genus-plugin.yaml", "agents/**/*", "workflows/*", "patches/*", "skills/**/*", "extra/*"]
```

| key | what it is | what happens to it |
|---|---|---|
| `agents` | a directory laid out like `templates/agents/core/main`: `manifest.template.yaml`, `instructions.template.md`, optional `setup.yaml` and `SKILL.md` | rendered by the agent-template installer — the same code as `genus agent install` — into `docs/agents/<id>.yaml` and the instruction file under the instance's `brain/`, and recorded in `.robothor/installed.yaml` with `source: plugin:<distribution>`. With no `setup.yaml`, the agent id is the directory name and the version is the plugin's. `.robothor/overrides/<id>.yaml` applies exactly as it does to any template |
| `workflows` | a file | copied to `docs/workflows/<basename>` |
| `skills` | a directory named after the skill (kebab-case) holding a `SKILL.md`, and any file the skill reads beside it | each regular file directly in it is copied into the instance skills tree, `brain/skills/<name>/<file>`, exactly as a `files:` entry in `overwrite` mode would be: same instance `brain/` ownership rules, same ledger, same remove. A directory without `SKILL.md`, or with a name that is not a valid skill name, is refused before pip runs |
| `patches` | `agent:` an agent id the plugin does **not** ship, `file:` a YAML file with top-level `install:` and `remove:` sections | each section has `set:` — a deep merge for mappings; any other value, lists included, replaces — `delete:`, a list of keys, dotted for nested ones, and `append:` / `detach:`, which add or take out single list items (see [Composable patches](#composable-patches-append-and-detach)). The order is `set`, `append`, `delete`, `detach`. A patch may not touch `id`. A patch whose target agent does not exist is skipped with a warning. **A list replaces**: `set: {tools_allowed: [x]}` on an agent with no `tools_allowed` (which means every non-opt-in tool) narrows it to `x`. `append:` does not help there either: it refuses to create or fill an absent or empty `tools_allowed` (or `heartbeat_tools_allowed` / `worker_tools_allowed`), and only adds `x` to an allowlist the agent already has. To give an unrestricted agent a plugin tool that is opt-in, append it to `tools_opt_in` |
| `files` | `src`, `dest`, `mode` (`overwrite`, the default, or `if_missing`) | `dest` must be under `brain/`, `docs/workflows/` or `docs/hooks/`, be exactly `docs/webhooks.yaml`, or be one `<name>.yaml` directly in `docs/webhooks.d/`. `if_missing` never replaces a file that exists. `brain/` has ownership rules, below (all of these are instance paths) |

### Composable patches: `append` and `detach`

`set:` owns a key wholesale, so only one plugin can `set: hooks` on an agent.
To let several plugins extend one agent — each giving `main` its own event
hook, instruction fragment or webhook channel — a patch names list **items**
instead:

```yaml
# example_agent/patches/main.patch.yaml
install:
  append:
    hooks:
      - stream: email
        event_type: email.new
        message: "A new email arrived; triage it."
    bootstrap_files: [brain/agents/main.d/example-agent.md]
    warmup.memory_blocks: [example_notes]
remove:                 # optional: without a detach, remove takes back what install appended
  detach:
    hooks:
      - {stream: email, event_type: email.new}
```

* **`append: {key: [items]}`** upserts each item into the list at `key` (dotted
  for nested), creating the list — and any missing mapping above it — when it
  is absent. A key that holds something other than a list is refused, and the
  patch is not applied.
* **Tool allowlists are never created.** An absent or empty `tools_allowed`
  (and `heartbeat.heartbeat_tools_allowed`, `worker.worker_tools_allowed`)
  means every non-opt-in tool, so appending to one would strip every other
  tool. `append:` refuses that, naming the key, and adds to an allowlist only
  where the agent already has a non-empty one. The same rule holds the other
  way: a `detach:` (or a removal) that would leave an allowlist empty is
  refused and the list is left as it is, so removing a plugin never widens an
  agent to every tool; the removal reports it, naming the key. Every one of
  these refusals is taken at plan time, before pip runs.
* **Identity.** A `hooks` item is identified by its `(stream, event_type)` and
  must have both (a `stream` may not contain `:`); an item of any other list (`bootstrap_files`,
  `warmup.memory_blocks`, `tools_allowed`, `tools_opt_in`, …) must be a scalar
  and is identified by its value. An item already present with the same
  identity is replaced in place, never duplicated, so a re-apply changes
  nothing.
* **`detach: {key: [items]}`** removes the entries whose identity matches and
  leaves the rest; an identity that is not there is a no-op. A `hooks` item in
  `detach` needs only `stream` and `event_type`.
* **Remove.** `genus plugin remove` applies the `remove:` section; when it has
  no `detach:`, the items the plugin last appended (recorded in the ledger) are
  detached for it. An upgrade that stops appending an item detaches it too,
  unless that would leave a tool allowlist empty: then the item is kept, the
  upgrade goes ahead with a warning naming the key, and the item is the
  operator's from then on (a later removal does not take it back).
  Detach removes every identity the plugin declared — including one that was
  already in the list before the plugin was installed (the original manifest is
  kept once as `.pre-<distribution>`).
* **Claims.** The ledger records each appended item as `hooks[<stream>:<event_type>]`
  or `<key>[<value>]`. Two plugins appending different items to the same list
  coexist; two appending the same identity are refused, as is one plugin
  appending to a list another `set`s or `delete`s (and the reverse).

* **Patches survive a re-render.** When a plugin re-renders an agent it ships
  (an upgrade, a reinstall, or any sync where the file differs from its
  render), the patches every other installed, enabled plugin has applied to
  that agent are applied again, in distribution-name order. The agent on disk
  is always the owner's render plus those patches, whichever plugins a sync
  touched and in whatever order; an agent that already matches is not
  rewritten, and an agent no other plugin patches is written exactly as
  rendered. When a patching plugin writes to such an agent (installed later,
  or upgraded), that agent alone is re-rendered straight after, so it settles
  on that one order; nothing is re-rendered while the shipping plugin's
  manifest cannot be read or its installed release has not been synced, and a
  `genus plugin sync` that applies the shipping plugin later in the same run
  leaves the re-render to it. A disabled or removed plugin's patch is not
  carried over a re-render; `genus plugin enable` plus a sync puts it back. A
  patch the re-render refuses (an `append:` to an allowlist the new render no
  longer has) fails `genus plugin sync --strict` as the patching plugin's
  failure, whichever plugin a sync reaches first.
* **Checking.** `genus plugin sync --check` writes nothing and exits `1`,
  naming the agent and the plugin, when a sync would still change an agent an
  installed, enabled plugin patches — it runs the sync's own patch steps on
  copies — or when a plugin-shipped agent's patched lists are not in the order
  the re-render gives. It reads the installed plugins, so one installed but not
  yet synced counts; `genus plugin sync` puts it right. It exits `2` when an
  installed plugin's manifest cannot be read.

A patch that uses `append:` or `detach:` belongs to a plugin that declares
contract `2.0` (see [The rules, and why](#the-rules-and-why)).

#### Keeping a plugin's everyday tools loaded

An agent allowed more than `ROBOTHOR_DEFERRED_TOOLS_THRESHOLD` tools (40) — any
agent with no `tools_allowed` — is shown only its core schemas plus
`tool_search`, `tool_describe` and `tool_call`
([Tools](TOOLS.md)). Every other tool, a plugin's included, stays
reachable but costs a search round-trip the first time a run uses it. To keep a
few general-purpose tools loaded for an agent you patch, append them to its
`tools_eager` list:

```yaml
# example_agent/patches/main.patch.yaml
install:
  append:
    tools_eager: [example_catalog_search, example_order_lookup]
```

`tools_eager` is not an allowlist: `append:` creates it when it is absent, the
agent keeps every tool it had, and removing the plugin detaches the items again.
It never widens reach: a name the agent may not use (denied, opt-in and not
opted in) is ignored. Keep the list short; each pinned schema is sent on every
call.

Three drop-in locations make the rest composable without a shared file:

* **Skills:** declare each skill directory under `skills:` (above). It lands in the instance skills tree,
  the same as a `files:` entry `{src: skills/<name>/SKILL.md, dest: brain/skills/<name>/SKILL.md}`
  would (plus any other file in the directory). The instance tree `brain/skills/` is
  what the engine reads (unless `ROBOTHOR_INSTANCE_SKILLS_DIR`
  points it elsewhere, in which case a skill shipped this way is not read), so
  the skill is live on the next run. An instance skill of the same name the
  plugin did not write is refused, as for any other instance `brain/` file. Give the plugin's
  agents a `skills:` list naming it ([Agent Builder](AGENT_BUILDER.md#skills-per-agent))
  so each sees only its own. `genus plugin remove` deletes the `SKILL.md` it
  wrote, unless it has been edited since, and the skill is gone from every
  catalogue. Remove leaves the directory itself and any `state.json` usage
  sidecar the engine wrote beside it: a directory without a `SKILL.md` is not a
  skill, so nothing reads them, but they are not cleaned up. The `SKILL.md` in an
  agent bundle (`agents/<id>/SKILL.md`) is the agent's description card, not a
  skill the engine runs.
* **Instruction fragments:** ship `brain/agents/<agent>/…` or
  `brain/agents/<agent>.d/<distribution>.md` as a `files:` entry (allowed for an
  agent the plugin patches) and `append` it to the agent's `bootstrap_files`;
  bootstrap files are read on every run. `brain/agents/<agent>.d/operator.md`
  and everything under `brain/agents/<agent>.d/.history/` are reserved for the
  operator's standing instructions, edited in the dashboard
  ([Agent Builder](AGENT_BUILDER.md#standing-instructions-from-the-operator)),
  and the instance's `brain/workflows/` for what an admin sets for a workflow
  ([Agent Builder](AGENT_BUILDER.md#what-an-admin-can-set-without-editing-the-file)):
  a plugin may not write them, and install, upgrade and remove leave them alone.
* **Webhook channels:** ship `docs/webhooks.d/<distribution>.yaml` (same shape
  as `docs/webhooks.yaml`, a `channels:` mapping). The engine merges every
  `*.yaml` there, in name order, after `docs/webhooks.yaml`. Install refuses a
  drop-in that does not parse, has a `rate_limit_per_min` or
  `timestamp_tolerance_seconds` that is not a whole number, or declares a
  channel the base file or another drop-in already has. If a bad drop-in still
  turns up (an operator edit), the engine logs an error naming the file, skips
  it, and keeps serving the rest. `docs/webhooks.yaml` itself stays strict: a
  broken base file stops the engine from starting, as it always has.

### Ownership

A plugin only ever writes what is its own, or what its manifest says, in
reviewable form, it means to change — the rule the template installer's
instruction-file check already applies to agents.

* **Reserved ids.** No plugin may ship an agent called `main`, or any agent
  in the template catalog's `core` department (today `main` and `concierge`) —
  not even an exact copy of one. Change those through `patches:`, which the
  scan grades `review` and which is conflict-tracked between plugins.
* **Agents.** An agent id whose `docs/agents/<id>.yaml` already exists is
  refused unless `.robothor/installed.yaml` records it as this plugin's — with
  one exception. An **unrecorded** manifest whose parsed data equals what the
  plugin's bundle renders on this instance (comments, quoting and key order may
  differ), and whose instruction file has the same bytes, is a hand copy of
  exactly this agent: it is *adopted* — recorded as `source: plugin:<dist>` with
  `adopted: true`, and left byte-for-byte as it is. The next release that
  renders something different writes the plugin's version and keeps the copy
  once as `.pre-<distribution>`; `remove` retires it like any plugin agent.
  Recorded elsewhere, or different in any way (`main`, an operator-edited
  copy), it is somebody else's: never overwritten, never retired.
* **A plugin agent's instruction file** must be its own:
  `brain/agents/<id>.md`, or a file under `brain/agents/<id>/`. Any other
  `instruction_file` (the instance's `brain/TOOLS.md`, another agent's file) is
  refused before pip runs, even when the bytes there are identical.
* **`brain/agents/<id>.md` and `brain/agents/<id>/…`** belong to agent `<id>`.
  A `files:` entry may write there only when `<id>` is one of the plugin's own
  `agents`, or an agent it declares a `patch` for. That is how a plugin turns
  `main` into its persona: a patch for `main` plus
  `{src: files/main.md, dest: brain/agents/main.md}`; the original is kept as
  `main.md.pre-<distribution>`.
* **`docs/hooks/`** is executed by the engine (a `command` hook runs shell), and
  `docs/hooks/global.yaml` carries the platform's own hooks. An existing file
  there that the plugin did not write is refused in `overwrite` mode, with no
  exception; `if_missing` may seed one, and identical bytes are adopted (and
  stay protected). `docs/webhooks.yaml` stays overwritable — with a backup —
  and the plan marks it `[engine-loaded config]`.
* **Any other existing `brain/` file** on the instance the plugin did not write is refused in
  `overwrite` mode — the instance's `brain/TOOLS.md` and `brain/AGENTS.md` cannot be replaced —
  unless an agent the plugin ships or patches claims it as `instruction_file`.
  `if_missing` may seed one where it is absent.
* **Adopted files.** A destination that already holds the plugin's exact bytes
  — an installer copied it first — is *adopted*: recorded with
  `adopted: true`, not written, and not the plugin's. A later release with
  different bytes is judged as replacing someone else's file (refused for a
  shared instance `brain/` file; written with a `.pre-<distribution>` backup where the
  rules allow it), and `remove` leaves an adopted file, and any backup beside
  it, in place.
* **Files** another plugin wrote are refused.
* **Patch keys.** Each patched key (agent plus dotted key, prefix-aware) is
  recorded per plugin; a second plugin that sets or deletes a key another
  plugin already patches is refused, naming both. Appended list items are
  claimed one by one, by identity (see
  [Composable patches](#composable-patches-append-and-detach)).
* **Operator edits.** A file the plugin wrote and the operator has since edited
  is left alone by sync (with a warning) and by remove. That covers a plugin
  agent's manifest and instruction file as well as `files:` and `workflows:`:
  the ledger records what the plugin last wrote, so an edited one is kept while
  an unedited one still takes a new release. A manifest key some plugin's
  patch manages is not an operator edit. A kept edit is a warning, so
  `sync --strict` does not fail on it. To take the plugin's version, delete the
  file and sync again.

### Refusals

Taken before anything is written — for `genus plugin install`, before pip runs:
an absolute path or one with `..`; a source outside the plugin's package; a
destination outside the allowlist, or reached through a symlink anywhere on its
way; a `manifest.template.yaml` whose `id` is not the bundle's agent id; any
breach of the ownership rules above; a malformed patch. `--dry-run` lists every
patch with its keys and marks each file that would replace an existing one.

A rendered agent the engine itself would refuse at load — its manifest schema
under `ROBOTHOR_MANIFEST_SCHEMA_MODE=enforce` — is refused too. The template
installer's checks A–R are **reported, not enforced**, as they are for `genus
agent install`: they cannot see plugin tools, which are not in the static
registry.

Everything one plugin writes in one run is applied **all or nothing**. A
failure part-way restores every file that run touched and leaves the record of
the previous run in place.

### Install, sync and remove

**`genus plugin install`** writes them from the reviewed wheel, after pip and
after the lockfile row. `--dry-run` lists them under `workspace`.

**`genus plugin sync`** writes them for **every installed distribution that
declares them**, from the installed copy. This is the whole install path for a
plugin put on the import path by hand, which is how a container image without
pip gets its plugins:

```bash
uv pip install --no-deps --target "$ROBOTHOR_PLUGIN_DIR" ./example_agent-1.0.0-py3-none-any.whl
genus plugin sync
```

**The plugin directory is read-only to the engine.** Everything in
`ROBOTHOR_PLUGIN_DIR` is on the engine's import path, so a file written there
runs inside the engine with its database and signing credentials. The Helm
chart mounts the directory read-only into every engine whose plugin directory
(or any `PYTHONPATH` entry) is on its writable workspace, and installs run in
an install Job that mounts the workspace volume itself. The engine's own
install and remove routes answer **409** *the plugin directory is read-only in
this engine; install with the install Job* there (only on a read-only mount: a
plugin directory that does not exist yet is created by the install as before).
The chart README's *Installing plugins with the install Job* has the Job.

The mount is the control. As a second, weaker wall, an agent's `write_file`
and `exec` refuse to write the plugin directory, the lockfile, or the files
beside it (`plugins.lock.grants.json`, `plugins.lock.tenant`), and `exec`
refuses `genus plugin install|remove|sync|enable|disable` outright. A check on
shell text can be talked around, so a deployment without the read-only mount
should not rely on it. Enable, disable and sync write only the lockfile, which
stays writable.

Sync applies the loader's own gate and nothing stricter: a plugin the loader
would refuse to import gets nothing written. `genus plugin sync` re-records the
lockfile rows first, so at that point a row's manifest digest always matches
and the filter that applies is **disabled**: `genus plugin disable <name>`
stops its files being written. In every manifest mode, `enforce`
included, a plugin the loader would load gets its declared files: its Python
already runs inside the engine, so letting it write declared, allowlisted
workspace files adds no privilege, and nothing undeclared is ever written.

One plugin failing does not stop the others. It is reported, its previous
files stay as they were, and sync exits `0`: the lockfile part, which every
other plugin depends on, did succeed.

A deploy job that needs to know uses **`genus plugin sync --strict`**: it does
exactly the same work, and exits `3` when any plugin's workspace files were
refused or failed (an unreadable `.robothor/plugin-assets.yaml` included),
naming them on stderr. A disabled plugin and one that has disappeared are not
failures. `2` still means the sync itself could not run.

```bash
genus plugin sync --strict || { rc=$?; [ "$rc" -eq 3 ] && echo "a plugin's files were refused"; exit "$rc"; }
```

Sync is idempotent, and safe to run after another tool has already copied the
same files or applied the same patch: identical content is adopted rather than
rewritten or backed up, a patch whose values are already present changes
nothing, and an existing backup is never overwritten.

A hand-copied agent manifest is adopted when its data matches (see
Ownership). One that differs is refused, and the whole plugin is skipped until
it is resolved: move the copied manifest **and** its instruction file
(`brain/agents/<id>.md`) aside, then sync — the refusal names both. An agent
the plugin already wrote is not re-rendered onto disk when nothing changed, so
a second sync touches no file.

**`genus plugin remove`** retires what the plugin wrote, from the record in
`.robothor/plugin-assets.yaml` (the wheel's patch files are gone by then):

* each agent's manifest moves to `docs/agents/retired/<id>.yaml` — the same
  retire the Helm does; nothing is unlinked, the instruction file stays — and
  its `installed.yaml` record goes. The ledger remembers the instruction file
  it left behind, so installing the same plugin again (or a release that ships
  the agent again) takes it back: an unedited file gets the plugin's version,
  and one the operator edited is kept, with a warning. An instruction file no
  record ties to this plugin, with bytes other than the plugin renders, is
  refused before pip runs;
* each workflow and file it wrote is deleted, unless it has been edited since,
  in which case it is left and named in the output;
* a file it overwrote is put back from its backup;
* a file it adopted is left where it is, with any backup beside it;
* each patch's `remove:` section is applied to its agent.

A distribution in `ROBOTHOR_PLUGIN_DIR` is removed **without `--force`**, even
one only `sync` recorded: that directory belongs to the platform. Its files are
deleted from that directory using its own `RECORD` (pip is not involved — it
cannot see a `--target` install, and the engine image does not ship it), so the
next `sync` does not find it again.

Everything that can refuse — an unreadable `.robothor/plugin-assets.yaml`, for
one — is checked before anything is deleted, so a refused remove leaves the
plugin, its lockfile row and its files as they were. A remove that stopped
after deleting the package is finished by running it again: no pip, no
`--force`.

**A plugin that disappeared** — no longer on the import path at the next
`sync` — is **reported, not retired**. Discovery reads the interpreter's path,
and a sync run from a shell missing the plugin directory would otherwise retire
every plugin's agents at once. Retire one on purpose with:

```bash
genus plugin remove --force example-agent
```

which, for a distribution that is no longer installed, skips pip and retires
its workspace files.

### Upgrades and backups

Upgrading re-renders the agents from the new templates with the operator's
`.robothor/overrides/<id>.yaml` applied, so a new release updates the agent and
keeps the operator's settings. Anything the new release no longer declares is
retired as a removal would. A patch is re-applied from the new `install:`
section; a key an older release set and the new one does not mention stays
until the plugin is removed.

What an admin set for one of the plugin's workflows, a pause or another
schedule, is not in the workflow's file and stays through an upgrade; see
[Agents](enterprise/04-agents.md#pausing-running-and-rescheduling-a-workflow).

The first time a plugin overwrites a file it did not create — a `files:`
destination, an agent it patches — the original is kept beside it as `<file>.pre-<distribution>`. Only
once, only when the content actually changes, and an existing backup is never
replaced.

Patches go through the same comment-preserving round trip `genus agent` uses,
which keeps comments only when `ruamel.yaml` is installed (the platform does
not depend on it). Without it the patched manifest is rewritten by PyYAML and
its comments are lost; the `.pre-<distribution>` backup is the original.

### Seeing what a plugin shipped

Three surfaces read the asset ledger and `.robothor/installed.yaml` (every agent
recorded with `source: plugin:<dist>`), so nobody has to open them by hand:

- the **`plugins_overview`** tool lists each installed plugin with its tools,
  doctor checks, agents (id, name, schedule), workflows (id, name, triggers),
  patched agents and other files — see [Tools](TOOLS.md#what-plugins-contribute-plugins_overview);
- each row of `GET /api/admin/plugins` carries **`assets`**:
  `{agents, workflows, patches, files}` in the same shapes, drawn on the Helm's
  Plugins page as **Agents and workflows**. If the asset ledger or
  `installed.yaml` cannot be read, the listing still answers: `assets.error`
  says which record (by exception class, never its text) and `assets.partial`
  is `true`, because the lists still hold what the other record gave. The
  Plugins page shows "unavailable" with that reason above whatever lists it
  could read (and no "none"). If the asset read fails outright, the lists are
  empty and `partial` is `false`;
- `GET /api/workflows` on the bridge lists every workflow defined in
  `docs/workflows/`, including one that has never run (`runs: 0`), with
  `source: "plugin:<dist>"` when the ledger records that a plugin wrote it and
  `"workspace"` otherwise (`null`, and a logged warning, when the ledger cannot
  be read).

Only `docs/workflows/*.yaml` is loaded by the engine, so a plugin file ending in
`.yml` there is listed under `files`, never as a workflow with triggers.

A plugin that ships only workspace files has no entry point, so the loader never
sees it; `plugins_overview` still lists it from the ledger, with state
`assets only`. All three are read-only and never create `.robothor/`.

### Scan verdict

A wheel whose manifest declares **any** workspace asset is graded `review`,
never `safe`, with one reason per kind, read from the declaration normalised
the way the installer reads it (`./brain/x` is `brain/x`, an instance path):

| declared | why it is `review` |
|---|---|
| `agents` | a rendered manifest can declare lifecycle hooks, including `command` hooks the engine runs as shell |
| `workflows`, `files` → `docs/workflows/` | the engine runs them |
| `files` → `docs/hooks/` | the engine executes them |
| `files` → `docs/webhooks.yaml`, `docs/webhooks.d/` (instance drop-ins) | configuration the engine loads |
| `files` → `brain/` (instance) | text a model reads |
| `skills` (instance `brain/skills/`) | text a model reads |
| `patches` | they change an agent the plugin does not own |

A packaged `.yaml` is otherwise inert data to the scan, which is why the
declaration, not the member list, is what it reads here. `genus plugin install`
needs `--accept-review` for any of these. `genus plugin sync` runs no scan; the
ownership rules above are what bound it.

Adopting a hand-copied agent does not raise the verdict further: whether a copy
exists is a fact about the workspace, not the wheel, every wheel that ships an
agent is already `review`, and the agents that matter most are reserved.

## Disabling and the lockfile

`pip install` used to be the whole of plugin governance: a distribution that
publishes a `genus.*` entry point became part of the engine, and the only way
to stop it was to uninstall the package. `plugins.lock` is the record that was
missing — what the operator accepted, what its manifest looked like at the
time, and which distributions are turned off.

It lives at `<workspace>/.robothor/plugins.lock` (override with
`ROBOTHOR_PLUGIN_LOCKFILE`), is written mode `0600`, and holds one JSON object
per **distribution** — not per entry point, because a distribution is what you
install, what gets recorded, and what `enable`/`disable` act on:

```json
{
  "lockfile_version": 1,
  "plugins": [
    {
      "name": "genus-hostinfo",
      "version": "0.1.0",
      "manifest_sha256": "…",
      "verdict": "unscanned",
      "enabled": true,
      "kinds": ["genus.schemas", "genus.services", "genus.tools"],
      "recorded_at": "2026-09-15T00:00:00+00:00",
      "dist_sha256": "…",
      "members_accounted": 14,
      "scan_reasons": ["acme_tools/__init__.py:1: imports httpx"],
      "source": {
        "origin": "registry",
        "index_url": "https://ironsail-llc.github.io/genus-plugins/index.json",
        "publisher_key_id": "genus-2026",
        "installed_at": "2026-09-15T00:00:00+00:00"
      }
    }
  ]
}
```

`verdict` is `unscanned` for anything `genus plugin sync` merely *found*
installed — nothing scans a distribution that is already a directory tree, and
a field reading `safe` because no scanner ran would be worse than no field at
all. A plugin that arrived through `genus plugin install` carries the verdict
its wheel actually got.

`dist_sha256`, `members_accounted`, `scan_reasons` and `source` appear only for
plugins this platform installed (`scan_reasons` only when the scan gave some). Their **absence** is information: a row without a `source`
is one an operator pip-installed by hand, and `genus plugin remove` refuses
those without `--force`; `members_accounted` is how many wheel members the scan
classified when the row was written, which is what makes the `verdict` beside it
a measurement rather than a claim; `scan_reasons` is what the scan said, so the
findings an operator accepted with `--accept-review` stay on record after the
install has answered. These facts describe the bytes that were installed, so a
`genus plugin sync` over a distribution whose version or manifest has since
changed (a hand `pip install -U`, an edited package) drops them: `verdict`
returns to `unscanned`, `dist_sha256`, `members_accounted`, `scan_reasons` and
the source's `publisher_key_id` are cleared, and only `enabled` and the
source's origin are kept, so the row reads Unsigned rather than Verified and
`remove` still knows the platform installed it. All four are additive — a lockfile written before they
existed parses unchanged.

### The verbs

| command | what it does |
|---|---|
| `genus plugin list` | what is installed, what it contributes, what is disabled, what was refused |
| `genus plugin info <name>` | one distribution: manifest, groups, contributions, lock row, where it came from |
| `genus plugin install <name\|wheel>` | install from a signed index, or from a wheel you hashed yourself |
| `genus plugin remove <name>` | uninstall a plugin this platform installed and drop its row |
| `genus plugin sync [--force]` | upsert a row per installed distribution; drop rows for ones that are gone |
| `genus plugin enable <name>` | let a recorded plugin load again |
| `genus plugin disable <name>` | stop it being imported at all |
| `genus plugin doctor [--json]` | the `plugins` category of `genus doctor` |

`enable` and `disable` write the file and nothing else — the running engine is
still serving the set it discovered until you reload it (SIGHUP, or `POST
/api/plugins/reload`). An unknown name exits 2 rather than creating a row: a
disable that invented a row for a typo would report success and change nothing.

### What the loader does with it

Consulted **before `ep.load()`**, which is the only point at which refusing
means anything:

* a row with `"enabled": false` → refused, `disabled by operator`, never imported;
* a row whose `manifest_sha256` no longer matches the manifest on disk → refused,
  `manifest changed since it was recorded; run genus plugin sync`. This is the
  rule `verify_adapter_integrity` applies to a pinned stdio command, one layer
  up: a declaration that updates itself is self-approving, and "it used to be
  fine" is not a verification;
* a distribution with **no row** → loads exactly as it does today.

That last one is the important one. **The lockfile is opt-in**: it constrains
what it has been told about, so a fresh install behaves as it always has and
`genus plugin sync` is what turns the control on.

### When the file is damaged

Two different cases, and they are handled differently on purpose:

* **The whole file** does not parse, is not even decodable text, or cannot be
  read at all. It is treated as absent — logged once, reported by
  `plugins.lockfile`, and nothing is refused. A governance file that could
  brick an engine would be deleted by the first operator it bricked.
* **One row** does not parse (not an object, or missing `name`). The rows that
  *do* parse still govern — discarding them would put every other disabled
  plugin straight back into service — and the unreadable ones are counted,
  logged once with their position, and reported by `plugins.lockfile`. They are
  never dropped in silence.

In both cases `genus plugin sync` **refuses**, because it carries `enabled`
forward from what it reads and a file it cannot read is one whose disables it
would erase. `--force` rebuilds from what is installed and accepts that loss —
it reports how many rows it could not read, names any disable it could still
make out, and keeps the old bytes as `plugins.lock.rejected` so nothing is
destroyed without a copy. The doctor points at `--force` and what it costs
rather than at a plain `sync`.

A third case is not a lockfile problem at all: if the *path* cannot be read (it
is a directory, or permissions deny it), `sync`, `enable` and `disable` report
an I/O error — exit 2 on the CLI, **503** over HTTP — rather than offering
`--force`, which cannot fix a filesystem.

### The doctor

| check | severity | what it asks |
|---|---|---|
| `plugins.lockfile` | recommended | present, parseable, every row readable, mode 0600 |
| `plugins.load` | required | every installed plugin loaded, or is disabled on purpose |
| `plugins.drift` | required | no recorded manifest differs from what is on disk |

`plugins.load` accepts two refusals — `disabled by operator`, which is the
operator's own decision arriving back at them, and `disabled by the root
tenant` (see [Per tenant](#per-tenant)), which is the root's. `plugins.drift` overlaps it
deliberately: both go red for a drifted plugin, and this is the one that names
`genus plugin sync`.

### Over HTTP

The engine owns every answer, because a plugin is an object in *that*
process; the bridge proxies them and audits the acts with identifiers only.
Every tenant runs its own engine, so the bridge sends each call to **one
tenant's engine**, and the gate depends on whose decision the act is:

* **The acting tenant's own plugins** — the listing, enable, disable and
  reload — take `require_tenant_admin` and go to the acting tenant's engine.
  A child's admin, or a root admin who switched into the child, reaches the
  child's engine and no other.
* **What is installed** — install, remove, sync — stays root-only
  (`require_root_operator`: a root owner or admin, at home). The body may name
  a `tenant_id` in the root's tree to act on that tenant's engine; without one
  it is the root's. A tenant outside the tree is a 404.
* **The root's per-child grant** is root-only too; see [Per tenant](#per-tenant).

| route (bridge) | engine | gate | what it does |
|---|---|---|---|
| `GET /api/plugins` | `GET /api/admin/plugins` | tenant admin | generation, lockfile state, one row per distribution, each with the `assets` it wrote into the workspace, its `forced` state and its `trust` (below) |
| `POST /api/plugins/sync` | `POST /api/admin/plugins/sync` | root | `{tenant_id?}`; record what is installed; **409** when the existing file's contents cannot be read (`--force` is CLI-only), **503** when the path itself cannot be written |
| `POST /api/plugins/{name}/enable` | `POST /api/admin/plugins/{name}/enable` | tenant admin | flip the row; 404 if unrecorded; **409** if the root tenant forced it; does **not** reload |
| `POST /api/plugins/{name}/disable` | `POST /api/admin/plugins/{name}/disable` | tenant admin | as above |
| `POST /api/plugins/reload` | `POST /api/admin/plugins/reload` | tenant admin | runs the SIGHUP body; returns `{generation, loaded, failures}` |
| `POST /api/plugins/install` | `POST /api/admin/plugins/install` | root | `{name, version?, index?, accept_review?, dry_run?, tenant_id?}` → the install plan and its verdict; **422** for a blocked or unreviewed wheel, an unverifiable index, or a `name` that is not a distribution name; **409** when the engine cannot write `ROBOTHOR_PLUGIN_DIR` (a dry run still plans) |
| `POST /api/plugins/{name}/remove` | `POST /api/admin/plugins/{name}/remove` | root | `{force?, tenant_id?}` → `{name, removed, row_dropped, reload_hint, note}`; **409** when the engine cannot write `ROBOTHOR_PLUGIN_DIR` |
| `PUT /api/plugins/{name}/tenants/{tenant_id}` | `POST /api/admin/plugins/reload` on that tenant | root | `{state: "on" \| "off" \| null}` → write or clear the grant, then reload that tenant's engine; see [Per tenant](#per-tenant) |

`tenant_id` is the bridge's routing field and is never forwarded to the engine.

Each row's **`trust`** is the lock row read back, never re-derived: nothing in a
listing fetches, hashes or verifies anything.

| field | meaning |
|---|---|
| `signature` | `{verified, key_id, index_url}`. `verified` only for a `registry` install with a publisher key id, which is recorded only after the index signature checked out against a pinned key. A wheel installed from disk is not signed |
| `wheel` | `{sha256, pinned}`: the wheel hash recorded at install, which matched the index's pin (or `--sha256`) before pip ran |
| `manifest` | `{sha256, matches}`: the recorded manifest digest and whether the installed manifest still hashes to it; `matches` is `null` with no row |
| `scan` | `{verdict, reasons, members_accounted}` from the install scan; `unscanned` for a row `sync` recorded |
| `lockfile` | `{recorded, drifted}` |
| `contract_version` | what the plugin's manifest declares |

The Helm's Plugins page shows one badge per row from these, worst first —
Blocked, Drifted, Review, Unsigned, Not scanned, Verified — with the facts in a
drawer behind it. The Marketplace view shows the same badge on each installed
agent: a plugin-shipped agent takes its plugin's, and any other agent is
Unsigned with the bundle sha256 it was pinned to (`source_sha256` and `plugin`
on `GET /api/installed-agents`). An older engine that sends no `trust` still
gets a badge, derived from `verdict`, `drifted` and `source`.

The listing also answers **`indexes`** — the index URLs this instance reads, in
order, **exactly as configured**, including one the install route would refuse.
An install form offers a *choice* between them rather than a free-text URL box,
because a browser that can type any URL is a browser that can make the engine
fetch on a caller's say-so. Filtering to what is *usable* is the consumer's
job: `install` refuses a non-`https` `index` with a 422, and a listing that
dropped one silently would leave an operator with a setting that has no effect
and no explanation. (The Helm filters, and names what it left out.)

Note that **omitting `index` is not the same as naming the first one**:
`load_indexes` reads every configured URL and is all-or-nothing, so a single
unusable entry refuses the whole set. A caller that has filtered the list should
name the index it chose rather than leave the field out.

The listing's `lockfile` block answers `path_configured`, `present`, `malformed`,
`rows` and **`problem`** — the sentence the CLI and the doctor print, or `null`
when the file is fine. `malformed` says *that* the whole file is unusable;
`problem` says *which* fault, and there are **five**, with different remedies:

| `problem` | `malformed` | what it means |
|---|---|---|
| `cannot be read (<OSError>)` | `true` | the PATH will not read — a directory, a permission denial. `--force` cannot fix a filesystem |
| `is not readable text (<error>)` | `true` | the bytes are not decodable |
| `is not valid JSON (<error>)` | `true` | the file does not parse |
| `does not hold a 'plugins' list` | `true` | it parses, but it is not a lockfile |
| `holds N row(s) that cannot be read (position(s) …)` | **`false`** | the file parses and the readable rows still govern; the unreadable ones are decisions that cannot be honoured |

The last one is the reason `problem` must be read **independently of
`malformed`**: it is the only signal that some rows govern nothing, `rows`
counts only the readable ones, and every other field looks healthy.

Each plugin row carries **`source`** — the lock row's origin block, or `null`
for anything this platform did not install, which is the only thing that
distinguishes a plugin `remove` will act on from one it refuses.

### Per tenant

Each tenant's engine reads **its own** lockfile, so a child decides for itself
which installed plugins load. That holds only while every engine has its own
workspace (the chart gives each cell one; on a single host, set
`ROBOTHOR_WORKSPACE` per engine, see
[TENANT_HIERARCHY.md](runbooks/TENANT_HIERARCHY.md#add-the-childs-engine)).
To catch a shared one, each engine claims its lockfile for its tenant at boot
in a `plugins.lock.tenant` marker beside it, and the first write claims an
unclaimed file. A root tenant's engine (its tenant row has no parent) takes a
claim back from a child, so on a shared workspace the child is the one
refused, whichever engine booted first; it never takes another root's claim. An engine whose lockfile another tenant claimed logs an error
and answers enable, disable and sync with **409** naming the fix. The root tenant can override that for one child:
a **grant** forces one plugin `on` or `off` for one child tenant.

```bash
# As a root owner or admin, at home (not switched into the child):
curl -X PUT "$BRIDGE/api/plugins/acme-tools/tenants/acme-child-a" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"state": "off"}'          # "on", "off", or null to clear
```

| grant | what the child's engine does |
|---|---|
| none | the child's lockfile decides, exactly as before |
| `off` | refused **before import**, with the reason `disabled by the root tenant` — whatever the child's lockfile says, a missing row included |
| `on` | loads even though the child's lockfile row says disabled. It never excuses a manifest that **drifted**: a grant overrides a decision, not the record of what was reviewed |

The child's admin sees a forced plugin with its switch locked and "Set by the
root tenant"; its engine answers enable or disable on one with **409**. Only a
root operator clearing the grant (`{"state": null}`) gives the decision back.

How it works:

* **Where it lives.** `tenant_plugin_grants` (migration 164,
  `robothor/plugins/grants.py`), one row per `(tenant_id, plugin)` with who set
  it and when. Not in `crm_tenants.settings`: a child admin may PATCH its own
  tenant's settings, and a save replaces the whole object.
* **When it applies.** The engine reads its own tenant's grants **once per
  plugin generation**, not per load. The bridge reloads the child's engine
  right after writing the grant and says in the answer whether that worked
  (`reloaded`, `reload_status`, `reload`). A reload that failed leaves the
  grant saved; it applies on that engine's next reload or restart.
* **Fail closed.** If the grant read errors, every plugin that was forced off
  at the last successful read stays refused, a forced `on` falls back to the
  child's lockfile, and the error is logged. The last successful read is also
  persisted in the engine's own workspace beside the lockfile
  (`plugins.lock.grants.json`, mode 0600, written atomically when it changes),
  so it holds across a restart with the database down. With nothing to fall
  back on at all (a brand-new engine whose first read fails), what the root
  forced off cannot be known: the engine logs an **error**, forces nothing, and
  asks again on the next load; the first read that then succeeds with anything
  forced off reloads the plugin registries.
* **Only the root writes a grant.** Row-level security on
  `tenant_plugin_grants` lets a connection scoped to the child read its own
  rows but not insert, change or delete them; only a connection scoped to the
  row's root tenant (or an unbound one, such as the migration runner) can. The
  bridge writes as the root.
* **The CLI does not read them from the database.** Every `genus` command
  registers plugin verbs at start-up, and that load applies only the persisted
  forced-off set, with no database read and no warning. The engine, and
  `genus plugin list`, read the grants.
* **The audit trail.** Every grant writes a `plugin.grant` event filed under
  the CHILD tenant, so the child's admins can see who decided; `state` is
  `on`, `off` or `cleared`.
* **What the root can name.** The child tenant must be a descendant of the
  root (404 otherwise); the root itself is a 422, because it decides for itself
  with enable and disable. A grant names a distribution, stored and matched in
  its PEP 503 canonical form (`Acme_Tools` is `acme-tools`); the child's engine
  needs that distribution installed for `on` to load anything.
* **Who sees what on the page.** Install, record and remove appear only for
  the root operator at home, since the bridge refuses them to anybody else.

#### Three namespaces, and the field that keeps them apart

A reload answers `failures[]` of
`{name, group, reason, distribution}`, and the first and last of those are
**different namespaces**:

| namespace | example | where it appears |
|---|---|---|
| distribution name | `genus-hostinfo` | `plugins[].name`, `failures[].distribution`, `enable`/`disable`/`remove` paths |
| entry-point name | `hostinfo` | `failures[].name` |
| contribution name | `host_state` | `manifest.declared` values, the keys of a loaded payload |

`manifest.declared` holds **contribution** names. It therefore says nothing
about which entry point a distribution publishes, and must never be read as a
denial that it owns one. `failures[].distribution` is the join key: the loader
has `ep.dist` in hand when it records the refusal, and `null` means only that
the metadata layer could not name the distribution.

No response carries a filesystem path. Which distributions are installed is a
platform fact; where an instance keeps its files is not, so the listing answers
`path_configured` and `present` and never *where*, `problem` is built from the
error class rather than the file — and the install response omits the pip
command, which holds a temp directory and the interpreter's location. The CLI
prints it; HTTP does not.

`install` takes a distribution **name** and nothing that could become a path or
a URL. A dashboard naming a filesystem path would be a file read on the
engine's box; one naming a URL would make the engine fetch on a caller's
say-so. Installing a wheel from disk is a CLI-only act, where the operator is
standing at the machine.

## Installing from the registry

The registry is not a server. It is a signed static file — `index.json` plus a
detached `index.json.sig` — that anything can host: GitHub Pages, an S3 bucket,
a company's own nginx, or a directory copied onto a box with no network.
Trust comes from the Ed25519 signature and the public key you pinned, never
from the host, so every mirror is exactly as trustworthy as the original.

```bash
# the newest published version
genus plugin install genus-hostinfo
# an exact version
genus plugin install genus-hostinfo==0.1.0
# the plan, and write nothing
genus plugin install genus-hostinfo --dry-run
```

What happens, in order, each step a refusal:

1. **Resolve** the name in every index `ROBOTHOR_PLUGIN_INDEXES` lists, in
   order. First index publishing the name wins — so a company index listed
   first shadows the platform's, on purpose. A name published by **two
   different publishers** is refused until you name one with `--index <url>`.
2. **Verify** the index's signature against a key you pinned. An index is
   also refused when its `key_id` is unknown, its `schema` is not 1, it is
   dated in the future, it is more than 90 days old (a mirror serving a
   pre-yank index would undo the yank silently), it redirects off its origin,
   it exceeds 1 MB, or its bytes are not the canonical form that was signed.
3. **Download** the wheel to a temp directory and check its sha256 against
   what the index signed. Size-capped at 50 MB.
4. **Open** it under bounded zip rules: no symlink member, no absolute or
   traversing path, no duplicate names, member and uncompressed-size caps —
   all checked against the headers before a byte is written.
5. **Compare** the wheel's `genus-plugin.yaml` to the `manifest_sha256` the
   index signed. A declaration widened after publication is refused here,
   rather than caught by the lockfile's drift check one import too late.
6. **Scan** it (below). `blocked` refuses; `review` refuses unless you pass
   `--accept-review`; `safe` proceeds.
7. **Install** with pip — and pip is allowed to do nothing at all:
   `--no-deps --no-index --find-links <the temp directory>`. It resolves
   nothing, reaches nowhere, and installs exactly the one file that survived
   the steps above. It never sees a URL, an `--index-url` or `--pre`. The
   engine's interpreter runs it as `python -m pip` when it has pip; a venv
   built by uv (the container image's) has none, so the installer runs
   `uv pip install --python <that interpreter>` with the same flags instead.
   With neither pip nor `uv` on PATH, the install is refused with a sentence
   naming both. Either way it reinstalls without a cache (`--force-reinstall
   --no-cache-dir` for pip, `--reinstall --no-cache` for uv), so installing a
   rebuilt wheel of a version already installed replaces its files, and what
   lands on disk is the file whose hash was checked, never a cached copy of
   the same name and version. `genus plugin remove` uninstalls through the same choice
   (`uv pip uninstall --python <that interpreter>` without pip). With neither,
   it refuses; `--force` then retires the plugin's workspace files and drops
   its lockfile row without uninstalling the package.
8. **Record** the row: verdict, wheel hash, and where it came from.

Nothing signals the engine. The running daemon keeps serving the plugin set it
discovered until you reload it (SIGHUP, or `POST /api/plugins/reload`).

### `--no-deps` is permanent, and it constrains you

A plugin's dependencies are **not** installed. An installer that resolved them
would let a plugin's own metadata name the next download, which is the supply
chain this design exists to close.

So a plugin that needs a library the platform does not already ship must either
vendor it, or ask for it to be added to the platform's extras. That is a real
constraint on plugin authors and it is deliberate.

### Pinning a publisher's key

`robothor/plugins/registry_keys.py` ships **empty**. The production key for the
Genus registry is minted by whoever runs that registry; a placeholder committed
before it exists is a placeholder nobody replaces.

To trust a publisher — your own company's internal registry, say — drop their
PEM **public** key into a directory and point `ROBOTHOR_PLUGIN_INDEX_KEYS` at
it. The file's stem is the `key_id` the index must name:

```bash
mkdir -p /srv/app/plugin-keys
cp acme-2026.pem /srv/app/plugin-keys/       # key_id "acme-2026"
genus config set ROBOTHOR_PLUGIN_INDEX_KEYS /srv/app/plugin-keys
genus config set ROBOTHOR_PLUGIN_INDEXES \
  "https://plugins.acme.example/index.json,https://ironsail-llc.github.io/genus-plugins/index.json"
```

Publishing to your own registry is `scripts/build_plugin_index.py`: it reads a
directory of wheels, takes every field out of the wheel itself, runs the same
scanner, signs the canonical bytes, and verifies its own output with the
shipped parser before it reports success.

```bash
python scripts/build_plugin_index.py dist/ \
  --out index.json --key ~/.keys/acme.pem --key-id acme-2026 \
  --publisher acme --base-url https://plugins.acme.example/wheels/
```

### The index also publishes agent bundles

An entry declares a `kind`: `plugin` (the default, and what every entry written
before this existed is) or `agent-bundle`. One signed document, one signature,
one set of pinned keys — an operator who already trusts a publisher's wheels
should not have to pin a second key for their agents.

```json
{
  "kind": "agent-bundle",
  "name": "triage-bot",
  "version": "1.2.0",
  "requires": {"plugins": ["genus-billing"], "adapters": [],
               "secrets": ["BILLING_API_KEY"], "skills": ["triage"]},
  "artifacts": [{"kind": "bundle", "filename": "agent-triage-bot-1.2.0.tar.gz",
                 "url": "https://plugins.acme.example/agents/agent-triage-bot-1.2.0.tar.gz",
                 "sha256": "…", "size": 4096}]
}
```

A plugin entry must carry a `wheel` artifact and a bundle entry a `bundle`
artifact; an entry that contradicts itself is refused at parse time. `requires`
and `scan` are read out of the bundle's own contents by the builder — the same
rule that keeps a publisher from typing a plugin's groups by hand — so the plan
an operator reads before installing is the one the signature covers.

**Bundles are scanned like wheels.** `build_plugin_index.py` records a
`{verdict, reasons, scanned_at}` for every bundle and refuses to sign a
`blocked` one without `--allow-blocked`, exactly as it does for a wheel the
static scanner blocked. The installer re-runs the scan on what it actually
downloaded — the publisher's verdict is advisory for a bundle for the same
reason it is advisory for a wheel. `blocked` (a credential literal, a foreign
home path) always refuses; `review` (a tool that acts on the world, an absent
`tools_allowed`, `can_spawn_agents`) needs `--accept-review`. Details in
`docs/AGENT_BUILDER.md` §8a.

The delivered body is also checked against the `size` the index signed, not only
against the 50 MB cap: a size a signed document declares and nobody verifies is
a field that means nothing.

`build_plugin_index.py` picks up `*.tar.gz` alongside `*.whl` and detects the
kind from `bundle.yaml`. Drop both in one directory and sign them together.

**The two verbs do not take each other's entries.** `genus plugin install` on an
agent bundle, or `genus agent install` on a plugin, is refused with the verb
that *does* take it — not with "not found", which would send you hunting for a
publishing mistake that is not there. See `docs/AGENT_BUILDER.md` §8a for the
agent side.

## Installing a wheel offline

No index, no network — a wheel on disk and a hash you obtained some other way:

```bash
genus plugin install ./genus_hostinfo-0.1.0-py3-none-any.whl \
  --sha256 3b1f…c0de
```

`--sha256` is **required**. There is no signed index vouching for a file you
name yourself, so the hash is the only thing that says it is the file you
meant. Everything from step 4 onward is identical, and the lock row records
`"origin": "wheel"` with no index or key.

This is CLI-only. The HTTP route takes a distribution name and nothing that
could become a path.

## What the scanner refuses, and why

The scan runs on the bytes actually downloaded, before pip is allowed near
them. It is offline, deterministic, and an **AST walk, never a grep**: a
docstring reading "never call `eval()`" must not block an install, and
`getattr(builtins, "ex" + "ec")` must. A text scan gets both backwards, and a
scanner that cries wolf is one whose verdict gets waved through every time.

### Every member is accounted for

The scan classifies **every file in the wheel**, not just the Python. Code is
parsed, prompt text is named, inert data (yaml, json, markdown, text, images,
fonts) is allowed *by type*, and **anything else is refused with the file
named**. This installer accepts pure-Python wheels only.

That rule exists because the first version of this scanner had no such rule,
and four wheels whose entire payload was a non-`.py` file came back `safe` with
zero reasons — including a `.pth`, which `site.py` executes at **every**
interpreter start, before the loader, before the manifest gate, and before a
`enabled: false` row is ever read. The plugin never had to load, or even be
enabled, to run.

**`blocked` — the install cannot proceed at all:**

| finding | why |
|---|---|
| a `.pth` file anywhere | `site.py` runs it at every interpreter start, before anything can refuse it |
| a `.so` / `.pyd` / `.dylib` / `.exe` | nothing here can read machine code |
| a `.sh` / `.ps1` / `.js` / other non-Python script | same, and it is not what a plugin contributes through |
| anything under `*.data/scripts/`, `*.data/data/` or `*.data/headers/` | pip installs these OUTSIDE the package — onto `PATH`, under `sys.prefix` |
| a member shipping with the execute bit set | a plugin contributes through entry points, never as a program |
| any other file type the scan cannot read | "we did not look" is never `safe` |
| two `genus-plugin.yaml` files | which declaration the engine would enforce is ambiguous |
| a `genus.*` group the manifest declares nothing for | undeclared surface: the loader would import it before anything could compare the two |
| an entry point the manifest's `entry_points:` does not name | undeclared surface, exactly |
| a manifest claiming a built-in name | shadowing `exec` or `web_fetch` is a takeover, not an extension |
| a `contract_version` this engine does not speak | third-party code expecting a different tool-calling contract |
| `os.system`, `os.popen`, `os.exec*`, `os.spawn*` | a program is executed directly |
| any `subprocess.*` call | a plugin runs inside the daemon; spawning is outside every guardrail applied to it |
| `shell=True` | a string handed to a shell |
| `eval` / `exec` / `compile` on non-literal input | what runs cannot be read |
| `eval` / `exec` / `compile` on a **literal** whose code is itself refused, or which will not parse | a literal is not safe because it is readable — it is safe only if something reads it, and now something does |
| `pickle` / `marshal` / `shelve` / `dill` loading anything but a literal | deserialising executes whatever the bytes say, by design |
| a decoder (`b64decode`, `unhexlify`, …) feeding `exec` | code hidden from review inside encoded data |
| **dynamic name resolution** — a non-literal `getattr`, `__import__` or `importlib.import_module`, or a `globals()` / `locals()` / `vars()` lookup | a name this cannot read is a name it cannot judge |
| `import ctypes` / `cffi` | native code outside every guardrail the engine applies to Python |
| a raw socket | egress the engine's rules never see |
| a write under `/etc`, an SSH directory, or a credentials path | persistence and credential theft |

The code rules follow **names, not spellings**. A per-module binding table is
built from the imports and straight-line assignments, so
`from os import system`, `import subprocess as s`, `builtins.exec`, `e = exec`,
`__import__("os").system` and `importlib.import_module("sub" + "process").run`
all reach the same rule as the literal spelling. Eight one-line renames of that
kind used to grade `safe`.

**`review` — refused unless you pass `--accept-review`:**

- it contributes to `genus.hooks`, `genus.guardrails`, `genus.sandboxes`,
  `genus.channels`, `genus.memory` or `genus.jobs` — these run with no tool
  call, on a schedule or on every turn, so installing one changes what the
  engine does by itself
- it imports `requests` / `httpx` / `urllib` — it reaches off the box
- it imports `os`, `subprocess`, `socket`, `importlib`, `shutil`, `pty`,
  `multiprocessing`, `pickle`, `marshal`, `shelve` or `dill` — named with the
  line, whatever the call sites look like
- it calls `exec` / `eval` / `compile` on a string literal that *was* parsed and
  scanned and came back clean — code arriving as data is worth an eye
- it reads `os.environ` directly rather than through the settings accessor
- it ships prompt text — a `*.prompt` file, a `SKILL.md`, an `instructions*`,
  or anything under a `skills/`, `prompts/` or `instructions/` directory.
  A plain `README.md` is documentation and does **not** count: matching every
  `*.md` meant a plugin that merely vendored one needed `--accept-review`
  forever, which is how a verdict stops meaning anything
- its manifest declares no `entry_points:`, so the surface is only compared at
  group granularity
- it publishes more entry points into a group than the manifest declares names
  for
- **anything the scan could not read**: a file that would not parse, one over
  the size cap, or a wheel with more files than the scan bound

Every reason names a `file:line` inside the wheel, and the count of classified
members is reported where an operator can compare it to the wheel — printed by
`genus plugin install --dry-run`, carried as `members_accounted` in the install
response, and recorded on the lockfile row — so the claim is checkable rather
than asserted.

**Expect `review` to be the common verdict.** `safe` means "contributes tools,
and touches nothing outside this process" — a genuinely narrow plugin. Anything
that imports `os` is `review`, and that is the intended shape: the operator
says yes once, having read what they are saying yes to.

### Prompt text and `--scan-prompts`

Prompt text is reported as `static-only` by default: the bytes were noticed,
not read. `--scan-prompts` runs the platform's existing injection screen over
the wheel's prompt text *and* its documentation, and a finding becomes a
`review` reason — so on a wheel that would otherwise be `safe`, the flag can
change the verdict.

Two honest caveats. The screen is the one built for **assembled agent prompts**,
so it is noisy over ordinary operations documentation: measured over five real
documents it flagged three, including a runbook containing `rm -rf /var/cache/…`
and a scheduling doc containing `cron('0 3 * * *')`. And its findings are never
`blocked` — they are reasons under a `review`. A screen that cannot run at all
reports `static-only` with a sentence rather than reporting clean.

### What the scanner cannot see

The binding table follows names through imports, aliases, straight-line
assignment, walrus bindings, class attributes and `functools.partial`. It is a
**lower bound on what the code can reach, not a proof**, and the honest list of
what still gets past it is short and worth knowing:

- **Indirection through data.** A list or dict holding `os.system`, indexed at
  the call site; `self.run = os.system` set in `__init__`; passing a dangerous
  callable as an argument to something else. These come back `review` rather
  than `blocked` — the import is named, the call is not.
- **Reflection the table cannot follow**, such as
  `operator.attrgetter('system')(os)`.
- **`types.FunctionType(compile(...))`** and similar constructions of a callable
  from parts.
- **Anything decided at run time** by control flow the scan does not execute.

Two things bound the damage. The modules those tricks have to reach through —
`os`, `subprocess`, `socket`, `importlib`, `pickle` and friends — are all
`review` reasons on the import alone, so a wheel using any of them stops and
asks. And the verdict is re-computed by the installer on the bytes it actually
downloaded, so a publisher's own `safe` is never taken on trust.

**The scan is not a sandbox and does not claim to be.** A plugin that passes
still runs with the daemon's privileges once it is imported. What the scan buys
is that hiding something costs effort, and that what it finds gets named.

The full design and what was deliberately left out is
[`docs/rfcs/0002-plugin-distribution.md`](rfcs/0002-plugin-distribution.md).

### From the Helm

**Settings › Plugins** drives every route above, and it is what makes the
lockfile reachable on a box nobody has a shell on.

**Install from the registry** sits at the top. Type a distribution name (and
optionally a version; the index is a picker when more than one is configured)
and press **Preview**, which posts `dry_run: true` and renders the plan: the
artifact, the first twelve characters of its sha256 with the whole hash on the
clipboard, the publisher key id that signed the index, the groups it
contributes to, how much was scanned, and every reason sentence in full. The
verdict is a **word** — `safe`, `review` or `blocked` — and never a checkmark,
because what the scanner offers is a narrow claim about source it did not
execute and a tick beside a package name reads as a clearance.

`review` is the ordinary outcome, not an error: anything importing `os`, or
whose manifest omits `entry_points:`, lands there. So **Install** is dead until
the operator ticks *I accept the review findings*, which is what becomes
`accept_review: true`. A `safe` plan needs no tick. A `blocked` plan gets **no
Install button at all** — not a disabled one, which is a control that looks
like it might work if you tried harder — and says so in as many words. Every
refusal from the route is printed as the server's own sentence; a **504** in
particular says the operation may still be running, which is not the same thing
as failed.

The form takes a name and never a path or a URL. To install a wheel you have on
disk, use `genus plugin install ./x.whl --sha256 …` on the box; the card says
so rather than leaving you to discover it.

Below that, **Record installed plugins** when no lockfile exists yet — the
switches are dead until then, because a toggle with no row to flip is a 404 —
and one card per distribution: its state (`loaded` as a fact, `disabled` as a
decision, `failed` as a fault), a drift badge carrying the engine's own
sentence, the entry-point groups, what it contributes as `kind × n`, its
manifest, and — for a distribution this platform installed — where it came
from and a **Remove** button. Remove confirms inline beside the card, and it
appears **only** where the lock row carries `source`: `remove` refuses a row
somebody pip-installed by hand, so a button on every card would answer 422 on
most of them, and `--force` stays on the CLI.

A reload's failures name ENTRY POINTS, not distributions, and the page files
each under `failures[].distribution` — printing `group/entry-point` beside the
line so the match can be checked. What the engine could not name, the page does
not name either: it goes to the unattributed list with its group and entry
point, for the operator to place.
Turning one off writes the row and nothing else, exactly as `genus plugin
disable` does, so the card says the engine is still running it and a bar offers
**one** reload after however many toggles; `disabled by operator` comes back in
that reload's failure list and is rendered as the operator's own decision, not
as something to fix. Removing does not unload either: the files go now, the
modules the engine already imported stay until the same bar's reload.

Two things it deliberately does not do. It never renders a **lock row's**
`verdict`: a row recorded by `sync` says `unscanned` — nothing looked at it —
and a word on the screen where third-party code is turned on reads as a
judgement. (The install card is the opposite case and shows its verdict in
full: that one is a measurement of the exact bytes about to be installed.) And
it offers no `--force`, pointing at `genus plugin sync --force` on the box
instead — and only when the engine's own refusal names it.

The page renders `lockfile.problem` — the same sentence the CLI and the doctor
print — **whenever it is non-null**, and the two faults get different cards
because they have opposite consequences:

- **`malformed: true`.** The file governs *nothing*: `usable = present and not
  malformed`, and the loader opens with `if not lock.usable: return None`. The
  card says every plugin that was turned off is loading again and sends the
  operator to Record, whose refusal distinguishes damaged contents (409) from an
  unwritable path (503).
- **`malformed: false` with a `problem`.** Unreadable *rows*. The readable ones
  still govern, so this is a warning rather than an alarm — but whatever the
  unreadable rows turned off is loading right now and the page cannot say which
  plugins those were, so it says that instead of showing a row count and a clean
  bill. The header chip says so too.

Neither card prescribes `--force`: the page offers it only when the server's own
refusal names it, since a 409 also answers "no lockfile path resolves", where
there is nothing to force.

## A worked example

### Installed payload verification

`robothor.plugins.installed.verify_installed_wheel` compares an installed
distribution with a separately fingerprinted wheel and its enabled governance
record. It checks payload bytes, declared files, extra package members and
symlinks without importing plugin code. The wheel is captured before inspection
so replacing the input during verification cannot substitute different bytes.
Installer metadata and caches corresponding to declared Python sources are
allowed; cache contents and already loaded Python objects are not attested.
Relocated `.data` layouts and shared namespace packages need separate support.
This is a verification primitive, not an installation or runtime readiness API.

Managed sales runtime readiness combines this primitive with cold startup
identity and native service-registry origin checks. It pins the governance file,
installed-file history and plugin generation. Reinstalling, restoring edited
files or reloading plugins requires a fresh engine process before managed work
can resume. This integrated path currently supports service-only fleet plugins.

Keep source-only build and deployment commands out of runtime plugin wheels.
Native installation scans the actual wheel; bundling a build command can cause
an otherwise inert adapter to be refused for its subprocess capability.

`plugins/genus-hostinfo` is a first-party plugin carried in this repo: host
thermal, GPU and memory state, which core deliberately does not ship because it
is a fact about one machine. It is a complete, installable reference — manifest,
entry points, schema, `read_only` declaration and tests.
