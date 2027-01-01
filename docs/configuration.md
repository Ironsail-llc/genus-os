# Configuration

This page is the hand-written tour: where a setting comes from, how to read and
change one, and what the install wizard wrote. It deliberately does **not** list
the variables.

!!! tip "The complete list is generated"
    Every `ROBOTHOR_*` and `GENUS_*` setting — with its type, default, what a
    change waits on, and whether it holds a credential — is rendered from
    the typed settings model into the
    [configuration reference](reference/configuration.md). A hand-written list
    is how variables ended up documented nowhere at all; this page stopped
    carrying one for that reason. `genus config schema` prints the same
    information as JSON Schema.

## Where a value comes from

Four layers, lowest priority first:

| Layer | Where it lives | Who writes it |
|-------|----------------|---------------|
| 1. Default | The typed settings model | The platform |
| 2. `config.yaml` | the `settings:` block of `<workspace>/.robothor/config.yaml` | `genus init`, `genus config set` |
| 3. Environment | the process environment — a systemd `EnvironmentFile`, a drop-in, `genus.env`, your shell | You, or the container |
| 4. Runtime | a `feature_flags` row, for **governed** flags only | `genus config set`, the dashboard |

`<workspace>` is `$ROBOTHOR_WORKSPACE`, or `~/robothor` when that is unset.

Two consequences worth internalising:

- **The environment beats the file.** A value you edited into `config.yaml`
  that is also set in the unit environment does nothing, and the running process
  is right. `genus config get` names the layer that won, which is the only
  reliable way to answer "what is this actually set to?" on a box with a
  drop-in, an env file and a config file.
- **A governed flag outranks everything.** The settings marked **governed** in
  the reference (`ROBOTHOR_RBAC_MODE` and most of the inventory in
  `infra/flags.yaml`) resolve from the flag store, which is live within
  seconds and needs no restart. That is deliberate: a guardrail you cannot
  turn off without a deploy is a guardrail nobody turns on. Not every flag in
  that inventory is governed — `ROBOTHOR_CONFIG_STRICT_MODE` deliberately is
  not, because it is read before a database exists, and neither is
  `ROBOTHOR_MANIFEST_SCHEMA_MODE`. Check the reference rather than assuming.
- **A governed flag written into `config.yaml` is never read.** The engine's
  flag reader falls back from the database row to the environment and stops
  there, while `genus config get` would report `config.yaml` as the winning
  layer. Set a governed flag with `genus config set`, which routes it to the
  store, or set it in the environment.

## Reading and changing settings

You should not have to grep `/etc` to answer "what is this set to?", and you
should not have to guess what a change needs restarting.

```bash
genus config get ROBOTHOR_MAX_CONCURRENT_AGENTS   # value + where it came from
genus config explain ROBOTHOR_RBAC_MODE           # everything declared about it
genus config list --group engine --changed        # what is off its default
genus config set ROBOTHOR_MAX_CONCURRENT_AGENTS 6
genus config schema                               # JSON Schema, for tooling
genus doctor                                      # is this instance working?
```

