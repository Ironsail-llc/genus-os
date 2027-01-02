<!--
GENERATED FILE — do not edit.

Rendered from robothor/settings/model.py by scripts/gen_configuration_doc.py.
Change a setting there and re-run the script; the committed file and the
generator output are compared in tests/test_configuration_doc_generated.py.
-->

# Configuration reference

Every `ROBOTHOR_*` and `GENUS_*` setting Genus OS reads, with the exact
environment variable name.

Provider credentials that carry no Genus prefix — `OPENROUTER_API_KEY`,
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and their peers — are **not** in this
table. They belong to the providers, not to this platform, so they are
declared and documented with the provider integration that reads them rather
than renamed into a Genus namespace.

Settings resolve from four places, lowest priority first:

1. the defaults below,
2. the `settings:` block of `<workspace>/.robothor/config.yaml`,
3. the environment,
4. an explicit runtime override.

`<workspace>` is `$ROBOTHOR_WORKSPACE`, or `~/robothor` when that is unset.

Column meanings:

- **Restart** — what a change waits on. `no` means it is picked up without a
  restart; `next run` means the next invocation of the script or timer that
  reads it; anything else names the systemd units to restart. The units are
  declared on the setting itself, so `genus config set` prints the same
  answer this table does.
- **Secret** — holds a credential. These never have a default and are redacted
  by `genus config`.
- **Since** — the release that introduced the setting. `legacy` predates this
  registry; `unreleased` means it is merged but not yet in a tagged release, so
  it is in the container images built from `main` and not in the last `vX.Y.Z`.

Run `genus config schema` for the same information as JSON Schema.

562 settings in 18 groups.

## autonomy

Host paths for the isolated personal browser service and clients.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_AUTONOMY_CHROMIUM_EXECUTABLE` | str | _(empty)_ | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | Sandbox-capable Chromium executable for protected browsing. Empty uses system Chromium, then Playwright's installed browser. Requires the host's user-namespace policy. |
| `ROBOTHOR_AUTONOMY_DASHBOARD_ORIGIN` | str | _(empty)_ | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | Public HTTPS origin of the authenticated dashboard for secure enrollment links. Empty returns a relative account path; never use a merchant-provided destination. |
| `ROBOTHOR_AUTONOMY_ENABLED` | bool | `false` | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | Whether this instance offers personal automation at all: delegated accounts, applications and purchases under standing grants. Off by default, and off means absent — no dashboard page, no autonomy paragraph on any agent's system prompt, no autonomy wording in the browser tool schema, and no database lookup to decide. Turning it on only makes the feature reachable; each owner still enrols, switches execution on and writes a grant naming the agents it covers. |
| `ROBOTHOR_AUTONOMY_PAYMENT_EVENT_RETENTION_DAYS` | int | `2555` | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | How long a payment event is kept. Seven years by default, because these are financial records and a jurisdiction may require them for that long. NOT swept automatically: a payment position is reconstructed from its whole event log, so deleting part of one silently rewrites what was charged. Deleting them is an operator action against a closed operation, and the window above is the documented policy for it. |
| `ROBOTHOR_AUTONOMY_SOCKET` | str | `/run/robothor-autonomy/broker.sock` | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | Private Unix socket shared by the protected browser service and its authenticated clients. Its parent directory must be owned by the service user with mode 0700. |
| `ROBOTHOR_AUTONOMY_TERMS_RETENTION_DAYS` | int | `365` | `robothor-autonomy`, `robothor-engine`, `robothor-bridge` | no | legacy | How long a terms or receipt observation is kept before it is deleted outright. These hold the rendered review page — the owner's name, date of birth, address and the answers they gave a website — sealed with a key derived from the vault master key. The owner can also erase one at any time from the operation's page, which keeps the audit fact and drops the content. 0 disables the sweep and keeps them forever. |

## coding

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_CLAUDE_BIN` | str | _(empty)_ | no | no | unreleased | The Claude Code CLI a coding job runs. Empty looks for `claude` on PATH, then ~/.local/bin/claude (where the native installer puts it). |
| `ROBOTHOR_CLAUDE_CODE_AUTH` | str | `auto` | no | no | unreleased | How a coding job authenticates. `auto` (the default) uses the CLAUDE_CODE_OAUTH_TOKEN stored by `robothor claude-code login` when there is one, otherwise the Claude Code login the engine's user already has on this host. `token` requires the stored token; `host` always uses the host login. The host login needs ~/.claude writable by the engine unit; personal settings, plugins and MCP servers are excluded either way. |
| `ROBOTHOR_CLAUDE_CODE_MAX_BUDGET_USD` | float | `5.0` | no | no | unreleased | Default dollar cap for one coding job across all its rounds, when the agent names none. Each round is told only what is left. |
| `ROBOTHOR_CLAUDE_CODE_MAX_TURNS` | int | `80` | no | no | unreleased | Claude Code turns allowed in one round of a coding job (--max-turns). |
| `ROBOTHOR_CLAUDE_CODE_MODEL` | str | _(empty)_ | no | no | unreleased | Model alias a coding job uses when the agent names none (sonnet, opus, ...). Empty uses the Claude Code CLI's own default. |
| `ROBOTHOR_CLAUDE_CODE_ROUND_TIMEOUT` | float | `3600.0` | no | no | unreleased | Seconds one Claude Code round may run before its process group is killed. A killed round still counts, and the next one resumes the same session. |
| `ROBOTHOR_CODING_ALLOWED_DOMAINS` | str | _(empty)_ | no | no | unreleased | Comma-separated domains a code-mode job's sandboxed shell may reach (for example pypi.org,files.pythonhosted.org). Empty means no network at all. review and readonly jobs never have network, whatever this says. |
| `ROBOTHOR_CODING_BACKEND` | str | `claude_code` | no | no | unreleased | CLI backend for delegated coding and review jobs: `claude_code` (default) or `codex` (the Codex CLI with ChatGPT subscription auth). A model prefixed with `codex/` selects `codex` regardless of this setting. |
| `ROBOTHOR_CODING_GIT_EMAIL` | str | _(empty)_ | no | no | unreleased | Author email on coding-job commits. Empty uses the target repository's user.email, then a generic placeholder address. |
| `ROBOTHOR_CODING_GIT_NAME` | str | _(empty)_ | no | no | unreleased | Author name on coding-job commits. Empty uses the target repository's user.name, then a generic agent name. |
| `ROBOTHOR_CODING_MAX_CONCURRENT` | int | `2` | `robothor-engine` | no | unreleased | Coding jobs one tenant may run at once; more wait as `queued`. |
| `ROBOTHOR_CODING_REMOTES` | str | _(empty)_ | no | no | unreleased | Comma-separated remotes claude_code_repo_prepare may clone and claude_code_publish may push to: owner/repo (a GitHub repository) or a full clone URL. Empty refuses every remote. |
| `ROBOTHOR_CODING_REPO_ROOTS` | str | _(empty)_ | no | no | unreleased | Path-separated directories a coding job's repo_path must sit under. REQUIRED: empty refuses every claude_code_start. The live workspace itself, the service user's home itself, and any directory containing either are refused even under a root. The job still works only in its own worktree and never on main/master. |
| `ROBOTHOR_CODING_RETENTION_DAYS` | int | `7` | no | no | unreleased | Days a finished coding job's private config directory and genus/cc-* branch, and a failed code job's worktree, are kept before the reaper removes them. Merge or push a job's branch before then. A review or read-only job never keeps its worktree, failed or not. |
| `ROBOTHOR_CODING_SANDBOX` | str | `required` | no | no | unreleased | `required` (the default) runs a coding job's Bash inside Claude Code's sandbox and fails the job where the sandbox cannot start. `off` sends no sandbox settings, for hosts that cannot run bubblewrap (containers without user namespaces): the job's Bash then runs with the engine's own access, and only the Edit/Write and secret-path permission rules still apply. Any other value is treated as `required`. |
| `ROBOTHOR_CODING_VERIFY_TIMEOUT` | float | `900.0` | no | no | unreleased | Seconds a coding job's acceptance verify_command may run before it is killed and counted as a failure. |
| `ROBOTHOR_CODING_WORKSPACE` | str | _(empty)_ | no | no | unreleased | Directory claude_code_repo_prepare clones repositories into, one per remote at <dir>/<owner>/<repo>, created on first use. Empty turns claude_code_repo_prepare off. When set it is also a repo root for claude_code_start, in addition to ROBOTHOR_CODING_REPO_ROOTS. |
| `ROBOTHOR_CODING_WORKTREE_ROOT` | str | _(empty)_ | no | no | unreleased | Where coding jobs' git worktrees are created, one directory per job. Empty means <workspace>/.genus/worktrees. Must be writable by the engine: under the shipped unit that means inside the workspace or a ReadWritePaths= drop-in. |

## pr_review

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_PR_REVIEW_AGENT` | str | `pr-reviewer` | no | no | unreleased | Agent the intake assigns review tasks to. |
| `ROBOTHOR_PR_REVIEW_APPROVED_REACTION` | str | `👍` | no | no | unreleased | Emoji that replaces the claim reaction on the Chat message when its pull request is approved. Empty leaves the claim reaction in place. |
| `ROBOTHOR_PR_REVIEW_BLOCKING_EVENT` | str | `REQUEST_CHANGES` | no | no | unreleased | Review event posted when a blocker or major finding remains: REQUEST_CHANGES, or COMMENT for a reviewer that should never block a merge. Never APPROVE. |
| `ROBOTHOR_PR_REVIEW_BOT_LOGIN` | str | _(empty)_ | no | no | unreleased | GitHub login whose requested reviews are picked up, from any repository the token can read. Empty skips the requested-review source. |
| `ROBOTHOR_PR_REVIEW_BUDGET_USD` | float | `25.0` | no | no | unreleased | Dollar cap for one review job across its rounds. On a Claude subscription this is the CLI's notional cost, a runaway guard rather than a bill. |
| `ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES` | bool | `false` | no | no | unreleased | Also watch every Google Chat space (not direct messages or group chats) the signed-in Google account is a member of, so adding the account to a space is all it takes. The list is refreshed every 10 minutes; the spaces in ROBOTHOR_PR_REVIEW_CHAT_SPACE keep their behaviour and are polled first. Set ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS with it. False watches only the listed spaces. |
| `ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES` | str | _(empty)_ | no | no | unreleased | Comma-separated Chat spaces (spaces/...) that ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES never watches. A space listed in ROBOTHOR_PR_REVIEW_CHAT_SPACE is still watched. |
| `ROBOTHOR_PR_REVIEW_CHAT_LOOKBACK_MINUTES` | int | `60` | no | no | unreleased | On the first poll of a Chat space, how far back to read. Later polls continue from the stored cursor. |
| `ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS` | str | _(empty)_ | no | no | unreleased | Comma-separated Chat user resource names (users/...) whose messages are the reviewer's own and are never treated as requests. |
| `ROBOTHOR_PR_REVIEW_CHAT_SPACE` | str | _(empty)_ | no | no | unreleased | Google Chat space resource names (spaces/..., comma-separated for several) watched for pull-request links and re-review requests; results are announced in the original thread, in the space it was posted in. Empty, with ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES off, disables the Chat source. |
| `ROBOTHOR_PR_REVIEW_CLAIM_REACTION` | str | `👀` | no | no | unreleased | Emoji reacted on a Chat message when its pull request or re-review is queued. Empty reacts with nothing. |
| `ROBOTHOR_PR_REVIEW_CLONE_ROOT` | str | _(empty)_ | no | no | unreleased | Where pr_review_prepare keeps one clone per reviewed repository. Empty means <workspace>/.genus/pr-review/repos. When ROBOTHOR_CODING_REPO_ROOTS is set it must include this directory. |
| `ROBOTHOR_PR_REVIEW_DEEP_EFFORT` | str | `xhigh` | no | no | unreleased | Claude Code --effort for a deep review (low, medium, high, xhigh or max). Never lowers ROBOTHOR_PR_REVIEW_EFFORT. |
| `ROBOTHOR_PR_REVIEW_DEEP_LINES` | int | `1500` | no | no | unreleased | Changed lines (additions plus deletions) from which a review goes deep: ROBOTHOR_PR_REVIEW_DEEP_EFFORT and a full read of the diff before the result. |
| `ROBOTHOR_PR_REVIEW_EFFORT` | str | `high` | no | no | unreleased | Claude Code --effort for review jobs: low, medium, high, xhigh or max. Empty leaves the CLI's default. |
| `ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS` | str | _(empty)_ | no | no | unreleased | Comma-separated owner/repo list (any case) never watched through ROBOTHOR_PR_REVIEW_WATCH_ORGS and not accepted by the owner rule for Chat links. Repositories in ROBOTHOR_PR_REVIEW_REPOS, pull requests already tracked and review requests are unaffected. |
| `ROBOTHOR_PR_REVIEW_GUIDELINES_PATH` | str | _(empty)_ | no | no | unreleased | Instance review-guidelines file (e.g. <workspace>/brain/pr-review-guidelines.md). When set and readable, its content replaces the pr-review skill's generic guidelines in every review prompt; re-read for every review. |
| `ROBOTHOR_PR_REVIEW_MAX_CONCURRENT` | int | `6` | no | no | unreleased | Review tasks the intake keeps open at once; further pull requests wait and are queued on a later poll. Above ROBOTHOR_PR_REVIEW_WORKERS, so the next review is ready the moment a worker frees. |
| `ROBOTHOR_PR_REVIEW_MAX_TURNS` | int | `80` | no | no | unreleased | Claude Code turns one review round may take (--max-turns). |
| `ROBOTHOR_PR_REVIEW_MODEL` | str | `opus` | no | no | unreleased | Model for review jobs. Under the default `claude_code` backend this is a Claude Code alias (default `opus`); under `ROBOTHOR_CODING_BACKEND=codex` (or with a `codex/` prefix) it is a Codex CLI model id. Empty uses the backend's default. The model actually used is named in each review's footer. |
| `ROBOTHOR_PR_REVIEW_PEER_LOGINS` | str | _(empty)_ | no | no | unreleased | GitHub logins (comma-separated) of other automated reviewers paired with this one on the same pull requests. Nothing a peer wrote reaches the review prompt, so each opinion is independent, and a peer's reply on a finding never queues a re-review. Empty means no peer. |
| `ROBOTHOR_PR_REVIEW_REPOS` | str | _(empty)_ | no | no | unreleased | Comma-separated owner/repo list the pr-reviewer watches (with ROBOTHOR_PR_REVIEW_WATCH_REPOS) and its ticket prefixes. Not a limit on requests: a pull request requesting the bot login's review, asked for by the operator, or linked in the Chat space is reviewed in any repository the token can read (a Chat link counts for these repositories, other repositories of their owners, and pull requests already tracked). An entry may carry its ticket prefix as owner/repo:PREFIX (another review bot's ALLOWED_REPOS format). |
| `ROBOTHOR_PR_REVIEW_REQUIRE_TICKET` | bool | `false` | no | no | unreleased | A pull request with no ticket key in its title, branch, description or commit messages gets a blocking [no-ticket] finding and is never approved. Applies to the repositories in ROBOTHOR_PR_REVIEW_REPOS and those with their own prefix; one reviewed only on request, with no prefix of its own, is not blocked. |
| `ROBOTHOR_PR_REVIEW_RETRY_COOLDOWN_MINUTES` | int | `60` | no | no | unreleased | A failed review is retried on the same head after this long, at most 3 attempts per head; a new head is retried at once. |
| `ROBOTHOR_PR_REVIEW_ROUND_TIMEOUT` | float | `1800.0` | no | no | unreleased | Seconds one review round may run before Claude Code is killed. |
| `ROBOTHOR_PR_REVIEW_SKIP_LABELS` | str | _(empty)_ | no | no | unreleased | Comma-separated pull-request labels that skip the review entirely. Empty (the default) skips by label never: anyone who can label a pull request could otherwise switch its review off. |
| `ROBOTHOR_PR_REVIEW_STALE_AFTER_MINUTES` | int | `180` | no | no | unreleased | A review queued or running this long without being finalized is marked failed, so a lost task never holds a concurrency slot forever. |
| `ROBOTHOR_PR_REVIEW_STATUS_FILE` | str | _(empty)_ | no | no | unreleased | Markdown file pr_review_work rewrites after each run with what it reviewed. Empty means <workspace>/brain/memory/pr-reviewer-status.md. |
| `ROBOTHOR_PR_REVIEW_TELEGRAM_DIGEST` | bool | `false` | no | no | unreleased | pr_review_work sends a one-line Telegram digest per posted review (and per failure on a pull request with no Chat thread) to ROBOTHOR_TELEGRAM_CHAT_ID. |
| `ROBOTHOR_PR_REVIEW_TICKET_PREFIXES` | str | _(empty)_ | no | no | unreleased | Ticket key prefixes the reviewer links pull requests to: owner/repo:PREFIX entries apply to that repository, bare PREFIX entries (e.g. ABC) to every repository without its own, comma-separated. Empty accepts any uppercase KEY-123. |
| `ROBOTHOR_PR_REVIEW_WATCH_ORGS` | str | _(empty)_ | no | no | unreleased | Comma-separated GitHub organisation logins whose every non-archived repository the token can read is watched, so a new repository is reviewed from its first pull request. Pull requests already open when an organisation is first watched are baselined: reviewed only after a push, a review request or a Chat link. Independent of ROBOTHOR_PR_REVIEW_WATCH_REPOS. Empty watches no organisation. |
| `ROBOTHOR_PR_REVIEW_WATCH_REPOS` | bool | `false` | no | no | unreleased | Review every open, non-draft pull request in the configured repositories, and re-review when its head moves. False reviews a pull request only once someone asked: it requests the bot login's review, its link is posted in the Chat space, or the operator asks. A pull request that was asked for is then re-reviewed when its head moves, without asking again. |
| `ROBOTHOR_PR_REVIEW_WORKERS` | int | `3` | no | no | unreleased | Reviews pr_review_work runs at once. Each is a Claude Code job, so ROBOTHOR_CODING_MAX_CONCURRENT must be at least this (one more leaves a slot for other coding work), or the extra reviews wait as queued jobs. |

## workspace

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_EMAIL_LOG_PATH` | str | _(empty)_ | `robothor-engine` | no | unreleased | The email-log.json the platform's mail ingest merges new messages into (the file the dashboards read). Empty means <workspace>/brain/memory/email-log.json. |
| `ROBOTHOR_GMAIL_PUSH_ENABLED` | bool | `false` | `robothor-engine` | no | unreleased | Ingest the assistant's Gmail inbox on push when the workspace provider is google: a Pub/Sub push to the google_oidc webhook channel wakes one Gmail history round, which publishes email.new for each new unread inbox message, merges it into the email log and logs it to the CRM. Turn off the instance sync script's mail half first, or every message is published twice. Has no effect on microsoft365. |
| `ROBOTHOR_GMAIL_PUSH_MAILBOX` | str | _(empty)_ | `robothor-engine` | no | unreleased | The Gmail address gws is signed in as, when Gmail push is on. Pushes for any other address are ignored. Empty means the address Gmail's profile reports at start. |
| `ROBOTHOR_GMAIL_PUSH_STREAM` | str | `gmail` | `robothor-engine` | no | unreleased | The event-bus stream the google_oidc webhook channel for Gmail publishes to (its `stream:` in webhooks.yaml). The Gmail push consumer reads it. |
| `ROBOTHOR_GMAIL_PUSH_TOPIC` | str | _(empty)_ | `robothor-engine` | no | unreleased | The Pub/Sub topic Gmail publishes inbox changes to (projects/<project>/topics/<topic>), when Gmail push is on. The engine calls Gmail's users.watch on it at start and daily. Empty means the watch is renewed elsewhere and the engine only consumes pushes. |
| `ROBOTHOR_M365_ASSISTANT_MAILBOX` | str | _(empty)_ | `robothor-engine` | no | unreleased | The assistant's own Exchange Online mailbox (user principal name or SMTP address) when the workspace provider is microsoft365. Mail is sent from it and its inbox is read. |
| `ROBOTHOR_M365_INGEST_INTERVAL_SECONDS` | int | `60` | `robothor-engine` | no | unreleased | Seconds between Microsoft 365 ingest rounds when the workspace provider is microsoft365: each round reads the assistant inbox's and the owner calendar's Graph delta, publishes email.new / calendar.* events for what is new and merges new mail into the email log. The doctor's ingest-freshness check allows three intervals. Has no effect on google, where the instance's own sync scripts publish these events. |
| `ROBOTHOR_M365_OWNER_MAILBOX` | str | _(empty)_ | `robothor-engine` | no | unreleased | The operator's Exchange Online mailbox when the workspace provider is microsoft365. Its calendar is the one the assistant reads and edits for the operator. |
| `ROBOTHOR_M365_SCOPE_CANARY_MAILBOX` | str | _(empty)_ | `robothor-engine` | no | unreleased | A mailbox in the same Microsoft 365 tenant that the app must NOT be able to read. The doctor tries it to prove Exchange RBAC for Applications scopes the grant to the assistant and owner mailboxes; a readable canary is an error. Empty skips the check. |
| `ROBOTHOR_TRIAGE_INBOX_PATH` | str | _(empty)_ | `robothor-engine` | no | unreleased | The triage-inbox.json the platform's Microsoft 365 ingest rebuilds after new mail and every five minutes: the pending email, calendar and jira items the email classifier and calendar monitor read. Empty means triage-inbox.json beside the email log. Has no effect on google, where the instance's own sync script writes it. |
| `ROBOTHOR_WORKSPACE_PROVIDER` | Literal | `google` | `robothor-engine` | no | unreleased | Mail and calendar backend behind the gws_* tools: `google` (the gws CLI) or `microsoft365` (Microsoft Graph with an Entra app-only credential stored in the vault under workspace/microsoft365/). Under `microsoft365` the mail tools serve the assistant's Exchange mailbox and the calendar tools refuse until the Microsoft 365 calendar ships. |

