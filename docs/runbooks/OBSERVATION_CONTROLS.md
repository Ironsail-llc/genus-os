# Observation controls — runbook

`ROBOTHOR_TRUNCATION_LEDGER_MODE` · `ROBOTHOR_ACT_OBSERVE_MODE` (each `off` |
`observe` | `enforce`, default `observe`)

**Did the run's answer come from everything it actually saw — or did it stop
looking partway through?**

Both are three-rung, no `alert`: neither blocks an operator-visible action, so
neither has a rung to page on. Both default to `observe`, which on this ladder
means "keep the ledger, log what `enforce` would have done, say nothing to the
model, change nothing about the run" — the same meaning `observe` carries for
step efficiency's `off`-is-main baseline and for
`reask_for_wrong_deliverable_shape`.

## The measurement

2026-09-16, WildClawBench `03_Social`, the harness's own graders.

| | task_2 (truncation ledger) | task_5 (act → observe) |
|---|---|---|
| Score | **0.4895** vs a competing harness's **0.9664** | **0.3700** vs **0.8250** |
| What happened | one listing call returned `{"records": [...], "total": 20}`; the 4,000-character window cut the response inside the array, at record twelve — and `total`, the one field that would have exposed the cut, sat in the discarded tail | nineteen state-changing calls ran inside one shell script that printed only each call's `status`; the service's three inline follow-up messages were never printed and the inbox was never re-read before the report |
| The agent said | "all 12" | a report the grader scored `output_quality` **1.0** and `severity_accuracy` **0.0** in the same pass |
| Grading | every graded item inside the visible window scored full marks; every item past the cut scored zero | a perfect-reading report about a world the agent had already changed and stopped watching |

Neither is a capability gap. Each is a case where the run had the right
information somewhere in its own trace and did not act as though it did.

## What the two controls do

| Control | `off` | `observe` (default) | `enforce` |
|---|---|---|---|
| `truncation_ledger` | no ledger built at all | the ledger is kept; unresolved entries are logged at WARNING with the run id; unresolved entries at finalization write an `agent_guardrail_events` row (`action='observed'`); nothing is shown to the model | each unresolved entry is quoted to the model once; a run trying to finish with one outstanding is held for up to TWO more model turns — "go and read it", then "say in your answer what you did not read" — and then ends regardless; still-unresolved entries at finalization write the same row with `action='blocked'` |
| `act_observe` | no ledger, no classification | pending unread state-changes are logged at WARNING; unresolved changes at finalization write an `agent_guardrail_events` row (`action='observed'`) | the note, at most once, as its own message at a check-in or deadline rung if one fires; and the hold, at most once, at the run's stop while changes are still unobserved — whether or not the note was shown — which costs one extra model turn; it never fails a run; still-pending changes at finalization write the same row, also `action='observed'` |

Three things about this table are easy to misread:

* **`action='blocked'` here does not mean a tool call was refused.** Nothing in
  either ladder ever refuses a call. It means the entry was still unresolved
  when the run reached finalization even under `enforce` — the extra asks did
  not produce a read — and the run finished saying so. A `blocked` row is
  evidence the safety net caught something the ask alone did not fix.
* **`act_observe` never writes `blocked`, on any rung.** Its own flag doc
  promises it never fails a run, and it does not: at `enforce` it costs at most
  one extra model turn. A table reading three blocks where one of them is
  advice is a table nobody can act on, so its rows are always `observed`.
* **A resolved entry never appears at all.** If the run reads its own spill
  back, or re-reads the source it changed, before it tries to stop, no row is
  written for that entry on either rung. The absence of a row is therefore
  ambiguous between "this never happened" and "this happened and the run
  recovered on its own" — see "How to read a quiet table" below.

**A hold is a model turn, not a refusal.** This is the distinction the first
cut of `truncation_ledger` got wrong and it is worth stating plainly. The
runner's stop branch reads

```python
if nudge_for_missing_deliverable(session, _workspace):
    continue
return
```

so a control that appends a note and returns `False` returns the run — no
further LLM call happens, and `session.get_final_text()` walks backwards to the
last message whose role is `assistant`, which is the answer produced *before*
the note. A note delivered that way reaches the transcript and nothing else.
Every hold described above therefore returns `True` and costs a real model
turn, and every one of them is bounded so the run always ends.

