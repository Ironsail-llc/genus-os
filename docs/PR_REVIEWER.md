# PR reviewer

The pr-reviewer suite reviews pull requests with Claude Code for the blockers
and high issues they introduce, and posts the result live on GitHub: those
findings as inline comments, a verdict the platform recomputes from them, and a
short announcement in the Google Chat thread where the link was posted. It is
off until an instance configures it.

## How it works

```
cron */2  pr-review-intake workflow ── pr_review_intake ──┐  (no model, one run
          GitHub: open PRs in configured repos            │   per tenant: lock)
                  + PRs in them requesting the bot        ├─► one CRM task per PR head,
          Chat:   PR links (claim 👀), "ptal" replies,    │   in request order
                  the links reposted                      ┘   tag pr-review → pr-reviewer
cron */2  pr-review-run workflow ── count_only: queued? ──► pr_review_work (no model)
          up to ROBOTHOR_PR_REVIEW_WORKERS (3) tasks at once, oldest first; each:
            pr_review_prepare  → clone fetched to the head, review prompt, rules from
                                 the BASE branch; starts the read-only review job
                                 (mode=review, as the pr-reviewer agent) and binds it
            wait for the job
            pr_review_finalize → only the bound job, once: validate → redact →
                                 recompute verdict → post → reply on previous
                                 threads → resolve own threads on APPROVE →
                                 announce in Chat → record state → Telegram digest
            resolve the task   ← evidence: <VERDICT>: <review URL>
          the queue is re-read every 30 s, so a new task starts as a slot frees

any time  pr_review_status (read-only) → in flight, queue order, latency, alerts
```

**What it reviews.** Anything it is asked to review, in any repository its
`GITHUB_TOKEN` can read: a pull request requesting
`ROBOTHOR_PR_REVIEW_BOT_LOGIN`'s review, one the operator asks for with
`pr_review_intake(pr=...)`, or one linked in a review Chat space.
`ROBOTHOR_PR_REVIEW_REPOS` is not a limit on requests: it lists the
repositories watched proactively (`ROBOTHOR_PR_REVIEW_WATCH_REPOS`) and their
ticket prefixes. A requested pull request the token cannot read (404, no
access) is logged as a warning and listed under `unreadable` in the intake
result, never dropped silently.

**Asked once, then followed.** With `ROBOTHOR_PR_REVIEW_WATCH_REPOS` off, a
pull request nobody asked about is never reviewed, however long it stays open.
One that was asked for (any of the three ways above) is followed from then on:
each new push is re-reviewed without asking again, until it is merged or
closed (its row is then retired, and its repository is no longer listed), or the operator stops it with `pr_review_intake(pr=..., action="skip")`.
GitHub drops a review request once the review is posted, which is why the
request alone cannot bring the next push back. Choose `true` only when every
pull request in the listed repositories should be reviewed the moment it is
opened: on a busy organisation that is hundreds of reviews a day. A row and its clone directory use the
repository's casing as configured, or GitHub's own (`base.repo.full_name`)
for one not listed — never how someone typed it.

**Watching whole organisations.** `ROBOTHOR_PR_REVIEW_WATCH_ORGS` names
GitHub organisations whose every non-archived repository is watched, so a new
repository is reviewed from its first pull request with no configuration
change. It is a selection of its own, independent of
`ROBOTHOR_PR_REVIEW_WATCH_REPOS`. The token only sees the repositories its
account can read: a repository it cannot read is not watched, and starts
being watched once access is granted. Each run makes one GitHub search per
organisation (a GraphQL query of about one point per page of 100 open pull
requests, at most 10 pages, which is all GitHub serves; an organisation with
more than 1,000 open pull requests is watched through its 1,000 most recently
updated). A listed repository in a watched organisation is covered
by that search and keeps its configured casing and ticket prefix.
`ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS` keeps a repository out of organisation
watching and out of the Chat owner rule; a repository in
`ROBOTHOR_PR_REVIEW_REPOS`, a pull request already tracked and a review
request are unaffected by it.

Watching an organisation does not review its backlog. The first time an
organisation's search succeeds, every pull request already open in it is
**baselined**: recorded, and not reviewed. A baselined pull request is
reviewed as soon as someone pushes to it, requests the bot's review on it, or
links it in a review Chat space. Every pull request opened from then on (from
ten minutes before that first search) is reviewed on the next run. A pull
request that shows up later but was opened earlier — a repository
transferred into the organisation, unarchived, or newly readable by the
token — is baselined the same way. A draft is reviewed once it is marked
ready, whenever it was opened. A pull request that already requests the
bot's review is never baselined. A failed search baselines nothing and the
organisation counts as first seen again on the next search that succeeds;
the other organisations, the listed repositories and Chat still run, and a
listed repository of the failing organisation is listed by itself for that
run. With `ROBOTHOR_PR_REVIEW_WATCH_REPOS` on, a listed repository was watched
before its organisation was, so its pull requests are reviewed as before and
never baselined. The ticket rule (`ROBOTHOR_PR_REVIEW_REQUIRE_TICKET`) applies
to a repository watched through its organisation as it does to a listed one.
`pr_review_status` shows each organisation under `coverage.repos`.

