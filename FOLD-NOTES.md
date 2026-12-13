# Fold notes: `fold/agents-core`

A local QA integration branch. Never opened as a PR, never merged. This page is
for whoever merges the real PRs: what the fold had to change beyond a plain
merge, and which PR has to carry each change.

## Merge order used

`origin/main`, then: `feat/workflow-resume` (contains `feat/workflow-concurrency-key`),
`feat/task-due-event`, `feat/hook-payload-match`, `feat/model-registry-current-generation`,
`feat/gen-1215-agent-skill-list`, `feat/gen-1246-agent-shadow-mode`, `feat/shadow-hold-audit`,
`feat/gen-1248-crm-conversation`, `feat/gen-1249-agent-step-json`,
`feat/gen-1247-agent-step-untrusted`, `fix/app-dependency-advisories`,
`fix/gen-1281-task-tags-merged`, `feat/gen-1283-update-task-tags`,
`fix/gen-1287-finalizer-open-task`, `fix/effects-fence-reporting-tools`
(stacked on `feat/hook-payload-match`).

"Whichever merges second" below means: the PR that lands after the other one
named has the conflict, or the gap, and carries the change.

## Fold-only changes (each must be carried by a real PR)

1. **An agent step's `mode` survives a workflow resume** (`robothor/engine/workflow.py`).
   `_step_context()` writes `"mode": result.mode` and `_result_from_context()`
   rebuilds `mode=entry.get("mode")`. Without it `steps.<id>.mode` is lost when
   a resumed run rebuilds completed steps from the stored context.
   Carrier: whichever of `feat/gen-1246-agent-shadow-mode` and
   `feat/workflow-resume` merges second. If shadow mode lands first, the resume
   PR adds the key to its two helpers; if resume lands first, the shadow-mode
   PR drops its inline step-context dicts (main loop and parallel branches) in
   favour of the helpers and adds the key there.

2. **`escalate_case` in `OUTWARD_TOOLS`** (`robothor/engine/tools/constants.py`,
   `robothor/engine/tests/test_agent_shadow_mode.py`). Shadow mode lists it in
   `PENDING_OUTWARD_NAMES` until it is registered; its own drift test then
   demands the move. The fold moves it, leaves `PENDING_OUTWARD_NAMES` empty,
   renames `test_escalating_a_case_is_pending_outward` to `..._is_outward`, and
   gives `test_an_unregistered_pending_name_is_harmless` its own made-up pending
   name. Carrier: whichever of `feat/gen-1246-agent-shadow-mode` and
   `feat/hook-payload-match` merges second.

3. **A held call's audit target names the calling agent**
   (`robothor/engine/tools/dispatch.py`, `_audit_outward_held`):
   `target_of(name, args, agent_id=ctx.agent_id)`. `escalate_case`'s target is
   `{caseKey, agent}`; without the agent id the `agent.outward_held` row said
   `agent: ""`. Carrier: whichever of `feat/shadow-hold-audit` and
   `feat/hook-payload-match` merges second.

4. **The task-row stand-in carries a status** (`robothor/crm/tests/test_dal_task_assigned.py`,
   `_row()` gains `"status": "TODO"`). With the tag edit, a `tags` argument
   takes the locked status-and-tags read, which the stand-in did not answer.
   Carrier: whichever of `feat/hook-payload-match` and
   `feat/gen-1283-update-task-tags` merges second.

5. **A completed run also clears `cancelled`; a failed run's tags are merged**
   (`robothor/engine/task_completion.py`, `robothor/engine/tests/test_completed_run_keeps_task_open.py`).
   `FAILURE_TAGS` gains `"cancelled"`, which the task-tags-merged branch writes
   for a cancelled run. `test_failed_run_handling_is_unchanged` expects the
   outcome tags merged into the task's own tags in order, without duplicates,
   instead of replacing them, with `changed_by` set to the run's agent (the
   task-tags-merged branch passes it on the status write), and
   `test_case_tag_survives_a_failed_run_then_a_follow_up_run`
   loses its strict `xfail` (it passes once tags merge). Carrier: whichever of
   `fix/gen-1281-task-tags-merged` and `fix/gen-1287-finalizer-open-task`
   merges second.

Dropped since earlier rounds because upstream now carries them: the
tenant-scope pins for `escalation_recovery.verify` and `crm_ref_recovery.verify`
in `tests/test_cross_tenant_scope_callers.py`, and the test agents reading
messages without the untrusted-content wrapper.

## Cross-PR conflict resolutions