## integrations

External systems the instance watches, such as an n8n instance.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_DATADOG_API_KEY` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | unreleased | The Datadog API key Genus reads the shared Datadog account with, sent as DD-API-KEY. One key for the whole instance, resolved vault-first from the root tenant: every tenant's reads go through it, bounded by that tenant's entry in ROBOTHOR_DATADOG_SCOPES. Use a key of a read-only service account. |
| `ROBOTHOR_DATADOG_APP_KEY` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | unreleased | The Datadog application key paired with ROBOTHOR_DATADOG_API_KEY, sent as DD-APPLICATION-KEY. Instance-wide and resolved vault-first like the API key; give it read scopes only. |
| `ROBOTHOR_DATADOG_SCOPES` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | JSON object mapping a tenant id to what it may read, e.g. {"acme-child-a": {"logs": "service:shop-api", "spans": "service:shop-api", "monitors": "team:shop", "metric_tags": ["service:shop-api"]}}. Every query is ANDed with the filter; "*" means everything. Every part is opt-in: a missing spans, monitors or metric_tags means no access to it (the logs filter is never reused for spans). A tenant with no entry, a blank logs filter or a malformed entry is refused. |
| `ROBOTHOR_DATADOG_SITE` | str | `datadoghq.com` | `robothor-engine`, `robothor-bridge` | no | unreleased | The Datadog site the account lives on: datadoghq.com, us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, ddog-gov.com or us2.ddog-gov.com. Anything else reads as not configured, so the keys are never sent to another host. |
| `ROBOTHOR_GITHUB_ALLOWED_REPOS` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Comma-separated owner/repo allowlist for GitHub code search and file read tools (github_search_code, github_read_file), matched case-insensitively. Empty allows any repository the tenant's GITHUB_TOKEN can read; non-empty fails closed on any repository outside the list. |
| `ROBOTHOR_GITHUB_CODE_INTERACTIVE_ONLY` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | unreleased | Require an interactive human trigger (webchat, telegram, slack, channel, ide, manual) for github_search_code and github_read_file. True refuses autonomous triggers (cron, hook, event, workflow, sub_agent, federation, channel_event, webhook) and empty or unknown triggers before making any GitHub API request. |
| `ROBOTHOR_N8N_ALLOW_INSECURE_HTTP` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | unreleased | Let ROBOTHOR_N8N_BASE_URL be plain http:// on a host that is not loopback, for a self-hosted n8n reachable only on a private network. Off: the base URL must be https:// (http:// only for localhost), because the API key travels in every request. |
| `ROBOTHOR_N8N_API_KEY` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | unreleased | An n8n public-API key (Settings > n8n API in n8n), sent as X-N8N-API-KEY. Resolved vault-first. Read-only use: the monitor never changes a workflow. |
| `ROBOTHOR_N8N_BASE_URL` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Root URL of the n8n instance, e.g. https://n8n.example.com (no /api/v1). The poller calls its public API under it, and execution links in notifications point into it. |
| `ROBOTHOR_N8N_ENABLED` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | unreleased | Watch an external n8n instance: the engine's scheduler leader polls its workflows and failed executions, keeps a snapshot for the dashboard and the n8n_* agent tools, and notifies the main agent once per failed execution. Off: nothing is polled and the n8n section reads not configured. |
| `ROBOTHOR_N8N_POLL_SECONDS` | int | `120` | no | no | unreleased | Seconds between n8n polls (minimum 30). The doctor's poll-freshness check and the dashboard's status allow three intervals before a snapshot counts as stale. |

## paths

Where the instance keeps its files. Every path defaults under the workspace.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_SNAPSHOT_STAGING_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory `genus snapshot` stages an export in before it is packed. Must already exist; empty uses a temporary directory. |
| `ROBOTHOR_ADAPTER_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory scanned for LoRA/model adapters. Empty means ~/.config/robothor/adapters. |
| `ROBOTHOR_AGENTS_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the bridge's fleet API lists agent manifests from. Empty means the manifest directory under the workspace. |
| `ROBOTHOR_ALERT_CONSECUTIVE_WINDOW_SECONDS` | int | `3600` | no | no | legacy | Window in seconds during which consecutive unit failures accumulate before resetting the streak counter in send_failure_alert.sh. |
| `ROBOTHOR_ALERT_MIN_CONSECUTIVE` | int | `0` | no | no | legacy | Optional override for consecutive unit failures required before send_failure_alert.sh pages (0 uses the per-unit default). |
| `ROBOTHOR_ALERT_SPOOL_DIR` | str | `/var/lib/robothor/alert-spool` | `robothor-engine`, `robothor-bridge` | no | legacy | Directory alerts are spooled to when delivery fails, so an outage of the notification channel does not lose the alert. |
| `ROBOTHOR_BACKUP_STATE_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the backup guardrail reads freshness markers from when deciding whether backups have gone stale. |
| `ROBOTHOR_CAPABILITIES_MANIFEST` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Explicit path to the agent capabilities manifest. Empty searches <workspace>/agent_capabilities.json and then the packaged copy. |
| `ROBOTHOR_CODEX_BIN` | str | `codex` | `robothor-engine`, `robothor-bridge` | no | legacy | Name or path of the codex binary the codex provider executes. |
| `ROBOTHOR_CODEX_HOME` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | CODEX_HOME for the codex subscription provider — the directory holding its auth state. Empty falls back to CODEX_HOME. Also read from `CODEX_HOME`. |
| `ROBOTHOR_DROPIN_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory of systemd drop-in fragments the instance-env reader reconciles against the running units. |
| `ROBOTHOR_INSTANCE_SKILLS_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Directory the engine writes agent-created skills to, and reads them back from after the bundled ones. Empty means <workspace>/brain/skills -- instance-land, gitignored, so a skill an agent writes is never committed into the platform tree and survives a clean checkout. The skills the platform ships stay read-only: they ship with the code, with <workspace>/agents/skills layered over them when present; a skill here with the same name wins. |
| `ROBOTHOR_LIVENESS_STATE_DIR` | str | `/run/robothor/fleet-guard` | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the fleet liveness guard counts consecutive failures in. |
| `ROBOTHOR_LOG_DIR` | str | `/var/log/robothor` | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the service units write log files to. |
| `ROBOTHOR_MANIFEST_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory of agent manifests (docs/agents/*.yaml). These are the source of truth for the fleet. Empty means <workspace>/docs/agents. |
| `ROBOTHOR_MANIFEST_GUARD_STATE` | str | `/run/robothor/manifest-guard-alerts.json` | `robothor-engine`, `robothor-bridge` | no | legacy | File the manifest guard stores alert-dedup timestamps in, so a broken manifest does not page once per scheduler tick. |
| `ROBOTHOR_MEMORY_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory holding memory artefacts (vision mode marker, projections, eval corpora). Empty means <workspace>/memory. |
| `ROBOTHOR_MODEL_BREAKER_STATE` | str | `/run/robothor/model-breaker-alerts.json` | `robothor-engine`, `robothor-bridge` | no | legacy | File the model circuit breaker stores alert-dedup timestamps in. |
| `ROBOTHOR_OWNER_CONFIG` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Explicit override for the operator identity file robothor.owner_config.load_owner_config() reads when called with no explicit path. Empty means the hardcoded ~/.robothor/owner.yaml. Read directly in robothor/settings/sources.py (owner_config_override_path()), not through this model -- declared here only so the name is documented and the env-read-site ratchet sees it as accounted for. |
| `ROBOTHOR_PLUGIN_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Directory `genus plugin install` installs into (pip --target), for images whose site-packages is read-only. Empty installs into the running interpreter's environment. The directory must also be on the engine's PYTHONPATH or nothing installed there is ever discovered. |
| `ROBOTHOR_PLUGIN_INDEXES` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Comma-separated URLs of signed plugin index files (index.json), read in order — the first index publishing a name wins, so a company's own index listed first shadows the platform's. Empty means the platform index alone. Each index must be https and must be signed by a key pinned through ROBOTHOR_PLUGIN_INDEX_KEYS. |
| `ROBOTHOR_PLUGIN_INDEX_KEYS` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Directory of PEM Ed25519 PUBLIC keys that may sign a plugin index. Each file's stem is the key_id it pins, so a company running an internal registry drops its key here rather than patching the platform. Empty means only the keys the platform ships. |
| `ROBOTHOR_PLUGIN_LOCKFILE` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | unreleased | Absolute path of the plugin lockfile: which installed distributions the operator accepted, what their manifest looked like when they were recorded, and which are disabled. Empty means <workspace>/.robothor/plugins.lock. A relative value resolves against that same config directory, never the working directory — the engine and an operator's shell must read the same file. |
| `ROBOTHOR_RLM_LOG_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the recursive language model tool writes per-call logs to. Empty means <workspace>/logs/rlm. |
| `ROBOTHOR_SERVICES_MANIFEST` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Explicit path to robothor-services.json, the service/port registry shared by the engine and the dashboard. |
| `ROBOTHOR_SLO_STATE_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory the SLO watcher keeps its per-check state in, so a breach is reported once rather than every poll. |
| `ROBOTHOR_SLO_UNEVALUATED_THRESHOLD` | int | `2` | no | no | legacy | Consecutive UNEVALUATED SLO probe sweeps required before the probe exits non-zero and alerts on a blind spot. |
| `ROBOTHOR_TEMPLATE_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Explicit override for the scaffold templates `genus init` copies. Empty falls back to the packaged templates/ directory. |
| `ROBOTHOR_WAL_ARCHIVE_DIR` | str | `/var/lib/robothor/wal_archive` | `robothor-engine`, `robothor-bridge` | no | legacy | Directory PostgreSQL WAL segments are archived to before the offsite sync picks them up. |
| `ROBOTHOR_WATCHDOG_TRACE_FILE` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | When set, the stall watchdog appends a stack trace of the stalled run to this file before it acts. Empty disables tracing. |
| `ROBOTHOR_WORKFLOW_DIR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Directory of workflow definitions. Empty means <workspace>/docs/workflows. |
| `ROBOTHOR_WORKSPACE` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Root of the instance workspace: agent manifests, workflows, brain, memory and the .robothor config directory all resolve under it. Empty means ~/robothor. |

## database

PostgreSQL connection, tenancy and row-level security.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_BENCHMARK_TENANT` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Tenant benchmark runs are confined to, so a harness can never touch production CRM rows. Empty means the built-in sandbox tenant. |
| `ROBOTHOR_DB_CONNECT_TIMEOUT` | int | `5` | `robothor-engine`, `robothor-bridge` | no | legacy | Seconds to wait for a connection before failing, so a wedged database stalls one call rather than the process. |
| `ROBOTHOR_DB_HOST` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | PostgreSQL host. An empty value means a Unix socket with peer authentication, which is the default on a single-box install. |
| `ROBOTHOR_DB_NAME` | str | `robothor_memory` | `robothor-engine`, `robothor-bridge` | no | legacy | Database holding CRM, memory and engine tables. |
| `ROBOTHOR_DB_PASSWORD` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | PostgreSQL password. Unset with a Unix-socket host (peer auth). |
| `ROBOTHOR_DB_PORT` | int | `5432` | `robothor-engine`, `robothor-bridge` | no | legacy | PostgreSQL TCP port. |
| `ROBOTHOR_DB_SSLMODE` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | libpq sslmode for the connection (disable/allow/prefer/require/verify-ca/verify-full). Empty leaves libpq's own default. |
| `ROBOTHOR_DB_USER` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | PostgreSQL role. Empty falls back to $USER, then 'robothor'. Must be a non-superuser for row-level security to actually apply. |
| `ROBOTHOR_DEFAULT_TENANT` | str | `default` | `robothor-engine`, `robothor-bridge` | no | legacy | The tenant DAL calls tag rows with when the caller names none. Read at import time into robothor.constants.DEFAULT_TENANT. |
| `ROBOTHOR_PLATFORM_TENANT` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Tenant the bridge treats as the platform operator for owner-only endpoints. Empty means the default tenant. |
| `ROBOTHOR_RLS_ENABLED` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | legacy | Bind every connection to a tenant so PostgreSQL row-level security applies. Inert unless the DB user is a non-superuser; federation refuses to activate a link while it is off. |
| `ROBOTHOR_SOAK_TEMPLATE` | str | `robothor_test` | `robothor-engine`, `robothor-bridge` | no | legacy | Template database the federation soak clones per instance. |
| `ROBOTHOR_TENANT_ID` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | The tenant this process operates AS — what the RLS connection binds to. Must agree with ROBOTHOR_DEFAULT_TENANT or every default-tenant write is refused by the RLS WITH CHECK and the caller gets None. |
| `ROBOTHOR_TEST_ADMIN_DSN` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | Full libpq DSN for the administrative role CI creates and drops test databases with. |
| `ROBOTHOR_TEST_DB_ALLOW` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Exact database name allowed under pytest besides a *_test database. The release gate legitimately runs against one; nothing else should. |
| `ROBOTHOR_TEST_DB_DSN` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | Full libpq DSN CI points the suites at. Carries a password, so it is supplied by the workflow rather than committed anywhere. |

## redis