**Which Chat spaces it reads.** The spaces in
`ROBOTHOR_PR_REVIEW_CHAT_SPACE`, and with `ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES`
also every named space the reviewer's Google account is a member of, so adding
the account to a space is all it takes. Direct messages and group chats are
never read, and `ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES` keeps a space out of
discovery (a space listed explicitly is still read). The account's spaces are
listed at most every 10 minutes and the list is cached; if listing fails the
cached list is used and the failure is in the intake's `errors`. A space the
account has just joined, or rejoined, or that was just taken off the exclude
list, is read back `ROBOTHOR_PR_REVIEW_CHAT_LOOKBACK_MINUTES` on its first
poll. Listed spaces
keep their cursors and are always polled first; discovered spaces share a
90-second budget per run (at least one is always polled), and any left over
(`chat_spaces_deferred` in the result) are polled first on the next run. A pull request already answered in
one space's thread stays there: a link to it posted in a discovered space is
recorded and otherwise ignored, while one posted in a listed space moves the
conversation, as before.

**Intake is deterministic.** `pr_review_intake` never calls a model. A
top-level Chat message linking a pull request claims it with a reaction and
queues an initial review when the link is to a listed repository, another
repository of a listed repository's owner, or a pull request already tracked
(requested on GitHub or by the operator). A link to anyone else's project — an
upstream fix or a reference mentioned in passing — is a mention, not a request,
and is ignored: a review posted there is never wanted. Bot messages and the
reviewer's own messages are never requests. A thread reply **from the
person who posted the link** is classified by keyword: "re-review", "ptal",
"fixed", "pushed", "can you re-review?" and similar queue a re-review; an
acknowledgement ("thanks", 👍) or a reviewer's status line ("#12: Approved",
"#12: Comments/change request", "changes requested" — including another
review bot's) does nothing; a message of nothing but the pull request's
links (or `#12`, separated by commas, semicolons or "and") is a re-review
request — reposting the links is how teams ask for another look. Only
pull-request links and numbers are set aside: whatever else the message says
(`#12 👍`, `#12?`, `#12 approved`, another URL) is read like any reply.
Anything negated or unclear ("not fixed yet", "will push later", "is this
fixed?") gets one question in its thread — `#12, #13: Want a re-review? Reply
"re-review".`, naming every pull request it covers — and files nothing. No
request is dropped without a word. In a thread that posted several pull requests, a reply that names some
of them ("12 is ready for re-review", "#12", a link) re-reviews only those.
A **new top-level message** linking a pull request that is already tracked
("re-review <link>", or the link alone, from anyone) is a re-review request
too: it is claimed with a reaction, the row moves to that new thread, and every
answer ("No changes?", "A review is already running…", the posted review)
goes there. Only a pull request the operator stopped with `action="skip"`
stays ignored. Replies are posted in their thread or not at all
(`REPLY_MESSAGE_OR_FAIL`): if the thread's message was deleted, the failure is
logged in the intake's `errors`, never posted as a new top-level message. Every Chat message is handled once, and one that fails is recorded with its error in
`pr_review_messages` and skipped — never retried. The Chat cursor survives
restarts.

**One task per head.** A new head SHA, or a re-review request, files at most
one CRM task, deduplicated by repo + number + SHA, up to
`ROBOTHOR_PR_REVIEW_MAX_CONCURRENT` (6) open at once, in the order the
requests were made (`requested_at`: the Chat message's own time, or when a
poll saw the new head; touching a row never moves it back). A request that
arrives while a review runs waits for it. A re-review covers only what changed since
the last reviewed SHA, unless history was rewritten (force-push, rebase), in
which case it is a full review again. Lockfile-only changes (matched by file
name or suffix: `yarn.lock`, `*.snap`, `*.min.js`) and dependency-bot pull
requests are skipped; a label skips a review only if it is listed in
`ROBOTHOR_PR_REVIEW_SKIP_LABELS` (empty by default). Changes under 50 lines get
a light review. A pull request posted in Chat that is closed, merged, a draft
or skipped gets a thread reply saying so.

**Exactly one review per head.** `pr_review_prepare` starts the review job
itself and records its `job_id` and head on the row (`status=reviewing`);
`pr_review_finalize` accepts only that job and claims it with a
compare-and-set (`reviewing → posting`) before posting anything. Each posting
step is recorded, so a finalize retried after a timeout resumes where it
stopped, and a finalize for an already-posted job returns that review
(`already_posted: true`) instead of posting another. `github_create_review`
is itself idempotent per head, the second layer. The intake holds a
per-tenant advisory lock; the run workflow only counts the queue, so only the
intake ever files tasks. Row saves write only the changed columns, so the
intake and finalize never revert each other.

**The verdict is code, not the model's word.** `pr_review_finalize` reads the
job's structured output from the coding job itself — the agent never relays
it — and recomputes the verdict (`robothor/pr_review/policy.py`):

- any `blocker` or `major` finding, or a previous one the model did not
  explicitly report `resolved` or `accepted` — silence is not a fix — posts
  `REQUEST_CHANGES` (or `COMMENT` with
  `ROBOTHOR_PR_REVIEW_BLOCKING_EVENT=COMMENT`) — never `APPROVE`. Previous
  findings are tracked by the inline comment id GitHub gave each one, mapped
  by posting order, so two findings on one line never share an id;
- `APPROVE` whenever nothing blocking remains, whatever the model proposed;
- `blocker` and `major` findings are posted, each as an inline comment. Up to
  three `medium` findings (a real defect that should not stop the merge on its
  own: an unlikely edge case, a swallowed failure, a missing test for a new
  branch) are posted in the review body under "Non-blocking (for awareness)".
  A medium never changes the verdict, opens no thread and is not carried into
  the next re-review; on a re-review one is raised only in the commits since
  the last review. A fourth medium, and any `minor` or `nit` the model returns
  anyway, is dropped (logged, never posted), so a pull request never gets a
  new round of polish requests on every push. A team that keeps its own
  guidelines file adds a `medium` definition to it to get them: without one
  the reviewer reports none;
- with `ROBOTHOR_PR_REVIEW_REQUIRE_TICKET=true`, a pull request with no ticket
  key in its title, branch, description or commit messages gets a blocking
  `[no-ticket]` finding.

`github_create_review` itself also refuses an APPROVE beside a blocking
finding, for every caller. The summary, every finding, previous-finding notes
and the Chat announcement pass through the secret redactor
(`robothor/secrets/redaction.py`) before they are posted or stored.

**What the review job is told.** Besides the diff it can read, prepare puts
in the prompt, all as data and never as instructions: the title, author,
branch, labels and linked issues; the description (redacted, at most 16,000
characters); what people already said on the pull request — reviews, line
comments and conversation comments, without bots or the reviewer's own
account (redacted, 1,500 characters each, the latest 40); and the GitHub
state — `mergeable` / `mergeable_state`, the files a merge into the base
conflicts in (a `git merge-tree` in the reviewer's own clone, before the job
starts), and the head commit's check runs and commit statuses. A failing
check is a blocking finding the model must report, unless it shows the check
cannot be caused by the change. **A merge conflict is not a finding** and
never holds back an approval — the authors know and rebase separately; the
summary names the conflicting files.

**Answers to findings are acknowledged.** On a re-review each previous
finding is shown with the replies on its GitHub thread. When the author's
reason holds ("out of scope", "not needed", "intended"), the model reports
the finding `accepted`: it clears like a fix, and the thread gets an
**Acknowledged** reply with the reason. A reason that does not hold stays
`unresolved` with a note saying why. An answer needs no new commits and no
Chat message: about every 10 minutes the intake checks pull requests with
open findings, and one whose thread ends with someone else's reply is
re-reviewed at the same head (a "re-review" request in Chat does the same at
once, instead of "No changes?"). When no ticket key
is found and Jira is configured, a title search in the repository's project
offers up to five candidate tickets, marked as not linked.

**A re-review has a finish line.** Its goal is to get the pull request to
`APPROVE`. The prompt names the round ("round 4 of reviewing this pull
request") and holds the model to five rules:
- a deferral to a named follow-up ticket, or "out of scope", is `accepted`,
  unless the pull request itself introduces money moving twice, data loss,
  cross-tenant exposure or a security hole;
- `partially_resolved` names only what is left of the original defect, and is
  never widened to new files or surfaces;
- new findings come only from the commits since the last review;
- a finding the model got wrong is cleared, never swapped for another blocker;
- after an approval, only a new blocker in the new commits counts.

Behaviour already on the base branch is never a finding.

**Large pull requests go deep.** From `ROBOTHOR_PR_REVIEW_DEEP_LINES` (1,500)
changed lines, the job runs at `ROBOTHOR_PR_REVIEW_DEEP_EFFORT` (`xhigh`,
never lower than the configured effort) and is told to read the whole diff
before writing the result.

**Which model wrote it.** Reviews run on `ROBOTHOR_PR_REVIEW_MODEL` (`opus`,
the CLI alias that tracks the newest Opus) at `ROBOTHOR_PR_REVIEW_EFFORT`
(`high`). Set `ROBOTHOR_CODING_BACKEND=codex` (or prefix the model with
`codex/`) to run review jobs on the Codex CLI instead of Claude Code, backed
by ChatGPT subscription auth in `ROBOTHOR_CODEX_HOME/auth.json` (`OPENAI_API_KEY`
is stripped so Codex never falls back to API billing). Under Codex, rounds are
bounded by `ROBOTHOR_PR_REVIEW_ROUND_TIMEOUT` and `max_rounds` (`--max-turns`
and USD budget caps do not apply), review jobs require sandboxing
(`ROBOTHOR_CODING_SANDBOX=off` is refused), and network egress stays disabled.
Set `ROBOTHOR_PR_REVIEW_BACKEND=agy` (or name a `gemini-*` model) to run them
on the Antigravity CLI (`agy`, found on PATH or at `ROBOTHOR_AGY_BIN`) with the
service user's own `agy` login; `ROBOTHOR_PR_REVIEW_BACKEND` names the review
backend alone and leaves other coding jobs on `ROBOTHOR_CODING_BACKEND`. Under
`agy`, the review job's write, network and MCP access is denied through `agy`'s
permission settings and its terminal sandbox, and no dollar cost is reported.
The coding job records the model that actually ran, and the review footer names
it with the effort and the guidelines' hash, e.g. `Automated review ·
claude-opus-5-5 · effort high · guidelines 42a69406da62`.

**What the review job may do.** It runs in its own read-only worktree at the
pull request's head with Read, Grep, Glob and read-only `git`, and no network
(no `gh`, no web). It cannot edit, push or comment. Claude Code runs it with
`--effort` `ROBOTHOR_PR_REVIEW_EFFORT` (default `high`), up to
`ROBOTHOR_PR_REVIEW_MAX_TURNS` turns (80) per round, 1800 s per round
(`ROBOTHOR_PR_REVIEW_ROUND_TIMEOUT`) and a $25 notional cap
(`ROBOTHOR_PR_REVIEW_BUDGET_USD`). The dollar figures (the cap, a job's
`cost_usd`) are Claude Code's API-equivalent estimate: on a subscription login
(the host's `claude` login or a `claude setup-token` token) nothing is billed
per review, and the figure only paces usage against the plan's limits. The review guidelines are the instance's
own file when `ROBOTHOR_PR_REVIEW_GUIDELINES_PATH` names a readable one, else
the `pr-review` skill (a short brief: what counts as a blocker or high issue,
what is not a finding, verify-or-drop, the re-review finish line); either way the prompt adds the operating
notes (real tools, output fields, the verdict rule) and the repository's own
`.github/review-guidelines.md`, `CLAUDE.md` or `AGENTS.md` read from the
**base** branch (`origin/<base>`), when present — a pull request cannot
rewrite the rules it is reviewed against.

**Three reviews at once, no model in the loop.** `pr_review_work` runs the
queued tasks — up to `ROBOTHOR_PR_REVIEW_WORKERS` (3) at a time, oldest
first — through the steps the pr-reviewer agent's brief lists, unchanged:
mark the task in progress, `pr_review_prepare`, wait for the job,
`pr_review_finalize`, resolve the task with `<VERDICT>: <review URL>` or
`<status>: <error>` (a `skip` with its reason, a failed prepare with
`Prepare failed: …`). It re-reads the queue every 30 s while a review is in
flight, so a request filed mid-run starts as soon as a slot frees; it takes
no new task after 45 minutes and returns inside its 3300 s workflow step, and
the next tick carries on. One run per tenant at a time. Each review is a
Claude Code job, so `ROBOTHOR_CODING_MAX_CONCURRENT` must be at least the
worker count (one more leaves a slot for other coding work), or the extra
reviews wait as queued jobs. Review jobs start under the pr-reviewer agent's
id (`ROBOTHOR_PR_REVIEW_AGENT`): the engine hands a job `GITHUB_TOKEN` only
for an agent whose own manifest names it, and the workflow's id names
nothing. That is why the agent stays installed although nothing wakes it.

**Who may call what.** The pr-reviewer agent's `tools_allowed` is eleven
tools — its task queue (`list_my_tasks`, `get_task`, `update_task`,
`resolve_task`), `claude_code_status/_wait/_cancel`,
`pr_review_prepare/_finalize`, and `read_file`/`write_file` for its status
file — so it stays under the deferral threshold and calls every tool
directly. It cannot start an arbitrary Claude Code job or post, reply on or
resolve a review itself. Migration 146 makes the rest a permission: `user` and `member`
callers are denied `github_create_review`, `github_reply_review_comment`,
`github_resolve_threads`, `claude_code_start/_followup/_cancel` and the three
`pr_review_*` tools; `service` — the role every unattended run dispatches as,
including both workflows and the pr-reviewer agent step — is denied only the
three `github_*` review-write tools, because finalize calls their handlers
directly. `owner` and `admin` keep everything. Migration 151 adds
`pr_review_work` and `pr_review_status` to the `user`/`member` denies;
`service` (the run workflow, main's heartbeat) keeps both.

**The linked ticket.** prepare finds a ticket key in the title, branch,
description or commit messages (trailers included), using the repository's
prefix from `owner/repo:PREFIX` entries in `ROBOTHOR_PR_REVIEW_REPOS` or
`_TICKET_PREFIXES` (bare `PREFIX` entries apply to every other repository).
With `ROBOTHOR_PR_REVIEW_REQUIRE_TICKET` on, the blocking `[no-ticket]`
finding applies to listed repositories, to the repositories of a watched
organisation (unless excluded) and to any with an `owner/repo:PREFIX`
entry of its own; a repository reviewed only because someone asked, with no
prefix of its own, is not blocked for a missing ticket (a key matching the
bare prefixes is still linked).
It fetches the issue through the Jira integration (`jira_get_issue` with
`include_text`, no model; `JIRA_BASE_URL`, `JIRA_USER_EMAIL`, `JIRA_API_TOKEN`)
and puts its summary, status, description and acceptance criteria — redacted,
at most 8,000 characters — in the prompt, telling the model to check the pull
request against each criterion. When Jira is not configured or the fetch
fails, the prompt says so and forbids inventing criteria.

**Asking for a review.** Main opts into `pr_review_intake`: when the operator
asks it to review a pull request it calls `pr_review_intake(pr="<url or
owner/repo#N>")`, which queues that one pull request (any repository the
token can read) for the pr-reviewer and returns `requested.status`; calling it again
reports `requested.review_url` once the review is posted. Such a review has no
Chat thread; its finalize result carries a Telegram digest line, which
`pr_review_work` sends to `ROBOTHOR_TELEGRAM_CHAT_ID`. Main runs as `owner`
on Telegram, which migration 146 leaves allowed.

**Stopping reviews of one pull request.** `pr_review_intake(pr="<url or
owner/repo#N>", action="skip")` closes its row, clears any queued trigger and
resolves its open review task — no hand edits to `pr_reviews`. It stays
stopped through later polls and Chat messages until someone asks for a review
of it again with `pr_review_intake(pr=...)`. A review job already running is
not killed (`claude_code_cancel` stops it), but its result is never posted. A
`closed` row is never dispatched, whatever trigger it still carries.

**Timeouts.** `claude_code_wait` enforces its own wait (up to 1800 s), so the
registry gives it 1830 s; `pr_review_prepare` and `pr_review_finalize` get the
600 s long-running floor; `pr_review_work` returns by its own 54-minute
deadline, so the registry gives it that plus 30 s. A git clone or fetch that is cancelled is killed,
never left running.

## Enabling it on an instance

1. **Claude Code and GitHub.** Run `genus claude-code login` once (see
   [Tools](TOOLS.md#claude-code-claude_code_)). Store a `GITHUB_TOKEN` in the
   vault for the account the reviews should come from; it needs read access
   to the repositories and permission to review pull requests.
2. **Install the agent.** `genus agent install pr-reviewer` (catalog
   department `engineering`). Nothing wakes it — `pr_review_work` runs the
   reviews — but the review jobs start under its id and its manifest names
   `GITHUB_TOKEN`, and the review tasks are assigned to it. For a Telegram
   digest of each review set `ROBOTHOR_PR_REVIEW_TELEGRAM_DIGEST=true`:
   `pr_review_work` sends each `PR review …` line to
   `ROBOTHOR_TELEGRAM_CHAT_ID` as the review is posted.
3. **Install the workflows.** Copy `templates/workflows/pr-review-intake.yaml`
   and `templates/workflows/pr-review-run.yaml` into the instance's
   `docs/workflows/`, and exclude them from git locally (append both paths to
   `.git/info/exclude`) — `docs/workflows/` is tracked, and which repositories
   an instance reviews is instance data.
4. **Configure** (environment or `config.yaml`, group `pr_review`):

   | Setting | What to set |
   |---|---|
   | `ROBOTHOR_PR_REVIEW_REPOS` | `owner/repo,owner/other` — the repositories it watches and their ticket prefixes (`owner/repo:PREFIX`); requested reviews are done in any repository the token can read |
   | `ROBOTHOR_PR_REVIEW_WATCH_REPOS` | `false` (default) reviews a pull request once someone asked (posted in Chat, requesting the bot, or the operator), then re-reviews its later pushes; `true` reviews every open pull request in the repos |
   | `ROBOTHOR_PR_REVIEW_WATCH_ORGS` | GitHub organisation logins (comma-separated) whose every non-archived repository the token can read is watched; pull requests already open at the first search are baselined (see [Watching whole organisations](#how-it-works)); empty (default) watches none |
   | `ROBOTHOR_PR_REVIEW_EXCLUDE_REPOS` | `owner/repo` (comma-separated, any case) never watched through an organisation and not accepted by the Chat owner rule |
   | `ROBOTHOR_PR_REVIEW_CHAT_SPACE` | `spaces/…` to watch and announce in — comma-separated for several review channels, each watched the same way, every answer going back to the space the PR was posted in; empty, with `_CHAT_ALL_SPACES` off, for GitHub only |
   | `ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES` | `true` also watches every named space the gws account is a member of (not direct messages or group chats); `false` (default) watches only the listed spaces |
   | `ROBOTHOR_PR_REVIEW_CHAT_EXCLUDE_SPACES` | `spaces/…` (comma-separated) the all-spaces setting never watches; a space in `_CHAT_SPACE` is still watched |
   | `ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS` | the `users/…` the gws CLI posts as, so its own messages are never requests. Required with `_CHAT_ALL_SPACES`: every space the account is in is read |
   | `ROBOTHOR_PR_REVIEW_BOT_LOGIN` | GitHub login whose requested reviews it picks up — requests naming that login directly (`user-review-requested:`); a review requested from a team the login belongs to is ignored |
   | `ROBOTHOR_PR_REVIEW_PEER_LOGINS` | logins of other automated reviewers paired with this one: they are kept out of the prompt and their replies queue nothing (see [Paired reviewers](#paired-reviewers)) |
   | `ROBOTHOR_PR_REVIEW_REQUIRE_TICKET` / `_TICKET_PREFIXES` | the optional ticket rule; prefixes as `owner/repo:PREFIX` or bare `PREFIX` |
   | `ROBOTHOR_PR_REVIEW_GUIDELINES_PATH` | the team's own review guidelines (see [parity](#parity-with-an-existing-review-bot)) |
   | `ROBOTHOR_PR_REVIEW_MODEL` | `opus` (default) for Claude Code, or a Codex CLI model id when `ROBOTHOR_CODING_BACKEND=codex` (or `codex/<model>`). The model actually used is named in every review footer |
   | `ROBOTHOR_CODING_BACKEND` | `claude_code` (default), `codex` (uses `codex exec` with ChatGPT subscription auth in `ROBOTHOR_CODEX_HOME`) or `agy` (the Antigravity CLI) |
   | `ROBOTHOR_PR_REVIEW_BACKEND` | the review jobs' own backend (`claude_code`, `codex` or `agy`); empty (default) follows the model (`codex/…` → `codex`, `gemini-…` → `agy`), then `ROBOTHOR_CODING_BACKEND` |
   | `ROBOTHOR_PR_REVIEW_WORKERS` | reviews run at once (3) |
   | `ROBOTHOR_PR_REVIEW_MAX_CONCURRENT` | review tasks kept open (6): more than the workers, so the next review is ready the moment one frees |
   | `ROBOTHOR_CODING_MAX_CONCURRENT` | Claude Code jobs per tenant (2 by default): set it to at least the worker count, one more to keep a slot for other coding work (4 for 3 workers) |

   [Settings](reference/configuration.md#pr_review) lists every
   `ROBOTHOR_PR_REVIEW_*` value. If `ROBOTHOR_CODING_REPO_ROOTS` is set, it
   must include the clone root (`ROBOTHOR_PR_REVIEW_CLONE_ROOT`, default
   `<workspace>/.genus/pr-review/repos`).
5. **Apply migrations 145** (`pr_reviews`, `pr_review_messages`,
   `pr_review_cursors`), **146** (tool permissions), **147** (per-job
   Claude Code limits on `coding_jobs`), **150** (`requested_at`, the queue's
   order) **and 151** (permissions for `pr_review_work` and
   `pr_review_status`) and restart the engine.
6. **Let main watch it.** Add `pr_review_status` to main's `tools_opt_in`
   beside `pr_review_intake`, so it can answer "how are reviews going?" and
   its heartbeat can raise the report's `alerts` (see
   [Monitoring](#monitoring)).

**Cutover from another review bot.** Do not run the suite beside a reviewer
it has not been told about: both would claim the same Chat links and read each
other's findings. Stop the other bot first, start with a disjoint
`ROBOTHOR_PR_REVIEW_REPOS` and move repositories over one at a time, or pair
the two on purpose (below).

## Paired reviewers

Two automated reviewers can give independent opinions on the same pull
requests. Each one runs under its own GitHub account and names the other in
`ROBOTHOR_PR_REVIEW_PEER_LOGINS` (comma-separated logins). With a peer named:

- **The review is blind.** Nothing the peer wrote (its reviews, inline
  findings, comments, thread replies) reaches the review prompt, so the second
  opinion is not an echo of the first.
- **A peer's reply is not an answer.** Only a person's reply on a finding
  queues a re-review. Two reviewers answering each other's threads would
  otherwise re-review without end.
- **Each keeps its own review and threads.** A review is found again by its
  author and head commit, and threads are resolved by the review that opened
  them, so neither touches the other's.

**Chat spaces.** A space both reviewers read — listed for both, or one both
accounts are members of with `ROBOTHOR_PR_REVIEW_CHAT_ALL_SPACES` — gets a claim
and a result from each, which is the point of a blind pair. Put each
reviewer's Chat user in the other's `ROBOTHOR_PR_REVIEW_CHAT_SELF_USERS`
(beside its own), so neither treats the other's messages as requests. To have
a link claimed and announced only once, give only one of the pair the space;
the other picks its pull requests up from `ROBOTHOR_PR_REVIEW_WATCH_REPOS` or
from a review requested of its login.

### Comparing a pair

With a peer named, `pr_review_status` adds a `paired` section, computed in
code from GitHub with no model, so the operator can see whether each reviewer
pulls its weight:

```json
"paired": {
  "peers": ["peer-bot"],
  "heads": [
    {"pr": "acme/widgets#7", "url": "...", "head_sha": "3f2a9c01b7de",
     "reviewed_at": "2026-11-17T10:02:00+00:00", "verdict": "APPROVED",
     "peers": {"peer-bot": {"verdict": "CHANGES_REQUESTED", "agree": false,
                            "only_ours": 1, "only_peer": 2, "both": 1}}}
  ],
  "heads_not_compared": 0,
  "summary": {"peer-bot": {"heads_compared": 1, "agreement_rate": 0.0,
                           "only_ours": 1, "only_peer": 2, "both": 1}}
}
```

- **Which heads.** Every pull request this reviewer posted a review on in the
  window, at the head commit of its latest review, newest first, up to 10
  per report (two GitHub calls each); `heads_not_compared` counts the rest.
- **Verdict.** The peer's latest review at that same commit: `APPROVED`,
  `CHANGES_REQUESTED` or `COMMENTED`; `DISMISSED` when its review there was
  dismissed, for example by a later push (it did post, so no alert, but the
  head is left out of the agreement rate); `null` when it has posted none
  yet; `"unknown"` when GitHub could not be read (no alert then). `agree` is
  `null` unless both verdicts are known.
- **Findings.** Ours are the findings stored with the review that name a
  file; the peer's are its inline comments on its reviews at that commit
  (replies left out). Two match on the same file with lines at most 3 apart;
  each matches once. A finding about the pull request as a whole, with no
  file, is not counted on either side.
- **Summary.** Per peer: heads where it posted a verdict, the share where the
  verdicts agree, and the finding totals.
- **Alerts.** One reviewer approves while the other requests changes; or the
  peer has posted nothing on a head reviewed longer ago than
  `ROBOTHOR_PR_REVIEW_STALE_AFTER_MINUTES` (180 by default).

### On a hosted deployment

On the Helm chart the steps above still apply, with these differences:

- **Claude Code or Codex CLI** are both baked into the released image.
  - For **Claude Code**: set `engine.coding.enabled: true` and put
    `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) and `GITHUB_TOKEN` in
    the `engine-providers` Secret. The chart selects token auth.
  - For **Codex CLI**: set `engine.coding.enabled: true`,
    `ROBOTHOR_CODING_BACKEND=codex`, and `ROBOTHOR_PR_REVIEW_MODEL` (plus
    `GITHUB_TOKEN` in `engine-providers`). The chart sets
    `ROBOTHOR_CODEX_HOME` to `<workspace>/coding/.codex` on the persistent
    workspace volume; sign in once with `genus codex login --device-auth` inside
    the engine pod so `auth.json` is stored and refreshed on disk without using
    `OPENAI_API_KEY`.
- **Paths.** The chart sets `ROBOTHOR_CODING_REPO_ROOTS` to
  `<workspace>/coding`, `ROBOTHOR_PR_REVIEW_CLONE_ROOT` to
  `<workspace>/coding/pr-review`, and `ROBOTHOR_CODEX_HOME` to
  `<workspace>/coding/.codex`, so clones and Codex auth live on the persistent
  workspace volume. Override repo or clone roots in `engine.env` only together
  with each other.
- **Sandbox.** Under the chart's default pod security every review fails at
  its first shell command. Set `engine.coding.sandbox.relaxPodSecurity: true`
  (engine container only) on nodes that support user namespaces, and check
  with `genus doctor --category claude_code` from the engine pod.
- **Egress** to the Git host and the model provider, on 443.
- **Whole organisations.** Set `ROBOTHOR_PR_REVIEW_WATCH_ORGS` in the
  reviewer's `env` instead of keeping `ROBOTHOR_PR_REVIEW_REPOS` in step with
  every new repository. The `GITHUB_TOKEN` account must be able to read the
  repositories (an organisation member, or a fine-grained token granted all
  of them).

The chart README's "Claude Code jobs" section
([deployment](deployment.md#claude-code-jobs-pr-reviewer)) has every value.

## Parity with an existing review bot

The suite is built to replace a team's own review bot (Claude Code over the
GitHub and Jira APIs, triggered from a Chat space) without the team noticing a
change in what it reads, and to beat it where it can. To reproduce one:

| Old bot setting | Genus setting |
|---|---|
| `ALLOWED_REPOS=owner/repo:PREFIX,…` | `ROBOTHOR_PR_REVIEW_REPOS` — the same value |
| `REVIEW_GUIDELINES_PATH` | copy the file to `brain/pr-review-guidelines.md` (instance data, gitignored with `brain/*.md`) and set `ROBOTHOR_PR_REVIEW_GUIDELINES_PATH=<workspace>/brain/pr-review-guidelines.md` |
| `REVIEW_MODEL` / `REVIEW_EFFORT` / `REVIEW_MAX_TURNS` / `REVIEW_TIMEOUT_MS` | `ROBOTHOR_PR_REVIEW_MODEL=opus`, `_EFFORT=high`, `_MAX_TURNS=80`, `_ROUND_TIMEOUT=1800` (all four are the defaults) |
| `CHAT_SPACE` / `CHAT_SELF_USER_ID` | `ROBOTHOR_PR_REVIEW_CHAT_SPACE` / `_CHAT_SELF_USERS` |
| `CHAT_CLAIM_REACTION` / `CHAT_APPROVED_REACTION` | `ROBOTHOR_PR_REVIEW_CLAIM_REACTION` (👀) / `_APPROVED_REACTION` (👍) |
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | `JIRA_BASE_URL`, `JIRA_USER_EMAIL`, and `JIRA_API_TOKEN` in the vault |
| `REVIEW_MODE=auto` | always: reviews are posted live, exactly once |

**Kept as the team knows it.** The guidelines file verbatim, framed the same
way ("the guidelines win on conflict", the operating notes, the re-review
section with the previous summary, previous issues and the incremental compare
range); the ticket and its acceptance criteria as the baseline; 👀 on the
claimed message and 👍 replacing it on approval; thread replies prefixed with
the linked PR number: `#N: Approved`, `#N: Comments/change request`,
`#N: No changes?` (a re-review request with no new commits), "A review is
already running for this PR…" (a request while one runs), "This PR is merged;
skipping the review.", and on a failure "⚠️ Automated review failed (attempt N
of 3): … I'll retry automatically in about 60 min; reply "re-review" to retry
now." — "gave up after 3 attempts … Reply "re-review" to try again." once the
retries are spent.

**Deliberately better.**

- **Blocking findings never get through.** The verdict is recomputed in code:
  a blocker or major finding, or a previous one not reported `resolved`, is
  `REQUEST_CHANGES`, whatever the model proposed. The old bot posted the
  model's verdict.
- **Previous findings are followed up, not just listed.** Each one is tracked
  by its inline comment id; the re-review replies on its thread (resolved,
  partially resolved, still open) and resolves our threads only on approval.
- **The prompt promises only what the job can do.** A review job has no
  network, so the operating notes say so and map guideline steps it cannot run
  (`gh pr diff`, sub-agents, Jira tools) to what it can (`git diff
  origin/<base>...HEAD`, separate passes, the ticket fetched for it), instead
  of leaving the model to fail at them.
- **The ticket is fetched for the model**, redacted and size-capped, and a
  missing or unreadable ticket is said plainly — the model is told not to
  invent criteria.
- **The Chat reply adds the blocking count**: `#N: Comments/change request —
  2 blocking`; the familiar prefix stays. A re-review requested while a review
  runs gets "No changes?" only if it was not already told a review is running.
- **Rules come from the base branch**, so a pull request cannot rewrite the
  `CLAUDE.md` it is reviewed against; output is redacted before posting; the
  job is sandboxed read-only.
- **The assistant can be asked** to review one pull request
  (`pr_review_intake(pr=...)`), and reports the posted review.

## Operating it

- `pr_review_intake` returns counts (`tasks_created`, `deferred`, `retries`,
  `chat_errors`, `open_tasks`, `queued_tasks`, `resumable_tasks`, `errors`) in
  each workflow run, or `{"skipped": "locked"}` when another intake run holds
  the tenant's lock.
- `pr_review_work` returns `processed`, `posted`, `unfinished`, the
  `digest` lines and per-task `outcomes` (`pr`, `status`, `verdict`,
  `review_url`, `resolution`) in each run's step output, or
  `{"skipped": "running"}` while another run holds the tenant. It rewrites
  `ROBOTHOR_PR_REVIEW_STATUS_FILE` (default
  `<workspace>/brain/memory/pr-reviewer-status.md`) after each run that did
  something.
- A review whose run died after prepare (engine restart, run timeout) is
  picked up again: `pr_review_work` takes `IN_PROGRESS` review tasks as well
  as new ones, and `pr_review_prepare` hands it the job already bound, so a
  restart never pays for a second review. The intake counts every review in
  flight in `queued_tasks` (and `in_flight_tasks`), so the next tick's worker
  resumes it at once; a run still attending it makes that one return
  `skipped: running`. If the task was lost, the intake finds the bound job
  finished for 10 minutes with nobody finalizing it and puts the task back
  to `TODO`.
- A job that keeps answering "still running" at once — this engine holds no
  live runner for it (HA, a failed resume, an orphan row) — is polled every
  30 s, not in a loop, and after 5 minutes its task is handed back
  `IN_PROGRESS` (outcome `unfinished`) for the orphan path.
- A task the CRM refuses to start or resolve is reported in the run's
  `task_errors` and that outcome's `error`; the review itself is never
  posted twice (finalize returns `already_posted`).
- `pr_reviews` holds one row per pull request: `status` is `pending`,
  `queued`, `reviewing`, `posting`, `approved`, `changes_requested`,
  `commented`, `failed`, `skipped` or `closed`; `job_id` is the review job
  prepare bound; `error` says why a review failed.
- A failed review (job failure, head moved, posting error, or a review that
  never finalized within `ROBOTHOR_PR_REVIEW_STALE_AFTER_MINUTES`) is retried
  at once on a new head, and on the same head after
  `ROBOTHOR_PR_REVIEW_RETRY_COOLDOWN_MINUTES` (default 60), at most 3 attempts
  per head; the author can always reply "re-review" in the Chat thread.
  **A prepare that fails before its job starts** (a fetch error, GitHub
  erroring, the job refusing to start) fails the row the same way, so it is
  never left `queued` with no task; a checkout or job-start failure is
  transient and retried after 5 minutes. Git work on one repository's clone
  (fetch, merge check, the job's worktree) runs one review at a time, so two
  reviews of one repository never race on its refs; different repositories
  run in parallel.
  **A posting failure never pays for a second review:** when the review was
  written and only the post failed, the intake retries after 5 minutes (not
  the full cooldown, since nothing is re-reviewed), the retry's
  `pr_review_prepare` binds the same finished job again (`status: posting`,
  `resumed: true`) and finalize posts it, skipping every step already
  recorded. This happens only while the pull request's head is still the
  commit that review was written for (`last_review.pending.reviewed_sha`); once
  the head has moved, the written review is dropped and the new head is
  reviewed afresh. A row left in `posting` with a job for another head is
  released to `failed` (status `stale`) and re-queued, never left waiting.
  `github_create_review` itself retries a 500/502/503/504 or a dropped
  connection three times (after 5 s, 20 s, then 60 s), checking before each
  retry that the review did not land anyway; a failure it gives up on carries
  `transient: true`. A
  failure on a pull request with no Chat thread is reported in the Telegram
  digest when `ROBOTHOR_PR_REVIEW_TELEGRAM_DIGEST` is on.

## Monitoring

`pr_review_status` is the reviewer's report, read-only and with no model. It
answers from `pr_reviews`, the `pr-review` tasks, `pr_review_messages` and the
coding jobs in flight:

- **now** — each review in flight (how long, its job's status), the queue in
  the order it will run (filed tasks, then requests still waiting for one),
  and free worker slots;
- **window** (`since_hours`, 24 by default) — reviews posted by verdict; the
  time from request to answer, median and p90 (from the request — the Chat
  message's time, the poll that saw a new head, or the operator's ask — to
  the moment the review was posted and its task resolved); failures and
  retries; how many requests were answered "No changes?" or "Want a
  re-review?"; and `reviews`, each posted review newest first (pull request,
  title, verdict, link, time), up to 50, with `reviews_not_listed` counting
  the rest — so "what did you review today?" is answered on request instead
  of by a Telegram line per review;
- **problems** and **alerts** — a review in flight over an hour, a failure
  out of retries, a dropped request (a reviewed pull request with a newer
  head that was never reviewed and nothing queued for it), and a queued
  request older than 30 minutes. `alerts` is one line per problem and empty
  when all is well. Each dropped-request candidate is checked on GitHub (up
  to 20 per call): one that is merged or closed is left out and its row
  closed, so it is never checked again; one that could not be checked is
  listed with `verified: false` and raises no alert;
- **coverage.chat** — which Chat spaces are watched: `mode` (`listed` or
  `all`), when the account's spaces were last listed (`discovered_at`), the
  `excluded` spaces, and each watched space's `name`, `display_name`,
  `origin` (`listed` or `discovered`) and `last_message_at` (how far its
  cursor has read), plus `deferred_from`, the discovered space the last run
  ran out of time before, if any. With all spaces on, a space list not refreshed for 30
  minutes is an alert: newly joined spaces are not being picked up;
- **coverage.repos** — which repositories are watched: the `listed`
  repositories, whether they are watched (`watch_repos`), the `excluded`
  ones, and per watched organisation its `org`, `since` (when its watch
  started), `polled_at` (its last successful search), the `repos` that search
  found open pull requests in, `open_prs`, and how many pull requests are
  `baselined` there and still waiting. An organisation not searched for 30
  minutes, or never, is an alert;
- **`pr=`** — one pull request's state, links and review history;
- **paired** — only with [paired reviewers](#paired-reviewers) configured:
  how this reviewer compares with each peer. See
  [Comparing a pair](#comparing-a-pair).

**When reviews fail.** Each review that fails is logged as a warning with its
reason (`pr_review_work <repo>#<n>: <status>: <reason>`). A run in which
reviews were tried, none was posted and every one failed raises one critical
alert, `pr_review_down`, listing the reasons: a full workspace volume, a model
provider's usage limit, a lost token. It carries one id per tenant, so the
alert cooldown keeps the cron from repeating it. A review job that fails
removes its worktree, and a job the provider refused for usage ends at once
with `provider usage limit: <the provider's message>`.

Main opts into it: the operator can ask "how are reviews going?", "where is
#123?" or "give me the week's review report" (`since_hours=168`), and main can
re-queue what it finds with `pr_review_intake(pr=...)`. On an instance that
wants it watched, main's heartbeat calls `pr_review_status` and says something
only when `alerts` is not empty — the decision-only practice — plus, if the
instance's `HEARTBEAT.md` asks for it, a short daily summary.
