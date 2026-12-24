# A2A v1.0 Protocol

Genus OS implements the Agent-to-Agent (**A2A v1.0**) protocol for durable,
multi-turn, artifact-producing delegation between agents. Every task is
persisted in PostgreSQL under row-level security (`a2a_tasks`, `a2a_messages`,
`a2a_artifacts`), streamed over HTTP+SSE, and mirrored onto the `a2a` Valkey
event stream so asynchronous callers can wake up on state transitions.

## Enabling A2A on an Agent Manifest

A2A exposure is opt-in per agent via the `a2a:` block in the agent's YAML
manifest (`docs/agents/<id>.yaml`):

```yaml
tools_opt_in:
  - a2a_reply        # opt-in: lets this callee pause a task with TASK_STATE_INPUT_REQUIRED

a2a:
  exposed: true
  visibility: local          # local | federation | public
  accepts_from: []           # empty = any local caller; otherwise allowlist of agent ids
  skills:
    - id: summarize-report
      name: Summarize Report
      description: Produce a concise executive summary from structured input.
      tags: [summary, analysis]
      input_modes: [text/plain, application/json]
      output_modes: [text/plain, application/json]
      examples:
        - "Summarize this week's operational metrics"
```

Because `a2a_reply` is an opt-in tool (`OPT_IN_TOOLS`), any exposed callee that
may pause a task with `TASK_STATE_INPUT_REQUIRED` must be granted it: if the
manifest declares a non-empty `tools_allowed` list, include `a2a_reply` in
`tools_allowed` (`tools_opt_in` is ignored when `tools_allowed` is set);
otherwise add `tools_opt_in: [a2a_reply]`. The dispatcher only injects the
`a2a_reply` prompt hint when the tool is offered to the callee.

If `a2a.skills` is omitted or empty, the AgentCard compiler synthesizes a
default skill from the agent's `id`, `name`, `description`, and `department`.

## Wire Format & Task State Machine

All wire objects follow **A2A v1.0 ProtoJSON** (`camelCase` JSON keys, explicit
`TASK_STATE_*` / `ROLE_*` enum values, and implicit-member `Part` objects with
`text`, `data`, `url`, or `raw` — without the legacy `kind` discriminator).

Valid lifecycle states:

| State | Category | Meaning |
|---|---|---|
| `TASK_STATE_SUBMITTED` | Active | Accepted and persisted; callee run queued |
| `TASK_STATE_WORKING` | Active | Callee agent is actively executing |
| `TASK_STATE_INPUT_REQUIRED` | Interrupted | Callee requested additional input via `a2a_reply` |
| `TASK_STATE_AUTH_REQUIRED` | Interrupted | Additional authorization is required before continuing |
| `TASK_STATE_COMPLETED` | Terminal | Finished with persisted output message and artifact |
| `TASK_STATE_FAILED` | Terminal | Callee run failed or raised an unhandled error |
| `TASK_STATE_CANCELED` | Terminal | Canceled by caller; in-flight run aborted |
| `TASK_STATE_REJECTED` | Terminal | Refused before execution |

Terminal states never transition further. Platform routing attributes
(`callerAgentId`, `calleeAgentId`, `correlationId`, `calleeRunId`, `direction`,
`skillId`, `tenantId`) are serialized inside `Task.metadata` so the wire
envelope stays strictly A2A v1.0 compliant.

## Engine HTTP+SSE Surface

Mounted on the Agent Engine under `/a2a/v1` and protected by `engine:control`
(`robothor/engine/auth.py`):

| Method & Path | Description |
|---|---|
| `GET /a2a/v1/agents` | List compiled AgentCards for locally exposed agents (`?visibility=` optional) |
| `GET /a2a/v1/agents/{agent_id}/agent-card` | Fetch one exposed agent's A2A v1.0 AgentCard |
| `POST /a2a/v1/agents/{agent_id}/message:send` | Submit a task and return `SendMessageResponse` (`{"task": <Task>}`); respects `configuration.returnImmediately` (`false` waits up to the bounded timeout, `true` returns immediately) |
| `POST /a2a/v1/agents/{agent_id}/message:stream` | Submit a task and stream A2A v1.0 `StreamResponse` frames (`{"statusUpdate": ...}` / `{"artifactUpdate": ...}`) over `text/event-stream` |
| `POST /a2a/v1/message:send` | Generic send endpoint routing via `?agent_id=` or `metadata.targetAgent` |
| `POST /a2a/v1/message:stream` | Generic SSE stream endpoint routing via `?agent_id=` or `metadata.targetAgent` |
| `GET /a2a/v1/tasks/{task_id}` | Fetch hydrated task state, message history, and artifacts |
| `POST /a2a/v1/tasks/{task_id}:reply` | Append a reply (resume `INPUT_REQUIRED` or post a callee prompt) |
| `POST /a2a/v1/tasks/{task_id}:cancel` | Cancel an in-flight task |

