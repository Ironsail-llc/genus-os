# Failure Paging (OnFailure → Telegram)

> **Scope.** The paging path ships with the platform; the unit list, the
> cooldowns and the incident notes describe how the first instance wired it.
> Purely single-machine runbooks live in
> [`docs/instance/`](../instance/README.md).

Any wired systemd unit that enters `failed` fires `robothor-alert@<unit>.service`,
which posts the unit name, host, and last journal lines to the operator's
Telegram via `scripts/send_failure_alert.sh`.

## Install on an instance

```bash
# 1. Render and install every robothor-* unit, robothor-alert@.service included.
#    Do NOT hand-copy it: scripts/install-units.sh runs each template through
#    scripts/render-unit.sh (which refuses an unexpanded placeholder or a %h),
#    gates the .service files on `systemd-analyze verify`, and installs only if
#    every one of them rendered. A hand-edited copy in /etc is the drift the
#    installer exists to end — it is why template fixes in the repo never
#    reached the box.
sudo scripts/install-units.sh
sudo systemctl daemon-reload

# 2. Wire anything the repo does not already carry a drop-in for.
#    install-units.sh installs robothor-*.service.d/*.conf too, so
#    robothor-engine, -bridge, -orchestrator, -vision and -autonomy are wired by
#    step 1 (each has a mirrored onfailure.conf). Name only the rest:
sudo scripts/install_onfailure_alerts.sh robothor-nats.service
sudo systemctl daemon-reload
```

`install-units.sh` needs `ROBOTHOR_WORKSPACE` and `ROBOTHOR_SERVICE_USER`; it
resolves anything unset from `/etc/robothor/robothor.env` (override with
`--env-file`). It is idempotent — a second run reports `unchanged` — and
without `--restart` it does not reload or restart anything, so the
`daemon-reload` above is yours to run. When you do restart, restart each unit
once — see "A deploy restarts each unit once" below.

## Verify

```bash
sudo systemctl start robothor-alert@manual-test
# → a "🔴 manual-test FAILED" style message should arrive on Telegram
```

Scope deliberately small (a handful of core units) to avoid alert fatigue;
timers' oneshot services can be added case-by-case once the baseline is quiet.
Add any instance-land units of your own to the same command — the installer
only ships `robothor-*` templates and refuses to touch anything else, but
`install_onfailure_alerts.sh` writes a `<unit>.d/onfailure.conf` for whatever
unit names you give it. Prefer mirroring the drop-in into
`infra/systemd/<unit>.service.d/` for a platform unit, so `install-units.sh`
keeps it and `check_dropin_drift.sh` can see it drift.

## What a page means

Line 2 of every composed page is the **consequence**: what the operator has
actually lost, not what systemd noticed. It exists because
`🔴 <unit> FAILED on <host>` is a fact about systemd and nothing else — ~50 of
those were scrolled past while every backup path was down, because the text
gave no way to tell "a log shipper is a few minutes behind" from "there is no
restorable copy of the database tonight". It sits on line 2 so it lands inside
Telegram's notification preview, legible without opening the message.

`consequence_for()` in `scripts/send_failure_alert.sh` is the whole map:

