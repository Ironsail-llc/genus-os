<!--
GENERATED FILE — do not edit.

Rendered from robothor/cli/_build_parser() by scripts/gen_cli_doc.py.
Add or rename a verb there and re-run the script; the committed file and the
generator output are compared in tests/test_cli_doc_generated.py.
-->

# CLI reference

Every verb the `genus` command accepts, with its flags and their defaults.

`genus` is the documented name. `genusos` and `robothor` are aliases for the
same entry point — existing systemd units, cron entries and older runbooks
invoke them, and they keep working.

Where to start, rather than reading this top to bottom:

| I want to… | Command |
| --- | --- |
| install an instance | `genus init` — and see the [quick start](../quickstart.md) |
| find out why an instance is unhealthy | `genus doctor` |
| repair what a diagnostic can repair | `genus doctor --fix` |
| read or change a setting | `genus config get`, `genus config set`, `genus config explain` |
| apply the schema, or see where it stands | `genus migrate`, `genus migrate --status` |
| get back into a fresh instance headlessly | `genus auth setup-link` |

Settings are documented in the [configuration reference](configuration.md),
not here: a flag belongs to one command, a setting to the whole instance.

43 verbs.

## `genus plugin`

List installed plugins, record them, and enable or disable one.

Usage: `genus plugin {list,info,enable,disable,sync,install,remove,new,doctor}`

### `genus plugin list`

Installed plugins, what they contribute, and any refusals.

Usage: `genus plugin list`

### `genus plugin info`

Everything known about one distribution.

Usage: `genus plugin info <name>`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Distribution name, e.g. genus-hostinfo |

### `genus plugin enable`

Let a recorded plugin load again.

Usage: `genus plugin enable <name>`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Distribution name |

### `genus plugin disable`

Stop a plugin being imported at all.

Usage: `genus plugin disable <name>`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Distribution name |

### `genus plugin sync`

Record the installed distributions in the lockfile.

Usage: `genus plugin sync [--force] [--strict] [--check]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--force` | — | off | Rebuild even when the existing lockfile cannot be read, accepting the loss of every disable it recorded |
| `--strict` | — | off | Exit 3 when any plugin's workspace files were refused or failed (the others are still synced) |
| `--check` | — | off | Write nothing; exit 1 when an installed plugin's patch is not in effect on the agent it targets |

### `genus plugin install`

Install a plugin from a signed index, or an offline wheel.

Usage: `genus plugin install <name> [--index INDEX] [--sha256 SHA256] [--accept-review] [--scan-prompts] [--dry-run]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Distribution name (optionally name==version), or the path or https URL of a wheel — a wheel also needs --sha256 |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--index` | `INDEX` | — | Read only this index URL, instead of the configured ones |
| `--sha256` | `SHA256` | — | Required when installing a wheel directly: the wheel's SHA-256. There is no signed index vouching for a file you name yourself. |
| `--accept-review` | — | off | Install a plugin the scan flagged for review, having read the reasons |
| `--scan-prompts` | — | off | Also run the platform's injection screen over any prompt text the wheel ships (off by default; the static scan only notices the files) |
| `--dry-run` | — | off | Print what would be downloaded, its hash, the verdict and the pip command, and write nothing |

### `genus plugin remove`

Uninstall a plugin this platform installed and drop its row.

Usage: `genus plugin remove <name> [--force]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Distribution name |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--force` | — | off | Remove even when the lockfile has no record that this platform installed it |

### `genus plugin new`

Scaffold a plugin repository: a tool, an agent, tests and CI.

Usage: `genus plugin new <name> [--dir DIR]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Plugin name, e.g. example-agent: also the agent id and package name |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--dir` | `DIR` | — | Where to write it (default: ./<name>) |

### `genus plugin doctor`

The plugins category of `genus doctor`.

Usage: `genus plugin doctor [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |

## `genus init`

Interactive setup wizard.

Usage: `genus init [--yes] [--docker] [--skip-models] [--skip-db] [--workspace WORKSPACE] [--substrate SUBSTRATE] [--wait-timeout SECONDS] [--image-tag TAG] [--dry-run] [--json] [--offline] [--preset PRESET] [--provider PROVIDER] [--model MODEL] [--secrets-backend SECRETS_BACKEND] [--telegram-token TELEGRAM_TOKEN] [--owner-name OWNER_NAME] [--owner-email OWNER_EMAIL] [--start]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--yes`, `-y` | — | off | Non-interactive mode |
| `--docker` | — | off | Use Docker for infrastructure |
| `--skip-models` | — | off | Skip Ollama model pulling |
| `--skip-db` | — | off | Skip database migration |
| `--workspace` | `WORKSPACE` | — | Workspace dir (default: ~/robothor) |
| `--substrate` | `SUBSTRATE` | — | Where the instance runs: local or compose (systemd and helm are not yet selectable) |
| `--wait-timeout` | `SECONDS` | `180` | How long --substrate compose waits for the stack to answer /ready (default: 180) |
| `--image-tag` | `TAG` | — | Released image tag --substrate compose runs (default: v<this CLI's version>; there is no floating `latest`) |
| `--dry-run` | — | off | Print the plan and write nothing |
| `--json` | — | off | Emit the plan, the step results and the first-run URL as JSON on stdout |
| `--offline` | — | off | Record the provider choice without testing it (no completion is made) |
| `--preset` | `PRESET` | — | Agent catalogue preset to install (see: genus agent catalog) |
| `--provider` | `PROVIDER` | — | Model provider id to configure |
| `--model` | `MODEL` | — | Model id to test and record |
| `--secrets-backend` | `env` \| `file` \| `sops` | — | Where this instance's credentials come from (default: env) |
| `--telegram-token` | `TELEGRAM_TOKEN` | — | Verify and configure a Telegram bot token (optional; nothing asks for one) |
| `--owner-name` | `OWNER_NAME` | — | Operator's name for owner.yaml |
| `--owner-email` | `OWNER_EMAIL` | — | Operator's email for owner.yaml |
| `--start` | — | off | Start the services at the end instead of printing the commands |

## `genus upgrade`

Upgrade platform to latest version.

Usage: `genus upgrade [--dry-run] [--pull] [--skip-migrations]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--dry-run` | — | off | Show what would change |
| `--pull` | — | off | Also run 'git pull --ff-only' (git checkouts only; wheels use pip) |
| `--skip-migrations` | — | off | Skip database migrations |

## `genus migrate`

Run database migrations.

Usage: `genus migrate [--dry-run] [--check] [--status] [--adopt-baseline] [--adopt-through MIGRATION_ID]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--dry-run` | — | off | Print SQL without executing |
| `--check` | — | off | Check if required tables exist |
| `--status` | — | off | Show the canonical migration ledger |
| `--adopt-baseline` | — | off | Adopt history this runner never wrote: record the baseline, plus every migration the legacy .robothor/migrations_applied.yaml names, as applied without executing them. For databases created by the retired initdb snapshot or the retired 'robothor upgrade' glob. |
| `--adopt-through` | `MIGRATION_ID` | — | Adopt every migration up to and including MIGRATION_ID without executing them — name the last migration this database already holds. Implies --adopt-baseline. Use when the ledger's only evidence is the legacy schema_migrations table and no side-ledger survives. |

## `genus snapshot`

Create, verify, restore, and retain instance snapshots.

Usage: `genus snapshot {create,list,verify,restore,prune}`

### `genus snapshot create`

Create an atomic snapshot.

Usage: `genus snapshot create [--repository REPOSITORY] [--output OUTPUT] [--workspace WORKSPACE] [--include-secrets] [--plaintext] [--passphrase-env PASSPHRASE_ENV] [--skip-database] [--skip-workspace] [--force]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--repository` | `REPOSITORY` | — | Snapshot repository directory |
| `--output` | `OUTPUT` | — | Exact output file path |
| `--workspace` | `WORKSPACE` | — | Workspace to snapshot |
| `--include-secrets` | — | off | Include .vault-key and existing federation identity key (requires encryption; never includes env secrets) |
| `--plaintext` | — | off | Explicitly disable encryption (forbidden with --include-secrets) |
| `--passphrase-env` | `PASSPHRASE_ENV` | `GENUS_SNAPSHOT_PASSPHRASE` | Environment variable holding the encryption passphrase |
| `--skip-database` | — | off | Create a workspace-only snapshot |
| `--skip-workspace` | — | off | Create a database-only snapshot |
| `--force` | — | off | Replace the exact --output path atomically |

### `genus snapshot list`

List managed snapshots.

Usage: `genus snapshot list [--repository REPOSITORY]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--repository` | `REPOSITORY` | — | Snapshot repository directory |

### `genus snapshot verify`

Authenticate, checksum, inspect, and compatibility-check a snapshot.

Usage: `genus snapshot verify <snapshot> [--passphrase-env PASSPHRASE_ENV]`

| Argument | Required | Description |
| --- | --- | --- |
| `snapshot` | yes | Snapshot file |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--passphrase-env` | `PASSPHRASE_ENV` | `GENUS_SNAPSHOT_PASSPHRASE` | Environment variable holding the decryption passphrase |