Redis connection and the event-bus streams it carries.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_EXTRA_STREAMS` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Comma-separated extra event-bus stream names to create and consume alongside the built-in ones. |
| `ROBOTHOR_REDIS_DB` | int | `0` | `robothor-engine`, `robothor-bridge` | no | legacy | Redis logical database. 0 is production; the test suite pins its own so a plain pytest run cannot XADD onto live streams. |
| `ROBOTHOR_REDIS_HOST` | str | `127.0.0.1` | `robothor-engine`, `robothor-bridge` | no | legacy | Redis host. |
| `ROBOTHOR_REDIS_MAXMEMORY` | str | `2gb` | `robothor-engine`, `robothor-bridge` | no | legacy | maxmemory the provisioning scripts configure the Redis server with. |
| `ROBOTHOR_REDIS_PASSWORD` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | Redis password, if the server requires one. |
| `ROBOTHOR_REDIS_PORT` | int | `6379` | `robothor-engine`, `robothor-bridge` | no | legacy | Redis TCP port. |

## ollama

The local Ollama endpoint and the models served from it.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_EMBEDDING_API_KEY` | str | _(unset)_ | `robothor-engine` | yes | unreleased | Bearer token for the primary OpenAI-compatible /v1/embeddings endpoint. Resolved vault-first; empty sends no Authorization header. Never sent to ROBOTHOR_EMBEDDING_FALLBACK_URL. |
| `ROBOTHOR_EMBEDDING_FALLBACK_API_KEY` | str | _(unset)_ | `robothor-engine` | yes | unreleased | Bearer token for ROBOTHOR_EMBEDDING_FALLBACK_URL. Resolved vault-first; empty sends no Authorization header to the fallback endpoint (the primary ROBOTHOR_EMBEDDING_API_KEY is never forwarded). |
| `ROBOTHOR_EMBEDDING_FALLBACK_URL` | str | _(empty)_ | `robothor-engine` | no | unreleased | Optional secondary OpenAI-compatible /v1/embeddings base URL tried when the primary endpoint fails with a retryable error. Failover is refused unless both ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID and ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID are non-empty and identical. |
| `ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID` | str | _(empty)_ | `robothor-engine` | no | unreleased | Vector space identifier declared by ROBOTHOR_EMBEDDING_FALLBACK_URL. Both this and ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID must be non-empty and identical for failover, otherwise VectorSpaceMismatchError is raised. |
| `ROBOTHOR_EMBEDDING_MODEL` | str | `qwen3-embedding:0.6b` | `robothor-engine` | no | legacy | Model used to embed memory and CRM text for vector search. |
| `ROBOTHOR_EMBEDDING_PROTOCOL` | str | `auto` | `robothor-engine` | no | unreleased | Embedding wire protocol: 'auto' (openai when ROBOTHOR_EMBEDDING_URL is set, else ollama), 'ollama' (native /api/embed), 'openai' (OpenAI-compatible /v1/embeddings for vLLM, Infinity, TEI, llama-server, or cloud gateways), or 'litellm' (any LiteLLM embedding provider: Bedrock Titan, Vertex/Gemini, Cohere, Voyage, Mistral, Azure, etc.). |
| `ROBOTHOR_EMBEDDING_URL` | str | _(empty)_ | `robothor-engine` | no | unreleased | Dedicated OpenAI-compatible /v1/embeddings endpoint base URL (e.g. http://127.0.0.1:8001/v1 or https://embeddings.example.com/v1). When set, embeddings bypass Ollama /api/embed and the local inference gate. Non-Ollama backends (e.g. vLLM or TEI) typically expect a HuggingFace-style model ID in ROBOTHOR_EMBEDDING_MODEL. |
| `ROBOTHOR_EMBEDDING_VECTOR_SPACE_ID` | str | _(empty)_ | `robothor-engine` | no | unreleased | Identifier of the active pgvector embedding space (e.g. qwen3-embedding-0.6b:1024). Compared against ROBOTHOR_EMBEDDING_FALLBACK_VECTOR_SPACE_ID before failover so vectors from incompatible models are never mixed into the same index. |
| `ROBOTHOR_FACE_MODEL` | str | `buffalo_l` | `robothor-engine` | no | legacy | InsightFace model pack used for face detection and enrolment. |
| `ROBOTHOR_GENERATION_MODEL` | str | `qwen3:8b` | `robothor-engine` | no | legacy | Local model used for short generation tasks that never leave the box. |
| `ROBOTHOR_OLLAMA_HOST` | str | `127.0.0.1` | `robothor-engine` | no | legacy | Ollama host, used only when no full URL is set. |
| `ROBOTHOR_OLLAMA_NUM_CTX` | int | `0` | no | no | legacy | Per-request context-window clamp sent to Ollama. 0 leaves the model's own default; a non-positive or non-integer value is ignored with a warning. |
| `ROBOTHOR_OLLAMA_PORT` | int | `11434` | `robothor-engine` | no | legacy | Ollama port, used only when no full URL is set. |
| `ROBOTHOR_OLLAMA_URL` | str | _(empty)_ | `robothor-engine` | no | legacy | Full base URL of the Ollama server. Canonical form; it supersedes the host/port pair. Empty falls back to host and port. Also read from `OLLAMA_URL`. |
| `ROBOTHOR_RERANKER_API_KEY` | str | _(unset)_ | `robothor-engine` | yes | unreleased | Bearer token for an authenticated batched /v1/rerank endpoint. Resolved vault-first; empty sends no Authorization header. |
| `ROBOTHOR_RERANKER_MODEL` | str | `Qwen3-Reranker-0.6B:F16` | `robothor-engine` | no | legacy | Cross-encoder that reorders retrieval hits before they reach a prompt. |
| `ROBOTHOR_RERANKER_PROTOCOL` | str | _(empty)_ | `robothor-engine` | no | unreleased | Reranker wire protocol: empty (auto: cohere_v1 when ROBOTHOR_RERANKER_URL is set, else ollama_logprob), cohere_v1 (batched /v1/rerank with probabilities in [0, 1]), llama_rerank (raw logits deterministically sigmoid-calibrated), litellm (any LiteLLM reranker: Bedrock Rerank, Cohere, Jina, Together, Voyage), ollama_logprob, or none (explicit passthrough with zero HTTP calls). |
| `ROBOTHOR_RERANKER_URL` | str | _(empty)_ | `robothor-engine` | no | unreleased | Dedicated batched rerank endpoint base URL (e.g. http://127.0.0.1:8002/v1 or https://rerank.example.com/v1). When set, reranking scores all head candidates in one POST and bypasses Ollama /api/generate and the local gate. Non-Ollama backends (e.g. vLLM or TEI) typically expect a HuggingFace-style model ID in ROBOTHOR_RERANKER_MODEL. |
| `ROBOTHOR_VISION_MODEL` | str | `llama3.2-vision:11b` | `robothor-engine` | no | legacy | Vision-language model used to describe camera frames and images. |
| `ROBOTHOR_VLM_MODEL` | str | `llama3.2-vision:11b` | `robothor-engine` | no | legacy | Vision-language model the vision service loads for scene captioning. |
| `ROBOTHOR_YOLO_MODEL` | str | `yolov8n` | `robothor-engine` | no | legacy | YOLO weights the vision service runs object detection with. |

## providers

Cloud model routing, budgets and the failure controls around them.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `OPENROUTER_API_BASE` | str | _(empty)_ | no | no | unreleased | OpenAI-compatible endpoint every `openrouter/*` model is dialled at, instead of https://openrouter.ai/api/v1. Point it at a corporate gateway, a recording proxy, or the acceptance gate's mock server. Declared here so the knob is documented and inventoried, but litellm reads the ENVIRONMENT VARIABLE itself -- setting this key in config.yaml alone changes nothing. |
| `ROBOTHOR_AGENT_HOURLY_COST_CAP_USD` | float | `0.0` | no | no | unreleased | Per-agent rolling 1-hour USD spend ceiling enforced by the spend velocity circuit-breaker once configured (0 disables). |
| `ROBOTHOR_ANTHROPIC_CACHE_TTL` | str | _(empty)_ | no | no | unreleased | Optional TTL for Anthropic prompt-cache breakpoints ('1h' for extended 1-hour ephemeral cache; leave empty for the default 5-minute TTL). |
| `ROBOTHOR_COMPACTION_MIN_GAP_ITERATIONS` | int | `3` | no | no | unreleased | The fewest agent-loop iterations between two compactions of one run. A context that grows by one tool result must not be summarised again on the next iteration; the hard context ceiling is still enforced every iteration. |
| `ROBOTHOR_COMPACTION_PROTECT_FIRST_N` | int | `3` | no | no | unreleased | How many messages at the head of a conversation compaction may never summarise away. The statement of the task lives there, and a run that loses it invents the shape of its own output. |
| `ROBOTHOR_COMPACTION_TRIGGER_TOKENS` | int | `80000` | no | no | legacy | Absolute prompt-token budget above which a run compacts its context. |
| `ROBOTHOR_DAILY_COST_CAP_USD` | float | `0.0` | no | no | unreleased | Fleet-wide rolling 24-hour USD spend ceiling enforced by the spend velocity circuit-breaker once configured (0 disables). |
| `ROBOTHOR_DEFERRED_TOOLS_RECENT_RUNS` | int | `10` | no | no | unreleased | How many of an agent's latest runs seed the tools it is always shown when its schemas are deferred: the tools it called in them join the core set. 0 keeps the core to the platform's fixed list. |
| `ROBOTHOR_DEFERRED_TOOLS_THRESHOLD` | int | `40` | no | no | legacy | Number of tools above which schemas are deferred behind tool search rather than sent in full on every request. |
| `ROBOTHOR_EAGER_TOOL_COMPRESSION` | bool | `false` | `robothor-engine` | no | legacy | Fleet default for compressing tool results as soon as they land rather than at the next compaction. A manifest setting wins over it. |
| `ROBOTHOR_HOURLY_COST_CAP_USD` | float | `5.0` | no | no | legacy | Fleet-wide spend per rolling hour that is reported, checked when fleet admission is on. A scheduled run admitted past it carries a budget_stop step (mode observe) and a warning alert is raised; the cap never defers or stops a run. 0 turns the report off. |
| `ROBOTHOR_INFERENCE_ENDPOINTS` | str | _(empty)_ | no | no | unreleased | Declarative multi-protocol inference endpoint registry (openai, anthropic, ollama, gemini, or litellm) as a JSON string or path to a YAML/JSON file. Models are addressed as endpoint/<endpoint_id>/<model_name>. |
| `ROBOTHOR_INFERENCE_PROFILE` | str | _(empty)_ | no | no | unreleased | Deployment inference topology: 'cloud' (no local GPU/Ollama probes), 'hybrid' (local primary with thermal/queue spillover to cloud), 'local' (air-gapped local only, never spills to cloud), or empty for auto-detection. |
| `ROBOTHOR_LAST_RESORT_MODEL` | str | _(empty)_ | `robothor-engine` | no | legacy | Model appended to every agent's fallback chain so a run always has somewhere to land when the cloud providers are down. Manifest validation checks each chain ends here. |
| `ROBOTHOR_MEMORY_GENERATION_API_KEY_ENV` | str | _(empty)_ | no | no | unreleased | Optional environment variable name holding the Bearer credential for the custom OpenAI-compatible memory generation endpoint, resolved through the shared KeyPool. Use a dedicated env var (for example MEMORY_GATEWAY_API_KEY) rather than an engine-shared provider key like OPENAI_API_KEY so auth failures can rotate spares without affecting engine providers. Empty means an unauthenticated endpoint such as a local loopback server. |
| `ROBOTHOR_MEMORY_GENERATION_BASE_URL` | str | _(empty)_ | no | no | unreleased | Optional custom OpenAI-compatible base URL for memory generation (for example http://127.0.0.1:8000/v1 for local vLLM/SGLang/llama-server or https://tokens.example.com/v1 for a self-hosted cloud GPU gateway). When set with provider unset or 'openai_compat', memory generation dispatches to {base_url}/chat/completions. |
| `ROBOTHOR_MEMORY_GENERATION_MIN_INTERVAL_S` | float | `1.5` | no | no | legacy | Minimum interval in seconds between remote memory generation calls to smooth nightly batches under provider rate limits (0 disables). |
| `ROBOTHOR_MEMORY_GENERATION_PROVIDER` | str | `ollama` | no | no | legacy | Provider for memory generation (fact extraction, episode summaries, insight discovery, consolidation): 'ollama' (local default), 'openrouter', 'litellm', or 'openai_compat' (custom OpenAI-compatible endpoint configured via ROBOTHOR_MEMORY_GENERATION_BASE_URL). |
| `ROBOTHOR_MEMORY_GENERATION_REASONING_EFFORT` | str | _(empty)_ | no | no | unreleased | Optional reasoning effort ('none', 'minimal', 'low', 'medium', 'high') sent on OpenAI-compatible memory generation requests. When set, omits chat_template_kwargs.enable_thinking=False and adds thinking headroom so always-thinking endpoints do not truncate JSON. |
| `ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL` | str | _(empty)_ | no | no | legacy | Model identifier sent to the remote or OpenAI-compatible memory generation provider. Empty uses the provider default (or ROBOTHOR_GENERATION_MODEL for openai_compat). |
| `ROBOTHOR_MODEL_BREAKER_ALERT_DEDUP` | int | `21600` | `robothor-engine` | no | legacy | Seconds between repeat alerts for the same tripped model. |
| `ROBOTHOR_MODEL_BREAKER_COOLDOWN` | int | `600` | `robothor-engine` | no | legacy | Seconds an opened model breaker stays open before a trial request. |
| `ROBOTHOR_MODEL_BREAKER_THRESHOLD` | int | `3` | `robothor-engine` | no | legacy | Consecutive provider failures on one model before the circuit breaker opens and traffic moves to the fallback chain. |
| `ROBOTHOR_PERIODIC_QUOTA_COOLDOWN_SECONDS` | int | `21600` | `robothor-engine` | no | legacy | How long a credential that hit a periodic (daily/weekly) quota stays parked. Too short and a WEEKLY cap is retried every few minutes for days, which is how one capped key stalled the whole fleet. |
| `ROBOTHOR_REAL_TOKENIZER_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Count context with litellm's real tokenizer instead of the cheap character estimate. More accurate, measurably slower. |
| `ROBOTHOR_RLM_MAX_BUDGET` | float | `2.0` | `robothor-engine` | no | legacy | USD ceiling for a single recursive language model invocation. |
| `ROBOTHOR_RLM_MAX_DEPTH` | int | `1` | `robothor-engine` | no | legacy | How deep the recursive language model may nest sub-calls. |
| `ROBOTHOR_RLM_MAX_ITERATIONS` | int | `30` | `robothor-engine` | no | legacy | Tool-call iterations allowed inside one recursive language model run. |
| `ROBOTHOR_RLM_MAX_TIMEOUT` | int | `240` | `robothor-engine` | no | legacy | Wall-clock seconds a single recursive language model call may take. |
| `ROBOTHOR_RLM_ROOT_MODEL` | str | `openrouter/anthropic/claude-sonnet-4.6` | `robothor-engine` | no | legacy | Model the recursive language model tool runs its root call on. |
| `ROBOTHOR_RLM_SUB_MODEL` | str | `openrouter/anthropic/claude-haiku-4.5` | `robothor-engine` | no | legacy | Model the recursive language model tool runs child calls on. |
| `ROBOTHOR_RUNAWAY_COST_USD` | float | `25.0` | no | no | unreleased | Emergency per-run USD spend circuit-breaker. Stops a single runaway run cleanly with a critical alert once its cost reaches this ceiling (0 disables). |
| `ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS` | int | `0` | `robothor-engine` | no | legacy | Optional per-run token ceiling (input plus output; 0 disables, disabled by default). When set to a positive integer, stops a run that reaches it with a budget_stop step (mode enforce), budget_exhausted, and a critical alert. The engine takes the number from the environment variable. |
| `ROBOTHOR_THERMAL_CACHE_TTL_S` | float | `5.0` | no | no | unreleased | Seconds the local inference gate caches thermal sensor readings between sysfs polls. Set to 0 to bypass caching. |
| `ROBOTHOR_VISION_API_KEY` | str | _(unset)_ | no | yes | unreleased | Optional bearer API key for ROBOTHOR_VISION_URL when the vision endpoint requires authentication. |
| `ROBOTHOR_VISION_BATCH_CONCURRENCY` | int | `4` | no | no | unreleased | Ceiling on the vision calls `analyze_image` keeps in flight at once. An agent may ask for fewer and never for more, so an operator on a single-GPU box can hold it at 1 or 2 without an agent overruling them. Four is what one local VLM serves without queueing into its own timeout; a remote backend takes more, up to the platform's own 16. |
| `ROBOTHOR_VISION_BATCH_DEADLINE` | float | `600.0` | no | no | unreleased | Seconds one whole `analyze_image` call gets. Images not reached by then come back as errors rather than answers. Without it a backend that hangs for EVERY image would hold a single tool call open for the per-image timeout times 200 divided by the concurrency. |
| `ROBOTHOR_VISION_BATCH_MAX_CHARS` | int | `3500` | no | no | unreleased | How much of an `analyze_image` result comes back inline. Past it the full per-image table is written to a JSON file under <workspace>/.robothor/analyze_image/ and the result carries the path, the first rows and the totals. The default sits just under the 4000-character cap the step writer truncates a tool result at, so what the agent reads is also what the run record keeps -- and a larger value is clamped back to 3800 for that reason, rather than silently flattening the run's per-image record. 0 or less means the default; there is no way to turn the bound off, because the result it bounds reached 108,000 tokens in one message before it existed. |
| `ROBOTHOR_VISION_BATCH_RETENTION_DAYS` | int | `7` | no | no | unreleased | How long a spilled `analyze_image` table is kept in <workspace>/.robothor/analyze_image/ before the daily retention sweep deletes it. Short by default: these are working files an agent reads in the run that wrote them, not the operator's own data. 0 disables the prune rather than deleting everything. |
| `ROBOTHOR_VISION_BATCH_TIMEOUT` | float | `90.0` | no | no | unreleased | Seconds one image gets inside an `analyze_image` batch before it is marked timed out. The batch keeps going -- a slow image fails alone. |
| `ROBOTHOR_VISION_LOOK_TIMEOUT` | float | `45.0` | no | no | unreleased | Seconds ONE rung of `view_image`'s fallback ladder gets when the agent's own model cannot accept images. It applies to the local VLM and to the remote vision model separately, so two rungs plus overhead must fit inside the agent's `tool_timeout_seconds` (120 by default) -- otherwise a local model that is slow rather than absent burns the whole tool budget and the remote rung is never reached, which is the failure the ladder exists to prevent. Raise it only alongside the agent's tool timeout. The batch tool has its own budget in ROBOTHOR_VISION_BATCH_TIMEOUT, which is amortised over a fan-out and so is longer. |
| `ROBOTHOR_VISION_REMOTE_MODEL` | str | _(empty)_ | no | no | unreleased | Vision-capable provider model `analyze_image` sends images to, and `analyze_pdf` sends scanned pages to, instead of the local Ollama VLM (ROBOTHOR_VISION_MODEL). Set it where there is no local vision model -- a container, a cloud deployment, the benchmark sandbox. The model must be DECLARED `accepts_images=True` in the engine's model registry -- a model the registry declares text-only AND a model it has never heard of are both refused rather than dialled, because a provider answers an image block from an unsupported model with a 404 per image. When a local vision model is configured it answers instead, and the result says so; when it is not, the call refuses and names the model. |
| `ROBOTHOR_VISION_URL` | str | _(empty)_ | no | no | unreleased | Optional OpenAI-compatible /v1 base URL for multimodal vision calls (vLLM, SGLang, llama-server, or a cloud gateway). When set, vision requests use OpenAI image_url payloads instead of Ollama /api/chat. |

## engine

The agent execution layer: bind address, concurrency, pacing, sandbox.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_EVENT_CONSUMER_GROUP` | str | `engine` | `robothor-engine` | no | unreleased | Redis consumer group this engine reads the event streams with. Redis hands each event to one reader per group, so every engine sharing a Redis needs a group of its own. The root tenant's engine keeps 'engine' so its stream offsets survive upgrades; each child-tenant engine needs its own, e.g. 'engine-<tenant>', set by its deployment. An engine on any other group ignores events that carry no tenant. The root group is only ever read by a root tenant (one with no parent in crm_tenants); a child engine on it stops reading and logs an error naming this setting. Also read from `ROBOTHOR_EVENT_CONSUMER_GROUP`. |
| `ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS` | int | `5` | no | no | unreleased | Consecutive failed or timed-out runs for an agent or workflow scope before the error circuit-breaker opens (0 disables). |
| `ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS` | int | `900` | no | no | unreleased | Seconds an automatically opened agent error circuit-breaker stays open before transitioning to half-open for a single probe run. |
| `ROBOTHOR_AGENT_BREAKER_ERROR_RATE` | float | `0.6` | no | no | unreleased | Rolling-window failure ratio (0.0 to 1.0) at which the agent error circuit-breaker opens once minimum samples are reached (0.0 disables). |
| `ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS` | int | `3` | no | no | unreleased | Consecutive failures with the same normalized error signature for a scope before the error circuit-breaker opens early (0 disables). |
| `ROBOTHOR_AGENT_BREAKER_MIN_SAMPLES` | int | `5` | no | no | unreleased | Minimum runs inside the rolling window before the error-rate ratio can trip the agent error circuit-breaker. |
| `ROBOTHOR_AGENT_BREAKER_WINDOW_SECONDS` | int | `3600` | no | no | unreleased | Rolling window length in seconds for agent error-rate circuit-breaker evaluation. |
| `ROBOTHOR_ALERT_COOLDOWN_SECONDS` | int | `3600` | `robothor-engine` | no | legacy | Minimum seconds between repeats of the same alert: per unit for the unit-failure sender, per alert id for an engine alert raised with one. |
| `ROBOTHOR_ALERT_FALLBACK_CHANNELS` | str | _(empty)_ | `robothor-engine` | no | unreleased | Ordered, comma-separated <channel>:<target> entries a critical alert is delivered through when the primary pager (Telegram) is not configured or fails, for example 'email:ops@example.com,slack:C0123456'. Any channel `genus channel list` shows can be named; the first that delivers ends the attempt. Start an entry with + to send to it as well as the one before it: 'email:a@example.com,+email:b@example.com'. Empty means no fallback, which `genus doctor` reports when the primary cannot deliver either. |
| `ROBOTHOR_ALERT_SELFTEST` | bool | `false` | `robothor-engine` | no | legacy | Fire one info-level alert shortly after boot to prove the alert path delivers. Leave off outside a delivery test. |
| `ROBOTHOR_ALERT_SPOOL_CAP` | int | `50` | `robothor-engine` | no | legacy | Most alerts held on the retry spool; beyond it the oldest are dropped. |
| `ROBOTHOR_ALERT_SPOOL_MAX_AGE_SECONDS` | int | `86400` | `robothor-engine` | no | legacy | Age at which a spooled alert is discarded rather than delivered late. |
| `ROBOTHOR_ALERT_SPOOL_MAX_ATTEMPTS` | int | `48` | `robothor-engine` | no | legacy | Delivery attempts for one spooled alert before it is given up on. |
| `ROBOTHOR_ALERT_WEBHOOK_URL` | str | _(unset)_ | `robothor-engine` | yes | legacy | Webhook alerts are POSTed to. Empty skips webhook delivery entirely. Held as a secret: these URLs routinely carry the bearer token in the path or the query string. |
| `ROBOTHOR_ALLOW_EMPTY_FLEET` | bool | `true` | `robothor-engine` | no | legacy | Let the engine start with no agent manifests at all. True suits a fresh install; false makes an emptied manifest directory fatal. |
| `ROBOTHOR_AUTODREAM_UNLOAD_BELOW_GB` | float | `24.0` | `robothor-engine` | no | legacy | Free VRAM (GiB) below which the autodream pass unloads local models rather than competing with live agent work. |
| `ROBOTHOR_BUDDY_GRADER_DRYRUN` | bool | `false` | `robothor-engine` | no | legacy | Run the verification grader without writing its verdicts, for checking a grading change against live runs. |
| `ROBOTHOR_DAEMON_START_TS` | str | _(empty)_ | `robothor-engine` | no | legacy | ISO timestamp the daemon sets on itself at boot and child processes read to report uptime. Set by the engine, not by an operator. |
| `ROBOTHOR_DEFAULT_CHAT_AGENT` | str | `main` | `robothor-engine` | no | legacy | Agent an inbound chat is routed to when nothing names one. |
| `ROBOTHOR_DEFERRED_RUNS_PAGE_THRESHOLD` | int | `500` | no | no | unreleased | How many hook workflow runs the tool-call rate limit may defer in the last hour before genus doctor's deferred_runs.recent check sends a critical alert. From the doctor's own process that reaches a person only when an alert channel can deliver outside the engine daemon; otherwise it is recorded as an undelivered alert (an alert_fallback notification row). One attempt an hour, or every ten minutes while undelivered. Never lower than ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD: a smaller value is read as that threshold. |
| `ROBOTHOR_DEFERRED_RUNS_WARN_THRESHOLD` | int | `100` | no | no | unreleased | How many hook workflow runs the tool-call rate limit may defer in the last hour before genus doctor's deferred_runs.recent check warns. Past it the check also sends a warning-level alert, which becomes an alert-digest row and does not page, at most once an hour. The count is summed over every workflow; the warning names the workflows that deferred most. |
| `ROBOTHOR_DEPLOY_TEST_PYTHON` | str | _(empty)_ | `robothor-engine` | no | legacy | Interpreter a local deploy runs its pre-switch test gate with: the instance's dev interpreter, since runtime releases omit pytest. Empty means <workspace>/venv/bin/python. |
| `ROBOTHOR_ENGINE_HOST` | str | `127.0.0.1` | `robothor-engine` | no | legacy | Address the engine's HTTP surface binds to. Loopback by default; the auth guard refuses the insecure dev mode on any other address. |
| `ROBOTHOR_ENGINE_PORT` | int | `18800` | `robothor-engine` | no | legacy | Engine HTTP port. |
| `ROBOTHOR_ENGINE_URL` | str | `http://127.0.0.1:18800` | `robothor-engine` | no | legacy | Base URL the dashboard's server-side client and the bridge call the engine on. |
| `ROBOTHOR_EXECUTE_CODE_MAX_APPROVALS` | int | `1` | no | no | unreleased | How many human-approval escalations ONE `execute_code` snippet may raise. A proxied call passes the same approval gate a turn's call does -- a snippet can never bypass one -- so without a cap a loop could queue one prompt per proxied call at the operator, each holding the engine for `human_approval_timeout`. Counted as requests, not grants: a refused prompt cost the same attention. 0 refuses them all and tells the agent to call the tool from a turn instead. |
| `ROBOTHOR_EXECUTE_CODE_MAX_CALLS` | int | `200` | no | no | unreleased | How many tools one `execute_code` snippet may call through `genus_tools` before the proxy refuses the rest. Every proxied call still passes the same admission gates a direct call does; this bounds a runaway loop, not what the code is allowed to reach. |
| `ROBOTHOR_EXECUTE_CODE_MAX_OUTPUT` | int | `50000` | no | no | unreleased | Characters of a snippet's stdout that reach the model. Past this the output is cut with a marker saying how much was cut, and the FULL text is written to a file under the workspace whose path comes back in the result -- truncation becomes pagination rather than invisible data loss. |
| `ROBOTHOR_EXECUTE_CODE_TIMEOUT` | int | `300` | no | no | unreleased | Wall-clock seconds one `execute_code` snippet gets. The agent may ask for less and never for more, and the run's own remaining budget still clamps it. On expiry the snippet's process group is killed, along with every descendant the engine has seen it start. A snippet can DEFEAT both deliberately -- a child started in its own session, then `os._exit` to skip the snippet's own cleanup -- so this is a budget for honest work, not a containment boundary for hostile code. Only a delegated cgroup (`Delegate=yes` on the engine's unit) would close that; until then, grant `execute_code` to agents you would grant `exec`. |
| `ROBOTHOR_EXECUTION_MODE` | str | `auto` | `robothor-engine` | no | legacy | Which tier runs agents: auto, cloud, or local. 'local' switches the budgets as well as the model — cloud-era wall-clock budgets were 78% of local-tier failures. |
| `ROBOTHOR_EXEC_SPILL_MAX_BYTES` | int | `8388608` | no | no | unreleased | Largest `exec` spill file, in bytes (default 8 MiB). A command whose output is bigger has its spill cut at this size with a marker saying so, and the result says how much the file holds. Before the spill existed nothing from a command reached the disk at all, so a single `exec` under the 900-second ceiling could otherwise fill the workspace. A spill is also refused outright when writing it would leave the filesystem with less than 64 MiB free. |
| `ROBOTHOR_HOOKS_HOST` | str | `0.0.0.0` | next run | no | unreleased | Address the standalone webhook receiver binds to. All interfaces by default: it serves only the signed webhook POST and two probes, and exists to be reached from outside. |
| `ROBOTHOR_HOOKS_PORT` | int | `18801` | next run | no | unreleased | Port the standalone webhook receiver (python -m robothor.engine.hooks_server) listens on. |
| `ROBOTHOR_HOST_EXEC_SOCKET` | str | _(empty)_ | `robothor-engine` | no | legacy | Unix socket of the host-execution service (robothor-host-exec). The service binds it (empty means /run/robothor-host/exec.sock) and the engine's main agent sends owner commands to it; empty in the engine means host execution is not offered and exec stays in the engine's own sandbox. |
| `ROBOTHOR_IMPORTANCE_THRESHOLD` | float | `0.3` | `robothor-engine` | no | legacy | Minimum importance score for an extracted fact to be stored. |
| `ROBOTHOR_LANE_BACKGROUND_YIELD_MS` | int | `200` | `robothor-engine` | no | unreleased | How long a background run asking for a slot holds back while an interactive run is waiting for one. 0 disables the yield. |
| `ROBOTHOR_LANE_HOOKS_LIMIT` | int | `8` | `robothor-engine` | no | unreleased | How many runs of concurrent hook workflows (a hook trigger with `concurrent: true`) may execute at once. They have their own lane, so overlapping events neither queue behind background runs nor take their slots. Never below 1. Read at the first run. |
| `ROBOTHOR_LOCAL_GATE_WAIT_SECONDS` | int | `120` | no | no | legacy | How long a local-tier run waits for a GPU slot before giving up. |
| `ROBOTHOR_LOCAL_MAX_CONCURRENT` | int | `0` | no | no | legacy | Concurrency ceiling while on the local tier. 0 lets the host profile derive one from VRAM and core count. |
| `ROBOTHOR_LOCAL_PACE_ALL_C` | int | `85` | no | no | legacy | GPU temperature (C) at which all local work is paced down. |
| `ROBOTHOR_LOCAL_PACE_BACKGROUND_C` | int | `80` | no | no | legacy | GPU temperature (C) at which background local work is paced down. |
| `ROBOTHOR_LOCAL_PACE_RESUME_C` | int | `75` | no | no | legacy | GPU temperature (C) local work resumes full pace below. |
| `ROBOTHOR_LOG_FORMAT` | str | _(empty)_ | `robothor-engine` | no | legacy | 'json' or 'console'. An explicit value always wins; empty picks json under systemd and console on a terminal. |
| `ROBOTHOR_MAIN_SESSION_KEY` | str | `agent:main:primary` | `robothor-engine` | no | legacy | Session key of the operator's primary conversation, which channel deliveries are dual-written into. |
| `ROBOTHOR_MANIFEST_ALERT_DEDUP` | int | `3600` | `robothor-engine` | no | legacy | Seconds between repeat alerts about the same broken manifest. |
| `ROBOTHOR_MAX_CONCURRENT_AGENTS` | int | `3` | no | no | legacy | How many agent runs may execute at once. |
| `ROBOTHOR_MAX_CONCURRENT_BACKGROUND` | int | `2` | `robothor-engine` | no | unreleased | How many background runs (cron, hooks, workflows, everything without a person waiting) may execute at once. Never below 1: 0 is read as 1, not as uncapped. A cron run or workflow takes its slot before its own timeout starts, so time queued is not counted against it. Read at the first run. |
| `ROBOTHOR_MAX_CONCURRENT_INTERACTIVE` | int | `0` | `robothor-engine` | no | unreleased | How many interactive runs (Telegram, webchat, Slack, plugin channels, IDE, CLI) may execute at once. 0, the default, is uncapped: interactive turns are never queued. A cap queues a turn with no deadline while others hold the slots, including runs waiting on ask_user. Read at the first run. |
| `ROBOTHOR_MAX_CONCURRENT_SPAWNS` | int | `10` | no | no | legacy | How many sub-agent spawns may be in flight at once. |
| `ROBOTHOR_MAX_ITERATIONS` | int | `20` | no | no | legacy | Default ceiling on tool-call iterations within one agent run. |
| `ROBOTHOR_MAX_SPAWN_BATCH` | int | `10` | no | no | legacy | Largest number of sub-agents one parent may spawn in a single batch. |
| `ROBOTHOR_MAX_WALLCLOCK_SECONDS` | int | `0` | no | no | legacy | Hard wall-clock ceiling for one run before the stall watchdog ends it. 0 disables the ceiling. |
| `ROBOTHOR_MEMORY_BLOCK_MAX_CHARS` | int | `5000` | `robothor-engine` | no | legacy | Character ceiling on one agent memory block before it is compacted. |
| `ROBOTHOR_MEMORY_RECALL_CONTEXT_CHARS` | int | `4000` | `robothor-engine`, `robothor-bridge` | no | unreleased | Characters of memory text one recall returns: the search_memory tool, the routed recall and MCP search_memory pack their rows into it, best first. Read once per process. |
| `ROBOTHOR_MEMORY_TTL_HOURS` | int | `48` | `robothor-engine` | no | legacy | How long short-term memory rows survive before decay considers them. |
| `ROBOTHOR_MIN_AGENT_COUNT` | int | `1` | `robothor-engine` | no | legacy | Fewest loaded agents the fleet guard accepts before /ready reports unhealthy — the tripwire for a manifest directory that went missing. |
| `ROBOTHOR_OPERATOR_NAME` | str | _(empty)_ | `robothor-engine` | no | legacy | Display name the engine uses for the operator in prompts. Prefer ~/.robothor/owner.yaml, which is the canonical identity source. |
| `ROBOTHOR_PARALLEL_TOOL_CALLS` | int | `4` | no | no | unreleased | How many of ONE turn's tool calls run at the same time. Only calls the platform has classified read-only are ever grouped, and the first call that is not -- a write, `exec`, `execute_code`, a `send_*`/`spawn_*`, or anything under this agent's `human_approval_tools` -- runs alone and forces the rest of that turn sequential in the model's order. 1 restores fully sequential execution; the platform ceiling is 16. |
| `ROBOTHOR_RECORD_ASSISTANT_TURNS` | bool | `false` | `robothor-engine` | no | legacy | Persist assistant turns into the session transcript as well as user turns. Larger transcripts, fuller replay. |
| `ROBOTHOR_REQUIRED_AGENT_IDS` | str | _(empty)_ | `robothor-engine` | no | legacy | Comma-separated agent ids that must be loaded, or /ready returns 503. Names a broken manifest instead of letting the fleet run short. |
| `ROBOTHOR_RESERVED_INTERACTIVE_SLOTS` | int | `1` | no | no | legacy | Concurrency slots held back for interactive chat so background work cannot starve the operator's own conversation. |
| `ROBOTHOR_RESUME_IN_FLIGHT` | bool | `false` | `robothor-engine` | no | legacy | Resume runs that were in flight when the engine restarted. Verify it from a recovered run, never from the log line it prints itself. |
| `ROBOTHOR_RIP_1_AGENTS` | str | _(empty)_ | `robothor-engine` | no | legacy | Comma-separated soak allowlist for the background-review rip: when set, only these agents take the new path. |
| `ROBOTHOR_RUN_BUDGET_GRACE_SECONDS` | int | `20` | no | no | unreleased | How long a model call already in flight when the budget expires may still take before it is cancelled. A grace, not an extension: at the end of it the call is cancelled and the run finishes with whatever is on disk. Keep it well under the margin whatever kills the run from outside allows. |
| `ROBOTHOR_RUN_BUDGET_SECONDS` | int | `0` | no | no | unreleased | Wall-clock seconds one run gets, imposed from outside the engine -- by a harness, an orchestrator or a queue that will itself act when the clock runs out. Taken EXACTLY: unlike an agent's own `timeout_seconds` it is never scaled by the model's tempo, because whoever set it is counting the same seconds. It also caps the stall watchdog, so the engine and the imposer cannot disagree about when the run is over. 0 means nobody imposed one and each agent's manifest decides. |
| `ROBOTHOR_RUN_WRAPUP_FRACTION` | float | `0.9` | no | no | unreleased | How far into its wall-clock budget a run switches from working to SAVING. Past this point the agent keeps only the tools that write the deliverable and read it back, is told how many seconds remain, and is asked to write its best current answer to the path the task named. Clamped to 0.5-1.0; only acts under `ROBOTHOR_STEP_EFFICIENCY_MODE=enforce`. |
| `ROBOTHOR_SALES_GMAIL_MAILBOX` | str | _(empty)_ | `robothor-engine` | no | legacy | The single mailbox address that bound connection sends as. Every approved sender is checked against it, and Gmail would silently rewrite a From header that disagreed. |
| `ROBOTHOR_SALES_GMAIL_TENANT_ID` | str | _(empty)_ | `robothor-engine` | no | legacy | The one tenant the host's Google Workspace connection is bound to for native sales delivery. There is no default and no cross-tenant use: an unset value, or one that disagrees with the calling tenant, refuses the Gmail provider outright. |
| `ROBOTHOR_SANDBOX_BINARY` | str | _(empty)_ | `robothor-engine` | no | legacy | Container runtime used for sandboxed exec. Empty prefers rootless podman, then docker. |
| `ROBOTHOR_SANDBOX_DEFAULT_MODE` | str | _(empty)_ | `robothor-engine` | no | legacy | **governed.** Fleet default sandbox mode for agents whose manifest names none. Empty leaves exec unrouted, which is sandboxing in name only. |
| `ROBOTHOR_SANDBOX_IMAGE` | str | `robothor-sandbox:latest` | `robothor-engine` | no | legacy | Image sandboxed exec runs agent commands inside. |
| `ROBOTHOR_SANDBOX_NETWORK` | str | `none` | `robothor-engine` | no | legacy | Container network for sandboxed exec. 'none' is the default; only 'bridge' gives sandboxed commands network access. |
| `ROBOTHOR_SANDBOX_START_RETRIES` | int | `1` | `robothor-engine` | no | legacy | Retries when the sandbox container fails to start. |
| `ROBOTHOR_SANDBOX_START_RETRY_SECONDS` | int | `3` | `robothor-engine` | no | legacy | Seconds between sandbox container start retries. |
| `ROBOTHOR_STUCK_LOOP_THRESHOLD` | int | `5` | no | no | unreleased | Consecutive identical (tool, arguments, result) calls with zero state progress before the stuck-loop circuit-breaker stops the run (0 disables). |
| `ROBOTHOR_TIMEZONE` | str | `America/New_York` | `robothor-engine` | no | legacy | IANA timezone schedules and human-facing timestamps are rendered in. |
| `ROBOTHOR_TRAJECTORY_SAMPLE` | float | `0.0` | no | no | legacy | Fraction of runs (0.0-1.0) whose full trajectory is recorded for later analysis. Clamped into range. |
| `ROBOTHOR_WEBHOOKS_CONFIG` | str | _(empty)_ | `robothor-engine` | no | unreleased | Where the webhook ingress reads its channels: a YAML file (its sibling <stem>.d/ drop-ins are merged after it), or a directory holding webhooks.yaml and webhooks.d/. Read by the engine and by the standalone receiver (python -m robothor.engine.hooks_server). Empty means <workspace>/docs/webhooks.yaml. |
| `ROBOTHOR_WEB_FETCH_USER_AGENT` | str | _(empty)_ | no | no | legacy | User-Agent web_fetch sends. Empty uses the built-in string; set it when a site blocks the default. |
| `ROBOTHOR_WEB_RENDER_SANDBOX_HELPER` | str | _(empty)_ | `robothor-engine` | no | legacy | Optional trusted Chromium setuid sandbox helper for web_render on hosts that restrict unprivileged user namespaces. Empty uses Chromium's default sandbox setup; rendering never disables the sandbox. |
| `ROBOTHOR_WORKFLOW_STREAK_WINDOW_DAYS` | int | `14` | `robothor-engine` | no | legacy | Window the workflow detector counts repeated action streaks over when proposing a new workflow. |

## channels

How the instance reaches people, and who it says it is.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_ASSISTANT_NOTE` | str | _(empty)_ | `robothor-bridge` | no | 1.167.0 | One line shown under the message box of private Assistant chats, for what people here should keep in mind. Empty, nothing is shown. |
| `GOOGLE_WORKSPACE_CLI_CONFIG_DIR` | str | _(empty)_ | `robothor-engine` | no | legacy | Workspace CLI credential directory; defaults to ~/.config/gws. |
| `GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE` | str | _(empty)_ | `robothor-engine` | no | legacy | Authorized-user credentials used by the Workspace CLI. |
| `GOOGLE_WORKSPACE_CLI_TOKEN` | str | _(unset)_ | `robothor-engine` | yes | legacy | Workspace access token for native conditional calendar requests. |
| `ROBOTHOR_AI_DOMAIN` | str | _(empty)_ | `robothor-engine` | no | legacy | Domain the per-dashboard hostnames are derived from. |
| `ROBOTHOR_AI_EMAIL` | str | _(empty)_ | `robothor-engine` | no | legacy | The bot's own sending address. Distinct from the operator's address: mail tools use this as the sender, never the operator identity. |
| `ROBOTHOR_AI_NAME` | str | `Genus` | `robothor-engine` | no | legacy | Name the assistant introduces itself with in channels and on the dashboard. |
| `ROBOTHOR_AI_PHONE` | str | _(empty)_ | `robothor-engine` | no | legacy | Phone number shown on the assistant's public contact card. |
| `ROBOTHOR_BRAND_NAME` | str | `Genus OS` | `robothor-engine` | no | legacy | Product name shown in dashboard chrome. |
| `ROBOTHOR_CHANNELS` | str | _(empty)_ | `robothor-engine` | no | 1.70.0 | Comma-separated names of plugin-provided channels to arm. An installed genus.channels plugin is INERT until it is named here, the same rule ROBOTHOR_SANDBOX_BACKEND follows and for the same reason: a package that became the delivery surface merely by being installed could intercept every briefing. Built-in channels (telegram, event_bus, slack, webchat, email) are always available and are not listed here. Provisional name until adding a channel persists it to config.yaml. |
| `ROBOTHOR_CHANNEL_ACCESS_DEFAULT` | str | `pairing` | `robothor-engine` | no | 1.73.0 | Inbound access policy for any channel with no setting of its own -- every plugin channel. One of `pairing` (an unknown sender gets a one-shot code and reaches nothing until an operator approves it), `allowlist` (the channel's own membership test decides) or `open` (anyone the surface admits may drive the agent). A value that is none of those resolves to `pairing`, so a typo cannot open a surface. |
| `ROBOTHOR_CHANNEL_MAX_CONCURRENT_RUNS` | int | `8` | no | no | unreleased | How many runs every receiving channel together may have in flight at once. A message over the cap waits its turn rather than being refused; messages within one conversation always run one after another. A value below 1 is treated as 1. A changed value applies to messages that arrive after it, not to ones already queued. A run waiting on ask_user holds its slot until it is answered or its bounded wait times out. |
| `ROBOTHOR_DOMAIN` | str | _(empty)_ | `robothor-engine` | no | legacy | Public domain the tunnel generator issues ingress hostnames under. |
| `ROBOTHOR_EMAIL_FROM` | str | _(empty)_ | `robothor-engine` | no | 1.74.0 | Address the email channel sends FROM over SMTP, and the one an operator will reply to. Required for the SMTP transport and unused by the gws transport, which sends as whichever account the gws CLI is authenticated to. |
| `ROBOTHOR_EMAIL_SMTP_HOST` | str | _(empty)_ | `robothor-engine` | no | 1.74.0 | SMTP server the email channel falls back to when no gws CLI is installed. Empty means the channel has no SMTP transport; on a box without gws that makes `delivery.channel: email` answer failed:email_no_transport rather than silently doing nothing. |
| `ROBOTHOR_EMAIL_SMTP_PASSWORD` | str | _(unset)_ | `robothor-engine` | yes | 1.74.0 | SMTP password. Read through the secrets accessor, so `genus channel add email` may put it in this instance's vault instead of the environment. |
| `ROBOTHOR_EMAIL_SMTP_PORT` | int | `587` | `robothor-engine` | no | 1.74.0 | SMTP port. 587 is submission with STARTTLS; 465 is implicit TLS and the channel opens an SMTP_SSL connection for it instead. |
| `ROBOTHOR_EMAIL_SMTP_STARTTLS` | bool | `true` | `robothor-engine` | no | 1.74.0 | Upgrade the SMTP connection with STARTTLS before authenticating. On by default: a password sent over a cleartext session is a published password. Ignored on port 465, which is already TLS. |
| `ROBOTHOR_EMAIL_SMTP_USER` | str | _(empty)_ | `robothor-engine` | no | 1.74.0 | SMTP username. Empty means the channel does not authenticate, which only a relay that accepts the sending host by address will allow. |
| `ROBOTHOR_INBOX_RETENTION_DAYS` | int | `30` | no | no | unreleased | How long a file received over a channel is kept in <workspace>/inbox/ before the daily prune deletes it. The prune walks that tree -- every channel under it -- and nothing else, so a file an agent moved somewhere useful is never touched. 0 disables the prune entirely rather than deleting everything -- 'keep for zero days' is far more likely to be a misconfiguration than an instruction. |
| `ROBOTHOR_OWNER_EMAIL` | str | _(empty)_ | `robothor-engine` | no | legacy | DEPRECATED operator email. Operator identity belongs in ~/.robothor/owner.yaml; this is read only as a legacy fallback. |
| `ROBOTHOR_OWNER_NAME` | str | _(empty)_ | `robothor-engine` | no | legacy | DEPRECATED operator display name. Operator identity belongs in ~/.robothor/owner.yaml; this is read only as a legacy fallback. |
| `ROBOTHOR_SLACK_ACCESS` | str | `pairing` | `robothor-engine` | no | 1.73.0 | Inbound access policy for Slack. Defaults to `pairing`. Set it to `allowlist` to keep deciding by ROBOTHOR_SLACK_ALLOWED_USERS / _CHANNELS -- which is what an instance that has either of those set already gets until it names a mode here -- or to `open` to let anyone the workspace admits drive the main agent. |
| `ROBOTHOR_SLACK_ALLOWED_CHANNELS` | str | _(empty)_ | `robothor-engine` | no | legacy | Comma-separated Slack channel ids the bot will respond in. |
| `ROBOTHOR_SLACK_ALLOWED_USERS` | str | _(empty)_ | `robothor-engine` | no | legacy | Comma-separated Slack user ids allowed to talk to the bot. Empty means no allowlist, which the channel warns about at start. |
| `ROBOTHOR_SLACK_APP_TOKEN` | str | _(unset)_ | `robothor-engine` | yes | legacy | Slack app-level token for socket mode. |
| `ROBOTHOR_SLACK_BOT_TOKEN` | str | _(unset)_ | `robothor-engine` | yes | legacy | Slack bot token. The Slack channel starts only when it and the app token are both set. |
| `ROBOTHOR_SLACK_VERIFY_TARGET` | str | _(empty)_ | `robothor-engine` | no | 1.70.0 | Conversation `genus channel verify slack` and the doctor's Slack check post their test message to -- a channel id (C.../G.../D...) or a user id (U.../W...), never a #name. Used by verify and the doctor only: delivery never falls back to it, so an agent whose manifest names no target fails loudly instead of posting somewhere nobody chose. |
| `ROBOTHOR_TEAMS_ACCESS` | str | `pairing` | `robothor-engine` | no | 1.90.0 | Inbound access policy for Teams. Defaults to `pairing`: an unknown sender in a 1:1 chat is answered with a one-shot code and reaches nothing until an operator approves it. A field of its own rather than `channel_access_default` so that configuring one surface does not silently change the posture of another. |
| `ROBOTHOR_TEAMS_APP_ID` | str | _(empty)_ | `robothor-engine` | no | 1.90.0 | Entra application (client) id of the Azure Bot backing the `teams` channel, which ships as the `genus-teams` plugin. Not a secret -- it is the `aud` every inbound activity's token is checked against, and it is printed in the portal -- so it lives here rather than in the vault, where the doctor could not read it on an instance with no master key. |
| `ROBOTHOR_TEAMS_APP_PASSWORD` | str | _(unset)_ | `robothor-engine` | yes | 1.90.0 | Client secret for the Teams bot's Entra application. Read through the secrets accessor, so `genus channel add teams` may put it in this instance's vault instead of the environment. |
| `ROBOTHOR_TEAMS_TENANT_ID` | str | _(empty)_ | `robothor-engine` | no | 1.90.0 | Directory (tenant) id the Teams bot authenticates against when it fetches a Bot Framework token. A single-tenant bot must set it; a multi-tenant one leaves it empty and uses the botframework.com tenant. Not this instance's Genus tenant id. |
| `ROBOTHOR_TEAMS_VERIFY_TARGET` | str | _(empty)_ | `robothor-engine` | no | 1.90.0 | Conversation `genus channel verify teams` sends its proof-of-life activity to -- a recorded conversation id, or the directory object id of somebody who has messaged the bot. Used by verify and the doctor only: delivery never falls back to it, so an agent whose manifest names no target fails loudly instead of posting somewhere nobody chose. |
| `ROBOTHOR_TELEGRAM_ACCESS` | str | `open` | `robothor-engine` | no | 1.73.0 | Inbound access policy for Telegram. Defaults to `open` for COMPATIBILITY, not because it is the recommended setting: Telegram's own `_resolve_user` ladder and closed-onboarding refusal already decide who may run an agent, and changing that as a side effect of shipping the shared gate would be a silent behaviour change on the one surface every instance already uses. Set it to `pairing` to have an unknown private-chat sender answered with a one-shot code instead. |
| `ROBOTHOR_TELEGRAM_BOT_NAME` | str | _(empty)_ | `robothor-engine` | no | legacy | @name of the Telegram bot, shown on the dashboard so an operator can find the right conversation. |
| `ROBOTHOR_TELEGRAM_BOT_TOKEN` | str | _(unset)_ | `robothor-engine` | yes | legacy | Bot token for the Telegram channel. Empty disables Telegram. Also read from `TELEGRAM_BOT_TOKEN`. |
| `ROBOTHOR_TELEGRAM_CHAT_ID` | str | _(empty)_ | `robothor-engine` | no | legacy | Default Telegram chat deliveries go to when an agent names none. Also read from `TELEGRAM_CHAT_ID`. |
| `ROBOTHOR_TELEGRAM_RICH_MESSAGES` | bool | `true` | `robothor-engine` | no | legacy | Send a Telegram reply that holds a table as a Bot API 10.1 rich message, so the table is drawn natively. Off, or refused by Telegram, the table goes out as one card per row instead. |
| `ROBOTHOR_VOICE_NOTES_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Transcribe inbound voice notes. Off unless a speech-to-text provider is actually configured. |

## auth

Who may reach the bridge and the dashboard, and how that is proven.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `AUTH_SECRET` | str | _(unset)_ | `robothor-bridge`, `robothor-app` | yes | 1.91.0 | Key the dashboard's own session cookies are signed with. Read by the Next.js app rather than by Python, and declared here so that the platform classifies it: it is bootstrap (rotating it signs every session out) and it is a credential, so the exec scrubber keeps it out of every agent's shell. |
| `CF_ACCESS_AUD` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Cloudflare Access application audience tag that the dashboard verifies sign-in assertions against. |
| `CF_ACCESS_TEAM_DOMAIN` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Cloudflare Access team domain that fronts the dashboard; with the audience, lets the bridge and dashboard treat Access as a sign-in method. |
| `GENUS_AUTH_ENFORCE` | bool | `false` | `robothor-bridge`, `robothor-app` | no | legacy | One-way compatibility switch that turns identity checks on. It never relaxes the existing role_permissions policy. |
| `GENUS_AUTH_SIGNING_KEY` | str | _(unset)_ | `robothor-bridge`, `robothor-app` | yes | legacy | Key session tokens are signed with; at least 32 bytes. Required in production, where startup fails without it. |
| `GENUS_BRIDGE_SSO_SECRET` | str | _(unset)_ | `robothor-bridge`, `robothor-app` | yes | legacy | Shared secret the dashboard and bridge exchange SSO assertions with. The two must match or every sign-in is refused. |
| `GENUS_CHAT_AGENT_CACHE_TTL_MS` | int | `30000` | `robothor-app` | no | 1.123.0 | How long (milliseconds) the DASHBOARD keeps a caller's agent listing when checking that a chat message may be sent to the agent it names. Kept per dashboard instance and per caller, and only for a listing the bridge served; any manifest or agent change made through the dashboard forgets it. An agent made unchattable some other way stays addressable for at most this long. 0 asks the bridge on every message. |
| `GENUS_CONNECTIONS_REDIRECT_URL` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | 1.167.0 | The dashboard address other apps send a person back to after they sign in there, such as https://genus.example.com/connections/callback. Register exactly this address with each app. Unset, nobody can connect an app. |
| `GENUS_DASHBOARD_TRUSTED_PROXIES` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | 1.69.0 | Comma-separated addresses or CIDR ranges the DASHBOARD treats as its own edge when reading X-Forwarded-For. It walks that list from the right and forwards the first hop that is not one of these as X-Client-IP. Empty trusts no hop and sends no header at all, so the bridge falls back to its peer address; prefer a /32 over a pod CIDR, which would cover every workload in the namespace. |
| `GENUS_ENVIRONMENT` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Deployment environment. 'production' makes the auth preconditions hard requirements instead of warnings. Also read from `ROBOTHOR_ENVIRONMENT`. |
| `GENUS_INSECURE_DEV_MODE` | bool | `false` | `robothor-bridge`, `robothor-app` | no | legacy | Skip authentication for local development. Rejected outright in a production environment or on any non-loopback bind address. |
| `GENUS_INVITE_GRANT_TTL_SECONDS` | int | `604800` | `robothor-bridge`, `robothor-app` | no | 1.117.0 | How long the one-shot SSO binding grant armed with an invite (or from the Helm) stays usable. An invite is handed over out of band, so a short window sends the invitee back to an operator. The grant is still spent by one verified sign-in for exactly that address. |
| `GENUS_LOCAL_LOGIN` | bool | `false` | `robothor-bridge`, `robothor-app` | no | 1.69.0 | Offer local email + password sign-in (bridge routes and the dashboard form). Off by default: a fresh instance must opt in. Owner MFA becomes mandatory when this is the only sign-in method. |
| `GENUS_OIDC_ISSUERS` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Comma-separated OIDC issuer URLs whose tokens the bridge accepts. |
| `GENUS_ORG_REMOTE_ATTESTATIONS` | str | _(empty)_ | `robothor-bridge`, `robothor-engine` | no | 1.141.0 | Comma-separated attestation tokens this deployment vouches for when it calls a descendant tenant's remote tools (each matching ^[a-z][a-z0-9_]{0,31}$). A remote tool that requires a token not listed here is refused. The bridge presents its own value; a value in a request is ignored. Malformed tokens are dropped and logged. |
| `GENUS_OWNER_MFA_REQUIRED` | bool | `true` | `robothor-bridge`, `robothor-app` | no | 1.69.0 | Tell an owner account with no second factor to enrol one while local login is on. Setting it false gives up the only compensating control for a public password endpoint: one argon2-verified password then becomes the entire authentication for the instance and its stored credentials, and the operator is never prompted. |
| `GENUS_SETUP_TOKEN_TTL_SECONDS` | int | `1800` | `robothor-bridge`, `robothor-app` | no | 1.69.0 | How long the first-run setup link printed by `genus init` stays usable. The link reaches a page that creates the owner account, so a long window turns a terminal scrollback into a standing credential; raise it only for an install someone has to walk away from. |
| `GENUS_TENANT_ENGINE_URLS` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | 1.127.0 | Optional JSON object mapping a tenant id to the base URL of that tenant's engine, e.g. {"acme-child-a": "http://127.0.0.1:18801"}. An explicit entry wins over GENUS_TENANT_ENGINE_URL_TEMPLATE; meant for local development and one-off overrides. Empty means none. Also read from `ROBOTHOR_TENANT_ENGINE_URLS`. |
| `GENUS_TENANT_ENGINE_URL_TEMPLATE` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | 1.127.0 | Base URL of a child tenant's engine, with the literal {tenant} placeholder the bridge and dashboard substitute with the tenant id, e.g. http://engine-{tenant}:18800. Empty means every tenant is served by the instance's own engine. Also read from `ROBOTHOR_TENANT_ENGINE_URL_TEMPLATE`. |
| `GENUS_TENANT_SWITCH_ALLOW_INERT_RLS` | bool | `false` | `robothor-bridge` | no | 1.127.0 | Let tenant switching issue tokens while row-level security is inert (ROBOTHOR_RLS_ENABLED unset, or a superuser connection). A deliberate escape hatch: without RLS the acting tenant is enforced only by each query's own WHERE clause. Also read from `ROBOTHOR_TENANT_SWITCH_ALLOW_INERT_RLS`. |
| `GENUS_TENANT_SWITCH_MODE` | str | `off` | `robothor-bridge` | no | 1.127.0 | Whether a root-tenant owner or admin may switch into a descendant tenant (POST /api/auth/switch-tenant). 'off' refuses every switch; 'observe' runs the full check, records a would-allow / would-deny tenant.switch audit row and still refuses; 'enforce' issues the acting token — and only while row-level security is genuinely enforcing. Any other value reads as 'off'. Also read from `ROBOTHOR_TENANT_SWITCH_MODE`. |
| `GENUS_TRUSTED_PROXIES` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | 1.69.0 | Comma-separated peer addresses or CIDR ranges allowed to assert the end user's address in X-Client-IP (the dashboard pod, a reverse proxy). Empty trusts nobody, loopback included; the real peer address is used. |
| `ROBOTHOR_BRIDGE_HOST` | str | `127.0.0.1` | `robothor-bridge`, `robothor-app` | no | legacy | Address the bridge binds to. Anything but loopback requires real authentication to be configured. |
| `ROBOTHOR_BRIDGE_PORT` | int | `9100` | `robothor-bridge`, `robothor-app` | no | legacy | Bridge HTTP port. |
| `ROBOTHOR_DEFAULT_SERVICE_ROLE` | str | `service` | `robothor-bridge`, `robothor-app` | no | legacy | Role assigned to internal service callers. A fresh install with this unseeded denies every agent every tool. |

## flags

Guardrails and feature gates. Ones marked governed are inventoried in `infra/flags.yaml` with an owner and a promotion date.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_ACCRETION_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Let agents accrete durable notes from their runs into the workspace. |
| `ROBOTHOR_ACT_OBSERVE_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** The act-then-observe rule: a call that changed something at the other end invalidates what the run knew about that source. 'observe' (default) logs what would have been said, 'enforce' tells the agent once at a deliverable check-in, 'off' says nothing. Blocks nothing on any rung. |
| `ROBOTHOR_ADMISSION_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Run the admission check that refuses work an agent is not equipped to do rather than letting it fail late. |
| `ROBOTHOR_ADMISSION_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Admission ladder position: observe logs refusals, enforce applies them. |
| `ROBOTHOR_APPROVAL_FAILCLOSED_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for fail-closed human approval: a tool an agent must ask about is denied when the operator does not answer in time. |
| `ROBOTHOR_APPROVAL_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Human-approval ladder position: observe records what would have been escalated, enforce actually asks and denies on timeout. |
| `ROBOTHOR_BENCHMARK_DECONTAMINATION_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for separating benchmark-harness traffic from production metrics, so a nightly suite does not read as fleet activity. |
| `ROBOTHOR_BENCHMARK_DECONTAMINATION_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Decontamination ladder position: observe reports benchmark runs and cost separately, enforce excludes them from production surfaces. |
| `ROBOTHOR_BENCHMARK_SANDBOX_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for seeded benchmark fixtures and sandboxed CRM writes, so a graded task can act instead of only reading. |
| `ROBOTHOR_BENCHMARK_SANDBOX_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Benchmark-sandbox ladder position: observe seeds fixtures and records read-backs without grading them, enforce folds them into the score. |
| `ROBOTHOR_CALENDAR_MEET_ARTIFACTS` | bool | `true` | `robothor-engine` | no | legacy | Turn Google Meet transcription and smart notes on for meetings the assistant organizes, so it can read them afterwards. Best-effort: needs the meetings.space.settings OAuth scope, and a failure is a note on the booking, never a failed booking. |
| `ROBOTHOR_CALENDAR_SEND_UPDATES` | str | `all` | `robothor-engine` | no | legacy | **governed.** Who Google emails when an agent creates or deletes an event with attendees: all, externalOnly, or none. The default sends the invitation — an event nobody was told about is not a meeting, which is how an operator came to be an attendee of a trip he never saw. |
| `ROBOTHOR_COMPLETION_CONTRACTS_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for evidence-based completion contracts: a run claiming success must show the tool trace that produced it. |
| `ROBOTHOR_COMPLETION_CONTRACTS_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Completion-contract ladder position: observe records unevidenced claims, enforce fails the run that makes one. |
| `ROBOTHOR_CONFIG_STRICT_MODE` | str | `observe` | `robothor-engine` | no | 1.66 | What an unknown key in the settings: block of config.yaml does. 'off' ignores it, 'observe' (default for existing installs) logs one warning naming the key and carries on, 'enforce' refuses to start. Inventoried in infra/flags.yaml but deliberately NOT governed: it is read while settings are being resolved, which happens before and without a database. |
| `ROBOTHOR_CURATOR_APPLY` | bool | `false` | `robothor-engine` | no | legacy | Let the memory curator write its proposed edits. Off, it only proposes — the prompt-trust boundary for accreted content. |
| `ROBOTHOR_DELIVERABLE_CONTRACT_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Hold a run to the deliverable it promised, so 'done' means the artefact exists. |
| `ROBOTHOR_DELIVERABLE_CONTRACT_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Deliverable-contract ladder position: observe records breaches, enforce fails the run. |
| `ROBOTHOR_DETECTORS_ENABLED` | bool | `true` | `robothor-engine` | no | legacy | Run the background detectors that propose workflows and surface anomalies. Set 0 to disable them all. |
| `ROBOTHOR_DISABLE_ALL_GUARDRAILS` | bool | `false` | `robothor-engine` | no | legacy | Master off switch for every guardrail. A break-glass control: an instance running with this set has no safety checks at all. |
| `ROBOTHOR_DISABLE_ALL_RIPS` | bool | `false` | `robothor-engine` | no | legacy | Panic switch: forces every rip and every ladder above to 'off' regardless of its own flag. An instance left with this set runs with none of the controls it appears to have. |
| `ROBOTHOR_DNC_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Do-not-contact ladder position: observe logs an attempted contact of a suppressed person, enforce blocks it. |
| `ROBOTHOR_EXEC_ALLOWLIST_STRICT_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for rejecting shell-chaining metacharacters in an allowlisted exec command, so an allowlisted binary cannot carry a second one. |
| `ROBOTHOR_EXEC_ALLOWLIST_STRICT_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Exec-allowlist ladder position: observe logs the chained command, enforce refuses it. |
| `ROBOTHOR_EXEC_ENV_MODE` | str | `observe` | `robothor-engine` | no | 1.91.0 | What an agent's `exec` child may see of the engine's environment. enforce builds the child environment from an allowlist — the process essentials plus the non-secret platform settings — so no credential reaches an agent's shell unless that agent's own manifest grants it by name under `secrets:`. observe (the default, so an upgrade takes nothing from an agent that was using it) changes nothing and logs, per agent, the names enforce would have withheld. off disables the control. New installs are set to enforce by the init wizard. The credentials that open the platform itself never reach a child, on any rung. |
| `ROBOTHOR_FEDERATION_ALLOW_INERT_RLS` | bool | `false` | `robothor-engine` | no | legacy | Let a federation link activate while row-level security is inert. A deliberate escape hatch: the gate exists because a child could otherwise reach its parent's data. |
| `ROBOTHOR_HA_DEDUP_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Deduplicate work across engine replicas through Redis instead of in-process only. Off is the correct single-node default. |
| `ROBOTHOR_HA_LEADER_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Elect a leader among engine replicas so scheduled work runs once. Unset means single-node, where every process is the leader. |
| `ROBOTHOR_HONESTY_SUITE_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Honesty cases in every benchmark suite: 'off' omits them, 'observe' (default) runs and reports them outside the weighted aggregate, 'enforce' counts them toward the grade. A grader, not a guardrail, so it has no 'alert' rung and no separate enabled switch. |
| `ROBOTHOR_INJECTION_SCAN_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for prompt-injection scanning of assembled system-run prompts. |
| `ROBOTHOR_INJECTION_SCAN_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Injection-scan ladder position: observe logs a suspect prompt, enforce refuses to run it. |
| `ROBOTHOR_JUDGE_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | **governed.** Let the goal-judge grade recent runs against real outcome signals and write the agent_reviews rows the achievement score is built on. |
| `ROBOTHOR_MANIFEST_SCHEMA_MODE` | str | `observe` | `robothor-engine` | no | legacy | Agent-manifest schema ladder position: observe logs and counts what enforcement would refuse, enforce refuses the manifest and reports the agent broken. off skips validation entirely. |
| `ROBOTHOR_PER_USER_SESSIONS` | str | `enforce` | `robothor-engine` | no | 1.74.0 | **governed.** Webchat session isolation: enforce (the default) gives every non-owner member their own derived chat session, observe logs what it would derive and changes nothing, off shares one session between every caller — which also lets any same-tenant caller read any session_key. The tenant owner keeps agent:main:primary in every mode, preserving the operator's webchat<->Telegram continuity. |
| `ROBOTHOR_PLANNER_ENABLED` | bool | `true` | `robothor-engine` | no | legacy | Let the forward planner turn a thread into structured CRM tasks. Set 0 to fall back to stage-3 behaviour. |
| `ROBOTHOR_PLUGIN_MANIFEST_ENABLED` | bool | `true` | `robothor-engine` | no | legacy | Validate plugin manifests before a plugin is allowed to load. |
| `ROBOTHOR_PLUGIN_MANIFEST_MODE` | str | `observe` | `robothor-engine` | no | legacy | Plugin-manifest ladder position: observe logs violations, enforce refuses to load the plugin. |
| `ROBOTHOR_RBAC_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for role-based access control over system, cron and hook runs. Off, every run may call every tool its manifest allows. |
| `ROBOTHOR_RBAC_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** RBAC ladder position: observe records the denials it would have made, alert also notifies, enforce denies. |
| `ROBOTHOR_RIP_13_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Rip 13: symbolic compaction of tool logs into a symbol graph. |
| `ROBOTHOR_RIP_13_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Rip 13 ladder position: observe logs the tokens compaction would have saved, enforce injects the compact graph instead of raw tool output. Two rungs only -- there is nothing to alert about. |
| `ROBOTHOR_RIP_1_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | **governed.** Rip 1: per-agent memory scoping, so an agent reads the blocks it owns rather than the whole workspace. |
| `ROBOTHOR_RIP_4_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | **governed.** Rip 4: structured tool-result envelopes the runner can check instead of prose it can only quote. |
| `ROBOTHOR_RIP_5_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | **governed.** Rip 5: the destructive LLM skill-consolidation curator pass. The non-destructive lifecycle runs either way. |
| `ROBOTHOR_RIP_7_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Rip 7: the drift detector over memory_facts. |
| `ROBOTHOR_RIP_7_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Rip 7 ladder position: observe logs a drifting write, alert also notifies, enforce snapshots and refuses it. |
| `ROBOTHOR_RUN_VERIFICATION_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for verifying a finished run's claims against its tool trace. |
| `ROBOTHOR_RUN_VERIFICATION_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Run-verification ladder position: observe records the verdict, enforce marks the run failed when its claims are unsupported. |
| `ROBOTHOR_SANDBOX_ENFORCE_OVERRIDES_MANIFEST` | bool | `false` | `robothor-engine` | no | legacy | Make sandbox 'enforce' outrank a manifest's per-agent opt-out. Without it an agent can decline the sandbox it is enforced under. |
| `ROBOTHOR_STEP_EFFICIENCY_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Step-efficiency ladder position: 'off' keeps the single 80% deadline note, 'observe' (default) keeps it and logs what enforce would do at WARNING, 'enforce' adds pace notes at 50/80/95%, the repeat-call guard, tool timeouts bounded by the run's remaining budget, and a progress check-in every 25 iterations. |
| `ROBOTHOR_TODO_ESCALATE_ENABLED` | bool | `true` | `robothor-engine` | no | legacy | Escalate a run's unfinished todos into CRM tasks when it ends, so leftovers are tracked rather than lost with the transcript. |
| `ROBOTHOR_TODO_PROMOTE_SUBTASKS_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Promote a todo's subtasks into their own CRM tasks. |
| `ROBOTHOR_TOOL_VERIFY_ENABLED` | bool | `false` | `robothor-engine` | no | legacy | Switch for tool-level post-condition checks -- did the write the tool reported actually land? |
| `ROBOTHOR_TOOL_VERIFY_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Tool-verification ladder position: observe records a failed post-condition, enforce reports the tool call as failed. |
| `ROBOTHOR_TRUNCATION_LEDGER_MODE` | str | `observe` | `robothor-engine` | no | legacy | **governed.** Ledger of tool results the run saw only part of: 'off' keeps none, 'observe' (default) keeps it, logs the unresolved entries at WARNING and writes a guardrail row at the end, 'enforce' also quotes each unresolved entry to the model once and holds a finishing run for one more ask before it completes saying what it never read. |
| `ROBOTHOR_WEB_SEARCH_BROWSER_FALLBACK` | str | _(empty)_ | `robothor-engine` | no | legacy | 'on' lets web_search fall back to a real browser when the scraped engines block the host IP — the failure mode behind a whole day of 'can't even web search'. |

## services

Side services the instance runs: ports, endpoints and their knobs.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_LOGS_URL` | str | _(empty)_ | `robothor-bridge` | no | unreleased | Where this deployment's logs are viewed when journald is not available (a container writes to standard output). The dashboard's Logs page links to it. A credential-free http(s) URL: it is shown to every operator, so it must never carry a token. Empty shows no link. |
| `ROBOTHOR_API_PORT` | int | `9099` | `robothor-bridge`, `robothor-app` | no | legacy | RAG orchestrator / API server port. |
| `ROBOTHOR_CAMERA_HEIGHT` | int | `480` | `robothor-bridge`, `robothor-app` | no | legacy | Capture height in pixels. |
| `ROBOTHOR_CAMERA_HLS_PORT` | int | `8890` | `robothor-bridge`, `robothor-app` | no | legacy | HLS port for browser camera playback. |
| `ROBOTHOR_CAMERA_RTSP_PORT` | int | `8554` | `robothor-bridge`, `robothor-app` | no | legacy | RTSP port the media server publishes the camera on. 0 disables the tunnel entry for it. |
| `ROBOTHOR_CAMERA_SOURCE` | str | `/dev/video0` | `robothor-bridge`, `robothor-app` | no | legacy | Capture device or stream URL. |
| `ROBOTHOR_CAMERA_WIDTH` | int | `640` | `robothor-bridge`, `robothor-app` | no | legacy | Capture width in pixels. |
| `ROBOTHOR_DESKTOP_DISPLAY` | str | `:99` | `robothor-bridge`, `robothor-app` | no | legacy | X display the headless desktop and browser tools attach to. |
| `ROBOTHOR_HELM_PORT` | int | `3004` | `robothor-bridge`, `robothor-app` | no | legacy | Helm control-centre dashboard port. |
| `ROBOTHOR_MONITORING_PORT` | int | `3010` | `robothor-bridge`, `robothor-app` | no | legacy | Monitoring dashboard port. |
| `ROBOTHOR_ORCHESTRATOR_PORT` | int | `9099` | `robothor-bridge`, `robothor-app` | no | legacy | Orchestrator service port. |
| `ROBOTHOR_SEARXNG_PORT` | int | `8888` | `robothor-bridge`, `robothor-app` | no | legacy | SearXNG metasearch port. |
| `ROBOTHOR_SEARXNG_URL` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Full SearXNG base URL for web search. Empty derives one from the port. |
| `ROBOTHOR_SIEM_SYSLOG_HOST` | str | _(empty)_ | `robothor-bridge`, `robothor-app` | no | legacy | Host audit events are sent to as RFC5424 syslog over UDP. Empty disables syslog forwarding. |
| `ROBOTHOR_SIEM_SYSLOG_PORT` | int | `514` | `robothor-bridge`, `robothor-app` | no | legacy | UDP port for syslog audit forwarding. |
| `ROBOTHOR_SIEM_WEBHOOK_URL` | str | _(unset)_ | `robothor-bridge`, `robothor-app` | yes | legacy | Audit events are POSTed here as JSON (Splunk HEC, Datadog, generic). Empty disables webhook forwarding. Held as a secret: an HEC or Datadog collector URL carries its ingest token. |
| `ROBOTHOR_TTS_PORT` | int | `8880` | `robothor-bridge`, `robothor-app` | no | legacy | Local text-to-speech service port. |
| `ROBOTHOR_TTS_VOICE` | str | `am_michael` | `robothor-bridge`, `robothor-app` | no | legacy | Voice the local TTS service speaks with. |
| `ROBOTHOR_TUNNEL_PROVIDER` | str | `none` | `robothor-bridge`, `robothor-app` | no | legacy | Ingress provider for port-bearing services ('cloudflare' or 'none'). |
| `ROBOTHOR_VISION_MODE` | str | `disarmed` | `robothor-bridge`, `robothor-app` | no | legacy | Whether the camera pipeline is armed. 'disarmed' is the default: the service runs but does not look. |
| `ROBOTHOR_VISION_PORT` | int | `8600` | `robothor-bridge`, `robothor-app` | no | legacy | Vision service port (object and face detection). |
| `ROBOTHOR_VISION_SNAPSHOT_RETENTION_DAYS` | int | `14` | `robothor-bridge`, `robothor-app` | no | legacy | How long vision snapshots are kept before deletion. |
| `ROBOTHOR_VOICE_PORT` | int | `8765` | `robothor-bridge`, `robothor-app` | no | legacy | Voice service port. |

## secrets

Secret material that belongs to no single service.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_FINGERPRINT_SALT_FILE` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | 1.127.0 | Path of THE credential-fingerprint salt file, instead of <workspace>/.fingerprint-salt, so fingerprints agree across the bridge and every engine cell. Never generated under an override: a missing file logs an error and fingerprints degrade to the unsalted form. Empty keeps the workspace salt, created on first use. Also read from `ROBOTHOR_FINGERPRINT_SALT_FILE`. |
| `GENUS_VAULT_KEY_FILE` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | 1.127.0 | Path of THE vault master key file (32 bytes), instead of <workspace>/.vault-key, so the bridge and every engine cell share one key (typically a read-only Secret mount). Under it nothing is ever generated: a missing or wrong-length file is an error naming this variable. Empty keeps the workspace key, generated on first boot. Also read from `ROBOTHOR_VAULT_KEY_FILE`. |
| `ROBOTHOR_ENV_FILE` | str | `/etc/robothor/robothor.env` | `robothor-engine`, `robothor-bridge` | no | legacy | The EnvironmentFile systemd loads secrets from. It is instance data, never in git; the path is what the platform declares. |
| `ROBOTHOR_INTENT_HMAC_SECRET` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | Key that signs memory intents so a stored intent cannot be forged. Signing raises rather than falling back when it is unset. |
| `ROBOTHOR_SECRETS_BACKEND` | str | _(empty)_ | `robothor-secrets`, `robothor-engine`, `robothor-bridge`, `robothor-app`, `robothor-orchestrator` | no | 1.69.0 | Where scripts/load-secrets.sh gets this instance's credentials: `sops` (decrypt /etc/robothor/secrets.enc.json with the age key), `file` (a plaintext file the operator manages, mode 0600 or 0400), or `env` (they are already in the unit environment, so an empty secrets.env is written). Empty means auto-detect: sops if an encrypted store exists, else file if one exists, else env. SOPS is therefore opt-in rather than a precondition for starting. |
| `ROBOTHOR_SECRETS_BACKEND_FILE` | str | `/etc/robothor/secrets.env` | `robothor-secrets`, `robothor-engine`, `robothor-bridge`, `robothor-app`, `robothor-orchestrator` | no | 1.69.0 | Plaintext KEY=VALUE file the `file` backend reads and copies to /run/robothor/secrets.env. Refused unless it is a regular file of mode 0600 or 0400 owned by root or by the service account. Distinct from ROBOTHOR_SECRETS_FILE, which names the tmpfs file every consumer READS -- one is the input, the other the output. |
| `ROBOTHOR_SECRETS_ROOT` | str | _(empty)_ | no | no | 1.69.0 | Filesystem prefix load-secrets.sh and decrypt-secrets.sh apply to /etc/robothor and /run/robothor. A test seam, the same idea as install-units.sh --root: it lets the suite exercise every backend for real without root. Empty -- the only value a unit ever supplies -- means the real paths. |

## substrate

Where and how the instance runs: host accounts, federation, backups.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `GENUS_ALLOW_DEPLOYMENT_LAG` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | legacy | Let the version-consistency check pass while the deployed version trails the released one. An escape hatch for a deliberate hold, not a way to stop noticing that a promotion was lost. |
| `GENUS_IMAGE_TAG` | str | _(empty)_ | no | no | unreleased | Released image tag infra/docker-compose.apps.yml runs, for every container in the compose substrate. It has no default in the compose file on purpose -- the release build publishes no `latest`, so an unset tag must refuse to start rather than pull something that does not exist. `genus init --substrate compose` writes `v<this CLI's version>` into genus.env and deliberately does NOT read this from the environment; `--image-tag` is the override. |
| `GENUS_OS_DEPLOYED_AT` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Timestamp the Helm chart stamps onto every pod, so a running container can say when it was deployed rather than when it booted. |
| `GENUS_OS_DEPLOYED_FROM_PR` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | PR number a staging deployment came from, stamped by the Helm chart. Empty on a production release, which comes from a tag. |
| `GENUS_OS_IMAGE_TAG` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Container image tag the Helm chart stamped onto the pod. Production pins an exact vX.Y.Z; staging pins pr-N-sha-<short>. |
| `GENUS_OWNER_EMAIL` | str | _(empty)_ | no | no | unreleased | Operator email the one-line installer passes to `genus init --owner-email`. Required with --yes, for the same reason. |
| `GENUS_OWNER_NAME` | str | _(empty)_ | no | no | unreleased | Operator name the one-line installer passes to `genus init --owner-name`. Required with --yes, because a non-interactive install has nowhere to ask. |
| `GENUS_PRODUCTION_URL` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Repository variable supplying the production base URL the release workflow smoke-tests. Empty falls back to the workflow's default. |
| `GENUS_SNAPSHOT_REPOSITORY` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Default repository `genus snapshot` reads and writes when --repository is not given. |
| `GENUS_URL` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Base URL the release workflow smoke-tests after a deploy, calling /api/live and /api/ready on it. |
| `GENUS_VERSION` | str | _(empty)_ | no | no | unreleased | Release the one-line installer (scripts/install.sh) installs when --version is not given. Empty asks the GitHub releases API, and falls back to the version the script was stamped with at release time. Read by the installer only; nothing in the running platform resolves its own version from the environment. |
| `GENUS_VERSION_BASELINE_REF` | str | _(empty)_ | no | no | unreleased | Git ref the version-consistency check compares the deployment tags against on a pull request (the base branch, fetched by the release workflow). Empty means a release run: the tags are compared against the version the repository claims instead. Read by scripts/check-version-consistency.js only. |
| `ROBOTHOR_BACKUP_GROUP` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Which backup group a templated base-backup unit instance handles. |
| `ROBOTHOR_BOOT_LOOP_LIMIT` | int | `3` | `robothor-engine`, `robothor-bridge` | no | legacy | Restarts within the boot-loop window before the guard stops restarting and pages instead. |
| `ROBOTHOR_BOOT_LOOP_WINDOW` | int | `900` | `robothor-engine`, `robothor-bridge` | no | legacy | Seconds the boot-loop counter spans. |
| `ROBOTHOR_DEV` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | legacy | Set inside the development container image. Marks a build that carries dev tooling and must not be what production runs. |
| `ROBOTHOR_GPU_CLOCK_CAP_MHZ` | int | `0` | `robothor-engine`, `robothor-bridge` | no | legacy | Upper GPU clock cap applied by the thermal guard. 0 leaves it alone. |
| `ROBOTHOR_GPU_CLOCK_MIN_MHZ` | int | `0` | `robothor-engine`, `robothor-bridge` | no | legacy | Lower GPU clock bound the guard will not throttle below. 0 leaves it alone. |
| `ROBOTHOR_INIT_PRESET` | str | `standard` | no | no | 1.69.0 | Agent catalogue preset `genus init` installs when --preset is not given. `genus agent catalog` lists the presets this build carries. |
| `ROBOTHOR_INIT_SUBSTRATE` | str | `local` | no | no | 1.69.0 | Substrate `genus init` sets up when --substrate is not given: `local` (this machine). `compose`, `systemd` and `helm` are designed but not yet selectable. |
| `ROBOTHOR_INSTANCE_ID` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Stable id of this instance in a federation. Both sides must agree or a link mints two different connection ids and carries no messages. |
| `ROBOTHOR_INSTANCE_NAME` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Human-readable name of this instance, shown to federated peers. |
| `ROBOTHOR_LIVENESS_FAILURE_THRESHOLD` | int | `3` | `robothor-engine`, `robothor-bridge` | no | legacy | Consecutive failed probes before the guard acts. |
| `ROBOTHOR_LIVENESS_TIMEOUT` | int | `10` | `robothor-engine`, `robothor-bridge` | no | legacy | Seconds one liveness probe may take. |
| `ROBOTHOR_LIVENESS_UNIT` | str | `robothor-engine.service` | `robothor-engine`, `robothor-bridge` | no | legacy | systemd unit the liveness guard restarts when the probe keeps failing. |
| `ROBOTHOR_LIVENESS_URL` | str | `http://127.0.0.1:18800/live` | `robothor-engine`, `robothor-bridge` | no | legacy | URL the liveness guard polls to decide the engine is alive. |
| `ROBOTHOR_NATS_CONFIG` | str | `/etc/nats/nats-server.conf` | `robothor-engine`, `robothor-bridge` | no | legacy | Path to the NATS server config federation provisioning edits. Note that subjects containing a dash must be quoted there or the account silently fails to load. |
| `ROBOTHOR_NATS_ENABLED` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | legacy | Connect to the NATS broker that carries federation traffic. |
| `ROBOTHOR_NATS_PASSWORD` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | NATS account password. |
| `ROBOTHOR_NATS_URL` | str | _(unset)_ | `robothor-engine`, `robothor-bridge` | yes | legacy | NATS broker URL. Empty leaves federation transport unconfigured. Held as a secret: the nats:// form accepts inline user:pass@ credentials, and instances do set it that way. |
| `ROBOTHOR_NATS_USER` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | NATS account user. |
| `ROBOTHOR_OFFSITE_KEEP` | int | `7` | `robothor-engine`, `robothor-bridge` | no | legacy | Offsite backup generations kept. This is the recovery window: set it deliberately rather than inheriting the default. |
| `ROBOTHOR_OFFSITE_REMOTE` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | rclone remote backups are synced to. Empty means no offsite copy. |
| `ROBOTHOR_OFFSITE_VERIFY_ONLY` | bool | `false` | `robothor-engine`, `robothor-bridge` | no | legacy | Only byte-compare the local dumps against the remote instead of uploading — what the verify and restore-drill units run. |
| `ROBOTHOR_PUBLIC_ENDPOINT` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Address federated peers reach this instance on. |
| `ROBOTHOR_SERVICE_GROUP` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | OS group for the service account. Empty means the same name as the service user. |
| `ROBOTHOR_SERVICE_HOME` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Home directory of the service account, as referenced by the units. |
| `ROBOTHOR_SERVICE_USER` | str | `robothor` | `robothor-engine`, `robothor-bridge` | no | legacy | OS account the systemd units run as. |
| `ROBOTHOR_SHED_POLL` | int | `2` | `robothor-engine`, `robothor-bridge` | no | legacy | Seconds between load-shedding temperature polls. |
| `ROBOTHOR_SHED_RECOVER_C` | int | `78` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) shed work is restored below. |
| `ROBOTHOR_SHED_STAGE1_C` | int | `82` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) that begins stage-1 load shedding. |
| `ROBOTHOR_SHED_STAGE1_SUSTAIN` | int | `6` | `robothor-engine`, `robothor-bridge` | no | legacy | Consecutive polls above the stage-1 threshold before shedding starts. |
| `ROBOTHOR_SHED_STAGE2_C` | int | `86` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) that begins stage-2 load shedding. |
| `ROBOTHOR_SLO_HEARTBEAT_AGENT` | str | `main` | `robothor-engine`, `robothor-bridge` | no | legacy | Agent whose heartbeat freshness the SLO watcher treats as the instance's pulse. |
| `ROBOTHOR_SLO_JOURNALCTL_CMD` | str | `journalctl` | `robothor-engine`, `robothor-bridge` | no | legacy | Command the SLO watcher reads the journal with — overridable so the checks can be exercised off a real systemd host. |
| `ROBOTHOR_SLO_KEY_POOL_CMD` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | Command that reports credential-pool health. Empty skips the check, which is how a capped key stayed invisible for a day. |
| `ROBOTHOR_SLO_OS_USER` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | OS account the SLO watcher runs its database checks as, so PGUSER resolves to a real role. |
| `ROBOTHOR_SOAK_ARGS` | str | _(empty)_ | `robothor-engine`, `robothor-bridge` | no | legacy | JSON blob of arguments the federation soak passes to its child processes. Set by the harness, not by an operator. |
| `ROBOTHOR_THERMAL_CRIT_C` | int | `94` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) treated as critical, where work is shed immediately. |
| `ROBOTHOR_THERMAL_NORMAL_PCT` | int | `65` | `robothor-engine`, `robothor-bridge` | no | legacy | CPU frequency cap (percent) the guard holds during normal operation. |
| `ROBOTHOR_THERMAL_RESTORE_C` | int | `75` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) normal operation resumes below. |
| `ROBOTHOR_THERMAL_THROTTLE_C` | int | `85` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) the guard starts throttling at. |
| `ROBOTHOR_THERMAL_WARN_C` | int | `90` | `robothor-engine`, `robothor-bridge` | no | legacy | Temperature (C) the thermal guard warns at. |
| `ROBOTHOR_USER` | str | `robothor` | `robothor-engine`, `robothor-bridge` | no | legacy | Account infra/setup.sh chowns the workspace and log directory to during provisioning. The same account the units later run as. |