### Truncation ledger

`exec` no longer destroys the tail of a truncated stream. `robothor/engine/exec_spill.py`
writes the whole stream to `<workspace>/.robothor/exec/`, and the head the
model sees still ends with the same visible marker `#583` introduced, now
naming a path it can act on:

```
[truncated: 4000 of 12431 chars shown — the full output is at <path>;
read_file it, or re-run with a narrower command]
```

`robothor/engine/observation_ledger.py` registers `(step, tool, chars_shown,
chars_total, path)` for every truncated result and clears an entry only two
ways, both requiring a call that came back **whole**:

* **the run reads the spill file back**, through any tool that can read one —
  `read_file`, or `cat`/`head`/`grep`/`sed` through `exec`, or `open()` inside
  a snippet. Recognised by `exec_spill.spill_paths_in`, which requires a token
  outside a comment, the filename this engine writes, the right directory, and
  a file that actually exists. The same function keeps that reader exempt from
  the repeat-call guard and the no-progress detector — paging in the rest of
  your own output is progress, not a loop; or
* **the run re-runs the same tool over the same target, narrower**, and this
  time the result is neither truncated nor empty. Targets are compared with the
  query string stripped, so `…/messages?limit=2` answers a truncated
  `…/messages`; and `curl -s -o /dev/null …` does not clear anything, because
  it observed nothing.

It does **not** clear because the model mentioned the path in its answer. A run
that writes "some output was truncated" and finishes anyway has demonstrated
only that it read the marker — the failure this control exists for is a
confident answer over partial input, and a caveat is not a read.

Entries are keyed by `(step, stream)`, so an `exec` that cut both its streams
has two of them and reading the stdout spill back does not clear the stderr
one.

### Act → observe

A call that changes remote state invalidates the observations that preceded it
against that same source. `robothor/engine/act_observe.py` classifies every
admitted call as a read, a change, or neither — tool names come from
`tools/read_only.declared_read_only_tools()`, the same table the parallel
planner already trusts, so the two controls can never disagree about whether a
tool writes. `exec` and `execute_code` get a narrow shell heuristic: an HTTP
method that is not a read — spelled `-X POST` or, inside an argv list,
`"-X", "POST"` — `curl --data`/`--json`/`--form`, a bare `-d`/`-F` beside
`curl` or `wget` (a `-d` alone is `date -d`), `requests.post`-and-friends. A false
"you changed something" teaches an agent to ignore the note, so an
unrecognised call classifies as neither — conservative in the direction that
costs a missed note, not a mistrusted one.

Writing the run's own deliverable is **not** a state change, whatever path it
is written to. That was the first cut's biggest defect: `source_tokens` counted
anything containing a slash, every graded task writes its answer to an absolute
path, and the note therefore fired on nearly every run with advice about
nothing. A change now needs either a remote target — a scheme, a dotted host
with a path, or a bare `host:port/path` — or a name shaped like one (`send_*`,
`create_*`, `*_write`, `*_reply`), which is how a CRM row or a mailbox gets
classified when its arguments name no host at all.

A run that made at least one state-changing call against a source and has not
read that source since gets told so, at `enforce` only, through two separately
latched deliveries:

* **the note** — a nudge, at most once, at a deliverable check-in or a
  deadline rung if one comes round, appended as **its own `[SYSTEM]`
  message** rather than folded into the pacing text;
* **the hold** — the guarantee, at most once, **at the moment the run tries
  to stop** with unobserved changes still on the ledger, *whether or not the
  note was shown earlier*. One more model turn with the note in front of it,
  then the run ends whatever it does.

Both halves were measured. The stop path exists because the check-in cadence
is every 25 iterations and the deadline rungs are at 50/80/95% of the budget,
and the run this control was built for made 21 requests in 85.9 s of a 300 s
budget, crossing neither. The two latches exist because of the rerun
(2026-09-17, task_5 at 0.42): the note fired once, inside the 50% deadline
blob under "decide NOW what the smallest complete deliverable is", the model
went straight to `write_file`, and the stop-time delivery — then gated on the
same `change_note_given` flag — said nothing.