### `genus snapshot restore`

Verify/dry-run by default; restore only with explicit confirmation.

Usage: `genus snapshot restore <snapshot> [--workspace WORKSPACE] [--passphrase-env PASSPHRASE_ENV] [--database-only] [--workspace-only] [--confirm] [--force]`

| Argument | Required | Description |
| --- | --- | --- |
| `snapshot` | yes | Snapshot file |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--workspace` | `WORKSPACE` | — | Target workspace |
| `--passphrase-env` | `PASSPHRASE_ENV` | `GENUS_SNAPSHOT_PASSPHRASE` | Environment variable holding the decryption passphrase |
| `--database-only` | — | off | Restore only PostgreSQL |
| `--workspace-only` | — | off | Restore only workspace state |
| `--confirm` | — | off | Execute the restore instead of a dry run |
| `--force` | — | off | Authorize destructive DB cleaning and workspace replacement |

### `genus snapshot prune`

Apply retention policy (dry-run unless --confirm).

Usage: `genus snapshot prune [--repository REPOSITORY] [--keep KEEP] [--older-than-days OLDER_THAN_DAYS] [--confirm]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--repository` | `REPOSITORY` | — | Snapshot repository directory |
| `--keep` | `KEEP` | `7` | Always keep at least this many newest snapshots |
| `--older-than-days` | `OLDER_THAN_DAYS` | — | Delete only snapshots older than N days |
| `--confirm` | — | off | Delete selected snapshots |

## `genus config`

Read and change settings.

Usage: `genus config {get,set,explain,list,validate,schema}`

### `genus config get`

Print one setting and where it came from.

Usage: `genus config get <name> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Environment variable name, e.g. ROBOTHOR_ENGINE_PORT |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |

### `genus config set`

Change one setting.

Usage: `genus config set <name> <value> [--json] [--apply] [--override]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Environment variable name |
| `value` | yes | New value; validated against the declared type |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |
| `--apply` | — | off | Change it in the layer that wins (a systemd drop-in when a unit sets it, else config.yaml), reload systemd and schedule the restart in 15s (uses sudo) |
| `--override` | — | off | With --apply: write a drop-in sorting after a later one that sets the variable |

### `genus config explain`

Everything declared about a setting.

Usage: `genus config explain <name> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Environment variable name |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |

### `genus config list`

List settings with their sources.

Usage: `genus config list [--group GROUP] [--changed] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--group` | `GROUP` | — | Only this group (e.g. engine) |
| `--changed` | — | off | Only settings that are not on their default |
| `--json` | — | off | Machine-readable output |

### `genus config validate`

Validate system configuration and connectivity.