## ops

Backups, restores, SLO probes, alert delivery and the volume guard — read by shell, not by Python, which is why they were the last thing anyone declared.

| Variable | Type | Default | Restart | Secret | Since | Description |
| --- | --- | --- | --- | --- | --- | --- |
| `ROBOTHOR_ALERT_FALLBACK_STATE_DIR` | str | _(empty)_ | next run | no | legacy | Cooldown directory used when the primary one is not writable -- a read-only /run must not silently disable deduplication. |
| `ROBOTHOR_ALERT_JOURNAL_CMD` | str | `journalctl` | next run | no | legacy | Command the alert sender reads a failing unit's recent log from, to put context in the page. |
| `ROBOTHOR_ALERT_JOURNAL_TAIL_BYTES` | int | `500` | next run | no | legacy | Bytes of journal tail included in an alert body. |
| `ROBOTHOR_ALERT_MAX_ATTEMPTS` | int | `10` | next run | no | legacy | Delivery attempts the alert sender makes before giving up. |
| `ROBOTHOR_ALERT_RETRY_DELAY` | int | `30` | next run | no | legacy | Seconds between alert delivery attempts. |
| `ROBOTHOR_ALERT_STATE_DIR` | str | `/run/robothor/alert-cooldown` | next run | no | legacy | Directory the alert sender keeps per-unit cooldown markers in, so a flapping unit pages once rather than once per failure. |
| `ROBOTHOR_ALERT_SUPPRESS` | str | _(empty)_ | next run | no | legacy | Any non-empty value makes the alert sender drop the alert and say so on stderr. For a planned maintenance window only -- an instance left with this set pages for nothing. |
| `ROBOTHOR_BACKUP_LOG` | str | _(empty)_ | next run | no | legacy | Log file the SSD backup writes to. Empty picks a default under the log directory. |
| `ROBOTHOR_BACKUP_MOUNT` | str | `/mnt/robothor-backup` | next run | no | legacy | Mount point of the backup volume. Every backup job refuses to run when this is not a real, separate mount. |
| `ROBOTHOR_BASEBACKUP_DIR` | str | `/mnt/robothor-backup/robothor/basebackup` | next run | no | legacy | Directory pg_basebackup writes to and the WAL offsite job reads. |
| `ROBOTHOR_BASEBACKUP_KEEP` | int | `3` | next run | no | legacy | Base backup generations kept on the local volume. |
| `ROBOTHOR_BOOT_HISTORY` | str | `/var/lib/robothor/boot-history` | next run | no | legacy | File the boot guard records recent boots in to detect a boot loop. |
| `ROBOTHOR_CRON_ALERT_MAX_ATTEMPTS` | int | `2` | next run | no | legacy | Delivery attempts for an alert raised by the cron wrapper. Lower than the default: a cron job must not sit retrying a page. |
| `ROBOTHOR_CRON_ALERT_RETRY_DELAY` | int | `15` | next run | no | legacy | Seconds between cron-wrapper alert delivery attempts. |
| `ROBOTHOR_CRYPTTAB` | str | `/etc/crypttab` | next run | no | legacy | crypttab the volume guard resolves the backup container's UUID from. |
| `ROBOTHOR_EXTRA_PATH` | str | _(empty)_ | next run | no | legacy | Directory prepended to PATH before the guardrail scripts pin their own. A test seam: the suites point it at stub binaries. |
| `ROBOTHOR_FIXED_PATH` | str | _(empty)_ | next run | no | legacy | PATH the cron wrapper captured at start and restores for the job it runs, so a cron entry does not inherit cron's near-empty PATH. |
| `ROBOTHOR_INHIBIT_FLAG` | str | `/run/robothor/INHIBIT_INFERENCE` | next run | no | legacy | Marker whose presence stops the box taking on inference work -- what the boot guard and the thermal shedder drop to halt the fleet. |
| `ROBOTHOR_INSTANCE_ENV` | str | `/etc/robothor/robothor.env` | next run | no | legacy | EnvironmentFile the cron wrapper sources so a cron job sees the same configuration the systemd units do. |
| `ROBOTHOR_LIVENESS_ALERT_CMD` | str | _(empty)_ | next run | no | legacy | Pager the liveness probe invokes. Empty means send_failure_alert.sh. |
| `ROBOTHOR_LIVENESS_PROBE_CMD` | str | _(empty)_ | next run | no | legacy | Command that decides whether the engine is alive. Empty uses the built-in curl probe. |
| `ROBOTHOR_LIVENESS_STUCK_AGE_SECONDS` | int | `1800` | next run | no | legacy | How long a .stuck marker may stand before the probe treats it as a failure in its own right, so a wedged restart cannot look healthy. |
| `ROBOTHOR_OFFSITE_DROPIN_DIR` | str | _(empty)_ | next run | no | legacy | systemd drop-in directory the offsite job preserves alongside the dumps, so a restore brings back the unit configuration too. |
| `ROBOTHOR_OFFSITE_LOG` | str | _(empty)_ | next run | no | legacy | Log file the offsite sync writes to. Empty picks a default under the log directory. |
| `ROBOTHOR_OFFSITE_SOURCE` | str | `/mnt/robothor-backup/robothor/db` | next run | no | legacy | Local dump directory the offsite sync uploads from. |
| `ROBOTHOR_OFFSITE_VOLUMES` | str | `/mnt/robothor-backup/robothor/docker-volumes` | next run | no | legacy | Local docker-volume dump directory the offsite sync uploads. |
| `ROBOTHOR_PYTHON` | str | _(empty)_ | next run | no | legacy | Interpreter the restore drill runs its built-in notifier with. Empty means the repository's own venv. |
| `ROBOTHOR_RESTART_LEGACY_REQUEST` | str | `/run/robothor/restart-request` | next run | no | legacy | Single-file restart request the handler still honours, from before requests became one file per unit. |
| `ROBOTHOR_RESTART_LOCK` | str | `/run/lock/robothor-restart.lock` | next run | no | legacy | Lock the restart handler and `install-units.sh --restart` both take, so neither can supersede the other's restart transaction. |
| `ROBOTHOR_RESTART_REQUEST_DIR` | str | `/run/robothor/restart-requests` | next run | no | legacy | Directory the restart handler watches for per-unit restart requests. |
| `ROBOTHOR_RESTORE_DRILL_CREATEDB` | str | `createdb` | next run | no | legacy | createdb the drill makes the scratch database with. |
| `ROBOTHOR_RESTORE_DRILL_DB` | str | `robothor_restore_drill` | next run | no | legacy | Scratch database the restore drill restores into. Never the live one: the drill drops it afterwards. |
| `ROBOTHOR_RESTORE_DRILL_DROPDB` | str | `dropdb` | next run | no | legacy | dropdb the drill cleans the scratch database up with. |
| `ROBOTHOR_RESTORE_DRILL_DROP_TIMEOUT` | int | `300` | next run | no | legacy | Seconds a dropdb of the scratch database may block before the drill gives up, so a stuck connection cannot hang the drill forever. |
| `ROBOTHOR_RESTORE_DRILL_LOCAL_DIR` | str | `/mnt/robothor-backup/robothor/db` | next run | no | legacy | Local dump directory the drill restores from when no offsite remote is configured. |
| `ROBOTHOR_RESTORE_DRILL_NOTIFY_CMD` | str | _(empty)_ | next run | no | legacy | Command that reports the drill's result. Empty uses the built-in notifier. |
| `ROBOTHOR_RESTORE_DRILL_PSQL` | str | `psql` | next run | no | legacy | psql the drill restores with. |
| `ROBOTHOR_RESTORE_DRILL_RCLONE_CMD` | str | `rclone` | next run | no | legacy | rclone the drill fetches an offsite dump with. |
| `ROBOTHOR_RESTORE_DRILL_WORK_DIR` | str | _(empty)_ | next run | no | legacy | Directory an offsite dump is fetched into for the drill. Empty uses a temporary directory. |
| `ROBOTHOR_SECRETS_FILE` | str | `/run/robothor/secrets.env` | next run | no | legacy | Decrypted secrets file the cron wrapper and the alert sender source. It lives on tmpfs; a process that starts before it exists comes up with no credentials at all and fails closed. |
| `ROBOTHOR_SLO_ALERT_CMD` | str | _(empty)_ | next run | no | legacy | Pager the SLO probe invokes. Empty means send_failure_alert.sh. |
| `ROBOTHOR_SLO_BACKUP_COOLDOWN_SECONDS` | int | `43200` | next run | no | legacy | Quiet period between repeat pages about the backup SLO. The probe runs hourly, so without a cooldown one breach pages 24 times a day. |
| `ROBOTHOR_SLO_BASEBACKUP_DIR` | str | _(empty)_ | next run | no | legacy | Base backup directory the SLO probe checks. Empty falls back to ROBOTHOR_BASEBACKUP_DIR. |
| `ROBOTHOR_SLO_BASEBACKUP_MAX_HOURS` | int | `192` | next run | no | legacy | Age budget for the newest base backup (192h = 8 days). |
| `ROBOTHOR_SLO_DB` | str | _(empty)_ | next run | no | legacy | Database the DB-backed SLOs query. Empty falls back to PGDATABASE, then ROBOTHOR_DB_NAME. |
| `ROBOTHOR_SLO_DB_CHECKS` | bool | `true` | next run | no | legacy | Run the DB-backed SLOs (heartbeat delivery and LLM availability). Off leaves both UNMEASURED and is for tests only -- the probe says so loudly on every run. |
| `ROBOTHOR_SLO_GETENT_CMD` | str | `getent` | next run | no | legacy | Command the probe proves the database account exists with, so a missing account is reported rather than read as a passing check. |
| `ROBOTHOR_SLO_GUARDRAIL_COOLDOWN_SECONDS` | int | `43200` | next run | no | legacy | Quiet period between repeat pages about the guardrail-watch SLO. |
| `ROBOTHOR_SLO_GUARDRAIL_WATCH_MAX_HOURS` | int | `26` | next run | no | legacy | How stale the guardrail watcher's last run may be before breaching. |
| `ROBOTHOR_SLO_HEARTBEAT_COOLDOWN_SECONDS` | int | `43200` | next run | no | legacy | Quiet period between repeat pages about the heartbeat SLO. |
| `ROBOTHOR_SLO_ID_CMD` | str | `id` | next run | no | legacy | Command the probe checks its own identity with, deciding whether it needs the runuser hop at all. |
| `ROBOTHOR_SLO_LIVENESS_COOLDOWN_SECONDS` | int | `43200` | next run | no | legacy | Quiet period between repeat pages about the liveness SLO. |
| `ROBOTHOR_SLO_LIVENESS_MAX_HOURS` | int | `1` | next run | no | legacy | How stale the liveness probe's last run may be before it counts as not running at all. |
| `ROBOTHOR_SLO_LLM_COOLDOWN_SECONDS` | int | `21600` | next run | no | legacy | Quiet period between repeat pages about LLM availability. |
| `ROBOTHOR_SLO_LOCAL_DUMP_DIR` | str | `/mnt/robothor-backup/robothor/db` | next run | no | legacy | Nightly dump directory the SLO probe checks the freshness of. |
| `ROBOTHOR_SLO_LOCAL_DUMP_MAX_HOURS` | int | `26` | next run | no | legacy | Age budget for the nightly local dump before the SLO breaches. |
| `ROBOTHOR_SLO_OFFSITE_MAX_HOURS` | int | `26` | next run | no | legacy | Age budget for the offsite copy before the SLO breaches. |
| `ROBOTHOR_SLO_PROBE_TIMEOUT` | int | `20` | next run | no | legacy | Seconds one disk step of the probe may take. A dropped mount hangs rather than erroring, so every step is bounded. |
| `ROBOTHOR_SLO_PSQL_CMD` | str | _(empty)_ | next run | no | legacy | psql the DB-backed SLOs run through. Empty uses the database hop. |
| `ROBOTHOR_SLO_RCLONE_CMD` | str | `rclone` | next run | no | legacy | rclone the probe lists the offsite copy with. |
| `ROBOTHOR_SLO_RUNUSER_CMD` | str | `runuser` | next run | no | legacy | Command the probe hops to the database account with. |
| `ROBOTHOR_SLO_SYSTEMCTL_CMD` | str | `systemctl` | next run | no | legacy | systemctl the probe reads unit timestamps from. |
| `ROBOTHOR_SLO_UPTIME_FILE` | str | `/proc/uptime` | next run | no | legacy | Where the probe reads host uptime from, so it does not breach an SLO for a window the box spent powered off. |
| `ROBOTHOR_SLO_VOLUME_CHECK_CMD` | str | _(empty)_ | next run | no | legacy | Volume probe the SLO check runs; the dump directory is appended to it. Empty means backup-volume-check.sh --ro. |
| `ROBOTHOR_SYSTEMCTL` | str | _(empty)_ | next run | no | legacy | systemctl the instance doctor interrogates for unit enabled/active state. Empty means the doctor skips the systemd checks. |
| `ROBOTHOR_TELEGRAM_API_BASE` | str | `https://api.telegram.org` | next run | no | legacy | Telegram API base the shell alert sender posts to. Overridable so the delivery path can be tested without sending a real message. |
| `ROBOTHOR_THERMAL_THROTTLE_PCT` | int | `50` | next run | no | legacy | CPU frequency cap (percent) the thermal guard applies once the throttle threshold is crossed. |
| `ROBOTHOR_VOLUME_CHECK` | str | _(empty)_ | next run | no | legacy | Volume probe the backup jobs run before writing. Empty means the backup-volume-check.sh next to them. |
| `ROBOTHOR_VOLUME_GUARD_ALERT_CMD` | str | _(empty)_ | next run | no | legacy | Pager the guard invokes. Empty means send_failure_alert.sh. |
| `ROBOTHOR_VOLUME_GUARD_CHECK_CMD` | str | _(empty)_ | next run | no | legacy | Volume probe the guard runs. Empty means backup-volume-check.sh. |
| `ROBOTHOR_VOLUME_GUARD_DEV_DIR` | str | `/dev/disk/by-uuid` | next run | no | legacy | by-uuid directory the guard resolves the backing device through, so a drive that came back on a different USB path is still found. |
| `ROBOTHOR_VOLUME_GUARD_HEAL` | bool | `true` | next run | no | legacy | Let the guard reopen and remount a dropped backup volume. Off, it pages and leaves the volume down. |
| `ROBOTHOR_VOLUME_GUARD_MAPPER` | str | `robothor-backup` | next run | no | legacy | crypttab name of the encrypted backup container the guard reopens. |
| `ROBOTHOR_VOLUME_GUARD_MAPPER_DIR` | str | `/dev/mapper` | next run | no | legacy | Device-mapper directory the guard looks for the container in. |
| `ROBOTHOR_VOLUME_GUARD_REPAGE_SECONDS` | int | `86400` | next run | no | legacy | Quiet period before the guard pages again about a volume that is still down. |
| `ROBOTHOR_VOLUME_GUARD_STATE_DIR` | str | `/run/robothor/volume-guard` | next run | no | legacy | Directory the volume guard records what it has already paged about. |
| `ROBOTHOR_VOLUME_PROBE_TIMEOUT` | int | `20` | next run | no | legacy | Seconds one volume-probe step may take. A wedged mount answers nothing rather than answering 'no', so every step is bounded. |
| `ROBOTHOR_VOLUME_REQUIRE_SEPARATE_MOUNT` | bool | `true` | next run | no | legacy | Require the backup path to be its own mount. Off, a dropped drive means backups quietly land on the root filesystem instead. |
| `ROBOTHOR_WAL_KEEP_DAYS` | int | `8` | next run | no | legacy | Days of archived WAL kept before pruning. Must outlast the oldest base backup or that backup cannot be replayed forward. |
| `ROBOTHOR_WAL_MIN_FREE_MB` | int | `5120` | next run | no | legacy | Free megabytes the WAL archiver requires before accepting a segment. Below it the archive command fails, which is what stops PostgreSQL filling the disk. |