| Key matches | Consequence line | First thing to check |
|---|---|---|
| `*wal-offsite*` | PITR recovery point aging past 15 min — WAL has stopped shipping; last good ship: *(marker)* | `docs/runbooks/PITR.md`; `journalctl -u robothor-wal-offsite` |
| `*backup-local*` | Nightly dump did NOT happen; newest good: *(marker)*; +24h dump-tier RPO/night | the backup volume — `docs/instance/BACKUP_VOLUME_GUARD.md` |
| `*backup-offsite*`, `*offsite-backup*` | Offsite NOT refreshed; a box loss restores from *(marker)* | `docs/runbooks/OFFSITE_BACKUP.md`; rclone remote reachable? |
| `*basebackup*` | No fresh base backup; PITR must replay every WAL since *(marker)* — restore time growing nightly | `docs/runbooks/PITR.md` |
| `*backup-verify*` | Backups are UNVERIFIED — a corrupt archive would now go unnoticed until a restore is attempted | `docs/runbooks/OFFSITE_BACKUP.md` |
| `robothor-engine.service` | Agents are DOWN — no scheduled runs, no heartbeat, no delivery until this is back | the engine journal; the liveness watchdog below |
| `*bridge*` | Inbound/outbound channel bridge is down — messages to and from the operator are not moving | the bridge journal |
| `*orchestrator*` | Workflows are not being scheduled or advanced; approvals and queued work sit untouched | the orchestrator journal |
| `*nats*` | The message fabric is down — agent mail and federation traffic are dropping, not queuing | `docs/runbooks/FEDERATION.md` |
| `robothor-vision.service`, `robothor-vision*` | Vision capture is down — no camera events; presence and face recognition are blind | the vision journal |
| `robothor-autonomy.service` | The protected browser service is down — delegated accounts, applications and purchases cannot run, and open workflows are gone. Unlike the units above it has a start limit (12 starts / 300 s), so a persistent misconfiguration stops instead of looping; the entry point logs the exception type and message first | the autonomy journal for the `workflow_service_failed: <Type>: <message>` line; then `systemctl reset-failed robothor-autonomy` to re-arm. `docs/AUTONOMOUS_EXECUTION.md` |
| `*liveness*` | The liveness watchdog itself is down — nothing is checking whether the engine is alive | this runbook, "Liveness watchdog" below |
| `*backup-volume-guard*` | The backup volume guard is down — a USB drop will no longer be detected or remapped, and every backup tier it gates goes quiet instead of failing | `docs/instance/BACKUP_VOLUME_GUARD.md`; `journalctl -u robothor-backup-volume-guard` |
| `*robothor-slo*` | The hourly SLO probe is down — backup freshness, liveness staleness and LLM availability will not page until it is back, however far they drift | `docs/runbooks/SLOS.md`; `systemctl status robothor-slo.timer` |
| `*restore-drill*` | The restore drill did not complete — nothing has proven the backups reconstitute a database, and the RTO number in the runbook is now unmeasured | `docs/runbooks/RESTORE_DRILL.md`; is a scratch database still there? |
| `*guardrail-watch*` | The daily guardrail watch is down — drop-in and host-script drift, flag soak deadlines and instance manifest validity are all unchecked | `docs/runbooks/GUARDRAIL_FLIPS.md`; `journalctl -u robothor-guardrail-watch` |
| `slo:backup-freshness`\* | At least one backup tier (local dump / offsite / basebackup) is older than its budget; the body names every breached tier and its age | `docs/runbooks/SLOS.md` (S4) |
| `slo:llm-availability`\* | 5+ runs in the last hour ended "All models failed" — every model shares one credential pool, check it before assuming a provider outage | `docs/runbooks/SLOS.md` (S6) |
| `slo:guardrail-watch-stale`\* | The daily guardrail-watch report has stopped completing — drift checks, drop-in checks and instance manifest validation may not be running at all | `docs/runbooks/SLOS.md` (S8) |
| `slo:liveness-stale`\* | The liveness watchdog itself has stopped — its timer stopped firing, or its last run did not succeed | `docs/runbooks/SLOS.md` (S5) |
| `backup-volume-down`\* | Nightly dump, offsite refresh and base backup/WAL prune are paused; WAL offsite replication of new segments keeps running | `docs/instance/BACKUP_VOLUME_GUARD.md` |
| `backup-volume-auto-recovered-N`\* | The volume dropped and the guard remapped it back on its own — the Nth such drop since boot | `docs/instance/BACKUP_VOLUME_GUARD.md` |
| `backup-volume-recovered`\* | The volume is healthy again, but the guard did not heal it — the device came back, or it was fixed by hand | `docs/instance/BACKUP_VOLUME_GUARD.md` |
| `alert-spool-stuck`\* | The pager's own delivery queue is not moving — every page behind the stuck one is late, not lost | "When you will hear that the spool is stuck" below |
| anything else | `(no consequence mapped — add one in send_failure_alert.sh)` | add a case; an unmapped page is a page nobody can triage from the preview |

\* Raised with the sender's **two-argument form** (`<key> "<body>"`), so
`consequence_for()` never sees the key — there is no unit by that name for it
to match. The caller's body carries the consequence directly; the line above
quotes it for reference, it is not a `consequence_for()` arm.

Three things about that table are load-bearing:

- **Matched as substrings, first match wins.** The same condition arrives under
  three spellings — a unit (`robothor-wal-offsite.service`), a cron pseudo-unit
  (`cron: ... wal-offsite.sh (exit 1)`), and a script's own label
  (`offsite-backup: ...`) — so the specific patterns are listed before the
  general ones and a new case must go in the right place.
- **`engine` and `vision` are anchored, not bare substrings.** `*engine*`
  matched `search-engine` and `*vision*` matched `provision` and `supervision`,
  so both are pinned to the real unit name instead.
- **The marker is read from `/var/lib/robothor/backup-state` on NVMe**, never
  from the volume that just failed
  (`ROBOTHOR_BACKUP_STATE_DIR`; `scripts/backup-state.sh`). An absent marker
  renders as `unknown (no successful run recorded)` — deliberately, because an
  empty string where a timestamp belongs reads as "recent" and means the
  opposite.

The consequence line is only added to the **composed** page. A two-argument
call supplies its own body and gets neither a headline nor a consequence — see
below.

## A deploy restarts each unit once

On 2026-09-17 an ordinary deploy paged the operator twice:

```
robothor-engine.service: Failed with result 'signal'.
robothor-orchestrator.service: Failed with result 'signal'.
```

Read the **unfiltered** journal before blaming the main process. This is what
it said, for the engine, at 08:55:

```
08:55:52.218  Stopping robothor-engine.service...
08:55:53.748  robothor-engine.service: Deactivated successfully.      <- main process, CLEAN
08:55:53.858  Starting robothor-engine.service...                     <- restart #1 begins
08:55:53.876  Control process exited, code=killed, status=15/TERM     <- ExecStartPre, 18 ms in
08:55:53.876  Failed with result 'signal'.
08:55:53.876  Triggering OnFailure= dependencies.                     <- the page
08:55:53.896  Starting robothor-engine.service...                     <- restart #2
```

The main process was never the problem: it is "Deactivated successfully" one
line earlier. systemd judges a **main** process by `EXIT_CLEAN_DAEMON`, where
death by SIGTERM is a clean stop — which is also why uvicorn's deliberate
re-raise of the signal in the orchestrator has never paged. It judges a
**control** process (`ExecStartPre=`, `ExecStartPost=`, `ExecStop=`, …) by
`EXIT_CLEAN_COMMAND`, where SIGTERM is not clean. The page is
`ExecStartPre=load-secrets.sh` being killed.

What killed it was the deploy itself, in two commands 1.65 s apart:

1. `systemctl restart robothor-secrets` — the engine, bridge, app and
   orchestrator all `Requires=` that oneshot, so the restart **propagates** to
   them: each is stopped and a start job queued.