## Agent Tools

Agents interact with A2A through four built-in tools documented in
[Tools](TOOLS.md#a2a-agent-to-agent-delegation). `a2a_discover` is open and
read-only; `a2a_delegate`, `a2a_reply`, and `a2a_task_status` are `OPT_IN_TOOLS`
denied to non-operator interactive roles (`user`, `member`) in
`role_permissions`, and enforce participant ownership (only `caller_agent_id`
or `callee_agent_id` may read, reply to, or cancel a task):

- `a2a_discover` — read-only discovery of exposed agents and their skills.
- `a2a_delegate` — submit a durable A2A task with optional `data`, `skill`,
  `context_id`, `reference_task_ids`, `crm_task_id`, `idempotency_key`
  (auto-generated UUID when omitted), and bounded `wait_seconds`.
- `a2a_reply` — answer an `INPUT_REQUIRED` task or (as the callee) ask the
  caller for clarification.
- `a2a_task_status` — inspect task status, messages, and artifacts (read-only
  unless `cancel=true`).

## Valkey Event Hooks

State transitions publish onto the `a2a` Redis Stream (`robothor:events:a2a`):

- `task.submitted` — emitted when a new task is created.
- `task.updated` — emitted when a task transitions to `INPUT_REQUIRED`,
  `COMPLETED`, `FAILED`, or `CANCELED`.

Callers that delegate asynchronously (`wait_seconds=0`) can subscribe to
`stream: a2a`, `event_type: task.updated` via manifest `hooks:` with a `match`
filter on `caller_agent_id` to wake up as soon as the delegated work finishes.
Set `requeue_if_busy: true` so a completion event is never dropped while the
caller is busy, and `include_payload: true` so the caller receives the task ID
and final state:

```yaml
hooks:
  - stream: a2a
    event_type: task.updated
    match:
      caller_agent_id: agent-alpha
    requeue_if_busy: true
    include_payload: true
    message: "An A2A task you delegated has been updated. Inspect its artifacts with a2a_task_status."
```

## Tenant Isolation, Safety Guards, Retention & Observability

- **Row-Level Security**: `a2a_tasks`, `a2a_messages`, and `a2a_artifacts` carry
  `tenant_id` with `ENABLE` + `FORCE ROW LEVEL SECURITY` and the platform's
  `tenant_isolation` policy. All store operations execute inside
  `tenant_scope(tenant_id)`.
- **Callee Tenant Confinement**: Every A2A callee run executes with
  `accessible_tenant_ids=(tenant_id,)`, `user_id=None`, and `confined_to_own_tenant`
  enforcement so delegation can never pivot across tenants.
- **Hop Limit & Loop Prevention**: Delegations track `hopCount` (max `3`) and
  `callChain` (`tenant:agent`) across nested runs, refusing cycles and overly
  deep chains.
- **Busy-Agent Dedup & Restart Recovery**: Callee execution acquires the engine's
  per-agent dedup lock (failing with retryable status when busy), uses per-turn
  generation tokens to prevent early-completion races, and reconciles stranded
  `SUBMITTED`/`WORKING` tasks to `FAILED` on engine startup.
- **Atomic Idempotency**: A partial unique index on
  `(tenant_id, caller_tenant_id, caller_agent_id, idempotency_key)` with
  `ON CONFLICT DO NOTHING` guarantees concurrency-safe replay and rejects
  conflicting callees.
- **Retention**: Terminal `a2a_tasks` rows older than 90 days are purged by
  `robothor/engine/retention.py`, cascading to `a2a_messages` and
  `a2a_artifacts`.
- **Metrics**: Prometheus exposes `robothor_a2a_tasks_total{agent_id,direction,state}`
  and `robothor_a2a_task_duration_seconds{agent_id,direction}`.
- **Bridge Read API**: Tenant administrators can inspect tasks via the
  read-only Bridge endpoints `GET /api/a2a/v1/tasks` and
  `GET /api/a2a/v1/tasks/{task_id}`.