- **`feat/workflow-resume` x `feat/hook-payload-match`**
  (`robothor/engine/models.py`, `robothor/engine/workflow.py`, `docs/TOOLS.md`):
  `WorkflowTriggerDef` keeps both `max_concurrent_runs` and `match`;
  `parse_workflow` sets both; `docs/TOOLS.md` keeps the `followUpAt` section,
  then the `escalate_case` section.

- **`feat/workflow-resume` x `feat/gen-1246-agent-shadow-mode`**
  (`robothor/engine/workflow.py`): keep the resume side (`_step_context`,
  cursor and results bookkeeping, branch results recorded as each branch
  finishes); the shadow side's inline dicts go, and `mode` moves into the
  helpers (fold-only change 1).

- **`feat/hook-payload-match` x `feat/gen-1248-crm-conversation`** (effect layer):
  - `effects.READBACK_TOOLS`: `create_task`, `create_note`, `escalate_case`,
    `create_message`, `create_conversation`, `resolve_person_by_identifier`,
    `resolve_company_by_identifier`; `test_readback_tools_are_the_registered_verifiers`
    expects all seven.
  - `effect_tools._CORE_TARGET_KEYS`: both sets of entries.
  - `effect_tools.target_of`: the `escalate_case` branch first
    (`escalation_recovery.target`), then gen-1248's
    `if tool_name == "org_tool_write": return _core_target(...)`, so the CRM
    reference tools fall through to their declared keys. (Not
    `if tool_name in _CORE_TARGET_KEYS`: that would send the CRM tools to
    `_core_target`.)
  - `effect_tools.verifier`: `escalation_recovery.verify` for `escalate_case`,
    `crm_ref_recovery.verify` for the four CRM tools, then plugin specs.
  - `effect_tools.sweep`: `tools = sorted(plugin | crm_ref_recovery.TOOLS | {escalation_recovery.TOOL})`.
  - `effect_recovery.reconcile_unverifiable`:
    `AND (NOT (tool_name = ANY(%s)) OR {unreadable} OR tool_name = 'escalate_case' AND coalesce(target->>'caseKey', '') = '')`.
    `escalate_case` is NOT added to `READBACK_NEEDS`: that would cut a keyless
    escalation's fence to the short window instead of the documented day.

- **`feat/gen-1246-agent-shadow-mode` / `feat/workflow-resume` x `feat/gen-1249-agent-step-json`**
  (`robothor/engine/workflow.py`, `docs/AGENT_BUILDER.md`): the agent step sets
  both `result.mode` and `result.tool_output = _jsonb_safe(parse_sole_json_object(...))`;
  both imports kept; the doc keeps "When the engine stops mid-run" and
  "Reading fields from an agent step's answer".

- **`feat/gen-1247-agent-step-untrusted` x the others** (`robothor/engine/workflow.py`,
  `docs/event-bus.md`, `docs/AGENT_BUILDER.md`): both imports
  (`untrusted.wrap_untrusted`, then `workflow_resume`); one event-bus sentence
  naming the untrusted boundary, `concurrent`, `max_concurrent_runs` and
  `concurrency_key`; AGENT_BUILDER keeps the `match:` paragraph, then the
  untrusted-content paragraph.

- **`feat/gen-1283-update-task-tags` x `feat/task-due-event` x `feat/hook-payload-match`**:
  - `robothor/crm/dal.py` `update_task`: keep the `follow_up_at = NULL`
    clearing; drop the old `tags = %s` set (the tag edit writes tags now); keep
    hook-payload-match's `before` read, then gen-1283's locked
    status-and-tags read; after commit publish `task.assigned` and build
    gen-1283's result. The published tags are
    `(edit.tags if edit is not None else before["tags"])`, the tags as
    written, engine-owned ones included, not the raw `tags` argument.
  - `robothor/engine/tools/handlers/crm.py` `_update_task`: gen-1283's shape
    (`addTags` / `removeTags` / `allowDroppingEngineTags`,
    `_requires_human_update_denial`, `task_update_result`) plus task-due's
    `followUpAt` parsing before the call and `followUpAt` in the result.
  - `robothor/api/mcp.py` `update_task`: gen-1283's validation and result,
    with task-due's `followUpAt` parsing before the call.

- **`feat/workflow-resume` x `fix/gen-1287-finalizer-open-task`** (`docs/features/runtime-recovery.md`):
  both sections kept, workflow runs cut off by a restart first, then the
  task a run was started for.