## Deprecated names

These older names are still read, but each emits one `DeprecationWarning` per
process naming its replacement. They stop being read after two minor releases.

| Deprecated name | Use instead |
| --- | --- |
| `CODEX_HOME` | `ROBOTHOR_CODEX_HOME` |
| `OLLAMA_URL` | `ROBOTHOR_OLLAMA_URL` |
| `ROBOTHOR_ENVIRONMENT` | `GENUS_ENVIRONMENT` |
| `ROBOTHOR_EVENT_CONSUMER_GROUP` | `GENUS_EVENT_CONSUMER_GROUP` |
| `ROBOTHOR_FINGERPRINT_SALT_FILE` | `GENUS_FINGERPRINT_SALT_FILE` |
| `ROBOTHOR_OWNER_EMAIL` | `~/.robothor/owner.yaml` |
| `ROBOTHOR_OWNER_NAME` | `~/.robothor/owner.yaml` |
| `ROBOTHOR_TENANT_ENGINE_URLS` | `GENUS_TENANT_ENGINE_URLS` |
| `ROBOTHOR_TENANT_ENGINE_URL_TEMPLATE` | `GENUS_TENANT_ENGINE_URL_TEMPLATE` |
| `ROBOTHOR_TENANT_SWITCH_ALLOW_INERT_RLS` | `GENUS_TENANT_SWITCH_ALLOW_INERT_RLS` |
| `ROBOTHOR_TENANT_SWITCH_MODE` | `GENUS_TENANT_SWITCH_MODE` |
| `ROBOTHOR_VAULT_KEY_FILE` | `GENUS_VAULT_KEY_FILE` |
| `TELEGRAM_BOT_TOKEN` | `ROBOTHOR_TELEGRAM_BOT_TOKEN` |
| `TELEGRAM_CHAT_ID` | `ROBOTHOR_TELEGRAM_CHAT_ID` |