| Command | What it does |
|---------|--------------|
| `get NAME` | The effective value and its provenance: `runtime` (an operator-set `feature_flags` row), `env`, `config.yaml`, or `default`. |
| `set NAME VALUE` | Routes by the setting's own metadata — see below. |
| `explain NAME` | Description, group, type, default, deprecated aliases, secret/governed/restart flags, `since`, and the current provenance. |
| `list [--group G] [--changed]` | Every setting, or one group, or only what is not on its default. |
| `validate [--json]` | **Deprecated.** Runs [`genus doctor --offline`](deployment.md#diagnostics-genus-doctor) and says so on stderr. |

A misspelled name exits 2 and suggests the nearest real one, rather than
reporting a value for something nothing reads.

**`set` routes by what the setting is**, not by what you typed:

- a **governed flag** goes to the flag store and is live within seconds — no
  restart, no file edit. The value is validated against the flag's own declared
  rungs first;
- a **secret** is refused, naming `genus vault set`. Writing a credential into
  a config file is not a shortcut worth having;
- **everything else** is written into the `settings:` block of
  `$ROBOTHOR_WORKSPACE/.robothor/config.yaml`, atomically and without
  disturbing your comments, and the reply is either `applied` or
  `restart required: robothor-engine`.

A secret is never printed. `get` and `list` show `<set, b2:ab12cd34>` —
enough to tell two boxes apart without putting the value on your screen.

### When a systemd unit sets it

`source: env` alone does not say *which* file to change, and the shell you run
`genus config get` in is often not the process that reads the setting (an
agent's owner shell runs under `robothor-host-exec`, which does not carry the
engine's drop-ins). So `get` also asks each unit the setting declares for its
fragment and drop-ins (`systemctl show -p FragmentPath,DropInPaths`), walks
their `[Service]` sections the way systemd does, and names the winner:

```text
ROBOTHOR_CALENDAR_OPERATIONS_ENABLED = false
  source: env (ROBOTHOR_CALENDAR_OPERATIONS_ENABLED)
  systemd: robothor-engine.service: ROBOTHOR_CALENDAR_OPERATIONS_ENABLED=false from /etc/systemd/system/robothor-engine.service.d/zzzzzzzz-calendar-operations-off.conf:16
    overrides /etc/systemd/system/robothor-engine.service.d/zz-calendar-operations.conf:3
```

A later `Environment=` line replaces an earlier one, and any
`EnvironmentFile=` beats every `Environment=` line. A value from an
environment file is never shown — only the file's path — and a value from an
`Environment=` line is masked when the setting is a secret or the name reads
like a credential. `--json` carries the same under `systemd`.

The operator's assistant has the same verbs as tools: `config_get` and
`config_set` (with `apply`, which runs through host exec). Both are owner-only.
The owner's assistant can also `read_file` the instance env file, with the secret
values masked; every other caller is refused.
See [The instance's own settings](TOOLS.md#the-instances-own-settings-config_get-config_set-and-reading-an-env-file).

`genus config set NAME VALUE` without `--apply` still writes `config.yaml`,
and warns on stderr when a unit's own value will keep winning. **`--apply`**
changes it in the layer that wins:

- the variable comes from a drop-in or the unit file → it writes
  `/etc/systemd/system/<unit>.service.d/zz-genus-config-<name>.conf` through
  `sudo -n`, with a header saying who wrote it and what it replaced. If a
  drop-in that sorts *after* that name sets the same variable, the command
  refuses and names that file; `--override` writes a name that sorts after it
  (`zzzzzzzzz-genus-config-<name>.conf`). `config.yaml` is not written — it
  would be shadowed anyway;
- the variable comes from an `EnvironmentFile=` → refused, naming the file,
  because no drop-in can outrank it;
- no unit sets it → the ordinary `config.yaml` write.

Then it runs `systemctl daemon-reload` and schedules the restart as a
transient timer, one per target unit with a fixed name:
`systemd-run --on-active=15s --unit=genus-config-restart-<unit> --collect
systemctl restart <unit>`. That way a run that made the change can finish
replying before its own engine restarts. If that unit's timer is already
waiting, a second `--apply` leaves it alone ("restart already scheduled"): it
fires after this reload, so it picks the change up, and a second restart a
second later would SIGTERM the first start's secrets loader.

It needs passwordless `sudo`, which the owner shell (`robothor-host-exec`) has
and the engine unit (`NoNewPrivileges=yes`) deliberately does not. A failed
step is reported by name and nothing after it runs. If the drop-in was
already installed when a later step failed, the reply says **PARTIAL** and
lists what landed (`--json`: `"partial": true`, `dropins`,
`restart_scheduled`).

Two refusals, both with nothing written:

- **A value with a control character** (newline, carriage return, NUL, any
  of `\x00`–`\x1f` or `\x7f`) is refused by `set` on every path. In a unit
  file a newline starts a new directive, and an `ExecStartPre=+…` line would
  run as root on the next restart.
- **A unit file or environment file that could not be read** (for example a
  root-only secrets file). The variable may be set there and win, so
  `--apply` will not claim success past it; the refusal names the file.
  `get` lists the same files under the unit as "could not read … unverified".

### From the Helm, without a shell

Everything above is also a screen. **Settings › Config** renders the same
declarations `genus config list` prints — one collapsible section per group,
with a filter over names and descriptions — and saves a section's changed
fields in one all-or-nothing write. It obeys the same three routing rules as
`set`, because it calls the same code: a secret is shown as
`configured · b2:ab12cd34` with no box to type in, a field the box's
environment supplies is read-only with the sentence explaining why a write
would apply to nothing, and a governed flag carries a link to the page that
says what it is actually doing. **Settings › Flags** is that page: every
governed flag, its rungs, and the verdict — what the control has done, and when
it last did it. A change there is live within seconds and needs no restart, and
it records the reason you type alongside it.

Config lists its sections as soon as it knows which settings exist, and each
section's values fill in once the instance has read them; config.yaml is read
once for the whole page, so a slow volume costs one read, not one per setting.
The list of settings changes only when the bridge restarts, so on every load
the browser asks whether it changed and downloads it again only when it has.

After a save that is *not* hot, Config shows a banner naming the units to
restart — `robothor-engine`, `robothor-bridge`, whatever the settings you
changed declare. Until you restart them the running services keep the values
they started with, and the file and the processes disagree. That banner is the
browser session's own memory of what it just saved: nothing on the instance
records it, so it is gone after a reload, and it is not the same thing as
`genus doctor --only config.pending_restart`, which reports the other case —
config.yaml being *ignored* because an environment variable overrides it.

### Hot or restart?

Every setting declares this, and both the reference table and
`genus config set` report the same answer from the same declaration:

| The setting is… | What a change needs |
|-----------------|---------------------|
| a governed flag | nothing — it applies live, through the flag store |
| declared `restart: no` | nothing — it is read each time it is used |
| declared `restart: next run` | the next invocation of the script or timer that reads it |
| anything else | the units it names restarted (usually `robothor-engine`, `robothor-bridge`) |

`genus doctor --only config.pending_restart` reports the one case that catches
people out: the file says one thing and the running process's environment says
another. It is a `recommended` finding, not a failure — the environment beating
the file is documented precedence, not a fault.

### `validate` is now an alias for `genus doctor`

Every question it used to ask is a doctor check — unknown keys, deprecated
names, a `settings:` value the running process disagrees with, a Telegram
credential that is not shaped like one — and the doctor asks a dozen more that
a fresh install actually fails on. Two things changed, and a script that reads
this command's output has to know both:

- **`--json` emits the doctor's payload**: `{status, summary, checks}`. The old
  document's `errors` and `pending_restart` keys are gone, so
  `genus config validate --json | jq '.errors'` now yields `null` — which reads
  as healthy and is not. Use `.summary.required_failed`, or the per-row
  `.checks[] | select(.status=="fail")`.
- **exit 1 means a *required* check failed.** A key nothing reads is a
  *recommended* finding and exits 0 while `ROBOTHOR_CONFIG_STRICT_MODE` is
  `observe` — under `enforce` the same key stops settings resolving at all and
  `config.settings_load` fails, which is required, so it exits 1 there.

The alias runs `--offline`: no model call, no Telegram round trip, no host
script. The command it replaces made no upstream call either, and a deprecation
is the last thing that should get more expensive. Run `genus doctor` for the
full report, including a live one-token model call.

## config.yaml and unknown keys

The `settings:` block mirrors the groups in the generated reference:

```yaml
settings:
  engine:
    max_concurrent_agents: 6
  flags:
    config_strict_mode: enforce
```

A key nothing reads is the quietest failure a config file has — the setting
simply never applies, and you read the default as your value.
`ROBOTHOR_CONFIG_STRICT_MODE` decides what happens to one:

| Rung | Behaviour |
|------|-----------|
| `off` | The key is ignored silently. |
| `observe` | **Default.** The key is ignored and logged once, naming it. What every install gets, new or upgraded — nothing writes `ROBOTHOR_CONFIG_STRICT_MODE`, so `enforce` is always an explicit act. |
| `enforce` | Resolving settings fails, naming the key. Recommended for new installs, and for any box where `genus doctor --only config.unknown_keys` reports none. |

The rung can be set in the environment or in the file it governs (as above), so
a new install can ship `enforce` without an environment file. An unrecognised
value falls back to `observe` rather than crashing — a typo in the strictness
knob must not be the thing that stops an instance booting.

## What the install wizard wrote

`genus init` does not scatter an instance's configuration across `/etc`. A
handful of files, each with one job:

| What | Where | Why there |
|------|-------|-----------|
| Operator identity | `~/.robothor/owner.yaml` | The file the platform reads. Never a `.env`: two files naming one operator is how an instance answers to one name and files CRM rows under another. |
| Settings — database host/port/name/user, provider model, Redis and Ollama endpoints, secrets backend, timezone, substrate | `<workspace>/.robothor/config.yaml` | Written through the same writer `genus config set` uses. The database **password** is never written here. |
| Sign-in secrets (`AUTH_SECRET`, `GENUS_BRIDGE_SSO_SECRET`) and, for the compose substrate, every other credential | `<workspace>/genus.env`, mode 0600 | One file the services read and nothing else may. `genus doctor` refuses to read it at any other mode. |
| Provider key | The instance vault, slot 1 | Secrets never go in `config.yaml`, which gets copied into bug reports. |
| Telegram bot token | `genus.env` on compose; **nowhere** on `local` | The channel and the doctor read `ROBOTHOR_TELEGRAM_BOT_TOKEN` from the environment, not the vault. `genus init --telegram-token` verifies the token and, on `local`, records only the bot's name. |
| Slack tokens | The instance vault (`channels/slack/bot_token`, `channels/slack/app_token`) when this install has a master key; `genus.env` otherwise | `genus channel add slack` prompts for each without echoing it and prints where it wrote (a token passed as a flag is refused, not stored). Every surface -- the daemon that starts the inbound bot, the outbound channel, `genus channel verify` and `genus doctor` -- resolves them through the one reader, so either place works and all four agree. [Setting Slack up](channels/slack.md). |
| Fleet model defaults | `<workspace>/docs/agents/_defaults.yaml` (instance data) | The probed model becomes the fleet primary, with up to two registry fallbacks — merged, never replacing a chain you wrote. |
| Skills your agents write | `<workspace>/brain/skills` (instance data), or `ROBOTHOR_INSTANCE_SKILLS_DIR` | The skills the platform ships are read-only: they ship with the code (the wheel and the image), and `<workspace>/agents/skills`, when present, is layered over them; what an instance learns is its own, so an upgrade never overwrites it and it is never committed. One of its skills shadows a bundled one of the same name. [Platform vs Instance](PLATFORM_INSTANCE.md). |

A chain that ends on an `ollama_chat/` model keeps answering when no cloud
credential works, and the engine sizes each call's context against the model it
will actually reach — the local one, once the pool is spent, not the primary it
cannot dial. Prove that tier before you need it with `genus doctor --only
models.local_fallback_ready` (a recommended check: it reports a degraded tier
without failing the whole doctor) and the opt-in
positive control `genus doctor --only models.local_fallback_probe --timeout
120`; the whole failure mode is in the [local fallback
runbook](runbooks/LOCAL_FALLBACK.md).

`<workspace>/.env` holds exactly one variable, `ROBOTHOR_WORKSPACE`: a
`config.yaml` that lives inside the workspace cannot say where the workspace is.

## Secrets

### The rule: a value you hand the assistant wins over what the box booted with

The vault is the store you and the assistant manage. The environment — which on
a systemd instance is `/run/robothor/secrets.env`, decrypted at boot from a
root-owned SOPS file — is **bootstrap only**.

**Why.** On 2026-09-15 the operator handed the assistant a GitHub token over
Telegram and expected it to be kept, used and rotated by the assistant. It
could not be. The assistant could write the vault, but the accessor read the
environment first, so the expired `GH_TOKEN` the box had booted with shadowed
the fresh vault row — and clearing it needed root to edit the SOPS file and
restart the unit, which the assistant cannot do and must never need to. A dead
environment value must never silently shadow a live vault row.

So precedence depends on **what the credential is**:

| Class | Which store wins | What is in it |
|-------|------------------|---------------|
| **Application** | **vault**, then environment | Every third-party token: provider keys, `GITHUB_TOKEN`, channel tokens, SMTP passwords, webhook URLs. The credentials an assistant is handed, uses, proves and rotates. |
| **Bootstrap** | **environment**, then vault | `ROBOTHOR_DB_PASSWORD` (the vault's own rows live in that database), the test DSNs, `ROBOTHOR_REDIS_PASSWORD`, `GENUS_AUTH_SIGNING_KEY`, `AUTH_SECRET`, `GENUS_BRIDGE_SSO_SECRET`, `ROBOTHOR_INTENT_HMAC_SECRET`, the NATS transport, and `ROBOTHOR_VAULT_*` / `SOPS_*`. |

A name nobody declared is an **application** credential — the safe default,
because the tokens this rule exists for are exactly the ones the platform has
never heard of.

**A vault row belongs to one tenant.** A tool reads the row of the tenant making
the call. The GitHub tools, the PR reviewer and Claude Code jobs read
`GITHUB_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` this way, so a token stored for the
root tenant is not returned to a call made in a child tenant. The environment
is not per tenant: a value an application credential falls back to there is
read by every tenant the engine serves. Store a token meant for the root alone
in the root's vault, never in the engine's environment.

The set is a marker on the settings declaration itself (`declare(...,
secret=True, bootstrap=True)`), never a list maintained beside it. `genus
secrets status` prints the whole table, and `robothor.secrets.classification`
is where the rule lives.

**An unreadable vault still falls through to the environment.** Failing closed
would take every channel, provider and integration down with a vault outage,
for credentials a root-owned file is still holding good copies of.

### Handing the assistant a credential

Paste the token to your main agent. It will:

1. `vault_set` the credential — encrypted, and redacted out of the stored step
   and the transcript, so it does not survive in `agent_run_steps.tool_input`.
2. `vault_test` it — which dials the vendor's identity endpoint and answers
   `{ok, identity_hint, error_class}`. The identity hint is the vendor's own
   name for the account (a GitHub login, a Slack team), which is what catches a
   token that works but belongs to the wrong account.
3. Answer you with the fingerprint and the test result.

It will not echo the value back, and it will not write it to a memory block, a
note or a file. It also **cannot read it**: `vault_get` returns
`{key, configured, fingerprint, source, updated_at}` and never a value — the
same write-only shape the Helm Secrets page uses.

The write takes effect immediately. No restart, and nothing for you to do.

**Writes from elsewhere.** A running process caches what the vault answered, per
key, for ten seconds (three for a "not configured" answer, because a feature
that stays dead reads as broken rather than slow). So a credential you store
with `genus vault set`, `genus secrets migrate` or the setup wizard lands within
that window on every running process.

Those commands also POST `/api/admin/secrets/reload` so it lands instantly.
`/api/admin/*` requires the `engine:control` scope, so the CLI mints a
120-second service token in the engine's own audience for that one request —
and refuses to mint when no signing key already resolves, because minting would
otherwise GENERATE one and invalidate every session and every stored MFA
secret. Where no credential can be minted the request goes unauthenticated, the
engine answers 401, the command says so, and the ten seconds applies. Saving
from the Helm's Settings page applies a change immediately too, because the
browser session has the scope.

The vault tools are **operator-tier**. An operator grants the tier explicitly:

```yaml
id: main
v2:
  credentials: operator
```

Everything else is refused, including any sub-agent one of them spawns — a
spawned child runs under its own agent id, so its own manifest is what is
checked.

**Credential intake in chat** is the second way through, and the only other
one. The default chat agent (`ROBOTHOR_DEFAULT_CHAT_AGENT`) may use the vault
tools without the tier when all three hold: the person in the conversation is
an `owner` or `admin`, the run is a top-level run a person started by typing in
chat (webchat, Telegram, Slack, a plugin channel or the IDE), and the run has
no parent. The person must be one the channel verified as registered: a
signed-in webchat or IDE account, or a sender registered with `genus user add`.
An unregistered Telegram sender in the operator's default chat is given the
`owner` role but not verified, and is refused; so is a run whose channel
carries no verified identity at all. The CLI and API triggers do not count: the
same trigger type carries unattended resumes that run as `owner`. A member or
viewer, a sub-agent, and a cron, hook or workflow run of the same agent are
refused.

Intake is also held to what the person TYPED this turn, never to what a tool
returned and never to the rest of the assembled turn: each channel passes the
person's own text apart from a quoted message they replied to, an attached
file's text and a forwarded message, and only that text counts. `vault_set`
stores a value only when that text carries it as a whole token (not part of a
longer word), the value is credential-sized (at least 16 characters, or at
least 8 when it has a character that is not a letter or digit, and never
letters alone), the value is not a URL, a path or an e-mail address, and it
sits beside a name for where it goes, in a token of its own: `NAME=value`, or
the same clause (no newline or `.`, `;`, `!`, `?` between them) within six
words of the vault key, a reader's name such as `OPENWEATHER_API_KEY`, or the
vendor, where the clause also says it is a credential (key, token, secret,
credential, password, or the value right after `name:`). "Review
https://github.com/example-org/example-app/pull/9" names GitHub only inside the
value, and hands nothing over. "My openweather key is X; openrouter is fine as
is" stores X for openweather and never for openrouter. `vault_delete` removes a
key only when one clause of that text asks for a removal (delete, remove,
revoke, forget, drop, clear, rotate out), names the key, and says it is a
credential with a store word or by naming the vault key or a reader's name
itself, and `vault_list` lists only when it asks for a list. So an instruction
injected into an email, a web page, a file or a quoted message can make the
agent store, remove or list only what the person typed. Every refusal carries
`gate` (`chat_agent`, `role`, `unverified_sender`, `human_chat`,
`not_handed_over` or `not_requested`) and `unlock`, the sentence the agent can
give the person. There is no switch for any of it; see
[Tools](TOOLS.md#credentials-vault_get-vault_set-vault_test-vault_list-vault_delete).

A value stored with `vault_set` is then redacted by value, as
`<redacted:b2:xxxxxxxx>`, from every later redaction pass (history, stored chat
messages, the run's task text, logs) — which is what takes a key with no
recognisable shape, such as 32 bare hex characters, out of the places the
person's message reached. Each row records `stored_by`, `via` and `run_id` in
its metadata, and `vault_get` returns them with `last_resolved_at`, when a
reader in the engine was last served the credential under any name that
resolves to that row. A `vault_test` probe does not count as use, the stamp is
per process, and writing a credential clears its own stamp only.

This is deliberately **not** the `role:` field. `role:` feeds RBAC, and setting
it to a value no `role_permissions` row seeds (`main`, `operator`) denies that
agent *every* tool under `ROBOTHOR_RBAC_MODE=enforce`. Two postures, two
fields; `ROBOTHOR_DEFAULT_SERVICE_ROLE` cannot grant the credential tier either.

**Spawning is not a way around it, but it is a way to reach it.** The tier is
read from the manifest of whichever agent is running, so a spawned sub-agent is
refused — that is the point. But an agent that holds `spawn` can spawn *an agent
that has the tier*, which then acts with it. That is the design: `spawn` is
delegation, and delegating to your operator agent is a normal thing to do. If it
is not what you want, take `spawn` out of that agent's `tools_allowed`, or
`tools_denied: [spawn]`. Grant the tier to as few agents as possible for the
same reason you would limit any other privileged role.

### What a sub-agent sees

Nothing *inherited*, unless its own manifest says so. An agent's `exec` commands used to
inherit the engine's whole process environment — all ~50 credentials. The child
environment is now built from an allowlist: the process essentials (`PATH`,
`HOME`, `LANG`, `LC_*`, `TERM`, `TZ`, `TMPDIR`, `ROBOTHOR_WORKSPACE`,
`ROBOTHOR_AGENT_ID`) plus the `ROBOTHOR_*`/`GENUS_*` settings the model marks
non-secret.

An agent that genuinely needs a credential names it in its own manifest:

```yaml
id: devops
secrets:
  - GITHUB_TOKEN
```

Those names, and only those, are resolved through the accessor (vault first) and
injected into that agent's children. **Grants are never inherited** — a
sub-agent gets what its own manifest names, which is usually nothing. Bootstrap
names are refused however a manifest spells them, and a grant that resolves from
neither store becomes a note in the tool result rather than a silent absence.

**`gh` in particular.** With neither `GH_TOKEN` nor `GITHUB_TOKEN` in the child
environment, `gh` falls back to its own login file — so the agent acts as
whoever ran `gh auth login`, not as the instance. Grant `GITHUB_TOKEN` if you
want the instance's identity instead.

`ROBOTHOR_EXEC_ENV_MODE` is the ladder: `off` disables the scrub, `observe` (the
default for an existing install) changes nothing and logs per agent exactly what
`enforce` would withhold, `enforce` applies it. Read the observe lines, grant
what your agents actually need, then promote. New installs start at `enforce`.
Grants apply on every rung, so promoting is never what first gives an agent a
credential.

**One class is outside the ladder.** The credentials that open the platform
itself never reach a child process, on any rung, `off` included: the database
and cache passwords, the signing keys, the vault's key files, and connection
strings such as `DATABASE_URL`. No manifest can grant them. A command that needs
the database goes through a tool instead.

- **Connection settings are judged by value too.** A `ROBOTHOR_DB_*` or
  `ROBOTHOR_REDIS_*` setting whose value holds a credential (a host set to
  `postgresql://user:password@host/db`, say) is held back like the password.
- **libpq's own password variables are removed at startup.** The engine removes
  `PGPASSWORD` and `PGPASSFILE` from its environment as it starts, and libpq
  reads them from there. An engine that reaches the database over TCP with
  either one set and `ROBOTHOR_DB_PASSWORD` empty refuses to start and says so;
  set `ROBOTHOR_DB_PASSWORD` instead (`PGHOST` counts as the host when
  `ROBOTHOR_DB_HOST` is empty). Over the local socket it starts and logs a
  warning, because peer authentication never reads them; a socket install that
  authenticates with a password must set `ROBOTHOR_DB_PASSWORD`, or every
  connection fails.
- **Lifecycle hooks are not on the ladder.** A `command` hook is written by the
  operator, so it keeps the engine's environment, its own tokens and webhook
  URLs included, less this class only.
- **The browser's Playwright driver** is started without this class too.
  Playwright copies the process environment for its driver itself; the engine
  wraps that copy when it starts.
- **One known exception.** The Telegram button that applies an approved
  proposal runs a script from the instance workspace with the engine's full
  environment, because the script reads the database from it. The path is
  fixed but the file is not: anything that can write the workspace can replace
  it. Keep that script read-only to agents, or leave the button unused.
- **What it does not stop.** With `ROBOTHOR_DB_HOST` empty the engine connects
  over the local Unix socket, and if `pg_hba.conf` allows peer authentication
  there, a child running as the engine's user can connect with no credential at
  all. Use a TCP host with password authentication, or a distinct database role
  for the engine, where that matters.

#### What the scrub is not

It removes **ambient inheritance**. It is not a process boundary, and it is
worth knowing exactly where the line is:

- The credentials are still in the **engine's own** environment. On Linux,
  `/proc/<pid>/environ` of a dumpable process is readable by any process of the
  same uid — and an `exec` child is one, with the engine as its parent. Genus
  sets `PR_SET_DUMPABLE=0` at startup so those entries become root-only, and
  `secret_paths` refuses `/proc/*/environ`, `set` and `declare -p`; the first is
  a real kernel boundary, the second is a denylist.
- **The remedy is to stop holding them there.** Run the migration and shrink the
  SOPS file (below): once the engine's environment carries only bootstrap
  credentials, that is all procfs can leak.
- **The boundary for an agent you do not trust is the sandbox.** `sandbox: docker`
  gives the container no host environment at all — which is also why a `secrets:`
  grant does not reach a sandboxed agent, and the tool result says so.

#### `gh` and other HOME-based logins

Taking `GH_TOKEN` out of the child does not make `gh` fail — it makes it fall
back to `~/.config/gh/hosts.yml`, so an ungranted agent would run as whoever ran
`gh auth login`. That is usually the operator personally, which is a *wider*
identity than the instance's token, not a narrower one.

So under `enforce` Genus points `GH_CONFIG_DIR` at an empty per-run directory
unless the agent is granted `GITHUB_TOKEN`: an ungranted agent's `gh` is logged
out, and a granted one acts as the instance. Reading the login files directly
(`gh auth token`, `cat ~/.config/gh/hosts.yml`, `~/.config/gcloud`) is refused
by `secret_paths`. Grant `GITHUB_TOKEN` to the agents that genuinely need
GitHub.

### Moving out of the environment

```bash
genus secrets status                      # what is where, and which store wins
genus secrets migrate --from-env --dry-run
genus secrets migrate --from-env
```

`migrate` copies every application credential the process environment holds into
the vault, refuses bootstrap names, and prints names and fingerprints only.
Afterwards, delete the migrated entries from the secrets file: until you do,
`genus doctor`'s `secrets.shadowed` check reports them, because a stale copy in
either store is a credential somebody will eventually read and a rotation
somebody will think they performed.

SOPS stays — as the bootstrap layer. See
[the SOPS runbook](runbooks/SOPS_BOOTSTRAP.md) for shrinking the file to just
that.

### The Secrets page

**Settings › Secrets** in the Helm is `genus secrets status` for an operator
who is not on the box. It lists every credential the instance declares or
holds, and for each one shows whether it is configured, which store holds it
(vault, environment, both, or neither), when the vault row last changed, and
which services read it: the restart units the setting's declaration names, or
`robothor-engine` and `robothor-bridge` for a credential nothing declares. A
row whose two copies differ says which store is not being served.

It never shows a value, a fingerprint or the vault key a row sits under. The
bridge route behind it (`GET /api/secrets`) does not send them, is
operator-only (owner or admin of the platform tenant), and is marked
`no-store`. On the box, `genus secrets status` shows the served value's
fingerprint, and `genus doctor` reports when an environment value shadows the
vault. If the vault cannot be read, the page says so and shows a credential
with no environment value as unknown rather than missing.

A credential whose last change is more than **90 days** old carries a
*rotation overdue* chip, and one with no recorded change (an environment-only
value, or a row from before change times were kept) says *never recorded*.
The page does not write: set or rotate a credential with `genus vault set`,
then restart the services listed as its readers.

### The rules the platform enforces

1. **A credential never goes in `config.yaml`.** `genus config set` refuses a
   setting declared secret and names `genus vault set` instead.
2. **Read one through the accessor, not `os.environ`.**

    ```python
    from robothor.secrets import get_secret, resolve_secret

    get_secret("OPENROUTER_API_KEY")       # value, or None
    resolve_secret("OPENROUTER_API_KEY")   # (value, "env"|"vault"|"missing"|"unavailable")
    ```

    The accessor applies the precedence above, and treats an unreadable vault as
    "not configured" rather than raising — an engine that could not make an LLM
    call because its credential store is momentarily unreachable would be worse
    than no vault at all.
3. **Nothing prints a key.** Logs, alerts, tool results, the status table and
   `repr()` use a one-way fingerprint (`b2:1a2b3c4d`, from
   `robothor.secrets.fingerprint`) rather than the last-four convention, which
   prints real key material.

   It is a keyed BLAKE2b digest, and the key is a random salt this instance
   writes to `<workspace>/.fingerprint-salt` on first use. So a fingerprint is
   stable here — the same credential gives the same eight characters across
   every process, for the life of the instance — and meaningless anywhere else:
   two boxes holding the same token print different fingerprints, and a leaked
   one cannot be checked against a guessed value by anyone who does not have
   that file. A key compiled into the source would have left a short or
   low-entropy secret open to an offline dictionary check by any reader of the
   repository.

### Where the values come from

The instance chooses one backend at install time (`genus init
--secrets-backend env|file|sops`), and `scripts/load-secrets.sh` is what
implements it. **SOPS is opt-in** — it used to be a prerequisite for starting at
all. The three backends, what each validates, and how a failure reaches a human
are in [Deployment § Secrets backends](deployment.md#secrets-backends).

### Provider keys, slot by slot

Five providers can hold credentials: `openrouter`, `anthropic`, `openai`,
`gemini`, `deepseek`. Each resolves **vault-first, then environment**, slot by
slot — a key written from the Settings page or the setup wizard wins the slot
it was written to, while a spare left in the shell keeps working. (Provider
slots have always worked this way; since 2026-09-15 every other application
credential does too.)

`vault.naming.vault_keys_for_env_name` is the one place the environment name
and the vault key are related in that direction: `OPENROUTER_API_KEY` finds
`providers/openrouter/api_key`, and a name with no richer spelling finds its own
lower-cased form. Both the accessor's search and `genus secrets migrate`'s
choice of where to write go through it, so a row the migration writes is a row
a reader finds.

| Slot | Vault key | Environment variable |
|------|-----------|----------------------|
| 1 (primary) | `providers/<id>/api_key` | `<PROVIDER>_API_KEY` |
| 2+ (spare) | `providers/<id>/api_key_<N>` | `<PROVIDER>_API_KEY_<N>` |

```bash
genus vault set providers/openrouter/api_key sk-or-v1-primary
genus vault set providers/openrouter/api_key_2 sk-or-v1-spare
```

**Spares must be contiguous.** The pool walks slots from 1 and stops at the
first empty one, so a key in slot 3 with slot 2 empty would be stored and never
dialled. `PUT /api/providers/{id}/keys/{n}` refuses that with a 409 naming the
slot to fill first, and `GET /api/providers` reports any pre-existing stranded
row as `state: "orphaned"`.

**When the engine reads the vault.** Once at startup (before any subsystem
runs, so direct-`os.environ` consumers see the key on the first turn), and again
on `POST /api/admin/secrets/reload` — what the Settings page calls after a save
— or on `SIGHUP`. Neither cancels in-flight work, so no restart is needed.
Between refreshes the values come from an in-memory snapshot: credential
resolution sits on the LLM hot path and must not open a database connection per
call.

Secrets are write-only end to end. `GET /api/providers` reports
`configured` for the provider and `{position, source, fingerprint, state,
updated_at}` for each slot — never a value — and the test connection's error text is scrubbed of every credential the
provider might have echoed back.

### Why spares matter

Every model in a fallback chain authenticates with the same provider key, so a
chain built on one credential is a chain of one link: on 2026-08-25 a single
capped `OPENROUTER_API_KEY` stopped the whole fleet, four cloud models and a
local tier notwithstanding.

| Behaviour | Rule |
|-----------|------|
| Order | Priority order — put the cheapest or highest-limit key first |
| Discovery | `_2`, `_3`, … up to `_16`; the walk **stops at the first gap** |
| Spend cap (HTTP 402) | Key sits out `900s`, then returns on its own — topping up needs no restart |
| Calendar-window quota (daily/weekly/monthly) | Key sits out **6 hours** (`ROBOTHOR_PERIODIC_QUOTA_COOLDOWN_SECONDS`). The short cooldown is wrong here: a weekly cap clears when the provider says so, and retrying it every 900s is ~96 revivals a day, each firing a fresh burst of 403s through every fallback chain — that retry loop was the 2026-08-27 outage |
| Rejected key (401) | Out for the life of the process; a revoked key never recovers |
| Model denied (403) | **No** rotation — OpenRouter answers 403 for "this key may not use *this model*", which is the model's problem, not the key's |
| Provider outage (5xx) | **No** key is retired — the credential was not the problem |
| Retry target | The **same** model, not the next one — a dead key is not a dead model |
| Nothing configured | No pool is built and litellm's own env lookup is used, exactly as before |
| Getting a key back early | `genus secrets reload` — the ONLY thing that clears a cooldown before it expires. Raising a cap at the provider changes nothing in the engine's memory, so a 6-hour quota retirement outlives the fix without it |

**After a top-up, run `genus secrets reload`.** It mints a short-lived
`engine:control` token, calls `POST /api/admin/secrets/reload` on the running
engine, and prints the providers it re-read plus the fingerprint of every
credential that was out of rotation and is back. `genus secrets status` shows
the same live pool state per credential — in rotation, or retired with the
reason and the time left.

## Settings the generated reference cannot carry

The reference is rendered from the typed registry, so three kinds of variable
are missing from it by design — a provider's own credential names, what the
Next.js dashboard reads, and what configures the compose file. They are
collected here so the reference's absence is not read as their absence; several
also have a home of their own, named in the row:

| Variable | What it is |
|----------|------------|
| `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY` (+ `_2`…`_16`) | Provider credentials. They belong to the providers, not to this platform, so they keep the providers' names rather than being renamed into a Genus namespace |
| `BRAVE_SEARCH_API_KEY` | Brave Search API key. Set it and `web_search` prefers the Brave API; unset means the provider is absent — no call, no error |
| `AUTH_SECRET` | The dashboard's own Auth.js secret. Read by Next.js, not by the Python settings model. Required, with `GENUS_BRIDGE_SSO_SECRET`, before the dashboard reports ready — see [Deployment](deployment.md#docker-compose) |
| `REDIS_URL` | An optional full Redis URL that overrides the `ROBOTHOR_REDIS_*` settings for the **event bus** (and is the service registry's override for the `redis` entry). Unset, the bus composes its URL from `ROBOTHOR_REDIS_HOST`, `_PORT`, `_DB` and `_PASSWORD` — the same settings every other Redis client in the engine uses — so configure the cache through those and leave this unset. Set it and the bus alone follows it: the rest of the engine stays on the settings |
| `EVENT_BUS_ENABLED`, `EVENT_BUS_MAXLEN` | The Redis Streams event bus: **on** by default, 10,000 entries per stream. Its own page is [Event Bus](event-bus.md) |
| `BRIDGE_URL`, `ORCHESTRATOR_URL`, `VISION_URL`, `SEARXNG_URL`, `HELM_URL`, `RTSP_URL` | Per-service base-URL overrides in the service registry, which outrank `robothor-services.json`. The MCP server reads `VISION_SERVICE_URL` for the same service — a separate name, and a real trap |
| `ROBOTHOR_MEMORY_GENERATION_PROVIDER`, `_REMOTE_MODEL`, `_BASE_URL`, `_API_KEY_ENV`, `_MIN_INTERVAL_S` | Offload memory generation (fact extraction, episode summaries, insight discovery) from the local GPU to a remote or custom OpenAI-compatible (`openai_compat`) provider — set `ROBOTHOR_MEMORY_GENERATION_BASE_URL` (and optionally a dedicated `ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV`) for vLLM, SGLang, llama-server, or a self-hosted gateway. Embeddings and reranking always stay local; a remote failure falls back to local Ollama with a `MEMORY_GENERATION_REMOTE_FALLBACK` WARNING |
| `ROBOTHOR_DECLARED_TOOL_OUTAGES` | `tool:reason,tool:reason` — outages the operator has already decided about, so the tool-outage detector stops alerting on them |
| `GENUS_WORKSPACE`, `GENUS_ENV_FILE`, `GENUS_UID`, `GENUS_GID` | These configure the **compose file**, not the platform, so `genus config` does not know them. (`GENUS_IMAGE_TAG` looks like one of them but *is* declared, in the `substrate` group.) See [Deployment](deployment.md#docker-compose) |

### The log-unit allowlist has no variable

`GET /api/logs` will follow one unit per `robothor-*.service` file that
`scripts/install-units.sh` installs into `/etc/systemd/system` — falling back
to the `infra/systemd/` templates when none are installed (a checkout, or a
container). Nothing else: not `sshd`, not a template unit like
`robothor-alert@`, and not a name the caller invents. There is deliberately no
setting for it, because a configurable allowlist is one an operator can widen
to "everything" from a page that is meant to be read-only — add the unit to
`infra/systemd/` and install it, and the route follows it. `GET /api/logs/units`
is the live answer for any given box. See
[Deployment](deployment.md#the-helms-observe-pages).

Where there is no journald (a container), `GENUS_LOGS_URL` is the one logs
setting: a credential-free link to where this deployment's logs are viewed,
which the Logs page offers as **Open logs**. Helm sets it from `logs.url`.

## Channels

Which channels exist, and whether each one is actually set up, is visible over
the API as well as from `genus channel list` / `genus channel verify`. Two
operator-only routes on the Bridge, both proxying the engine — a channel is an
object in the engine process holding that process's credentials, so nothing
else can ask one anything:

| Route | What it answers |
|-------|-----------------|
| `GET /api/channels` | Every channel a manifest's `delivery.channel` could resolve to: whether it is built in, whether it reports itself configured, its (redacted) health report, whether it can be verified, the access mode in force (`pairing` / `allowlist` / `open`) and how many senders are waiting on a pairing decision. A `pending_pairings` of `null` means the pairing rows could not be read, which is not the same claim as `0`. |
| `POST /api/channels/{name}/verify` | Runs the channel's own `verify()` and returns each step. A channel that declares none gets `steps: []` and `verify_available: false` — never a fabricated pass; one that hangs or raises gets `configured: null` and an `error_class`, because a pass nobody observed is not a pass. Aimed with an optional `{"target": "..."}`, and it may really send a message. |

Neither route writes a credential, and neither returns one: a token, a chat id
or anything else secret-shaped in a health report comes back as a `b2:`
fingerprint. **Adding a channel's token is still `genus channel add` on the
box** (and `genus init --telegram-token` for Telegram) — there is no API that
writes channel credentials, by design.

### Many conversations at once

A receiving channel — Slack, or a plugin channel such as a public chat widget —
runs every inbound message through one shared pipeline, and that pipeline keeps
three promises. Different conversations run concurrently and never wait on each
other. Two messages in **one** conversation (one session key) run one after the
other, so the second sees the first's exchange in its history. And all receiving
channels together have at most `ROBOTHOR_CHANNEL_MAX_CONCURRENT_RUNS` runs in
flight (default 8): a message over the cap waits for a slot rather than being
refused. A run waiting on `ask_user` keeps its slot until it is answered or its
bounded wait times out, so a few unanswered questions can hold the cap. The
pipeline reads the cap on every message rather than once at start,
so it is declared `restart: no`: a new value applies as soon as the engine's
settings are re-read.

Each successful exchange is appended to the conversation's session history
(trimmed to the platform's usual window) and saved through the same chat store
the Helm uses, so a channel conversation is remembered across restarts; only a
run that completed with output is recorded — a refused, failed, timed-out or
empty one records nothing. Ordering and the cap are per engine
process: a deployment with several replicas orders and caps within each one. A channel
can opt out per message, or hand the run only the last few turns, through
`handle_message`'s `record_turn` and `history_limit` arguments
([Plugins](PLUGINS.md)).

### Interactive turns and background work

Every run shares one event loop, so a burst of scheduled and hook runs could
hold the thread workers and the local inference slots a person's turn needs.
The engine therefore splits work into two lanes.
**Interactive** is a run a person is waiting on: Telegram, the chat panel,
Slack, plugin channels, the IDE and the CLI. **Background** is everything else:
cron, hooks, workflows, autodream, the curator, memory ingest and embeddings,
and the post-turn saves. Background runs are capped by
`ROBOTHOR_MAX_CONCURRENT_BACKGROUND` (default 2); interactive runs are uncapped
by default (`ROBOTHOR_MAX_CONCURRENT_INTERACTIVE`, default 0). A cap there queues a turn,
with no deadline, while other turns hold the slots, including turns waiting on
an `ask_user` answer. Each lane has its own thread workers, so blocking
background work cannot delay a turn's own blocking calls. When the interactive
lane is capped and a turn is waiting, a background run asking for a slot holds
back for up to `ROBOTHOR_LANE_BACKGROUND_YIELD_MS` (default 200): this frees no
interactive slot, but leaves the loop, the CPU and local inference to the turns
already running. On a device with two or more local inference slots, one is kept for interactive requests, and a waiting
interactive request is served first.

A run waiting for its lane has not started: no timeout or budget is touched
while it waits, and a queued workflow's run row is `pending`, with no start
time, until it takes its slot, so it never reads as a stuck run. The scheduler
and the workflow engine take the slot before starting their own clocks (a cron run's safety timeout, a workflow's
`timeout_seconds`), so a run queued behind a burst is never timed out, or
counted toward its circuit breaker, for waiting. A whole workflow holds one
background slot and its steps share it. `ROBOTHOR_MAX_CONCURRENT_BACKGROUND`
never goes below 1. A sub-agent a run waits on shares its parent's slot.
Work a turn leaves running after it ends, such as the background review fork,
is background: its thread calls go to background workers, and a run it starts
takes its own background slot. Hook runs also still share the fleet's
`max_concurrent_agents` limit. Occupancy is on `GET /health` under
`execution_lanes` and in the `robothor_lane_active` and `robothor_lane_waiting`
gauges ([Observability](OBSERVABILITY.md)).

### How replies look in Telegram

Agents write Markdown; Telegram is read on a phone. Every Telegram send goes
through `robothor/engine/telegram_format.py`, which renders the Markdown to
Telegram's HTML: headings become a bold line, `---` a thin rule, lists `•` /
`1.` with nesting, `>` a quote, and a table one card per row
(`Header: value` lines) — a pipe grid is unreadable at phone width. Long
replies are split *after* rendering, with open tags closed and reopened at
each cut, so Telegram never refuses a half-formatted chunk; a chunk it does
refuse is resent as clean plain text, never raw Markdown.

A reply holding a table is sent instead as one Bot API 10.1 rich message,
which draws the table natively; if Telegram refuses it, the card rendering
goes out. `ROBOTHOR_TELEGRAM_RICH_MESSAGES=0` turns the rich path off. Runs
whose words reach Telegram (an interactive Telegram turn, or a manifest with
`delivery.mode: announce` to `channel: telegram`) are also told so in their
engine-context turn, so the model writes for a phone in the first place.

### How replies look in the chat panel

The dashboard's chat panel renders agent replies as Markdown — paragraphs,
lists, headings, tables and links (which open in a new tab; footnote anchors
stay on the page) — with typography that follows the light or dark theme. A
webchat turn (the chat panel, and the terminal client, which shows plain text)
gets a note in its engine-context turn, in these words: "This reply is read in
a chat view. Answer the question first. Use short paragraphs with a blank line
between them. Use headings and lists only when they help the reader, and bold
sparingly. Do not give a multi-section overview of what you can do unless
asked." The note lives in `WEBCHAT_SURFACE_NOTE` in
`robothor/engine/prompts.py`.

## Integrations

The `integrations` group holds the settings for external systems the instance
watches. Today that is one n8n instance: `ROBOTHOR_N8N_ENABLED`,
`ROBOTHOR_N8N_BASE_URL`, `ROBOTHOR_N8N_API_KEY` (a secret, resolved from the
vault first) and `ROBOTHOR_N8N_POLL_SECONDS`. All are off or empty by default.
See [n8n monitoring](integrations/n8n.md) for setup, what is polled and what
alerts, and the [settings reference](reference/configuration.md#integrations)
for the full table.

The group also holds the read-only Datadog access: `ROBOTHOR_DATADOG_API_KEY`
and `ROBOTHOR_DATADOG_APP_KEY` (secrets, one instance-wide credential),
`ROBOTHOR_DATADOG_SITE` and `ROBOTHOR_DATADOG_SCOPES` (what each tenant may
read). See [Reading Datadog from Genus](OBSERVABILITY.md#reading-datadog-from-genus).
The Datadog watch and Datadog alerts need no setting of their own: each
finding and alert is delivered in its own tenant through the normal alerts
path (`ROBOTHOR_ALERT_COOLDOWN_SECONDS`, `ROBOTHOR_ALERT_FALLBACK_CHANNELS`);
see [Genus watches Datadog](OBSERVABILITY.md#genus-watches-datadog) and
[Datadog alerts into Genus](OBSERVABILITY.md#datadog-alerts-into-genus).

## Plugins

`ROBOTHOR_PLUGIN_LOCKFILE` points at the plugin lockfile — the record of which
installed distributions the operator accepted, what each one's manifest looked
like when it was recorded, and which are disabled. Empty (the default) means
`<workspace>/.robothor/plugins.lock`, beside `config.yaml`, and the file is
written mode `0600`. **Give it an absolute path.** A relative value resolves
against that same config directory rather than the working directory, because
the engine runs under systemd's `WorkingDirectory` and you run `genus plugin
disable` from wherever you happen to be standing — a CWD-relative path would
mean the two read different files and the disable would never reach the daemon.

Three things follow from it, and none of them is on until `genus plugin sync`
has run once: an installed plugin can be turned off without uninstalling it, a
manifest that changes underneath the engine is refused rather than imported,
and `genus doctor` can tell you which of your plugins stopped loading. A
distribution with no row loads exactly as it did before the lockfile existed,
and a lockfile that does not parse is ignored rather than fatal.

`ROBOTHOR_PLUGIN_MANIFEST_MODE` and `ROBOTHOR_PLUGIN_MANIFEST_ENABLED` are the
separate, older ladder that decides whether a distribution shipping no
`genus-plugin.yaml` is refused before import. Both, the verbs, the doctor
checks and the four HTTP routes are in [Plugins](PLUGINS.md#disabling-and-the-lockfile).

## Authentication

Three sign-in methods, and a deployment needs at least one. Local
email+password exists so a five-minute install does not have to stand up an
identity provider first; OIDC and Cloudflare Access are unchanged and can run
alongside it. The wizard turns local login on when it creates your account —
you do not set `GENUS_LOCAL_LOGIN` yourself — and the dashboard asks the bridge
which methods are live rather than reading its own environment. Names, defaults
and restart requirements for all of them are in the
[`auth` group of the reference](reference/configuration.md).

What the settings do not tell you:

- Passwords are argon2id, minimum 12 characters (`MIN_PASSWORD_LENGTH` in
  `robothor/auth/local_login.py`; the hashing itself is
  `robothor/auth/passwords.py`).
- Every failure — unknown email, wrong password, disabled account, locked
  account — answers the same `invalid credentials`. The only distinguishable
  state is `mfa_required`, and only after a correct password.
- Ten consecutive failures freeze the account for 15 minutes; five attempts per
  (email, IP) per minute are allowed before a 429. On top of that, a coarse
  ceiling nothing in the request can change: 30 credential attempts per minute
  per connecting peer and 300 per minute for the whole Bridge process, checked
  before any account is loaded, so a spray of fabricated addresses cannot spend
  one 64 MiB argon2 hash per request. A credential body over 8 KiB is refused
  with 413 before it is parsed.
- TOTP codes are single-use: the accepted time step is recorded, so a code
  cannot be replayed inside the verifier's ±1 step window (RFC 6238 §5.2).
  Rotating `GENUS_AUTH_SIGNING_KEY` invalidates every enrolled second factor,
  because it derives the key that encrypts stored TOTP secrets — recover with
  `genus user mfa-reset`.
- Changing a password revokes every other refresh session, keeping only the one
  that made the change.
- **Owner MFA is mandatory whenever local login is on.** The owner still signs
  in, but the dashboard shows a banner that cannot be dismissed until a factor
  is enrolled at `/account/security`. It does not matter what else is
  configured: `GENUS_OIDC_ISSUERS` is the Bridge's issuer allowlist, not a
  sign-in method, and the `CF_ACCESS_*` variables are dashboard-only, so
  neither can answer "is there another way in". Set
  `GENUS_OWNER_MFA_REQUIRED=false` to opt out explicitly.

### Users & roles over the API

`genus user add` / `genus user list` are not the only way to administer
accounts any more. Six operator-only Bridge routes, all scoped to the caller's
own tenant — an account in another tenant answers 404, never 403. The Helm's
**Settings › Users & roles** page is built on exactly these, and adds nothing of
its own: an invite defaults to SSO when the instance has an identity provider,
and it shows an SSO grant's expiry and issuer once, because a binding grant
carries no secret to re-read — the first verified sign-in for that address spends
it. No mail is sent by any of this; the operator passes the invitation on.

| Route | What it does |
|-------|--------------|
| `GET /api/auth/roles` | The roles an account may hold, with one sentence each. Served from `robothor.auth.tokens.HUMAN_ROLES`, which `genus user` and the token layer now share rather than each keeping a copy. |
| `GET /api/users` | Every account in the tenant: id, address, display name, role, status, whether it is bound to an identity provider, whether MFA is enrolled, last sign-in. Never a password hash, an MFA secret or an IdP subject. |
| `POST /api/users` | Creates the `user_accounts` row — **narrower than `genus user add`**, which also writes the CRM person, the tenant membership and the channel identifiers. `{"sso": true}` also arms a one-shot SSO binding grant and returns its id, expiry and issuer pin, plus a `warning` when the sign-in will be refused because the address does not belong to this tenant and the inviter is not a root operator, or, for a root operator, because another tenant has an open invitation for it. A root operator inviting somebody whose account is in another tenant gets a 409 that names `genus tenant move-account`. |
| `PATCH /api/users/{id}` | Role, display name, `status: active\|disabled`. |
| `POST /api/users/{id}/binding-grant` | Arms a fresh binding grant for an existing account (seven days unless `GENUS_INVITE_GRANT_TTL_SECONDS` says otherwise), pinned to the configured issuer when the appliance has exactly one. Carries the same `warning`. |
| `GET /api/users/{id}/binding-grants` | Every grant armed for that account, live or spent. |

**The owner role is not an ordinary role here.** Only an owner may grant or
remove it, only an owner may demote, disable or arm a binding grant on the
owner account (403 otherwise), and the tenant's only owner cannot be demoted or
disabled at all (409) — whatever its status, because an `invited` or `disabled`
owner still occupies migration 071's single owner slot. No caller may demote or
disable *themselves* (409) either: the session keeps its old claims until the
token expires. Disabling revokes that account's live sessions — without it a
refresh token keeps working for up to thirty days. Changing the owner is
`genus user` on the box.

Not here, and still `genus user` on the box: setting a password, resetting a
second factor, and deleting an account. Nothing on this surface sends mail, so
an invited person has to be told out of band: the page offers instructions to
copy that send them to the dashboard to choose "Sign in with SSO", never to the
identity provider's own address.

### Tenant switching over the API

On a deployment that serves a tenant hierarchy, a root-tenant owner or admin
can act in a descendant tenant. Off unless `GENUS_TENANT_SWITCH_MODE=enforce`,
and enforce additionally requires row-level security to be genuinely
enforcing — see [Tenant isolation](runbooks/TENANT_RLS.md#tenant-switching).

| Route | What it does |
|-------|--------------|
| `GET /api/tenants/accessible` | Any signed-in human: `[{id, display_name, parent_tenant_id, is_home}]`, home first. Owners and admins also get their home's descendants; every other role gets only its home. |
| `POST /api/auth/switch-tenant` | `{"tenant": "<id>"}` → `{access_token, refresh_token: null, user}`, the access token acting in that tenant (`tid`, `home_tid`, `act`). Naming the home tenant switches back. The refresh token is unchanged and keeps the home tenant. |

`"below_acting": true` in the switch narrows it to the acting tenant and what is
below it. The dashboard sends it to open one record of another organization, so
such a request never climbs back towards the home tenant. It keeps that token on
the server for at most a minute and never gives it to the browser. Records at a
parent are described in
[Tenant hierarchy](runbooks/TENANT_HIERARCHY.md#records-of-the-organizations-below).

### The command centre over the API

`GET /api/org/overview` answers a human `owner` or `admin` signed in to their
own tenant (not acting in another) with how their tenant and each of its
descendants is doing. A member or other role, a service token, or a person
acting in another tenant gets a `403`.

| Field | Meaning |
|-------|---------|
| `as_of` | When the figures were read, for the whole reply. |
| `home_tenant_id` | The caller's tenant, whose entry is in `tenants`. |
| `has_children` | `false` when the tenant has no descendants; `tenants` then holds only its own entry. |
| `switching_enabled` | Whether `GENUS_TENANT_SWITCH_MODE` is `enforce`, so a switch into a listed tenant can succeed. |
| `tenants` | One entry per tenant, in the shape the `org_overview` tool returns ([Tools](TOOLS.md#child-tenants-org_overview-the-tenant-argument-and-dry_run)), including `status: "error"` with an `error` for a tenant that could not be read. |

Every descendant read writes an `org.overview` audit row filed under that
descendant, so each call leaves one row per child. The dashboard calls it only
when its page is opened or refreshed. The Helm's page over this route is described in
[Tenant hierarchy](runbooks/TENANT_HIERARCHY.md#the-command-centre).

### Remote tools over the API

`GET /api/org/connections` answers the same callers as `/api/org/overview`
(a human `owner` or `admin` at home; anyone else `403`) with what each
descendant's engine offers its parent through remote tools. The home tenant is
not in `tenants`. Each engine is asked concurrently with a 10-second budget, so
one slow or stopped engine is that entry's `status: "error"` and never holds
the reply.

| Field | Meaning |
|-------|---------|
| `as_of` | When the reply was assembled. |
| `home_tenant_id` | The caller's tenant. |
| `tenants` | One entry per descendant: `tenant_id`, `display_name`, `status` (`ok` or `error`), `error` (null when `ok`), and the engine's `plugins` (name, version, enabled), `tools` (name, plugin, `read` or `write`, attestations, short description) and `checks` (the plugins' doctor checks: name, status, short detail; secrets are redacted, filesystem paths replaced and any URL cut to its scheme, host and port). |

Each descendant asked writes an `org.connections` audit row filed under it.

`GET /api/org/remote/catalogue?tenant=<id>[&tool=<name>]` and `POST
/api/org/remote/call` are for engines only: a service token carrying the
`org:remote` scope (a person, whatever their role, gets `403`). The token's
tenant is the home tenant. The bridge refuses an unknown or non-descendant
target with `404` and the engine's unreachable sentence, checks the mode and
who the call is for, then forwards to the target's engine (up to 165 seconds,
one attempt) with its own `GENUS_ORG_REMOTE_ATTESTATIONS`, and answers with the
target's status and body unchanged. Refusals have the body
`{"error": "<code>", "message": "...", "attestation": null}`. Each call writes an
`org.remote_call` (or `org.remote_catalogue`) audit row filed under the target,
with a digest of the arguments, never the arguments. The agent's side is in
[Tools](TOOLS.md#a-child-companys-own-tools-org_tools-org_tool_read-org_tool_write).

### The forwarded client address needs two allowlists to agree

The dashboard reads `X-Forwarded-For`, walks it from the **right**, and forwards
the first hop not named in `GENUS_DASHBOARD_TRUSTED_PROXIES` as `X-Client-IP`;
the Bridge honours that header only from a peer named in
`GENUS_TRUSTED_PROXIES`. Either one empty means no forwarded address, and the
Bridge uses its peer — safe, but then the sign-in limiter sees one address for
every user.

The left-most `X-Forwarded-For` entry is the one a client can write — every
appending proxy produces `<what the client sent>, <the real client>` — so
reading it would let a caller choose its own limiter key and write its own
address into the audit trail and `user_sessions.ip`.

Loopback is **not** implicitly trusted: a tunnel on the same host (a reverse
proxy, an SSH forward) makes every remote client a loopback peer. Set
`GENUS_TRUSTED_PROXIES=127.0.0.1/32` when the dashboard and the Bridge share a
host — but only when nothing else can reach that loopback port, because that one
line grants every client behind such a tunnel the `X-Client-IP` assertion.
Prefer a `/32` over a pod CIDR, which covers every workload in the namespace.

Operator commands:

```bash
genus user set-password alice@example.com      # prompts twice, no echo
genus user set-password alice@example.com --password-stdin < secret
genus user mfa-reset alice@example.com         # clears a lost authenticator
```

## Agent manifests

`ROBOTHOR_MANIFEST_SCHEMA_MODE` validates each manifest against
`robothor/engine/schema/agent_manifest.yaml` at load, on a three-rung ladder:
`off` skips validation, `observe` (the default) logs each error with the agent,
path and code and counts it in
`robothor_manifest_schema_would_reject_total`, and `enforce` refuses the
manifest and reports the agent **broken** — never absent, so the scheduler will
not prune its schedules.

Only `error`-severity findings block under `enforce`. Advisory findings — a
model that is not in the registry, an unknown guardrail name, a key sitting in
the wrong block — stay warnings on every rung, because each describes a
manifest that loads and runs.

Validation runs on the **merged** manifest: the file plus `_defaults.yaml`,
exactly the layers a run merges. A typo in the fleet defaults therefore marks
every agent that inherits it broken, rather than passing a per-file check and
failing at run time.

Under `enforce`, `/ready` returns `503` with `checks.fleet: "error:broken:<n>"`
and a `broken_agents` list of ids. An agent reported **broken** needs its
manifest fixed; an agent reported **missing** needs re-creating. The two are
never collapsed.

Unknown keys are a warning at load and an error only under `strict`. The engine
itself never loads a manifest that way — a live instance may fairly carry a
field a plugin reads — but two things do run `strict`: `genus doctor`'s
`manifests.schema_warnings` check, against the fleet in the configured
manifest directory, and the repository's own template test, against every
bundle under `templates/agents/`. So an unknown key is a recommended doctor
finding on a live box and a hard failure in CI for a shipped template.

### When a chat turn pays for a planner call

A planning phase is a separate LLM call made before the tool loop. The router
calls any message over 500 characters complex, but length alone does not buy
that call on a chat turn: a Telegram, webchat or plugin-channel turn plans only
when one of these holds:

- the turn is in plan mode, or executes an approved plan;
- the manifest asks for it (`planning_enabled: true` or
  `difficulty_class: complex`);
- the message lists at least three steps: numbered or bulleted lines, or the
  words "then", "after that", "afterwards" and "finally" between actions. This
  is a text match, not a model call, and it only keeps a plan the length rule
  would have made; a short message is routed as any other run.

The run keeps the rest of the complex profile (verification, checkpoints,
scratchpad), and the model it runs on and its fallback chain do not change.
Scheduled, workflow, hook and sub-agent runs keep the length rule. The
classified deadline is written once per run, after routing and any planning.

## Web fetch and web search

`web_fetch` resolves a host, refuses any private, loopback, link-local or
carrier-internal (CGNAT) address in either IP family, and then connects to the
exact address it vetted — pinned at the socket, so the request keeps its
hostname and Host, TLS SNI and certificate verification all see the real name.
Certificate verification is never disabled; an untrusted certificate is
reported as such. Redirects are followed one hop at a time and re-vetted at
every hop, up to 5 real hops (the canonical `http→https` and `apex↔www` bounces
do not count). `ROBOTHOR_WEB_FETCH_USER_AGENT` is how the tool names itself —
sites that block HTTP-library defaults answer 403 to `python-httpx/*`.

**For web search, from a residential or datacenter IP, most scraped engines
block you.** The Brave Search API is the supported reliable path
(`BRAVE_SEARCH_API_KEY`); the chain below is the best effort for an instance
without a key.

Brave's free plan is 2,000 queries per 30 days at one per second, and every
reply carries the remaining quota. The engine reads it: a per-second limit is
retried after the interval Brave names; a spent month is **not** retried — the
tool skips Brave until the window resets and says so in its result
(`brave_skipped`, `brave_quota`). A Brave answer carries `brave_quota` once
fewer than a tenth of the month remains, and the `search_quota_detector` pages
a warning at that point and a critical alert when the month is gone. The fix
in either case is a second provider key or a paid plan.

The `web_search` tool grades the answer it gets back. It scores results by the
*rare* terms of the query — a term carried by nearly every result is what the
results have in common, not evidence they answer the question — and always
requires a place or number the operator named to appear. When SearXNG errors,
reports its general engines unresponsive, or comes back failing that grade, the
search re-runs through the `browser` provider: the engine's own browser loads a
real results page **in a background tab**, never moving the page an agent is
working on. It advances to the next source when one returns too few rows *or*
when the query named a place and the rows never mention it — one engine pins a
local query to the egress IP's own city, another honours the words that were
typed — and the rows that name the place lead the answer, with `place_source`
saying which source supplied them. The result then carries
`"provider": "browser"`, `"fallback_from": "searxng"`, a `fallback_reason`,
`sources` (every source tried, in order), and the unresponsive-engine list.

`fallback_reason` values: `low_relevance`, `missing_place_terms`,
`engines_unresponsive`, `error`, `browser_low_relevance` (the browser answer
missed too), `browser_parse_empty` (page loaded, nothing parsed — the result
selectors have moved), `browser_blocked` (challenge/interstitial),
`browser_timeout`, `browser_denied` (the run may not use the browser tool),
`browser_unavailable`, `browser_fallback_disabled`.

A local-looking query ("… near X", "… in Springfield", a postcode) also gets up
to five OpenStreetMap rows under `places`: for a mapped category the place is
geocoded once with Nominatim — using exactly the words the query gave, never an
inferred city or state — and the amenities around it come from Overpass;
anything else falls back to a free-text Nominatim lookup. Both APIs share one
≤1 request/second courtesy budget. When the local path runs and finds nothing,
the result says why in `places_reason`: `geocode_failed:<place>`,
`overpass_empty`, `overpass_error`, `category_unmapped`, or
`place_not_in_query`.

An agent can force one provider with the tool's `provider` argument
(`auto`, `searxng`, `browser`, `brave`, `perplexity`); `auto`, or omitting it,
runs the chain above. `ROBOTHOR_WEB_SEARCH_BROWSER_FALLBACK=off` disables the *implicit*
browser fallback (it drives a headed browser on the operator's display); an
explicit `provider="browser"` still runs.

`perplexity` is an outside AI service: the query leaves the instance for it.
It is never part of the automatic chain, runs only when an agent names it, and
needs `PERPLEXITY_API_KEY`; without that key no request is sent and the result
says the credential is missing.

## Budgets and stops

The fleet hourly cost cap (`ROBOTHOR_HOURLY_COST_CAP_USD`, 5.0) reports and
never stops a run: a run that reaches it carries a `budget_stop` step with mode
`observe`, the existing alert is raised, and the run continues. The per-run
runaway-token hard cap (`ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS`, 5,000,000) stops
the run that reaches it: the step has mode `enforce`, the run is marked
`budget_exhausted` with the reason, a critical alert is raised, and the person
who asked is told the request grew too large to finish and to narrow or split
it. Raise the number for an instance whose runs legitimately need more. `genus doctor --only budget_stops.recent`
counts the last day's stops. The full inventory of budgets, caps and stops is
in `docs/BUDGETS_AND_STOPS.md` (repository only).

## Failure-mode detectors

`ROBOTHOR_DETECTORS_ENABLED=0` disables every detector; what each one watches
is in `docs/OBSERVABILITY.md` (repository only), under failure-mode detectors.
`ROBOTHOR_RECORD_ASSISTANT_TURNS` persists each assistant turn onto its
`agent_run_steps` row so a finished run's reasoning can be read back. It is off
by default and should stay off unless you need it: a turn contains whatever the
agent was reasoning about, which on a real instance is the operator's own data.

## Reading settings from Python

```python
from robothor.config import get_config

cfg = get_config()
print(cfg.db.dsn)           # "dbname=robothor_memory port=5432 user=..." —
                            # host= is omitted entirely when the host is
                            # empty, which is how libpq is told to use the
                            # Unix socket
print(cfg.redis.url)        # "redis://127.0.0.1:6379/0"
print(cfg.ollama.base_url)  # "http://127.0.0.1:11434"
print(cfg.workspace)        # Path("<workspace>")
```

The config is a singleton. Call `reset_config()` in tests to reload from the
environment.