- **`fix/effects-fence-reporting-tools` x `feat/gen-1248-crm-conversation`**
  (`robothor/engine/runtime/effects.py`, `begin`'s fence query): merged
  without a conflict. In the request, goal and budget scope a reporting tool
  skips other tools' unknown writes only:
  `(request_id=%s OR goal_id=%s OR budget_id=%s) AND (NOT %s OR tool_name=%s AND (%s OR target_key IS NULL OR target_key=%s))`.
  Its own earlier unknown call on the same target still fences it everywhere.
  gen-1248's unreadable-row clause and its parameters come later in the same
  query. `test_fold_seams.py` checks the placeholder count and the parameter
  order. No fold-only change.

## Two engine identities: workflow resume and task assignments

They coexist; neither reads the other's key, and the two ids never meet.

- Workflow resume (`robothor/engine/workflow_resume.py`): each
  `WorkflowEngine` takes `new_owner()` (`host:pid:uuid`), writes it to
  `workflow_runs.context._resume.owner`, and holds a Postgres advisory lock on
  `["workflow-owner", tenant, owner]` over a dedicated connection. Another
  engine treats a free lock as a dead owner: at once without HA, after
  `OWNER_GRACE_SECONDS` under HA.
- Task assignments (`robothor/engine/hooks.py`): each `EventHooks` takes a
  `boot_id` (uuid hex), records it in the `task.assigned` run key, and keeps
  `robothor:hooks:engine-alive:<boot_id>` in Redis (90 s TTL, refreshed every
  30 s, deleted on stop). A claim whose owner is not this engine and has no
  liveness key is dead at once.
- Different stores (Postgres advisory lock vs Redis key) and different
  records (workflow runs vs `task.assigned` agent runs). The daemon builds one
  `WorkflowEngine` and one `EventHooks`, so one process has two ids, each
  compared only inside its own mechanism. A workflow's agent steps run with
  trigger `workflow` and no assignment claim, and a `task.assigned` run is not
  a workflow run, so no run is owned by both.
- The one difference that shows: under HA a workflow run waits out the owner
  grace, while an assignment whose engine stopped cleanly is retried at the
  next sweep. A crashed engine's key lives up to 90 s, which plays the same
  role as the grace. Nothing in the fold needed changing.
- With `ROBOTHOR_RESUME_IN_FLIGHT` on (main, opt-in), the in-flight resume
  writes a new run row naming the one it continues
  (`runtime_context.resume_from_run_id`, from `run_identity`) and no task. The
  assignment sweep follows that chain and takes the claim over, so a resumed
  assignment run is not retried. Covered in `test_fold_seams.py`.
- A clean stop deletes the engine's liveness key at once, so the next engine
  counts its running claims at the start-up sweep, not after the 90 s TTL.

## Shadow mode and the reporting exemption

A shadow agent's outward call is held at the dispatch gate, before effect
admission, so the reporting exemption never applies to it. After an unknown
outcome, a held `escalate_case` is still held and audited
(`agent.outward_held` with `{caseKey, agent}`) and never executed. Live, the
same call gets past another tool's unknown write in the request or goal, while
that write itself stays refused. A reporting tool's own unknown call still
fences a repeat on the same target: for `escalate_case` the same case key
(another case goes through); `send_notification` has no target, so any earlier
unknown notification blocks the next.

## Seams worth a look (not changed in the fold)

- A task with a future `followUpAt` and an assignee publishes `task.assigned`
  at once, so the agent starts on a snoozed task. (The reverse, an agent
  snoozing its assigned task, now works end to end: the task stays open, its
  due event starts one run attached to it, and a repeat escalation of the
  case finds it. The one hold is a follow-up time still in the future when
  the run ends: a due run that sets a new one keeps the case open; one that
  only writes a status (`REVIEW`, `IN_PROGRESS`) is closed when it completes,
  so the next escalation of that case key opens a new task. A run on an
  untouched `TODO` task is closed too: `close_run_task` moves it to
  `IN_PROGRESS` first, which the DAL requires before resolving.)
- A JSON answer over 64 KB is stored as its truncation marker; after a resume
  later steps read the marker, though the agent-step doc says they read the
  whole object.
- A `json_object` request whose user text names "json" anywhere, including a
  workflow id in an untrusted wrapper's `source`, gets no JSON line.
- `feat/hook-payload-match`'s `_clear_failure_tags` in `hooks.py` is now
  redundant: the finalizer (`fix/gen-1287-finalizer-open-task`) clears
  `failed`, `timeout`, `cancelled`, `agent-failed` and the agent id on every
  completed run that has a task. Two writers, the same result; harmless.
- The assignment exhaustion and clearing code reads the tags, then replaces
  them; `update_task(add_tags=..., remove_tags=...)` would do it in one locked
  write.

`robothor/engine/tests/test_fold_seams.py` covers the seams the fold checked.
