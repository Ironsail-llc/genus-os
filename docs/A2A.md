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
  visibility: local          # local | org | federated | federation | public
  accepts_from: []           # empty = any local caller (or any cross-tenant caller permitted by tenant_handoff_grants); use "<tenant>:<agent>" for cross-tenant allowlist entries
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

- `a2a_discover` — read-only list of the other exposed agents and what to ask each
  one; with `agent_id`, that agent's full card.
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

## Multi-Tenant Handoffs (Cross-Cell A2A via Bridge)

In multi-tenant deployments where each tenant runs its own isolated Agent
Engine cell, cross-tenant delegation flows through the Bridge (`caller engine
-> bridge -> target engine`). Engines never call each other directly.

### Target Syntax

Agents address remote agents using explicit `<scope>:<agent>` syntax in
`a2a_delegate` (and in manifest `escalates_to` for `escalate_case`):

- `<agent-id>` — intra-cell delegation within the caller's own tenant.
- `parent:<agent-id>` — resolves the caller tenant's direct parent in
  `crm_tenants` and delegates to `<agent-id>` in the parent cell.
- `<tenant-id>:<agent-id>` — delegates to `<agent-id>` in an explicitly named
  tenant cell (parent, child, or sibling).

`a2a_discover(scope="org" | "all")` queries the Bridge (`GET /api/a2a/v1/agents`)
to list exposed (`visibility: org | federated`) agents across all target cells
authorized by active outgoing grants.

### Handoff Grant Policy (`tenant_handoff_grants`)

Cross-tenant handoffs are **denied by default**. A root operator must create an
explicit, active row in `tenant_handoff_grants` for every `(from_tenant_id,
to_tenant_id, direction)` pair, where `direction` is validated against
`crm_tenants` ancestry (`parent_to_child`, `child_to_parent`, or `sibling`).

Policy invariants enforced on every handoff:

- **No self-grants and no wildcards**: `allowed_caller_agents`,
  `allowed_target_agents`, and `allowed_skills` must contain explicit
  identifiers (no `*`, `?`, `[`, or `]`).
- **Attestations**: Bridge attaches `GENUS_ORG_REMOTE_ATTESTATIONS` and checks
  that `required_attestations` is a subset of presented attestations.
- **Data classification, BAA attestation & pinned JSON Schemas**:
  `data_classification` accepts only `non_phi` or `phi`.
  - A `non_phi` grant enforces system-level part validation on caller-to-callee
    messages: it accepts **only** structured `data` parts (rejecting any message
    containing `text`, `url`, or `raw` parts with `non_phi_structured_data_only`,
    regardless of caller-supplied metadata labels), refuses payloads marked
    `phi`, and requires explicit `non_phi` declaration from regulated tenants
    (tenants marked via `genus tenant set-phi <tenant_id> --contains-phi true`,
    which sets `{"contains_phi": true}` in `crm_tenants.settings`; callers from
    regulated tenants must explicitly pass `data_classification="non_phi"` on
    `a2a_delegate`, `a2a_reply`, or `escalate_case`, or use a `phi` grant).
    Every `non_phi` grant **requires** a closed Draft 2020-12 JSON Schema
    (`--input-schema` with `"additionalProperties": false`); creating a
    `non_phi` grant without `input_schema` is rejected, and runtime evaluation
    fails closed with HTTP `422` (`non_phi_schema_required`) if a `non_phi`
    grant lacks one. Multi-turn replies on `non_phi` grants require a closed
    `--reply-schema` (setting `--allow-input-required` without `--reply-schema`
    is rejected, and runtime replies without a `reply_schema` fail closed with
    `non_phi_replies_disabled`). When the **target** tenant is regulated
    (`contains_phi: true`), Bridge also **redacts** callee responses across
    send, status, reply, and callback paths: any `text`, `url`, or `raw` parts
    are stripped (keeping structured `data` parts intact), non-empty status
    messages are replaced with `"non_phi_response_redacted"`, and terminal
    state transitions are still applied cleanly so outbound tasks never strand
    in `WORKING`; non-regulated targets continue returning normal text output.
    Skills declaring JSON-first or JSON-only `output_modes` (e.g.
    `[application/json]`) automatically emit `Part(data=...)` when their
    completion output parses as a JSON object.
  - A `phi` grant touching any regulated tenant (source or target) **requires**
    `'baa'` in `required_attestations` (rejected at creation and denied at
    runtime with HTTP `403` `phi_grant_requires_baa_attestation`). Pinned
    `input_schema` and `reply_schema` are validated across both `non_phi` and
    `phi` grants, failing closed with HTTP `422` (`non_phi_schema_violation` /
    `schema_violation`).