2. `systemctl restart robothor-engine robothor-bridge robothor-orchestrator
   robothor-app` — a second restart job for each, which **supersedes** the
   start job already running. systemd kills whatever that job was doing. For
   the bridge and the app that was nothing yet, and they stayed clean; for the
   two units with an `ExecStartPre` it was the secrets loader, 18 ms in.

**The fix is one restart transaction.** Named together in a single
`systemctl restart`, the propagated and the explicit jobs merge and each unit
restarts once:

```bash
sudo scripts/install-units.sh --restart
# = take the restart broker's lock, daemon-reload, then ONE `systemctl restart
#   robothor-secrets.service <every unit that Requires= it>`, the set derived
#   from the rendered units; a unit that already has a job queued is left to
#   that job and named in the output; every unit's state is printed afterwards
#   and the exit code is 1 if any is not active.
# Without --restart the installer prints that one command instead. Run it as
# printed — never `restart robothor-secrets` and then the consumers again.
```

The agent-side restart broker (`infra/bin/robothor-restart-handler.sh`) is held
to the same rule: every request in a pass is issued as one `systemctl restart`,
a unit that already has a job queued (`systemctl show -p Job <unit>`) is left
to that job, and the same lock (`/run/lock/robothor-restart.lock`) serialises
the broker and the deploy — so a deploy cannot supersede a broker restart the
engine asked for a second earlier, or the other way round.

**`SuccessExitStatus=SIGTERM` is not the fix, and is dangerous here.** It does
silence the page — and on a unit with an `ExecStartPre` it does so by telling
systemd the killed step *succeeded*: systemd proceeds to `ExecStart`, and the
engine comes up with `/run/robothor/secrets.env` absent or half-written, failing
closed and quietly. That is the 2026-09-11 sign-in outage (eight days of 403s)
re-armed on every deploy race. `tests/test_pager_hardening.py` fails any unit
that runs a control process and whitelists SIGTERM; `SIGKILL` and a stop
timeout are never whitelisted anywhere, because a process that ignores SIGTERM
until systemd kills it is a real failure and must page.

**Prove it on an instance.** A single restart never reproduced this; the race
needs two.

```bash
# Before the fix (two transactions, the deploy's exact shape). The first step
# also bounces app, bridge and orchestrator via Requires= propagation — this is
# a full fleet restart, do it in a window:
sudo systemctl restart robothor-secrets && sleep 1.5 && sudo systemctl restart robothor-engine
journalctl -u robothor-engine --since '-1 min' | grep -E "Control process exited|Failed with result"
# expect: "Control process exited, code=killed, status=15/TERM" and
#         "Failed with result 'signal'" — and a page.

# After the fix (one transaction):
sudo scripts/install-units.sh --restart
journalctl -u robothor-engine -u robothor-orchestrator --since '-1 min' \
  | grep -E "Control process exited|Failed with result|Deactivated successfully"
# expect: "Deactivated successfully" only — no "Control process exited",
#         no "Failed with result", nothing under `systemctl list-units 'robothor-alert@*' --all`.