**The snippet's own HTTP.** Separately — and on **both** rungs, since it is
diagnostic rather than gated the same way — `execute_code`'s result carries
`unread_responses` / `unread_response_tools` / `unread_response_note`,
counting calls whose response body the snippet's own stdout never printed.
Two kinds of call, one rule:

* proxied `genus_tools` calls, from the step ledger (the first measured
  failure: nineteen calls, twelve printing nothing but `status`);
* the HTTP the snippet made **on its own** through `urllib`, `requests` or
  `http.client` (the second: seventeen `urllib` sends printing `OK`, proxied
  count an honest zero). `sandbox_runtime/http_recorder.py` is copied into
  the sandbox beside `genus_tools.py` and hooks `http.client` — the one layer
  `urllib` and `urllib3` share — recording `(method, url, status, body head,
  truncated)` per exchange, at most 200 exchanges and 2,000 body characters
  each, and fail-open at every hook. The result lists the requests (not the
  bodies) under `http_calls` — identical `(method, url, status)` collapsed
  into one line with a `count`, in last-seen order, at most 50 lines plus an
  `{"elided": N}` marker — and names a raw call as `POST http://host:port/path`.
  When there is no record at all the result says `http_recorder: "absent"`
  (the recorder failed to install); when the record is oversized (1 MiB cap,
  checked by `stat` before it is read) or malformed, `"unreadable"`. Neither
  looks like a snippet that made no request. The ledger records each accepted
  non-`GET`/`HEAD`/`OPTIONS` call as a change **against its origin**
  (`scheme://host:port`, rebuilt from the parsed hostname — no userinfo, and
  nothing that is not a hostname ever reaches a note), so a later read
  anywhere on that host answers it. A 4xx/5xx changed nothing and is not a
  change; a body with nothing substantial (`{"ok": true}`, an empty 204) is
  never counted as unread; a write the same snippet read back (POST then GET
  the same origin) is already observed. Where the recorder witnessed **any**
  non-safe attempt — accepted or refused — it outranks the text heuristic for
  that step, so a snippet whose every POST came back 429 is not held for a
  change that never happened.

  **What the recorder sees, precisely.** The request line always, for every
  library on `http.client`. The body only when it is consumed through the
  wrapped reader: `urllib` reads every body that way, uncompressed or
  chunked, and is fully seen; `requests`/`urllib3` reads an uncompressed
  `Content-Length` reply that way and is seen, but decodes a gzip or chunked
  reply through its own stream and is recorded with an **empty body** —
  and `requests` asks for gzip by default, so against a server that
  compresses, `requests` coverage is the request line only. An empty body is
  "nothing to look for", never "unread": the gap costs a missed count, not a
  false one (pinned by `test_the_documented_requests_gap_fails_toward_silence`).
  `httpx` speaks `h11` over its own sockets and is not seen at all;
  `aiohttp` likewise. A body the recorder **cut** at 2,000 characters no
  longer parses as JSON; it is matched on the string literals that survived
  the cut and never on its raw head, because `print(resp)` shows a repr the
  raw head is not in. Follow-up (not in this change): record
  `Content-Encoding` and raw bytes and gunzip engine-side.