Usage: `genus config validate [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |

### `genus config schema`

Print the JSON Schema of every declared setting.

Usage: `genus config schema`

## `genus channel`

List delivery channels, verify one, or add its credentials.

Usage: `genus channel {list,verify,add,access}`

### `genus channel list`

Every channel a manifest's delivery.channel could resolve to.

Usage: `genus channel list [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Machine-readable output |

### `genus channel verify`

Prove a channel works, step by step (exit 1 on a failed step, 2 if unset).

Usage: `genus channel verify <name> [--target TARGET] [--to TARGET] [--tenant TENANT] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Channel name, e.g. slack |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--target` | `TARGET` | — | Where to post the test message; defaults to the channel's |
| `--to` | `TARGET` | — | Alias for --target. The email channel has no configured fallback address, so it is named here every time |
| `--tenant` | `TENANT` | — | Tenant whose do-not-contact list the email channel checks --to against. Defaults to this instance's configured tenant |
| `--json` | — | off | Machine-readable output |

### `genus channel add`

Store a channel's credentials.

Usage: `genus channel add <name> [--bot-token BOT_TOKEN] [--app-token APP_TOKEN] [--smtp-password SMTP_PASSWORD] [--app-password APP_PASSWORD] [--app-id APP_ID] [--tenant-id TENANT_ID] [--verify-target VERIFY_TARGET] [--from-address FROM_ADDRESS] [--smtp-host SMTP_HOST] [--smtp-port SMTP_PORT] [--smtp-starttls SMTP_STARTTLS] [--smtp-user SMTP_USER] [--to TO]`

| Argument | Required | Description |
| --- | --- | --- |
| `name` | yes | Channel name, e.g. slack |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--bot-token` | `BOT_TOKEN` | — | REFUSED: a token on a command line is world-readable. Use the prompt or export ROBOTHOR_SLACK_BOT_TOKEN |
| `--app-token` | `APP_TOKEN` | — | REFUSED, as --bot-token. Export ROBOTHOR_SLACK_APP_TOKEN instead |
| `--smtp-password` | `SMTP_PASSWORD` | — | REFUSED, as --bot-token. Export ROBOTHOR_EMAIL_SMTP_PASSWORD instead |
| `--app-password` | `APP_PASSWORD` | — | REFUSED, as --bot-token. Export ROBOTHOR_TEAMS_APP_PASSWORD instead |
| `--app-id` | `APP_ID` | — | Entra application (client) id of the Azure Bot backing the Teams channel. Not a secret: it is the audience every inbound activity is checked against |
| `--tenant-id` | `TENANT_ID` | — | Directory (tenant) id a single-tenant Teams bot authenticates against. Not this instance's Genus tenant id |
| `--verify-target` | `VERIFY_TARGET` | — | Conversation `genus channel verify` and the doctor post their test message to. Never a delivery fallback |
| `--from-address` | `FROM_ADDRESS` | — | Address the email channel sends FROM over SMTP. Required for the SMTP transport; the gws transport sends as its own account |
| `--smtp-host` | `SMTP_HOST` | — | SMTP server for the email channel's fallback transport |
| `--smtp-port` | `SMTP_PORT` | — | SMTP port. 587 is submission with STARTTLS, 465 is TLS |
| `--smtp-starttls` | `true` \| `false` | — | Upgrade the SMTP session with STARTTLS before authenticating. Default true; ignored on port 465 |
| `--smtp-user` | `SMTP_USER` | — | SMTP username, if the server needs one |
| `--to` | `vault` \| `env` | — | Where to write: the vault, or the instance env file. Default: the vault when this instance has a master key, the env file otherwise |

### `genus channel access`

Who may drive this instance over a channel: pending pairings, approvals, revocations.

Usage: `genus channel access {list,approve,deny,revoke}`

## `genus doctor`

Diagnose this instance and optionally repair what can be repaired.

Usage: `genus doctor [--fix] [--dry-run] [--json] [--only ID] [--category C] [--agent ID] [--offline] [--timeout S]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--fix` | — | off | Repair the failures that declare themselves repairable (migrations, RBAC seed) |
| `--dry-run` | — | off | With --fix, report what would be repaired |
| `--json` | — | off | Machine-readable output |
| `--only` | `ID` | — | Run one check by id |
| `--category` | `C` | — | Run one category, e.g. database |
| `--agent` | `ID` | — | Per-agent checks (e.g. --category capabilities) report only this agent |
| `--offline` | — | off | Make no upstream call; the provider completion check is skipped |
| `--timeout` | `S` | `5.0` | Per-check budget in seconds |

## `genus serve`

Start the API server.

Usage: `genus serve [--host HOST] [--port PORT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--host` | `HOST` | `127.0.0.1` | Bind address |
| `--port` | `PORT` | `9099` | Port |

## `genus mcp`

Start the MCP server (stdio transport).

Usage: `genus mcp`

## `genus goals`

Manage durable short- and long-term goal pursuit.

Usage: `genus goals {list,enable,disable,create,adopt,get,pause,resume,cancel,approve,reconcile,update} [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — |  |

### `genus goals list`

Usage: `genus goals list`

### `genus goals enable`

Usage: `genus goals enable`

### `genus goals disable`

Usage: `genus goals disable`

### `genus goals create`

Usage: `genus goals create <objective> [--criterion CRITERION] [--kind KIND] [--mode MODE] [--parent-goal-id PARENT_GOAL_ID] [--cost-budget-usd COST_BUDGET_USD] [--max-attempts MAX_ATTEMPTS] [--deadline-seconds DEADLINE_SECONDS] [--token-budget TOKEN_BUDGET] [--review-seconds REVIEW_SECONDS] [--human-review]`

| Argument | Required | Description |
| --- | --- | --- |
| `objective` | yes |  |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--criterion` | `CRITERION` | — |  |
| `--kind` | `short` \| `long` | `short` |  |
| `--mode` | `finite` \| `ongoing` | `finite` |  |
| `--parent-goal-id` | `PARENT_GOAL_ID` | — |  |
| `--cost-budget-usd` | `COST_BUDGET_USD` | — | Optional monetary spending cap in USD (omit for unlimited) |
| `--max-attempts` | `MAX_ATTEMPTS` | — | Optional maximum number of runs |
| `--deadline-seconds` | `DEADLINE_SECONDS` | — | Optional wall-clock deadline in seconds |
| `--token-budget` | `TOKEN_BUDGET` | — | Deprecated (ignored; token budgets are not enforced) |
| `--review-seconds` | `REVIEW_SECONDS` | `86400` |  |
| `--human-review` | — | off |  |

### `genus goals adopt`

Usage: `genus goals adopt <legacy_task_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `legacy_task_id` | yes |  |

### `genus goals get`

Usage: `genus goals get <goal_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

### `genus goals pause`

Usage: `genus goals pause <goal_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

### `genus goals resume`

Usage: `genus goals resume <goal_id> [--cost-budget-usd COST_BUDGET_USD] [--max-attempts MAX_ATTEMPTS] [--deadline-seconds DEADLINE_SECONDS] [--token-budget TOKEN_BUDGET] [--clear-cost-budget]`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--cost-budget-usd` | `COST_BUDGET_USD` | — | Optional monetary spending cap in USD (omit for unlimited) |
| `--max-attempts` | `MAX_ATTEMPTS` | — | Optional maximum number of runs |
| `--deadline-seconds` | `DEADLINE_SECONDS` | — | Optional wall-clock deadline in seconds |
| `--token-budget` | `TOKEN_BUDGET` | — | Deprecated (ignored; token budgets are not enforced) |
| `--clear-cost-budget` | — | off | Clear any monetary USD budget cap (make unlimited) |

### `genus goals cancel`

Usage: `genus goals cancel <goal_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

### `genus goals approve`

Usage: `genus goals approve <goal_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

### `genus goals reconcile`

Clear recovery state and settle uncertain effects after operator review.

Usage: `genus goals reconcile <goal_id> [--note NOTE]`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--note` | `NOTE` | `Reconciled by operator via CLI` | Audit note describing what was verified |

### `genus goals update`

Apply a versioned GoalUpdate JSON object.

Usage: `genus goals update <goal_id> [--file FILE]`

| Argument | Required | Description |
| --- | --- | --- |
| `goal_id` | yes |  |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--file` | `FILE` | — | JSON file, or - for stdin |

## `genus effects`

List unresolved writes and record what happened to one.

Usage: `genus effects {list,resolve} [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant id (default: the default tenant) |

### `genus effects list`

Writes whose outcome is unknown, oldest first.

Usage: `genus effects list`

### `genus effects resolve`

Record whether an unresolved write took effect, and why you know.

Usage: `genus effects resolve <effect_id> [--outcome OUTCOME] [--reason REASON] [--actor ACTOR]`

| Argument | Required | Description |
| --- | --- | --- |
| `effect_id` | yes | The effect id the refusal or `list` names |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--outcome` | `applied` \| `not-applied` | — |  |
| `--reason` | `REASON` | — | What you checked, kept with the record |
| `--actor` | `ACTOR` | `operator:cli` | Who is recording it (default: operator:cli) |

## `genus goal`

Manage the active long-running session goal.

Usage: `genus goal {set,status,evidence,complete,edit-objective,add-criterion,set-target,remove-target} [--tenant TENANT] [--agent AGENT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (defaults to ROBOTHOR_DEFAULT_TENANT or 'default') |
| `--agent` | `AGENT` | — | Agent ID for a per-agent goal (workspace goal otherwise, owner=main) |

### `genus goal set`

Create the active session goal.

Usage: `genus goal set <objective> [--criteria CRITERIA] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `objective` | yes | Goal objective (one sentence) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--criteria` | `CRITERIA` | `[]` | Success criterion; repeat to provide an explicit completion contract |
| `--json` | — | off | Output JSON |

### `genus goal status`

Show the active session goal.

Usage: `genus goal status [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Output JSON |

### `genus goal evidence`

Record typed evidence.

Usage: `genus goal evidence [--kind KIND] [--summary SUMMARY] [--reference REFERENCE] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--kind` | `test_run` \| `commit` \| `ci_run` \| `note` | — | test_run: pytest:passed:N or run UUID; commit: git SHA validated via git cat-file; ci_run: https URL; note: free-form (does not satisfy completion) |
| `--summary` | `SUMMARY` | — | Short evidence summary |
| `--reference` | `REFERENCE` | — | Verifiable reference for this kind |
| `--json` | — | off | Output JSON |

### `genus goal complete`

Mark the active session goal complete.

Usage: `genus goal complete <note> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `note` | yes | Completion note |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Output JSON |

### `genus goal edit-objective`

Replace the goal's objective in place.

Usage: `genus goal edit-objective <objective> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `objective` | yes | New objective text |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

### `genus goal add-criterion`

Append a success criterion to the goal.

Usage: `genus goal add-criterion <text> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `text` | yes | Criterion text |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

### `genus goal set-target`

Add or replace a metric target on the goal.

Usage: `genus goal set-target <metric> <target> [--weight WEIGHT] [--window-days WINDOW_DAYS] [--category CATEGORY] [--id TARGET_ID] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `metric` | yes | Metric name (e.g. benchmark_pass_rate) |
| `target` | yes | Target comparator e.g. ">=0.85" or "<0.05" |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--weight` | `WEIGHT` | `1.0` |  |
| `--window-days` | `WINDOW_DAYS` | `7` |  |
| `--category` | `reach` \| `quality` \| `efficiency` \| `correctness` | `correctness` |  |
| `--id` | `TARGET_ID` | — | Stable id for this target (defaults to metric) |
| `--json` | — | off |  |

### `genus goal remove-target`

Remove a metric target by id.

Usage: `genus goal remove-target <target_id> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `target_id` | yes | Target id (typically the metric name) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

## `genus legacy-goal`

Usage: `genus legacy-goal {set,status,evidence,complete,edit-objective,add-criterion,set-target,remove-target} [--tenant TENANT] [--agent AGENT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (defaults to ROBOTHOR_DEFAULT_TENANT or 'default') |
| `--agent` | `AGENT` | — | Agent ID for a per-agent goal (workspace goal otherwise, owner=main) |

### `genus legacy-goal set`

Create the active session goal.

Usage: `genus legacy-goal set <objective> [--criteria CRITERIA] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `objective` | yes | Goal objective (one sentence) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--criteria` | `CRITERIA` | `[]` | Success criterion; repeat to provide an explicit completion contract |
| `--json` | — | off | Output JSON |

### `genus legacy-goal status`

Show the active session goal.

Usage: `genus legacy-goal status [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Output JSON |

### `genus legacy-goal evidence`

Record typed evidence.

Usage: `genus legacy-goal evidence [--kind KIND] [--summary SUMMARY] [--reference REFERENCE] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--kind` | `test_run` \| `commit` \| `ci_run` \| `note` | — | test_run: pytest:passed:N or run UUID; commit: git SHA validated via git cat-file; ci_run: https URL; note: free-form (does not satisfy completion) |
| `--summary` | `SUMMARY` | — | Short evidence summary |
| `--reference` | `REFERENCE` | — | Verifiable reference for this kind |
| `--json` | — | off | Output JSON |

### `genus legacy-goal complete`

Mark the active session goal complete.

Usage: `genus legacy-goal complete <note> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `note` | yes | Completion note |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Output JSON |

### `genus legacy-goal edit-objective`

Replace the goal's objective in place.

Usage: `genus legacy-goal edit-objective <objective> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `objective` | yes | New objective text |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

### `genus legacy-goal add-criterion`

Append a success criterion to the goal.

Usage: `genus legacy-goal add-criterion <text> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `text` | yes | Criterion text |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

### `genus legacy-goal set-target`

Add or replace a metric target on the goal.

Usage: `genus legacy-goal set-target <metric> <target> [--weight WEIGHT] [--window-days WINDOW_DAYS] [--category CATEGORY] [--id TARGET_ID] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `metric` | yes | Metric name (e.g. benchmark_pass_rate) |
| `target` | yes | Target comparator e.g. ">=0.85" or "<0.05" |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--weight` | `WEIGHT` | `1.0` |  |
| `--window-days` | `WINDOW_DAYS` | `7` |  |
| `--category` | `reach` \| `quality` \| `efficiency` \| `correctness` | `correctness` |  |
| `--id` | `TARGET_ID` | — | Stable id for this target (defaults to metric) |
| `--json` | — | off |  |

### `genus legacy-goal remove-target`

Remove a metric target by id.

Usage: `genus legacy-goal remove-target <target_id> [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `target_id` | yes | Target id (typically the metric name) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off |  |

## `genus memory-eval`

Run the memory retrieval benchmark suite.

Usage: `genus memory-eval [--suite SUITE] [--failure-report FAILURE_REPORT] [--release-manifest RELEASE_MANIFEST] [--tenant TENANT] [--keep] [--json] [--record] [--triggered-by TRIGGERED_BY] [--world] [--world-seed WORLD_SEED] [--world-size WORLD_SIZE] [--split SPLIT] [--answers] [--systems SYSTEMS] [--reference REFERENCE] [--token-budget TOKEN_BUDGET] [--repeats REPEATS] [--answer-model ANSWER_MODEL] [--judge-model JUDGE_MODEL] [--limit-per-stratum LIMIT_PER_STRATUM] [--concurrency CONCURRENCY] [--cache-dir CACHE_DIR] [--report REPORT] [--progress PROGRESS] [--extraction] [--fixtures FIXTURES] [--baseline BASELINE] [--from-report FROM_REPORT] [--extraction-model EXTRACTION_MODEL] [--record-baseline] [--benchmark BENCHMARK] [--benchmark-path BENCHMARK_PATH] [--limit LIMIT] [--limit-per-type LIMIT_PER_TYPE] [--abstention-stratum] [--half HALF] [--split-seed SPLIT_SEED] [--ingest INGEST] [--context-tokens CONTEXT_TOKENS] [--cells CELLS] [--answer-models ANSWER_MODELS] [--bench-dir BENCH_DIR] [--carry-forward CARRY_FORWARD] [--include-adversarial] [--extract-concurrency EXTRACT_CONCURRENCY] [--dry-run] [--rescore RESCORE]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--suite` | `SUITE` | `docs/benchmarks/memory/suite.yaml` | Path to the eval suite YAML |
| `--failure-report` | `FAILURE_REPORT` | — | Classify failures in saved benchmark records without database or model calls |
| `--release-manifest` | `RELEASE_MANIFEST` | — | Review a saved held-out evidence bundle without a database or model calls |
| `--tenant` | `TENANT` | — | Isolated eval tenant (default: memory-eval; memory-eval-world with --world) |
| `--keep` | — | off | Skip cleanup of seeded facts (debugging) |
| `--json` | — | off | Output JSON |
| `--record` | — | off | Write the result to benchmark_results so the fleet grader can see it |
| `--triggered-by` | `TRIGGERED_BY` | `manual` | Provenance recorded alongside the result (e.g. cron) |
| `--world` | — | off | Run the generated synthetic world instead of the suite file |
| `--world-seed` | `WORLD_SEED` | `1` | Seed for the synthetic world (same seed, same world) |
| `--world-size` | `small` \| `full` | `full` | Synthetic world size |
| `--split` | `dev` \| `held_out` \| `all` | `dev` | Which world cases, or with --extraction which labelled conversations, to score |
| `--answers` | — | off | With --world: answer and judge each case per system instead of substring scoring |
| `--systems` | `SYSTEMS` | `recall,recall_budget,keyword_only,raw_verbatim,full_context` | Comma-separated systems to compare (first is the system under test) |
| `--reference` | `REFERENCE` | — | Reference system for the deciding comparison (default: keyword_only) |
| `--token-budget` | `TOKEN_BUDGET` | `2048` | Context tokens every system may fill |
| `--repeats` | `REPEATS` | `1` | Repeat the answer runs to measure spread |
| `--answer-model` | `ANSWER_MODEL` | — | Model that answers (default: the generation model) |
| `--judge-model` | `JUDGE_MODEL` | — | Model for answers the rule judge cannot settle |
| `--limit-per-stratum` | `LIMIT_PER_STRATUM` | — | At most this many cases per stratum |
| `--concurrency` | `CONCURRENCY` | `4` | Cases answered at once (model slots) |
| `--cache-dir` | `CACHE_DIR` | — | Embedding cache directory (default: ~/.cache/...) |
| `--report` | `REPORT` | — | Write the JSON report here and a .md summary beside it |
| `--progress` | `PROGRESS` | — | Append each judged case to this JSONL; rerunning with it resumes |
| `--extraction` | — | off | Measure conversation fact extraction on the labelled set (no database) |
| `--fixtures` | `FIXTURES` | `docs/benchmarks/memory/conversation-facts.yaml` | With --extraction: the labelled conversations |
| `--baseline` | `BASELINE` | — | With --extraction: compare against this recorded baseline; exit 2 on a regression |
| `--from-report` | `FROM_REPORT` | — | With --extraction --record-baseline: record from this saved run report (repeatable) |
| `--extraction-model` | `EXTRACTION_MODEL` | — | With --extraction: the local model that extracts (default: the generation model) |
| `--record-baseline` | — | off | Write the report as the recorded baseline (world: under docs/benchmarks/memory/; extraction: to --baseline, or beside the fixtures) |
| `--benchmark` | `longmemeval` \| `locomo` | — | Run a public long-memory benchmark from --benchmark-path instead of the suite |
| `--benchmark-path` | `BENCHMARK_PATH` | — | Local benchmark file (downloaded, never committed) |
| `--limit` | `LIMIT` | — | With --benchmark: at most this many questions, stratified by type |
| `--limit-per-type` | `LIMIT_PER_TYPE` | — | With --benchmark: at most this many questions per type |
| `--abstention-stratum` | — | off | With --benchmark: abstention questions get their own quota in --limit / --limit-per-type |
| `--half` | `dev` \| `held_out` \| `all` | `all` | With --benchmark: only the seeded dev half, only the held-out half, or both |
| `--split-seed` | `SPLIT_SEED` | — | With --benchmark: seed of the dev / held-out split |
| `--ingest` | `segments` \| `extract` | `segments` | With --benchmark: raw chat and segments only, or also the product's fact extraction |
| `--context-tokens` | `CONTEXT_TOKENS` | — | With --benchmark: context budget(s) per question, comma-separated (default: the product's recall cap) |
| `--cells` | `CELLS` | — | With --benchmark: budget:answer-model pairs to run, comma-separated (default: every --context-tokens with every --answer-models) |
| `--answer-models` | `ANSWER_MODELS` | — | With --benchmark: comma-separated answer models, one cell each (openai/<id> is hosted) |
| `--bench-dir` | `BENCH_DIR` | — | With --benchmark: cache of contexts, answers and judgements, reused across runs |
| `--carry-forward` | `CARRY_FORWARD` | — | With --benchmark: systems whose cached contexts from any code version are reused |
| `--include-adversarial` | — | off | With --benchmark locomo: keep category 5, which published comparisons drop |
| `--extract-concurrency` | `EXTRACT_CONCURRENCY` | `1` | With --benchmark --ingest extract: extraction calls in flight (a server's parallel slots) |
| `--dry-run` | — | off | With --benchmark: print the questions, tokens and spend per cell; ingest and call nothing |
| `--rescore` | `RESCORE` | — | With --benchmark: re-score saved report(s), comma-separated, from their cached contexts (answer-turn evidence, loss split); no model call, no database |

## `genus memory-replay`

Replay real recall questions through today's and the new recall (read-only).

Usage: `genus memory-replay [--tenant TENANT] [--from-runs] [--from-chat] [--questions QUESTIONS] [--as-person AS_PERSON] [--as-user AS_USER] [--since SINCE] [--limit LIMIT] [--sample] [--seed SEED] [--compare COMPARE] [--json] [--out OUT] [--redact]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant whose questions and memory to read |
| `--from-runs` | — | off | The queries of past search_memory tool calls, read as the run could read |
| `--from-chat` | — | off | Recent user chat turns, each read as its conversation's owner |
| `--questions` | `QUESTIONS` | — | File with one question per line |
| `--as-person` | `AS_PERSON` | — | With --questions: read as this CRM person |
| `--as-user` | `AS_USER` | — | With --questions: read as this user id |
| `--since` | `SINCE` | — | Only questions since: 7d, 12h, 30m or a date |
| `--limit` | `LIMIT` | `50` | Questions to replay |
| `--sample` | — | off | A seeded random sample, not the newest |
| `--seed` | `SEED` | `1` | Seed for --sample |
| `--compare` | `COMPARE` | — | Two presets A,B (default today,new; also new+graph, new-segments) |
| `--json` | — | off | Output JSON |
| `--out` | `OUT` | — | Write the report here instead of stdout |
| `--redact` | — | off | Replace recalled text and questions with ids and lengths |

## `genus memory-identity`

CRM-anchored memory identity: seed, backfill, reverse.

Usage: `genus memory-identity {sync,backfill,reverse}`

### `genus memory-identity sync`

Give every CRM person and company exactly one linked memory node.

Usage: `genus memory-identity sync [--tenant TENANT] [--json] [--dry-run]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant to act on (required) |
| `--json` | — | off | Output JSON |
| `--dry-run` | — | off | Report what would change and write nothing |

### `genus memory-identity backfill`

Resolve the names in existing facts into mentions (resumable).

Usage: `genus memory-identity backfill [--tenant TENANT] [--json] [--dry-run] [--resume-from RESUME_FROM] [--batch-size BATCH_SIZE]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant to act on (required) |
| `--json` | — | off | Output JSON |
| `--dry-run` | — | off | Report what would change and write nothing |
| `--resume-from` | `RESUME_FROM` | — | Continue after this fact id (the last_fact_id of a previous run) |
| `--batch-size` | `BATCH_SIZE` | `500` | Facts per batch, one transaction each |

### `genus memory-identity reverse`

Reverse a resolution decision and re-point its mentions.

Usage: `genus memory-identity reverse [--tenant TENANT] [--json] [--dry-run] [--decision DECISION] [--reason REASON] [--entity ENTITY] [--fact FACT] [--all]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant to act on (required) |
| `--json` | — | off | Output JSON |
| `--dry-run` | — | off | Report what would change and write nothing |
| `--decision` | `DECISION` | — | Decision id to reverse |
| `--reason` | `REASON` | — | Why the decision was wrong |
| `--entity` | `ENTITY` | — | Entity id the mentions belong to instead (omit to leave them unresolved) |
| `--fact` | `FACT` | — | Only the decision's mention on this fact (repeatable); the decision stays live |
| `--all` | — | off | Every mention the decision carries, and the name from now on (preview with --dry-run) |

## `genus status`

Show system status.

Usage: `genus status`

## `genus start`

Start all Genus OS services.

Usage: `genus start`

## `genus stop`

Stop all Genus OS services.

Usage: `genus stop`

## `genus pipeline`

Run intelligence pipeline (coming in v0.2).

Usage: `genus pipeline [--tier TIER]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tier` | `1` \| `2` \| `3` | `1` | Pipeline tier (1=ingest, 2=analysis, 3=deep) |

## `genus version`

Show version.

Usage: `genus version`

## `genus tui`

Launch the terminal chat interface.

Usage: `genus tui [--url URL] [--session SESSION]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--url` | `URL` | `http://127.0.0.1:18800` | Engine URL |
| `--session` | `SESSION` | — | Session key (auto-generated if omitted) |

## `genus tunnel`

Manage tunnel/ingress config.

Usage: `genus tunnel {generate,status}`

### `genus tunnel generate`

Generate tunnel config from enabled services.

Usage: `genus tunnel generate [--provider PROVIDER] [--domain DOMAIN]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--provider` | `PROVIDER` | — | Provider: cloudflare, caddy (default: from env) |
| `--domain` | `DOMAIN` | — | Domain (default: from env) |

### `genus tunnel status`

Check tunnel connectivity.

Usage: `genus tunnel status`

## `genus vault`

Manage the secret vault.

Usage: `genus vault {init,set,get,list,delete,import-env,export-env,audit,rotate-resources}`

### `genus vault init`

Generate vault master key.

Usage: `genus vault init`

### `genus vault set`

Store a secret.

Usage: `genus vault set <key> [value] [--category CATEGORY]`

| Argument | Required | Description |
| --- | --- | --- |
| `key` | yes | Secret key (e.g. telegram/bot_token) |
| `value` | no | Value (prompted if omitted) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--category` | `CATEGORY` | `credential` | Category (default: credential) |

### `genus vault get`

Retrieve a secret.

Usage: `genus vault get <key>`

| Argument | Required | Description |
| --- | --- | --- |
| `key` | yes | Secret key |

### `genus vault list`

List secret keys.

Usage: `genus vault list [--category CATEGORY]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--category` | `CATEGORY` | — | Filter by category |

### `genus vault delete`

Delete a secret.

Usage: `genus vault delete <key>`

| Argument | Required | Description |
| --- | --- | --- |
| `key` | yes | Secret key to delete |

### `genus vault import-env`

Import secrets from .env file.

Usage: `genus vault import-env <file>`

| Argument | Required | Description |
| --- | --- | --- |
| `file` | yes | Path to .env file |

### `genus vault export-env`

Export all secrets as KEY=VALUE.

Usage: `genus vault export-env`

### `genus vault audit`

Audit secret usage across the codebase.

Usage: `genus vault audit`

### `genus vault rotate-resources`

Rotate the encryption key for personal vault resources and connected accounts.

Usage: `genus vault rotate-resources`

## `genus connector`

Manage the apps people may connect their own account to.

Usage: `genus connector {set,secret,list,remove}`

### `genus connector set`

Offer an app, or change one.

Usage: `genus connector set <file> [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `file` | yes | YAML declaration; it must hold no secret |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant (default: this instance's) |

### `genus connector secret`

Set an app's client secret, read from stdin and never shown.

Usage: `genus connector secret <id> [--from-env NAME] [--clear] [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `id` | yes | The app's id |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--from-env` | `NAME` | — | Read it from this environment variable instead |
| `--clear` | — | off | Forget it |
| `--tenant` | `TENANT` | — | Tenant (default: this instance's) |

### `genus connector list`

List the offered apps.

Usage: `genus connector list [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant (default: this instance's) |

### `genus connector remove`

Stop offering an app; connections to it stop working at once.

Usage: `genus connector remove <id> [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `id` | yes | The app's id |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant (default: this instance's) |

## `genus secrets`

Where this instance keeps its credentials.

Usage: `genus secrets {status,reload,migrate}`

### `genus secrets status`

Every credential: which store has it, which store wins, fingerprints.

Usage: `genus secrets status [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant id (default: this one) |

### `genus secrets reload`

Make the running engine re-read credentials and put retired keys back in rotation (run this after a top-up or a raised cap).

Usage: `genus secrets reload`

### `genus secrets migrate`

Move application credentials out of the environment and into the vault.

Usage: `genus secrets migrate [--from-env] [--dry-run] [--only NAME] [--overwrite NAME] [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--from-env` | — | off | Read candidates from this process's environment (required) |
| `--dry-run` | — | off | List what would be stored; write nothing |
| `--only` | `NAME` | — | Migrate only these names |
| `--overwrite` | `NAME` | — | Replace the vault's value for these names with the environment's. Without it a differing vault row is KEPT and reported, because the vault wins for application credentials and a migration must never revert a rotation. Per name, never a blanket flag. |
| `--tenant` | `TENANT` | — | Tenant id (default: this one) |

## `genus skills`

Skill library maintenance.

Usage: `genus skills {migrate-state,migrate-instance}`

### `genus skills migrate-state`

Move runtime keys (usage_count, last_used, state) out of tracked meta.json files into gitignored state.json sidecars (idempotent).

Usage: `genus skills migrate-state`

### `genus skills migrate-instance`

Move skills agents created out of the tracked agents/skills/ tree into this instance's own skills directory (idempotent).

Usage: `genus skills migrate-instance [--dry-run]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--dry-run` | — | off | Report what would move without touching anything |

## `genus agent`

Agent management.

Usage: `genus agent {scaffold,list,catalog,install,export,remove,update,resolve,import,setup,search,publish,bind,unbind}`

### `genus agent scaffold`

Scaffold a new agent.

Usage: `genus agent scaffold <agent_id> [--description DESCRIPTION]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID (kebab-case, e.g., ticket-router) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--description`, `-d` | `DESCRIPTION` | — | One-line description |

### `genus agent list`

List installed agents with source/version.

Usage: `genus agent list`

### `genus agent catalog`

Browse available templates.

Usage: `genus agent catalog [--department DEPARTMENT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--department`, `-d` | `DEPARTMENT` | — | Filter by department |

### `genus agent install`

Install agent from template or bundle.

Usage: `genus agent install [source] [--preset PRESET] [--yes] [--set SET] [--sha256 SHA256] [--id NEW_ID] [--strict] [--index INDEX] [--accept-review]`

| Argument | Required | Description |
| --- | --- | --- |
| `source` | no | Agent ID, template path, bundle directory, bundle .tar.gz, or https URL |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--preset` | `PRESET` | — | Install a preset group |
| `--yes`, `-y` | — | off | Non-interactive |
| `--set` | `SET` | `[]` | Override variables (key=value) |
| `--sha256` | `SHA256` | — | Expected SHA-256 of the bundle archive (required for a URL) |
| `--id` | `NEW_ID` | — | Install under a different agent ID |
| `--strict` | — | off | Refuse the install unless every requirement is already satisfied |
| `--index` | `INDEX` | — | Install from this signed index URL instead of the hub |
| `--accept-review` | — | off | Install a bundle the scan marked 'review' (never one it blocked) |

### `genus agent export`

Export an installed agent as a portable bundle.

Usage: `genus agent export <agent_id> [--out OUT] [--include-adapters] [--exported-at EXPORTED_AT]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID to export |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--out`, `-o` | `OUT` | — | Output directory, or a .tar.gz path (default: ./agent-<id>-<version>.tar.gz) |
| `--include-adapters` | — | off | Carry this agent's adapter definitions, with credentials collapsed to ${NAME} |
| `--exported-at` | `EXPORTED_AT` | — | Pin the bundle's exported_at timestamp (ISO-8601) for a reproducible build |

### `genus agent remove`

Remove an installed agent (assistant comes back at the next start: docs/ASSISTANT.md).

Usage: `genus agent remove <agent_id> [--archive]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID to remove |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--archive` | — | off | Archive instead of delete |

### `genus agent update`

Update agent from template.

Usage: `genus agent update [agent_id] [--template TEMPLATE]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | no | Agent ID (or all) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--template` | `TEMPLATE` | — | New template path |

### `genus agent resolve`

Preview variable resolution.

Usage: `genus agent resolve <path> [--dry-run] [--set SET]`

| Argument | Required | Description |
| --- | --- | --- |
| `path` | yes | Template bundle path |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--dry-run` | — | on | Preview only |
| `--set` | `SET` | `[]` | Override variables (key=value) |

### `genus agent import`

Reverse-engineer existing agent to template.

Usage: `genus agent import <agent_id> [--output OUTPUT]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID to import |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--output`, `-o` | `OUTPUT` | — | Output directory |

### `genus agent setup`

Interactive onboarding wizard.

Usage: `genus agent setup`

### `genus agent search`

Search the hub for agents.

Usage: `genus agent search [query] [--department DEPARTMENT]`

| Argument | Required | Description |
| --- | --- | --- |
| `query` | no | Search query |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--department`, `-d` | `DEPARTMENT` | — | Filter by department |

### `genus agent publish`

Publish template to hub.

Usage: `genus agent publish <repo_url>`

| Argument | Required | Description |
| --- | --- | --- |
| `repo_url` | yes | GitHub repo URL to publish |

### `genus agent bind`

Bind agent to channel/cron schedule.

Usage: `genus agent bind <agent_id> [--channel CHANNEL] [--cron CRON] [--to TO]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID to bind |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--channel` | `CHANNEL` | — | Delivery channel (e.g. telegram) |
| `--cron` | `CRON` | — | Cron expression (e.g. '0 * * * *') |
| `--to` | `TO` | — | Delivery target (e.g. chat ID) |

### `genus agent unbind`

Clear cron and set delivery to none.

Usage: `genus agent unbind <agent_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID to unbind |

## `genus federation`

Peer-to-peer instance networking.

Usage: `genus federation {init,invite,connect,status,list,export,suspend,remove}`

### `genus federation init`

Initialize instance identity (Ed25519 keypair).

Usage: `genus federation init`

### `genus federation invite`

Generate a connection invite token.

Usage: `genus federation invite [--name NAME] [--relationship RELATIONSHIP] [--ttl TTL]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--name` | `NAME` | — | Display name for the peer |
| `--relationship` | `parent` \| `child` \| `peer` | `peer` | Relationship to the connecting instance |
| `--ttl` | `TTL` | `24` | Token TTL in hours (default 24) |

### `genus federation connect`

Accept a connection invite token.

Usage: `genus federation connect <token> [--trust]`

| Argument | Required | Description |
| --- | --- | --- |
| `token` | yes | Invite token from the peer instance |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--trust` | — | off | Skip signature verification (use for pre-shared tokens on trusted networks) |

### `genus federation status`

Show all connections and their health.

Usage: `genus federation status`

### `genus federation list`

List connected instances.

Usage: `genus federation list`

### `genus federation export`

Expose a capability to a peer.

Usage: `genus federation export <connection> <capability>`

| Argument | Required | Description |
| --- | --- | --- |
| `connection` | yes | Connection ID |
| `capability` | yes | Capability to export |

### `genus federation suspend`

Suspend a connection.

Usage: `genus federation suspend <connection>`

| Argument | Required | Description |
| --- | --- | --- |
| `connection` | yes | Connection ID |

### `genus federation remove`

Disconnect from a peer.

Usage: `genus federation remove <connection>`

| Argument | Required | Description |
| --- | --- | --- |
| `connection` | yes | Connection ID |

## `genus auth`

Manage user accounts and identity.

Usage: `genus auth {bootstrap,grant-binding,grants,revoke-binding,setup-link}`

### `genus auth bootstrap`

Seed the owner.yaml operator as the tenant 'owner' account.

Usage: `genus auth bootstrap [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--json` | — | off | Output JSON |

### `genus auth grant-binding`

Arm a one-shot grant binding an existing account to its next SSO sign-in.

Usage: `genus auth grant-binding [--email EMAIL] [--tenant TENANT] [--ttl TTL] [--reason REASON] [--issuer ISSUER] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--email` | `EMAIL` | — | Account email to bind |
| `--tenant` | `TENANT` | — | Tenant ID (default: platform default) |
| `--ttl` | `TTL` | `15m` | Grant lifetime, e.g. 45s/15m/2h/1d |
| `--reason` | `REASON` | — | Audit reason |
| `--issuer` | `ISSUER` | — | Pin the grant to one IdP issuer URL (default: any allowlisted IdP) |
| `--json` | — | off | Output JSON |

### `genus auth grants`

List SSO binding grants.

Usage: `genus auth grants [--tenant TENANT] [--all] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: platform default) |
| `--all` | — | off | Include used/revoked/expired grants |
| `--json` | — | off | Output JSON |

### `genus auth revoke-binding`

Revoke a pending binding grant.

Usage: `genus auth revoke-binding <grant_id> [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `grant_id` | yes | Grant ID |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: any) |

### `genus auth setup-link`

Mint a fresh first-run /setup link (before an owner account exists).

Usage: `genus auth setup-link [--host HOST] [--ttl TTL] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--host` | `HOST` | — | Host the browser will reach the dashboard on (default: 127.0.0.1) |
| `--ttl` | `TTL` | — | Link lifetime, e.g. 45s/15m/2h (default: the configured TTL) |
| `--json` | — | off | Output JSON |

## `genus user`

Register/link users into the identity graph (closed-allowlist onboarding).

Usage: `genus user {list,add,link,link-face,set-password,mfa-reset}`

### `genus user list`

List tenant users.

Usage: `genus user list [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Filter by tenant (default: all tenants) |

### `genus user add`

Register a new user with full identity linkage.

Usage: `genus user add [--tenant TENANT] [--name NAME] [--role ROLE] [--telegram-id TELEGRAM_ID] [--email EMAIL] [--sso] [--person-id PERSON_ID] [--create-person]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |
| `--name` | `NAME` | — | Display name |
| `--role` | `ROLE` | — | Role: owner/admin/member/user/viewer/auditor |
| `--telegram-id` | `TELEGRAM_ID` | — | Telegram user id |
| `--email` | `EMAIL` | — | Email address |
| `--sso` | — | off | Create the account for SSO sign-in: active, with no password, ready for `auth grant-binding` (the same shape as the Helm's SSO invite) |
| `--person-id` | `PERSON_ID` | — | Link to an existing crm_people row |
| `--create-person` | — | off | Force-create a new crm_people row |

### `genus user link`

Link a Telegram id to a person.

Usage: `genus user link [--telegram-id TELEGRAM_ID] [--tenant TENANT] [--person-id PERSON_ID] [--email EMAIL]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--telegram-id` | `TELEGRAM_ID` | — | Telegram user id |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |
| `--person-id` | `PERSON_ID` | — | Existing crm_people id |
| `--email` | `EMAIL` | — | Look up the existing person by email |

### `genus user link-face`

Upsert a face label -> person binding.

Usage: `genus user link-face [--label LABEL] [--person-id PERSON_ID] [--display-name DISPLAY_NAME] [--tenant TENANT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--label` | `LABEL` | — | Face label |
| `--person-id` | `PERSON_ID` | — | crm_people id |
| `--display-name` | `DISPLAY_NAME` | — | Display name to store (default: derived from the person's CRM first+last name) |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |

### `genus user set-password`

Set a user account's local sign-in password (argon2id).

Usage: `genus user set-password <email> [--tenant TENANT] [--password-stdin]`

| Argument | Required | Description |
| --- | --- | --- |
| `email` | yes | Account email address |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |
| `--password-stdin` | — | off | Read the password from stdin instead of prompting (for automation) |

### `genus user mfa-reset`

Clear a user account's two-factor enrollment (they re-enroll).

Usage: `genus user mfa-reset <email> [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `email` | yes | Account email address |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |

## `genus export`

Export configuration as a portable bundle.

Usage: `genus export [--tenant TENANT] [--output OUTPUT] [--include-memory]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant` | `TENANT` | — | Tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |
| `--output` | `OUTPUT` | — | Output directory (default: ./robothor-export-<tenant>) |
| `--include-memory` | — | off | Include memory block contents (opt-in — may contain PII) |

## `genus import`

Import configuration from another agent platform.

Usage: `genus import [platform] [--source SOURCE] [--tenant TENANT]`

| Argument | Required | Description |
| --- | --- | --- |
| `platform` | no | Source platform (default: auto-detect) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--source` | `SOURCE` | — | Source path (file or directory) |
| `--tenant` | `TENANT` | — | Target tenant ID (default: ROBOTHOR_DEFAULT_TENANT) |

## `genus tenant`

Create, list, and inspect tenants; claim SSO domains; move accounts and workloads.

Usage: `genus tenant {create,list,status,set-domains,set-phi,move-account,move-workload,grant-handoff,list-handoffs,revoke-handoff}`

### `genus tenant create`

Create a new tenant.

Usage: `genus tenant create <id> [--name NAME] [--telegram-user-id TELEGRAM_USER_ID] [--parent PARENT]`

| Argument | Required | Description |
| --- | --- | --- |
| `id` | yes | Tenant ID (e.g. acme) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--name` | `NAME` | — | Display name (default: tenant ID) |
| `--telegram-user-id` | `TELEGRAM_USER_ID` | — | Bind a Telegram user id to the new tenant |
| `--parent` | `PARENT` | — | Parent tenant ID |

### `genus tenant list`

List all tenants.

Usage: `genus tenant list`

### `genus tenant status`

Show tenant details, memory stats, and recent run counts.

Usage: `genus tenant status <tenant_id>`

| Argument | Required | Description |
| --- | --- | --- |
| `tenant_id` | yes | Tenant ID |

### `genus tenant set-domains`

Set the email domains whose new SSO users are provisioned into this tenant.

Usage: `genus tenant set-domains <tenant_id> [domains]`

| Argument | Required | Description |
| --- | --- | --- |
| `tenant_id` | yes | Tenant ID |
| `domains` | no | Email domains (e.g. example.com); none clears the tenant's claim |

### `genus tenant set-phi`

Mark or unmark a tenant as regulated (sets contains_phi in tenant settings).

Usage: `genus tenant set-phi <tenant_id> [--contains-phi CONTAINS_PHI]`

| Argument | Required | Description |
| --- | --- | --- |
| `tenant_id` | yes | Tenant ID |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--contains-phi` | `CONTAINS_PHI` | — | Whether the tenant holds regulated data ('true' or 'false') |

### `genus tenant move-account`

Move an account and every row linked to it to another tenant.

Usage: `genus tenant move-account [--email EMAIL] [--to TO] [--from FROM_TENANT] [--role ROLE] [--detach-person] [--dry-run] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--email` | `EMAIL` | — | The account's email address |
| `--to` | `TO` | — | Target tenant ID |
| `--from` | `FROM_TENANT` | — | Source tenant ID, when the address has an account in more than one tenant |
| `--role` | `admin` \| `member` \| `viewer` | — | Role in the target tenant (default: keep it; an owner moving into a child tenant needs --role admin) |
| `--detach-person` | — | off | Leave the account's CRM contact and its history in the source tenant and give the account a new contact in the target (required when that contact has history) |
| `--dry-run` | — | off | Show what would move; change nothing |
| `--json` | — | off | Print the report as JSON |

### `genus tenant move-workload`

Move the history of named agents and workflows to another tenant.

Usage: `genus tenant move-workload [--from FROM_TENANT] [--to TO] [--agent AGENT] [--workflow WORKFLOW] [--dry-run] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--from` | `FROM_TENANT` | — | Tenant the workload ran in |
| `--to` | `TO` | — | Target tenant ID: a descendant or sibling under the same root |
| `--agent` | `AGENT` | `[]` | Agent ID to move (repeatable) |
| `--workflow` | `WORKFLOW` | `[]` | Workflow ID to move (repeatable) |
| `--dry-run` | — | off | Show what would move; change nothing |
| `--json` | — | off | Print the report as JSON |

### `genus tenant grant-handoff`

Create or update a cross-tenant A2A handoff grant (root shell required).

Usage: `genus tenant grant-handoff [--source-tenant SOURCE_TENANT] [--target-tenant TARGET_TENANT] [--direction DIRECTION] [--allowed-caller-agents ALLOWED_CALLER_AGENTS] [--allowed-target-agents ALLOWED_TARGET_AGENTS] [--allowed-skills ALLOWED_SKILLS] [--data-classification DATA_CLASSIFICATION] [--input-schema INPUT_SCHEMA] [--reply-schema REPLY_SCHEMA] [--allow-input-required] [--allow-unattended] [--required-attestations REQUIRED_ATTESTATIONS] [--max-rpm MAX_RPM] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--source-tenant` | `SOURCE_TENANT` | — | Source (caller) tenant ID |
| `--target-tenant` | `TARGET_TENANT` | — | Target (callee) tenant ID |
| `--direction` | `parent_to_child` \| `child_to_parent` \| `sibling` | — | Topological handoff direction |
| `--allowed-caller-agents` | `ALLOWED_CALLER_AGENTS` | — | Comma-separated list of permitted caller agent IDs (no wildcards) |
| `--allowed-target-agents` | `ALLOWED_TARGET_AGENTS` | — | Comma-separated list of permitted target agent IDs (no wildcards) |
| `--allowed-skills` | `ALLOWED_SKILLS` | — | Optional comma-separated list of permitted A2A skill IDs (no wildcards) |
| `--data-classification` | `non_phi` \| `phi` | `non_phi` | Maximum permitted data classification (default: non_phi) |
| `--input-schema` | `INPUT_SCHEMA` | — | Draft 2020-12 JSON Schema (inline JSON or @filepath) pinning request data parts (required for non_phi grants with additionalProperties: false) |
| `--reply-schema` | `REPLY_SCHEMA` | — | Optional Draft 2020-12 JSON Schema (inline JSON or @filepath) pinning reply data parts |
| `--allow-input-required` | — | off | Allow multi-turn replies (requires a closed --reply-schema on non_phi grants) |
| `--allow-unattended` | — | off | Permit unattended (cron/event/workflow) cross-tenant handoffs |
| `--required-attestations` | `REQUIRED_ATTESTATIONS` | — | Optional comma-separated list of required bridge attestations |
| `--max-rpm` | `MAX_RPM` | `30` | Maximum requests per minute for this grant (default: 30) |
| `--json` | — | off | Print the grant as JSON |

### `genus tenant list-handoffs`

List cross-tenant A2A handoff grants.

Usage: `genus tenant list-handoffs [--source-tenant SOURCE_TENANT] [--target-tenant TARGET_TENANT] [--direction DIRECTION] [--include-revoked] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--source-tenant` | `SOURCE_TENANT` | — | Filter by source tenant ID |
| `--target-tenant` | `TARGET_TENANT` | — | Filter by target tenant ID |
| `--direction` | `parent_to_child` \| `child_to_parent` \| `sibling` | — | Filter by direction |
| `--include-revoked` | — | off | Include revoked (inactive) grants |
| `--json` | — | off | Print grants as a JSON array |

### `genus tenant revoke-handoff`

Revoke a cross-tenant A2A handoff grant (root shell required).

Usage: `genus tenant revoke-handoff [--source-tenant SOURCE_TENANT] [--target-tenant TARGET_TENANT] [--direction DIRECTION] [--json]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--source-tenant` | `SOURCE_TENANT` | — | Source (caller) tenant ID |
| `--target-tenant` | `TARGET_TENANT` | — | Target (callee) tenant ID |
| `--direction` | `parent_to_child` \| `child_to_parent` \| `sibling` | — | Topological handoff direction |
| `--json` | — | off | Print revocation result as JSON |

## `genus run`

Run agent with a message (non-interactive).

Usage: `genus run [message] [--agent AGENT] [--model MODEL] [--print] [--json] [--timeout TIMEOUT]`

| Argument | Required | Description |
| --- | --- | --- |
| `message` | no | Task description (reads stdin if omitted) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--agent`, `-a` | `AGENT` | — | Agent ID (default: main) |
| `--model`, `-m` | `MODEL` | — | Model override |
| `--print` | — | off | Print final output only |
| `--json` | — | off | Output as JSON |
| `--timeout` | `TIMEOUT` | `600` | Timeout in seconds |

## `genus chat`

Interactive chat (launches TUI).

Usage: `genus chat`

## `genus agents`

List configured agents (shortcut).

Usage: `genus agents`

## `genus costs`

Show cost breakdown.

Usage: `genus costs [--hours HOURS]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--hours` | `HOURS` | `24` | Lookback hours |

## `genus codex`

Manage Codex subscription provider.

Usage: `genus codex {login,status,doctor,test}`

### `genus codex login`

Log in to Codex with ChatGPT.

Usage: `genus codex login [--with-access-token] [--device-auth]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--with-access-token` | — | off | Read CODEX_ACCESS_TOKEN from stdin via codex login |
| `--device-auth` | — | off | Use ChatGPT device-code sign-in (for headless servers and pods) |

### `genus codex status`

Show Codex login status.

Usage: `genus codex status`

### `genus codex doctor`

Validate ChatGPT subscription auth for codex/* models.

Usage: `genus codex doctor`

### `genus codex test`

Run a small codex/* provider call.

Usage: `genus codex test [prompt] [--model MODEL] [--timeout TIMEOUT]`

| Argument | Required | Description |
| --- | --- | --- |
| `prompt` | no |  |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--model` | `MODEL` | `codex/gpt-5.5` |  |
| `--timeout` | `TIMEOUT` | `120` |  |

## `genus claude-code`

Manage the Claude Code token the claude_code_* tools use.

Usage: `genus claude-code {login,status}`

### `genus claude-code login`

Run `claude setup-token` and store the token in the vault.

Usage: `genus claude-code login [--token-stdin] [--no-ping]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--token-stdin` | — | off | Read an existing token from stdin instead of running setup-token |
| `--no-ping` | — | off | Skip the one-turn proof call |

### `genus claude-code status`

Show the CLI version and token source, and prove it with a ping.

Usage: `genus claude-code status [--no-ping]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--no-ping` | — | off | Skip the one-turn proof call |

## `genus workspace`

Connect the mail and calendar backend (Microsoft 365).

Usage: `genus workspace {connect}`

### `genus workspace connect`

Connect Microsoft 365: create the app certificate, print the admin steps.

Usage: `genus workspace connect <provider> [--tenant-id TENANT_ID] [--client-id CLIENT_ID] [--assistant-mailbox ASSISTANT_MAILBOX] [--owner-mailbox OWNER_MAILBOX] [--canary-mailbox CANARY_MAILBOX] [--dry-run] [--rotate] [--enable] [--json]`

| Argument | Required | Description |
| --- | --- | --- |
| `provider` | yes | The provider to connect (Google needs no connect step) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--tenant-id` | `TENANT_ID` | — | Entra directory (tenant) id or verified domain |
| `--client-id` | `CLIENT_ID` | — | Application (client) id of the app registration |
| `--assistant-mailbox` | `ASSISTANT_MAILBOX` | — | The assistant's own mailbox |
| `--owner-mailbox` | `OWNER_MAILBOX` | — | The operator's mailbox (its calendar is managed) |
| `--canary-mailbox` | `CANARY_MAILBOX` | — | A third mailbox the app must NOT be able to read |
| `--dry-run` | — | off | Print the plan; write nothing to the vault or config |
| `--rotate` | — | off | Replace the stored certificate with a new one |
| `--enable` | — | off | Set workspace_provider=microsoft365, only if the doctor probe passes |
| `--json` | — | off | Machine-readable output |

## `genus engine`

Manage the agent engine.

Usage: `genus engine {run,start,stop,status,list,history,failures,workflow}`

### `genus engine run`

Run a single agent.

Usage: `genus engine run <agent_id> [--message MESSAGE] [--trigger TRIGGER] [--deep]`

| Argument | Required | Description |
| --- | --- | --- |
| `agent_id` | yes | Agent ID (from YAML manifest) |

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--message`, `-m` | `MESSAGE` | — | User message (default: cron payload) |
| `--trigger` | `TRIGGER` | `manual` | Trigger type |
| `--deep` | — | off | Use deep reasoning (RLM) instead of the normal agent loop |

### `genus engine start`

Start the engine daemon.

Usage: `genus engine start`

### `genus engine stop`

Stop the engine daemon.

Usage: `genus engine stop`

### `genus engine status`

Show engine status.

Usage: `genus engine status`

### `genus engine list`

List configured agents.

Usage: `genus engine list`

### `genus engine history`

Show recent agent runs.

Usage: `genus engine history [--agent AGENT] [--limit LIMIT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--agent` | `AGENT` | — | Filter by agent ID |
| `--limit` | `LIMIT` | `20` | Max results |

### `genus engine failures`

Failed, refused and denied tool calls and failed workflow steps, grouped.

Usage: `genus engine failures [--hours HOURS] [--json] [--tenant TENANT] [--limit LIMIT]`

| Flag | Takes | Default | Description |
| --- | --- | --- | --- |
| `--hours` | `HOURS` | `24` | Window in hours (default 24) |
| `--json` | — | off | Print JSON |
| `--tenant` | `TENANT` | — | Tenant id (default: this one) |
| `--limit` | `LIMIT` | `50` | Max groups printed |

### `genus engine workflow`

Manage workflows.

Usage: `genus engine workflow {list,run,pending,approve,reject}`

## Exit codes

Two commands make promises about their exit code, because scripts gate on them:

| Command | 0 | 1 | 2 |
| --- | --- | --- | --- |
| `genus init` | the instance is initialized | a required check failed and **nothing was written** | — |
| `genus doctor` | no `required` check failed | a `required` check failed, or the check `--only` named failed (any severity) | the doctor could not run (an unknown `--only` id, a registry that would not import) |

`genus doctor`'s 2 is deliberately separate from its 1: "nothing is wrong" and
"nothing was checked" must never share an exit code, or a typo in a CI gate
becomes a permanently green build.