# The pager itself is intact:
sudo systemctl kill -s SIGKILL robothor-vision
# expect: "Failed with result 'signal'" and a page — a hard kill is a failure.
```

The engine's own stop path is separately budgeted to fit inside its
`TimeoutStopSec=15` (`robothor/engine/shutdown_budget.py`): announce 2 s, drain
7 s, dispatcher stop 3 s, 3 s margin for the rest. A stop signal that arrives
again within 2 s of the first (`STOP_SIGNAL_ECHO_WINDOW_SECONDS`,
`robothor/engine/daemon.py`) is the same stop echoing through the process and
is ignored (one info line) — the 2026-09-17 deploy page after the two-strikes
handler shipped was exactly that: systemd sent one SIGTERM, uvicorn's
`capture_signals` re-raised it 138 ms later, and the engine exited 1. The
health server no longer captures signals at all
(`robothor/engine/tests/test_daemon_signal_echo.py`). A second SIGTERM or
Ctrl-C **later** than that window, during a drain that is still running, is a
human insisting and forces the exit (`second signal — exiting now`) — with exit
0 for SIGTERM, so a deliberate repeated `kill` does not page, and 130 for
Ctrl-C. A drain that outlives `TimeoutStopSec` is still SIGKILLed by systemd
and still pages.

## Reading `reap_category` on a reaped run

When the engine's watchdog tombstones a stale `agent_runs` row it records WHY
in `reap_category` (`classify_reap_reason`, `robothor/engine/daemon.py`). That
column is the first thing to read before blaming a restart:

| `reap_category` | What it claims | Where to look |
|---|---|---|
| `no_steps` | No `agent_run_steps` at all — the runner died during setup | the engine journal around `started_at` |
| `post_llm_crash` | Last step was `llm_call` / `llm_response` | the provider, and `slo:llm-availability` |
| `post_tool_crash` | Last step was `tool_call` / `tool_result` — including a sub-agent abandoned by its parent's tool deadline | the named tool; `error_traceback` now carries the cancel diagnostic |
| `post_error_crash` | Last step was an `error` step | that step's `error_message` |
| `daemon_restart` | The run started BEFORE the current daemon booted | `_set_daemon_start_ts`; was the restart intended? |

`daemon_restart` used to be over-claimed. It was decided by comparing two
ISO-8601 **strings** whose UTC offsets differ — `daemon_start_ts` is always
UTC, `started_at` comes off the row in the session's local offset — so on
2026-09-03 a run that started nine minutes AFTER the boot was filed against
it, and the truthful `post_tool_crash` never got a say. Both sides are parsed
to instants now. If you are reading a `daemon_restart` row older than that
fix, re-check it by hand before concluding a restart killed anything.

## Why the alert unit has no systemd start limit

`robothor-alert@.service` sets `StartLimitIntervalSec=0` — deliberately, and
against the usual systemd advice. It previously carried
`StartLimitIntervalSec=3600` / `StartLimitBurst=5`, and on 2026-08-20 two
crash-looping services tripped that limit 60 times:

```
robothor-alert@robothor-orchestrator.service.service: Failed with result 'start-limit-hit'.   (31x)
robothor-alert@robothor-bridge.service.service:       Failed with result 'start-limit-hit'.   (29x)
```

A flapping service was silencing its own pager for an hour — exactly the case
the pager exists for. Dedup belongs in the sender, which already suppresses
repeat pages per unit for `ROBOTHOR_ALERT_COOLDOWN_SECONDS` (default 1h) and
only stamps that cooldown after a *delivered* send. Do not restore the start
limit; `tests/test_liveness_watchdog.py` fails if it comes back.

## Two ways to call the sender

```bash
send_failure_alert.sh <unit>            # the sender composes the page
send_failure_alert.sh <key> "<body>"    # the caller composes the page
```

**One argument** is the `OnFailure=` shape: `<unit>` is both the dedup key and
the headline, and the page is built from it — `🔴 <unit> FAILED on <host>`, the
consequence line for that unit, the timestamp, and the tail of that unit's
journal.

**Two arguments** and the *body is the page*. Nothing is prepended to it; the
only thing added is a `<timestamp> on <host>` trailer. `<key>` is then a dedup
key and nothing else — it never appears in the message. That matters because
the composed shape actively contradicts some callers: a RECOVERY notice sent
with one argument paged as `🔴 backup-volume-recovered FAILED` above its own ✅
line, and a key outside the consequence map appended `(no consequence mapped —
add one in send_failure_alert.sh)`, a note for whoever maintains this script,
to the operator's phone.

The cooldown still keys on `<key>`, so pick a stable one per condition: pages
for the same key inside `ROBOTHOR_ALERT_COOLDOWN_SECONDS` (1h) are suppressed,
and a key that varies per run defeats that.

### The cooldown falls back when the caller is not root

The stamp files live in `ROBOTHOR_ALERT_STATE_DIR`
(`/run/robothor/alert-cooldown`), which the systemd units create `root:root`
`0755`. Cron runs as the operator's own user, so for every cron-driven page the
`touch` failed silently — it is `|| true`, because a broken stamp must never
block a real page — and the next run re-read an empty state dir and paged
again. A crontab entry pointing at a deleted script paged once a day for 129
days, and the backup storm paged with no dedup at all.

So when `ROBOTHOR_ALERT_STATE_DIR` is not writable, **both** the read and the
stamp move to a per-uid directory — moving only the stamp would leave dedup
half-wired, reading a directory nothing ever writes:

| Order | Fallback |
|---|---|
| 1 | `ROBOTHOR_ALERT_FALLBACK_STATE_DIR`, if set |
| 2 | `$XDG_RUNTIME_DIR/robothor-alert-cooldown` when that dir exists and is writable — tmpfs, per-user, and gone on logout/reboot like `/run/robothor` itself |
| 3 | `/tmp/robothor-alert-cooldown-$(id -u)` |

It is created `0700`, and then **re-checked**: `mkdir -p` succeeds silently on
an existing directory, does not chmod one, and follows a symlink, so a local
user who pre-creates that exact path could plant stamps and suppress a real
page. If the leaf is not a real directory owned by this user, **dedup is
disabled for that send** rather than the send being aborted — a page must never
be suppressed by an untrusted directory, and never dropped either. Both
outcomes are named on stderr (`using cooldown state dir ...`, or
`... dedup disabled for this send`), because a cooldown that moves silently is
one nobody can find when they go looking for why a page did not arrive.

Root's path is untouched: root can write `/run/robothor/alert-cooldown`, so
none of this fires.

The engine keeps its own startup pages (pending migrations, a missing migration
ledger) in the same state dir and falls back by a different order. Its unit has
`PrivateTmp=yes`, and systemd discards that private `/tmp` on every restart, so a
stamp there could not hold a page across a crash loop. The engine therefore uses
`ROBOTHOR_ALERT_FALLBACK_STATE_DIR` if set, otherwise `engine-alert-cooldown`
beside the state dir (`/run/robothor`, which the engine may write and which
survives restarts), and only then the temp dir. A fallback must be a real
directory the engine owns with no group or other write bit; an existing
directory's mode is checked, not assumed. The shared state dir is used only
when the engine can write it and no group or other user can. Anything else
disables dedup and pages, so a stamp planted by another user cannot suppress a
page.

**A test that can reach the pager must pin the cooldown dirs as well as the
spool** — see the end of the spool section below.

The form exists for the backup volume guard, whose `backup-volume-degraded` /
`backup-volume-recovered` notices are the case that broke the composed shape:
a ✅ recovery paged under a `🔴 ... FAILED` headline, with a maintenance note
where the consequence line belongs.

`scripts/thermal-guard.sh` and `scripts/boot-guard.sh` still use the single
argument, passing their whole message as the key
(`"THERMAL-CRITICAL 96C — clean reboot now"`). That works — it is also the
shape this form replaces, since the sender then wraps that message in a
headline, an unmapped consequence line, and the journal tail of a unit that
does not exist. Moving them over is a `<stable key> "<message>"` change, and
the stable key is what gives them an hour of dedup.

Whatever composes the body, the fixture-path guard reads it as well as the
key, so a body built from a path cannot page a pytest tmpdir.

## The spool: a page DNS ate is late, not lost

Since 2026-08-31 the journal carries 63 `curl_rc=6` lines — `Could not resolve
host: api.telegram.org`. The `OnFailure=` path survives those, because
`robothor-alert@.service` has `Restart=on-failure` behind it. The callers with
no retrying unit behind them do not: `scripts/cron-wrapper.sh`,
`backup-offsite.sh`, `thermal-guard.sh` and `boot-guard.sh` exhaust the retry
loop, exit 1, and the page is gone.

A longer backoff only helps the path that already retries; a pinned IP breaks on
rotation; `curl --dns-servers` needs a c-ares build. So an exhausted send writes
the page it composed to a **durable spool** and still exits 1:

```
/var/lib/robothor/alert-spool/<epoch>-<key>.msg
```

`/var/lib`, not `/run` — the boot window that breaks a page usually ends in a
reboot, and a tmpfs spool would lose it there.

Draining is not a separate service. Every invocation of the sender drains
first, and `robothor-liveness.timer` (root, every 5 min, `After=network-online`)
runs `send_failure_alert.sh --drain` at the top of each tick, so a healthy
engine still clears the backlog. The drain:

- goes **oldest first** and prefixes each page `⏳ DELAYED (queued HH:MM):`, so
  an hour-old page cannot be misread as a live incident;
- **ignores the cooldown** — a spooled page is one the operator has never seen,
  and the stamp exists to dedup repeats of a page they *have*;
- deletes a file only on a **2xx** — and the delete is **checked**: in a 1777
  spool this account may not own the file, and `rm` failing silently meant the
  same page went out again on every tick while the log called it delivered. A
  non-root drain takes only files it owns and leaves the rest to root's tick;
- **stops at a 5xx or a network failure** (the endpoint is down; the rest of
  the spool would be burned for nothing) and counts the attempt in a
  `<file>.attempts` sidecar;
- **quarantines** a page it cannot ever deliver into
  `/var/lib/robothor/alert-spool/poison/` and carries on with the next one: a
  content rejection (a 4xx other than 401/403/408/429 — those mean bad
  credentials or rate limiting, which apply to every page equally), or a file
  past `ROBOTHOR_ALERT_SPOOL_MAX_ATTEMPTS`, or one older than
  `ROBOTHOR_ALERT_SPOOL_MAX_AGE_SECONDS`. Before this, one rejected page sat
  at the head of the queue and nothing behind it was ever delivered;
- keeps at most 50 pages, dropping the oldest and saying `N older pages
  dropped` in the log. The **Telegram notice is deferred**: a drop only ever
  happens mid-outage, which is the one moment the notice cannot be sent, so
  the count is appended to `<spool>/.dropped` and the next page that actually
  lands carries it as its first line; the counter is cleared only after that
  page is delivered. Several drops in one outage add up to a single notice;
- logs (and keeps) an empty or unreadable `.msg` rather than deleting it — it
  leaves the queue when it ages out into `poison/`;
- refuses any spooled page naming a pytest temp path, the same guard the entry
  point applies to the unit name (the spool dir is world-writable, see below).

| Variable | Default | Meaning |
|---|---|---|
| `ROBOTHOR_ALERT_SPOOL_DIR` | `/var/lib/robothor/alert-spool` | durable spool for undelivered pages |
| `ROBOTHOR_ALERT_SPOOL_CAP` | `50` | pages kept; older ones are dropped, loudly |
| `ROBOTHOR_ALERT_SPOOL_MAX_ATTEMPTS` | `48` | failed deliveries before a page is quarantined (≈4h of 5-min ticks) |
| `ROBOTHOR_ALERT_SPOOL_MAX_AGE_SECONDS` | `86400` | age at which a page is quarantined unsent |
| `ROBOTHOR_ALERT_JOURNAL_CMD` | `journalctl` | journal reader for the page's tail (a test seam) |

Two dotfiles live alongside the pages: `.dropped` (truncation notices owed
to the operator) and `.stuck` (one line saying why the queue is not moving —
see below). Neither is a page and neither is drained.

Anything in `poison/` is a page that was **never delivered**. Read it, then
delete it — nothing else will:

```bash
ls -l /var/lib/robothor/alert-spool/poison/   # pages given up on, with the reason in the journal
journalctl -u robothor-liveness.service | grep QUARANTINED   # why each one was given up on
```

The directory is `1777` (sticky), created by
`infra/tmpfiles/robothor-restart.conf`: root's units and the operator's cron
jobs both spool into it and neither can chown the other's files, and sticky
keeps each writer able to delete only its own. The cost is that any local user
can plant a `.msg` there, which is why the drain re-applies the fixture-path
refusal to the message body.

```bash
ls -l /var/lib/robothor/alert-spool           # anything here is a page still owed
sudo scripts/send_failure_alert.sh --drain    # deliver it now
```

### When you will hear that the spool is stuck

`--drain` exits 0 whatever happens, and it has to: a backlog is not an
incident, and failing the liveness unit over one would fire that unit's own
`OnFailure=` page about the outage that filled the spool. The consequence used
to be that a revoked token, or a queue nothing had moved in a day, produced
journal lines and nothing else — the spool promises a page is *late*, not
lost, and a queue that cannot move breaks that promise in silence.

So the queue reports on itself, in two steps:

1. A drain that gives up mid-queue writes one line to
   `/var/lib/robothor/alert-spool/.stuck` — the timestamp, the head page, and
   the `curl_rc` / HTTP status it stopped on. It is written only when the head
   page has burned **half** the attempt budget (24 of 48 ≈ 2h of ticks) or has
   been queued past **half** the age cap (12h). Below that this is a DNS blip
   and the next tick clears it. Any **delivered** page removes the marker, as
   does a drain that finds the queue empty.
2. `scripts/liveness_probe.sh` reads that marker on every 5-minute tick. Once
   it has stood for 30 minutes (`ROBOTHOR_LIVENESS_STUCK_AGE_SECONDS`) it
   counts as a probe failure on its own key, `alert-spool-stuck` — its own
   counter, so a healthy engine cannot reset it — and after the usual
   `ROBOTHOR_LIVENESS_FAILURE_THRESHOLD` consecutive ticks it pages:

   ```
   🔴 alert spool STUCK 47m: 2026-09-02T14:40:12+01:00 1756... undelivered
      after 24/48 attempts (curl_rc=0 http_status=401)
   ```

   Deliberately one short line: the delivery path is the thing that is broken,
   so the smallest page is the one most likely to get through. If even that
   send fails, the probe exits non-zero and `robothor-liveness.service`'s own
   `OnFailure=` is what carries it — that hook, not this page, is the real
   floor.

Worst case the operator hears about a stuck spool ~35 minutes after it goes
stuck, and a stuck spool is by definition at least 2h (attempts) or 12h (age)
into the outage that caused it.

When that page arrives:

```bash
cat  /var/lib/robothor/alert-spool/.stuck      # what the drain stopped on
ls -l /var/lib/robothor/alert-spool/*.attempts # how hard it has tried, per page
ls -l /var/lib/robothor/alert-spool/poison/    # pages already given up on
```

Read `curl_rc` **first**. It is the field that says whether the message or the
network is the problem, and on this platform the common answer is the network:
one 2026-08-31 window put 63 `curl_rc=6` lines in the journal and not one of
them was a page anybody needed to act on.

- `curl_rc=6` — DNS (`Could not resolve host: api.telegram.org`). **The
  overwhelmingly common case, and not an alerting fault at all**: the spool is
  doing exactly its job, the pages are late rather than lost, and there is
  nothing to fix but the network. Do not rotate a token over this.
- `curl_rc=0` with an HTTP status — curl reached Telegram and Telegram
  answered. Now the status matters:
- `http_status=401` or `403` — the bot token is wrong or revoked. Check
  `ROBOTHOR_TELEGRAM_BOT_TOKEN` in `/run/robothor/secrets.env`, rotate it with
  BotFather, re-encrypt (or rewrite the plaintext file), `scripts/load-secrets.sh`, then
  `sudo scripts/send_failure_alert.sh --drain`. The marker clears itself on
  the first delivered page.
- `http_status=400` on page after page — the pages themselves are being
  refused; they are in `poison/`, and reading one shows what Telegram would
  not take. The usual cause is a body that is not valid UTF-8: the journal
  tail is sliced by **bytes** (`tail -c`, `ROBOTHOR_ALERT_JOURNAL_TAIL_BYTES`,
  default 500) and journal lines carry arbitrary bytes of their own. The
  sender now takes a little more than the budget, drops what does not
  round-trip through `iconv -c -f utf-8 -t utf-8`, cuts to the real budget,
  then scrubs the new boundary too — the second cut can split a character just
  as the first one could. Without `iconv` (a from-scratch container) it falls
  back to stripping to ASCII: losing the em dashes beats losing the page. A
  400 here means something got past that, so read the file.
- A marker with an EMPTY spool means nothing could clear it — almost always a
  `.stuck` owned by the other account in the 1777 dir. The drain says so in
  the journal (`could not clear ... (not owner)`); remove it as that user.

**Tests must pin `ROBOTHOR_ALERT_SPOOL_DIR`.** A cooldown stamp written by a
test only suppresses a page; a spooled file is a page the next tick will
actually *deliver*. The base envs in `tests/test_pager_hardening.py`,
`tests/test_failure_alerts.py` and `tests/test_liveness_watchdog.py` pin it, and
`test_run_send_default_env_never_spools_to_the_real_dir` fails if that stops
being true. Repo-wide,
`tests/test_alert_never_pages_from_tests.py::test_every_test_that_can_page_pins_the_spool_and_the_state_dirs`
fails, naming the file, if any test that runs the pager leaves the spool or
either cooldown dir unpinned — redirecting the API is not enough once an
undelivered page is spooled rather than dropped.

## Liveness watchdog (the path that does not use OnFailure=)

`OnFailure=` is a single, best-effort, in-band hook. It fires exactly once, and
it does not fire at all when:

- the process is **SIGKILLed** during a shutdown/boot transaction — on
  2026-08-19 13:50 systemd logged `robothor-engine.service: Failed to enqueue
  OnFailure= job, ignoring: Transaction for
  robothor-alert@robothor-engine.service.service/start is destructive (...)`
  and no page was sent;
- the process is **wedged but running** — it never enters `failed`, so nothing
  fires.

`robothor-liveness.timer` closes both. Every 5 minutes it runs
`scripts/liveness_probe.sh`, which probes the engine's unauthenticated `/live`
endpoint from outside and pages through the same sender after N *consecutive*
failures (a single blip does not page; any success resets the count). It shares
no code, no process, and no systemd dependency with the engine it watches.

```bash
sudo scripts/install-units.sh          # installs the .service and .timer
sudo systemctl daemon-reload
sudo systemctl enable --now robothor-liveness.timer
systemctl list-timers robothor-liveness.timer
```

| Variable | Default | Meaning |
|---|---|---|
| `ROBOTHOR_LIVENESS_URL` | `http://127.0.0.1:$ROBOTHOR_ENGINE_PORT/live` | endpoint to probe |
| `ROBOTHOR_LIVENESS_FAILURE_THRESHOLD` | `3` | consecutive failures before paging (~15 min at a 5 min interval) |
| `ROBOTHOR_LIVENESS_TIMEOUT` | `10` | per-probe seconds — a wedged engine accepts the connection and never answers |
| `ROBOTHOR_LIVENESS_UNIT` | `robothor-engine.service` | unit named in the page; its journal tail is quoted |
| `ROBOTHOR_LIVENESS_STATE_DIR` | `/run/robothor/liveness` | consecutive-failure counter (tmpfs: resets on reboot) |
| `ROBOTHOR_LIVENESS_PROBE_CMD` | — | replaces the curl probe (tests, non-HTTP probes) |
| `ROBOTHOR_LIVENESS_ALERT_CMD` | `send_failure_alert.sh` | replaces the sender; the unit name is appended |
| `ROBOTHOR_ALERT_SPOOL_DIR` | `/var/lib/robothor/alert-spool` | the spool this tick drains, and where it reads `.stuck` |
| `ROBOTHOR_LIVENESS_STUCK_AGE_SECONDS` | `1800` | how long a `.stuck` marker may stand before it is a probe failure |

Set them in `/etc/robothor/robothor.env` (the unit's `EnvironmentFile=`).

An undelivered page is not treated as success: the probe checks the sender's
exit status, logs `page for <unit> was NOT delivered`, fails the unit (which
fires its own `OnFailure=`), and leaves the counter armed so the next tick
retries.

The tick answers two questions, not one: *is the engine answering* (keyed on
`ROBOTHOR_LIVENESS_UNIT`) and *is the alert spool moving* (keyed on
`alert-spool-stuck`). Separate counters, because sharing one would let a
recovering engine reset the spool's count every tick. See
[When you will hear that the spool is stuck](#when-you-will-hear-that-the-spool-is-stuck).

### Probe it — do not trust the silence

```bash
# 1. A real outage must produce a real page (maintenance window, ~12 minutes):
sudo systemctl stop robothor-engine.service
journalctl -u robothor-liveness.service -f      # 1/3, 2/3, then "paging"
sudo systemctl start robothor-engine.service    # page should have arrived

# 2. A crash loop must not silence the pager:
for i in $(seq 8); do sudo systemctl start robothor-alert@probe-test.service; sleep 2; done
journalctl -u 'robothor-alert@*' --since '-5min' | grep start-limit-hit   # must be EMPTY
# exactly one page arrives — the rest are deduped by the sender's cooldown
```

## Engine alert severity routing

Application-level alerts go through `robothor/engine/alerts.py::alert()`:
`critical` pages Telegram immediately; `warning`/`info` are written as
`alert_digest` notification rows instead of paging. A page Telegram cannot
deliver goes to the fallback channels below; only when none of them delivers
is an `alert_fallback` notification row written, so the alert is not lost.

### Fallback channels for a page

Telegram is the primary pager. When it is not set up (no sender registered, or
no `ROBOTHOR_TELEGRAM_CHAT_ID`), or its send fails, the page is tried on each
entry of `ROBOTHOR_ALERT_FALLBACK_CHANNELS`, in order:

```bash
ROBOTHOR_ALERT_FALLBACK_CHANNELS="email:ops@example.com,slack:C0123456"
```

Each entry is `<channel>:<target>`: any channel `genus channel list` shows
(email, Slack, an armed plugin channel), and the address that channel sends to.
The first channel whose receipt is complete ends the attempt, so a second
address on its own is a backup and hears nothing while the first works. Start an
entry with `+` to send to it **as well as** the one before it:

```bash
ROBOTHOR_ALERT_FALLBACK_CHANNELS="email:ops@example.com,+email:owner@example.com,slack:C0123456"
```

Both addresses get every page Telegram did not deliver; Slack is tried only when
neither was delivered. `+` adds nobody to a page that Telegram delivered, so it
means nothing on the first entry, and the engine log says so.
A `+` entry that fails while the other delivers is logged and not retried. The engine log
says which channel delivered each alert:

| Log line | Meaning |
|---|---|
| `Alert <id> delivered via telegram` | The primary delivered; no fallback was tried |
| `Alert <id> delivered via email (fallback: the primary channel telegram is not configured)` | Telegram is not set up; the fallback delivered |
| `Alert <id> delivered via email (fallback: the primary channel telegram failed to deliver)` | Telegram was tried and failed (its own warning precedes this line) |
| `would have sent alert <id> via email (...)` | That fallback has no send credentials (its `health()` says it cannot send), so it was not called |
| `Alert <id> delivered via webhook (fallback: ...)` | No fallback channel delivered; `ROBOTHOR_ALERT_WEBHOOK_URL` accepted the POST |
| `Alert <id> reached no one: every alert channel failed (tried telegram, email, webhook)` | ERROR. Nothing delivered; an `alert_fallback` row was written for the next briefing |

After the fallback channels, a page that is still undelivered is POSTed to
`ROBOTHOR_ALERT_WEBHOOK_URL` when it is set (the same webhook
`alert(..., channel="webhook")` uses; JSON `{level, title, body, metadata}`,
any status below 400 counts as delivered).

### Every alert is a log line

Whatever its level and whatever happens to its delivery, every alert writes one
ERROR line first, so an instance with no alert channel at all still has the
alert in its logs:

```text
event=alert kind=tool_outage severity=critical subject=example_tool alert_id=3f2a9c1b7e44
```

`kind` is the alert's `kind=` argument, or the part of its title before the
first colon in `snake_case`; `subject` is the rest of the title, redacted. The
body is never logged. A repeat suppressed inside its cooldown writes no second
line, and an alert raised by benchmark traffic is logged at INFO with
`benchmark=true`.

An email fallback target must be an address, not a CRM person id: a person id
resolves through the database, and the alert that matters most is the one
about the database. For the same reason an alert to its configured email
target is sent even when the opt-out list cannot be read (the email channel
logs a warning); a readable list that flags the address still refuses it, and
every other email send still refuses with the list unread.

The email fallback counts the `gws` CLI as a transport only when it is
installed **and** signed in; a binary with no credential is ignored, so a
configured SMTP server is used instead, and `alerts.delivery` fails naming the
missing sign-in when there is no SMTP either. An alert whose first email
transport fails at send time (a revoked sign-in, say) is tried once on the next
one this instance has, and the engine logs which transport failed.

An alert raised with an `alert_id` and delivered once is not sent again for
the same id inside `ROBOTHOR_ALERT_COOLDOWN_SECONDS`. A repeat of an alert that
was **not** delivered is a retry, so it is never suppressed. Alerts raised
without an id are never suppressed.

`genus doctor --only alerts.delivery` reports each configured alert channel on
its own row (a configured webhook passes as "configured (not probed)", since a
probe would be a real POST) and fails with "no alert channel can deliver",
naming Telegram, `ROBOTHOR_ALERT_FALLBACK_CHANNELS` and
`ROBOTHOR_ALERT_WEBHOOK_URL`, when none of them can send, including when
nothing is configured at all. It
reads each fallback channel's `health()` and sends nothing. The check is
`recommended`: in a full run a failure marks the instance degraded on the
Health view without failing an install gate that asserts no `required`
failure, and `genus doctor --only alerts.delivery` exits 1 when it fails, so a
cron or a monitor can gate on it.

### `ROBOTHOR_ALERT_SELFTEST` must not page critical in production

`ROBOTHOR_ALERT_SELFTEST=1` makes the engine fire one alert shortly after
startup (`robothor/engine/daemon.py::_maybe_run_alert_selftest`). It fires at
`info`, so it lands as an `alert_digest` row and the operator agent surfaces it
on the next heartbeat. **Leave it at `info`.**

It has been wrong in both directions. At first the probe fired at `info` while
claiming to verify Telegram delivery end-to-end — which `info` cannot do, so it
was a probe that could not fail. Raising it to `critical` made it honest and
made it a pager: the engine restarts, so the flag paged CRITICAL on *every
start* — 52 pages in 7 days, none of them an incident. A self-test that trains
the operator to scroll past red costs more than the blind spot it closed.

What the probe proves is that `alert()` runs and reaches durable storage; the
row write is checked, not assumed, and a failure is logged at ERROR. It does
not prove Telegram delivery, and it is not supposed to. Those paths prove
themselves: `send_failure_alert.sh` verifies its send by HTTP status (a 401 is
not a delivery) and spools what it could not send, and the liveness watchdog
checks the sender's exit code. To confirm a page really lands, use the Verify
step at the top of this runbook — a deliberate, one-off `robothor-alert@manual-test`.

`robothor/engine/tests/test_alert_selftest.py::test_the_selftest_never_pages`
fails if the level goes back up.

### Who reads the digest

`robothor/engine/warmup.py` is the consumer. On the operator-facing agent's
heartbeat (`build_warmth_preamble`) and on its first interactive turn
(`build_interactive_preamble`) it reads unread `alert_digest` /
`alert_fallback` rows and renders them at the top of the preamble:

```
--- UNREAD ALERTS (3) ---
Warning/info alerts that did NOT page. Act on them, then clear each with
ack_notification(notificationId=...).
• 2h ago — [warning] Agent 'x' declares unavailable tools — id=<uuid>
```

Bounds: `MAX_ALERT_ROWS` (8) rows and `MAX_ALERT_SECTION_CHARS` (900) chars.
Overflow is announced, not hidden — the agent reads the rest with `get_inbox`.
An empty inbox renders nothing at all.

**Acknowledgement is verified, not assumed.** The preamble is hard-truncated at
`MAX_WARMTH_CHARS` *after* assembly, so a section that was built is not
necessarily a section that was delivered. `_ack_surfaced_alerts` acknowledges
only rows whose id literally appears in the final preamble text; anything the
truncation ate stays unread and comes back next run. This mirrors
`alerts.py`'s `delivered = bool(sent)`. The agent can also clear a row itself
with the `ack_notification` tool once it has acted on it.

### If the digest looks empty when it should not be

1. Confirm rows exist: `get_inbox(agentId="main", unreadOnly=true)`.
2. Confirm they are unread — a dashboard read (`mark_notification_read`) also
   takes a row out of the digest.
3. Confirm the operator agent's manifest declares at least one `warmup:` key;
   the runner only builds the cron preamble when it does. The interactive
   preamble has no such precondition.