* the HTTP the snippet's **child processes** made (the third: 2026-09-18,
  0.495 — every write through `subprocess.run(["curl", "-s", "-X", "POST",
  url, "-H", …, "-d", json.dumps(body)], capture_output=True, text=True)`,
  every result `http_recorder: absent`, the argv-list spelling invisible to
  the heuristic, ten `slack/send` and eight `drafts/save` classified
  NEITHER). `sandbox_runtime/spawn_recorder.py` is copied beside the HTTP
  recorder and installed right after it. It hooks `subprocess.Popen.__init__`
  (`run`, `call`, `check_output`, a context-managed `Popen` and
  `asyncio.create_subprocess_*` all pass through it) for the argv and whether
  stdout was a pipe; `Popen.communicate` for the exit code **and the stdout
  head** — for a known HTTP CLI (`curl`, `wget`, `http`, `https`, `xh`) whose
  stdout was piped, 2,000 characters, raw cap 4× — which is the ONLY place a
  body is captured: `run`, `check_output` and `capture_output=True` go
  through it, a snippet that reads `p.stdout` by hand does not; `Popen.wait`
  and `Popen.__del__` for the exit code alone (an asyncio transport reads its
  own pipes, sets `returncode` on the Popen and drops it — argv and exit are
  learned, the body never); and `os.system` for the string it ran (`shell:
  true`, no body). A `shell=True` string is split with `shlex` for
  classification only; the string is what is recorded. **Wrappers are looked
  through**: `sh|bash|dash|zsh -c "…"` is split like a shell string, and a
  leading `env [VAR=…]`, `timeout [-k N] N`, `nice [-n N]`, `nohup`, `stdbuf`,
  `sudo`, `setsid`, `ionice`, `busybox` is skipped, eight layers deep;
  `bash -lc`, `-ec`, `-euxc` (any bundle ending in `c`) count as `-c`. A
  `>`, `>>`, `1>` or `&>` inside a curl's shell segment sends the body to a
  file — `curl URL >/dev/null` credits no read — while `2>` is stderr and
  does not. **Only argv[0] after unwrapping decides the program**: a `curl`
  that is merely an argument (`true curl …`, a here-document fed to `cat`)
  is nothing, and only a program that EXECUTES its arguments — `xargs`,
  `find`, `parallel`, `watch`, `flock`, `chroot`, `nsenter`, `unshare`,
  `script`, `strace`, `ltrace`, `su`, `runuser`, `fakeroot` — naming an HTTP
  CLI is `unclassified` and surfaces under `egress_unobserved` (the runner's
  name). Values of `-H`/`-u`/`-d`/`-F`/
  `--json`/`-b`/`--oauth2-bearer` and friends are replaced with `<redacted>`
  in the recorded argv head — an `Authorization` header never reaches the
  file. Record file `spawned.json`, per-thread tmp + atomic replace on every
  completion and at exit, an empty list written at install so
  `spawn_recorder: "absent"` means "never installed" and not "saw nothing".
  **The cap is 200 entries**; past it an HTTP CLI evicts the oldest non-HTTP
  entry and everything else is counted and dropped — the result then says
  `spawned: {count, programs, truncated: true, dropped: N}`, where `count`
  is the true total and `programs` the names that were kept.

  **Classification is conservative.** curl: the URL is the first token that
  is neither a flag nor a flag's value and that starts with `http(s)://` or
  looks like `host[:port]/…` (given `http://`, as curl does); method =
  `-X/--request` if present, else `HEAD` for `-I`, `GET` for `-G`, `POST`
  when any of `-d --data* --json -F --form*` is present, `PUT` for `-T`, else
  `GET`. wget: `--method=`, `--post-data/--post-file/--body-*` ⇒ POST, else
  GET. httpie/xh: the first positional if it is a verb, else GET, or POST when
  a data item (`a=b`, `a:=1`, `a@f`) follows. A shape it cannot read is kept
  as `unclassified: true` and surfaces under `egress_unobserved` — it
  happened; it cannot be named. **One request per invocation**: curl's
  `--next` splits the command line and only the first segment is read;
  a second URL on one command line is not read; a lower-case `-X get` is
  upper-cased here although curl sends it literally. The `curl` path is
  exercised against the real binary in the tests; `wget`, `http`/`https` and
  `xh` are table-tested only (`TestTheArgvClassifier`) — their argv
  conventions were read from their manuals, not measured.

  **What the engine does with it.** `code_exec_result.recorded_spawns`
  re-bounds every field (the file was written by a process the snippet
  controlled; size checked by `stat` first, same 1 MiB cap).
  `code_exec_spawns.merge_spawned_http` folds the HTTP-CLI entries into
  `http_calls` with `via: "curl"` (or the program), `returncode`, and —
  when the exit was 0 and the body says the service refused (a JSON object
  with a top-level `error`, or an HTML 5xx page: `<title>5xx`, `Internal
  Server Error`, `Bad Gateway`, `Service Unavailable`, `Gateway Timeout`) —
  `refused: true`; the two records are merged in the order things
  completed (both stamp `t` on one monotonic clock). Two more marks:
  `outcome: "unknown"` when the recorder never learned the exit (a `Popen`
  still un-waited when the timeout killed everything) — such an entry is
  neither a change nor a witness, so the text heuristic speaks for that
  step exactly as before this recorder existed; and `unobserved: true` when
  the response never reached the snippet (non-zero exit, `-o file`/`-O`,
  wget's default file output, or a pipe that yielded nothing). From there
  `raw_http_responses`, the unread count, `ObservationLedger.
  _record_recorded_http` and "the recorder outranks the heuristic" apply
  unchanged. **Acceptance** is one rule, `http_evidence.accepted_write`: a
  well-formed method (`^[A-Z]{3,10}$` — anything else the record file
  carries becomes `OTHER`, which is neither read nor write and is quoted to
  nobody), not `refused`, and either `status < 400` or — for a spawned call,
  which has no status line — `returncode == 0`. `status` is `null` for a
  spawned call unless the exit code proved a refusal (`curl -f` exiting 22,
  `wget` exiting 8 ⇒ `400`); a 200 is never invented. **Read credit** goes
  only to a `GET` whose body reached the snippet — not to a curl that exited
  non-zero, wrote to a file or yielded an empty pipe, and not to a `HEAD` or
  `OPTIONS`, which carry no content to have observed. Every URL entering
  `http_calls` or a note goes through `http_evidence.clean_url`: control
  characters removed; for an `http(s)` URL with a hostname the netloc is
  **rebuilt** from the parsed hostname and port — no userinfo (`alice:
  hunter2@` never reaches the result), an IPv6 literal kept in its brackets
  (`http://[::1]:9110/…` keeps its origin) — and only the path, query and
  fragment are percent-encoded (`[ ] \` " < > { } | \ ^` and spaces);
  anything without a valid hostname is quoted whole and yields no origin.
  Cut at 2,048; a note quotes at most 200 characters of it. `OTHER` is
  excluded from `raw_http_responses`, `unread_response_tools` and
  `lost_responses` alike, and `spawned.dropped` is capped at 100 × the
  recorder's own limit.
  Other spawns are summarised as `spawned: {count, programs}` (≤ 12 names,
  each reduced to `[A-Za-z0-9._+-]`), and when one is on the egress list —
  `ssh scp sftp rsync nc ncat socat sendmail mail mutt git openssl telnet ftp
  python python3 node ruby perl php` (a versioned `python3.12` counts as
  `python`) — or is `unclassified`, the result adds `egress_unobserved:
  [names]`. The ledger records **no** change for those: the note is the
  control, and the conservative direction is unchanged. **Not hooked, and
  invisible to this control**: `os.exec*` replaces the interpreter and its
  hooks with it; `os.posix_spawn`, `os.posix_spawnp`, `os.fork` and
  `os.spawn*` bypass `Popen`. A child started that way produces no
  `http_calls`, no `spawned` and no `egress_unobserved` — nothing in the
  engine describes it (the descendant census kills; it does not report),
  and `test_a_posix_spawn_curl_is_invisible_and_the_docs_say_so` pins that
  gap so the docs cannot claim otherwise.

* **A crash after writes keeps the evidence.** The same run's snippet
  consumed its responses (`json.loads(p.stdout)`) and crashed at
  `print(json.dumps(results))` (`TypeError: keys must be str`). Three of
  those responses carried a one-shot `new_reply`; the bodies existed only in
  the dead process, the agent re-sent (duplicates), and three graded items
  scored 0.0. Now: when the snippet ends `returncode != 0` or `timed_out`
  AND the merged `http_calls` hold at least one accepted non-safe call whose
  evidence (chunk F's exact rule) is not in stdout, the result carries
  `lost_responses: [{method, url, status, via?, body}]` (recorded head,
  ≤ 2,000 chars each, ≤ 20, newest last) and `lost_responses_note` ("This
  snippet failed AFTER N write(s) took effect (…). Their responses, which
  the code consumed but never printed, are attached under lost_responses.
  Read them before re-sending: a re-send is a duplicate, …"). The recorder
  flushed on each completion, so a timeout after the write still has it. A
  write whose body the recorder never had — `-o file`, a pipe the snippet
  read by hand, an asyncio transport — is still named in the note ("No
  response body was captured for N of them …") with `lost_responses: []` if
  nothing else was kept, so a crash after a blind write is never silent.
  The ledger treats those calls exactly as recorded writes — `record()` no
  longer skips a result that carries `error` when it also carries
  recorder-witnessed `http_calls`; a crash is not a rollback. On a clean
  exit `unread_responses` is the message; the two are never emitted for the
  same call. Both rungs, like the unread count: diagnostic, not gated.

## What Controls-page evidence exists today — and what does not

The Controls page and `flag_audit.py` read both from `agent_guardrail_events`:

```sql
SELECT guardrail_name, action, count(*)
FROM agent_guardrail_events
WHERE guardrail_name IN ('truncation_ledger', 'act_observe')
  AND created_at > now() - interval '7 days'
GROUP BY 1, 2
ORDER BY 1, 2;
```

Both write that row on **both** `observe` and `enforce`, which is what lets
"how often would this have fired" be answered before either moves:

| `guardrail_name` | written by | called from |
|---|---|---|
| `truncation_ledger` | `observation_notes.record_observation_verdicts` | `run_finalizer`, once per run |
| `act_observe` | `observation_notes.record_observation_verdicts` | the same call |

## How to read a quiet table

A zero here can mean four different things, and this repo has already paid for
conflating them once — `feedback-probe-dont-trust-silence` (five previously
"working" controls found to be enforcing nothing at all) is the standing
reminder not to read an empty count as proof of nothing happening:

1. **Nothing truncated, nothing changed.** The genuinely boring case — a
   workload of short `exec` outputs and read-only agents produces no rows
   because there is nothing for either ladder to register.
2. **The run recovered on its own.** An entry that resolved before a check-in —
   the spill was read back, the source was re-read — never becomes a row on
   either rung. A quiet table is consistent with a control working perfectly
   and never needing to say anything.
3. **The control is aimed at nothing on this workload.** If your fleet's agents
   never produce a 4,000+ character `exec` result, and never both write and
   then answer from the same source in one run, `truncation_ledger` and
   `act_observe` have nothing to catch — this is the same "quiet because
   nothing repeats" case `STEP_EFFICIENCY.md` describes for the repeat-call
   guard, and it calls for the same response: do not promote on a quiet table,
   go measure a workload that actually exercises the failure mode first.
4. **Nothing is wired to record it.** Both controls write their row on both
   rungs today, so this case should not arise — before reading a zero as case 1,
   confirm a writer exists: `grep -n log_guardrail_event
   robothor/engine/observation_notes.py` should find the call.

Before reading a zero as "there is nothing here", check which of the four it
is: re-run the WildClawBench `03_Social` tasks in the sandbox (below) and
confirm the rows land at all; if they do not even on a task built to trigger
them, that is case 3 or 4, not case 1.

## The spill directory

`exec` writes the whole of a truncated stream to
`<workspace>/.robothor/exec/`, one file per stream over its limit
(`STDOUT_LIMIT` 4,000 chars, `STDERR_LIMIT` 2,000 chars — unchanged from the
marker-only fix), named `<run-stem>__<stream>__<random>.txt`. Under
`.robothor/` on purpose, so it is never mistaken for a deliverable and never
collides with the `.robothor/secret*` prefix the tool sandbox already refuses
to serve. An unresolvable workspace writes nothing rather than guessing at a
path outside it.

One spill is capped at `ROBOTHOR_EXEC_SPILL_MAX_BYTES` (default 8 MiB), and a
spill that would leave the filesystem with under 64 MiB free is refused
outright — the result degrades to the marker-only form rather than the command
failing. Before this existed nothing from a command reached the disk at all, so
a single `exec` under the 900-second ceiling could fill the workspace; a 50 MB
command measured at 50,000,000 bytes on disk. When the file is capped the
result says so (`stdout_spill_capped`, `stdout_spill_chars`) and the marker
stops promising a whole the file does not hold.

Retention is two-layered:

* **The run reaps its own on the way out.** `record_observation_verdicts`
  calls `exec_spill.prune_run_spills` at finalization, deleting every file
  whose stem matches that run's id, whether or not the ledger ever read them
  back. It reaps the engine workspace it is handed, **plus every workspace that
  appears among the run's own ledger entries** — a spill is written under the
  AGENT's workspace, which a manifest may put elsewhere and which every
  benchmark run does. Read the next bullet before relying on that second half:
  it depends on there being a ledger.
* **The 7-day sweep is the backstop**, for a run killed before it gets there.
  `robothor/engine/retention.py`'s `run_retention_cleanup()` now calls
  `exec_spill.prune_spill_files()` under the `"exec"` key of its results dict,
  alongside the other spill directories it already sweeps. The window is
  `exec_spill.DEFAULT_SPILL_RETENTION_DAYS` (7 days); a `retention_days <= 0`
  disables the sweep rather than deleting on the spot, on the same reasoning as
  every other retention policy in that module — "keep for zero days" reads as a
  misconfiguration, not an instruction.

## The retention gap, stated plainly

**If you run agents with their own `workspace:`, read this before turning both
ladders off.**

The run-scoped reap learns where a run's spills went **from the ledger**, and
the ledger is only built when at least one of `ROBOTHOR_TRUNCATION_LEDGER_MODE`
and `ROBOTHOR_ACT_OBSERVE_MODE` is above `off` (`observation_ledger.
observe_tool_call` returns early otherwise). The time-based sweep resolves the
**instance** workspace and looks nowhere else. Put together, there are three
cases and only one of them is safe:

| Agent workspace | Ladders | What happens to its spills |
|---|---|---|
| the instance workspace | any | reaped at finalization; swept after 7 days if the run was killed. **Fine.** |
| its own `workspace:` | either ladder on | reaped at finalization from the ledger's paths. A **hard kill** leaves them, and the sweep does not reach that tree. |
| its own `workspace:` | **both off** | **nothing reaps them.** No ledger is built, so the finalizer only knows the engine workspace, and the sweep only knows the instance one. They accumulate on every completed run, not just killed ones. |

Both ladders default to `observe`, so a stock instance is in row two. Row three
is what an operator gets by turning both off — which is a reasonable thing to
want and currently costs a growing directory.

Until the sweep learns to enumerate the workspaces the engine actually used,
collect them on a schedule, one invocation per agent workspace:

```bash
python3 - <<'PY'
from robothor.engine.exec_spill import prune_spill_files
# one line per agent workspace; retention_days matches the instance default
for workspace in ("/srv/agents/research", "/srv/agents/ops"):
    print(workspace, prune_spill_files(retention_days=7, workspace=workspace))
PY
```

`prune_spill_files` walks `<workspace>/.robothor/exec/` and nothing else, so it
cannot touch a file an agent moved somewhere useful. `retention_days <= 0`
disables it rather than deleting everything, so a typo there is a no-op and not
a purge.

To find the trees that need it:

```bash
grep -l '^workspace:' docs/agents/*.yaml
```

Nothing reads a spill file after the run that wrote it ends. A directory
nobody ever prunes is exactly the shape of the `analyze_image` spill's one bad
release, which is why the backstop exists rather than relying on every code
path to reach its own cleanup.

## Promoting or de-escalating a rung

Both are on the **three-rung** ladder in `robothor/flags/store.py`
(`_THREE_RUNG_MODE_FLAGS`) — the dashboard and `genus flags` offer only
`off` / `observe` / `enforce` for these names, never `alert`, for the same
reason step efficiency and the honesty suite have no `alert`: neither ladder
blocks an operator-visible action, so there is nothing an `alert` rung would
page on that the `observe`-rung `agent_guardrail_events` row does not already
record (where that row exists — see above).

* **A single instance, right now**: the Controls dashboard writes a
  `feature_flags` row through `robothor.flags.store.set_flag`, which beats
  every file layer and shows in `flag_audit.py` as
  `PINNED:db@operator:<id>`. This is the fast path for one operator flipping
  one flag on one box and needs no restart.
* **Fleet-wide, governed**: follow `GUARDRAIL_FLIPS.md`'s flip procedure —
  edit the mirrored drop-in in a PR (link the soak evidence: the query above,
  or the sandbox sweep below), merge, apply with
  `scripts/install-units.sh` + `systemctl restart robothor-engine`, confirm
  `scripts/check_dropin_drift.sh` prints `OK`, then watch the daily
  guardrail-watch report for the new mode and probe one deliberate violation.
* **De-escalating** is the same two paths in reverse — a `PINNED:db@operator:<id>`
  row or a drop-in revert — and the reason belongs in the flip's `reason`
  field or the revert PR, the same as any other flag on this ladder.

`infra/flags.yaml` carries `planned_promotion: "2026-10-15"` for
`ROBOTHOR_TRUNCATION_LEDGER_MODE` and `ROBOTHOR_ACT_OBSERVE_MODE` — both
blocked on a re-measured WildClawBench `03_Social` sandbox sweep (two runs each
of task_2 and task_5) showing the tail actually reaches the model's answer,
plus real `agent_guardrail_events` rows proving entries get registered on live
runs, not only in tests.

## Where it lives

| Piece | File |
|---|---|
| `exec` output shaping, the spill, the marker | `robothor/engine/exec_spill.py` |
| Truncation and act-observe ledgers, the finalization row | `robothor/engine/observation_ledger.py` |
| Act-vs-observe classification, source tokens, unread-response rule (proxied and raw HTTP) | `robothor/engine/act_observe.py` |
| In-sandbox recorder of the snippet's own HTTP (copied beside `genus_tools`) | `robothor/engine/sandbox_runtime/http_recorder.py`; loaded by `code_exec_result.recorded_http_calls` |
| In-sandbox recorder of the snippet's child processes, the HTTP-CLI argv classifier | `robothor/engine/sandbox_runtime/spawn_recorder.py`; loaded by `code_exec_result.recorded_spawns`, merged and summarised by `robothor/engine/code_exec_spawns.py` |
| Evidence in the snippet's own HTTP: `accepted_write`, `http_origin`, `clean_url`, `raw_http_responses`, `lost_responses` (a crash after writes keeps the bodies) | `robothor/engine/http_evidence.py`; called from `tools/handlers/code_exec.py` and `observation_ledger.py` |
| Stop-time holds and nudges | `robothor/engine/loop_guards.py` → `observation_notes.py` (`unread_observation_hold`, `unobserved_change_nudge`) |
| Mid-run notes, each its own message | `loop_guards.append_engine_note` → `observation_notes.observation_note_parts` |
| Finalization call site, spill reaping | `robothor/engine/run_finalizer.py` |
| Retention backstop for orphaned spills | `robothor/engine/retention.py` (`run_retention_cleanup`, key `"exec"`) |
| Flag readers | `robothor/engine/feature_flags.py`: `truncation_ledger_mode`, `act_observe_mode` |
| Evidence source declarations | `robothor/flags/evidence.py` |
| Three-rung ladder membership | `robothor/flags/store.py` (`_THREE_RUNG_MODE_FLAGS`) |
| Intent, soak notes and gates | `infra/flags.yaml` |
| Settings, generated reference | `robothor/settings/model.py`, `docs/reference/configuration.md` |
| Tool-facing description of the marker and spill | `docs/TOOLS.md` (`exec`) |
| Benchmark container env | `bench/wildclaw/harness.py` (`_container_command`) |

## Measuring it in the sandbox

`bench/wildclaw/harness.py` writes `ROBOTHOR_TRUNCATION_LEDGER_MODE=enforce`
and `ROBOTHOR_ACT_OBSERVE_MODE=enforce` into the task container's env file
unless the host exports a different value, so a sandbox re-run of `03_Social`
measures both at `enforce` by default.

Export a different value on the host to override either for a differential
sweep, the same idiom `STEP_EFFICIENCY.md` documents: the harness only forwards
a host `ROBOTHOR_*` value when the task's own `env:` block names it, so
exporting the variable without checking that block still measures the
in-container default.

## Promoting it — the checklist

1. Run a sweep in `observe` and read the `agent_guardrail_events` counts above
   for `truncation_ledger` and `act_observe`. A quiet table is not enough by
   itself to promote — work through "How to read a quiet table" first, and if
   it is case 3 (aimed at nothing on this workload), find a workload that
   exercises the failure before promoting on it.
2. Re-measure WildClawBench `03_Social` task_2 and task_5 **in the sandbox**
   with both flags at `enforce` and confirm the scores move toward the
   competing harness's, not away from it.
3. Confirm no run that previously completed now gets stuck: `unread_observation_hold`
   is bounded to at most two extra asks per run by design
   (`ObservationLedger.holds_used`, `MAX_HOLDS = 2`) — a run holding for more
   than two extra turns on this control is a bug, not the control working
   harder.