- **Target `accepts_from` allowlist**: For cross-tenant inbound callers,
  `a2a.accepts_from` matches tenant-qualified `<tenant>:<agent>` entries (never
  bare local agent names); an empty `accepts_from` list accepts any caller
  permitted by `tenant_handoff_grants`.
- **Unattended policy**: Unattended handoffs require `allow_unattended = TRUE`.
  Unattended `parent_to_child` handoffs additionally require
  `crm_tenants.child_data_access = TRUE` on the parent tenant.
- **Per-grant rate limit**: Sliding-window 60-second `max_rpm` counter per grant.
- **Hop & loop prevention**: Bridge and Engine propagate `X-A2A-Hop-Count` and
  `X-A2A-Call-Chain`, refusing chains at `hop_count >= 3` or when the target
  `(tenant, agent)` is already in the call chain.
- **Callee tenant confinement**: Every inbound cross-tenant A2A run executes on
  the target cell with `accessible_tenant_ids == (callee_tenant_id,)` and
  `user_id=None`, preventing confused-deputy pivots through a parent hub into
  sibling tenants.
- **Trusted callback delivery**: Callee engines post `INPUT_REQUIRED` and
  terminal state callbacks strictly to their own configured Bridge URL
  (`/api/a2a/v1/callback`), never to caller-supplied headers or metadata.
- **Cross-tenant escalations**: When an agent's `escalates_to` names a
  cross-tenant target (`parent:<agent>` or `<tenant>:<agent>`), `escalate_case`
  delegates via `a2a_delegate` with `skill="escalate"` and a structured `data`
  payload carrying `summary`, `case`, `tags`, `caseKey`, `personId`, and
  `companyId`. Because `summary` and `case` carry free-text context, cross-tenant
  `escalate_case` from a regulated tenant requires a `phi` grant with
  `--required-attestations baa` rather than a `non_phi` grant.

### Managing Grants & Regulated Tenants via CLI

Run tenant PHI classification and grant mutations from the root tenant shell:

```bash
genus tenant set-phi tenant-a --contains-phi true

genus tenant grant-handoff \
  --source-tenant tenant-a \
  --target-tenant tenant-b \
  --direction sibling \
  --allowed-caller-agents agent-alpha \
  --allowed-target-agents platform-triage \
  --allowed-skills file-platform-bug \
  --data-classification non_phi \
  --input-schema '{"type":"object","properties":{"component":{"type":"string","enum":["bridge","engine","ui","auth"]},"severity":{"type":"string","enum":["low","medium","high","critical"]},"error_code":{"type":"string","pattern":"^[A-Z0-9_.-]{2,64}$"},"correlation_ref":{"type":"string","format":"uuid"}},"required":["component","severity","error_code","correlation_ref"],"additionalProperties":false}' \
  --allow-unattended \
  --max-rpm 30

genus tenant list-handoffs --json
genus tenant revoke-handoff --source-tenant tenant-a --target-tenant tenant-b --direction sibling
```

### Bridge Multi-Tenant A2A Surface

| Method & Path | Caller | Description |
|---|---|---|
| `GET /api/a2a/v1/tasks` | Tenant admin | List tenant's local/outbound/inbound A2A tasks |
| `GET /api/a2a/v1/tasks/{task_id}` | Tenant admin (or cell engine with `target_tenant`) | Fetch task detail locally or proxy cross-tenant status |
| `GET /api/a2a/v1/agents` | Cell engine (`a2a:bridge`) | Discover granted cross-tenant `org`/`federated` AgentCards |
| `POST /api/a2a/v1/message:send` | Cell engine (`a2a:bridge`) | Evaluate handoff grant, forward strict A2A v1.0 `SendMessageRequest` to target `/a2a/v1/agents/{agent_id}/message:send`, and return `SendMessageResponse` (`{"task": <Task>}`) |
| `POST /api/a2a/v1/tasks/{task_id}:reply` | Cell engine (`a2a:bridge`) | Proxy caller reply to target cell engine |
| `POST /api/a2a/v1/tasks/{task_id}:cancel` | Cell engine (`a2a:bridge`) | Proxy cancel request to target cell engine |
| `POST /api/a2a/v1/callback` | Callee cell engine (`a2a:bridge`) | Mirror state/artifacts into caller's outbound proxy task and publish `a2a:task.updated` |
| `GET / POST / DELETE /api/a2a/v1/grants` | Root operator | List, upsert, and revoke `tenant_handoff_grants` |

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
