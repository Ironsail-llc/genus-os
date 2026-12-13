# Event Bus

Redis Streams-based publish-subscribe system with consumer groups, RBAC, and JSON file fallback.

## Streams

These streams carry system events:

| Stream | Key | Events |
|--------|-----|--------|
| Email | `robothor:events:email` | `email.new`, `email.classified`, `email.responded` |
| Calendar | `robothor:events:calendar` | `calendar.new`, `calendar.modified`, `calendar.rescheduled`, `calendar.cancellation`, `calendar.conflict` |
| CRM | `robothor:events:crm` | `crm.create`, `crm.update`, `crm.merge`, `crm.delete`, `task.created`, `task.resolved`, `task.due` — see [A task falls due](#a-task-falls-due-taskdue) |
| Vision | `robothor:events:vision` | `vision.motion`, `vision.person`, `vision.unknown` |
| Health | `robothor:events:health` | `health.check`, `health.alert`, `health.recovery` |
| Agent | `robothor:events:agent` | `agent.started`, `agent.completed`, `agent.error` |
| System | `robothor:events:system` | `system.boot`, `system.shutdown`, `system.error` |
| Operations | `robothor:events:operations` | `operation_action.approved` — see [Operations ledger](OPERATIONS.md#executing-an-approved-action-from-a-workflow) |

Each stream is a circular buffer (default 10,000 entries, configurable via `EVENT_BUS_MAXLEN`).

## Envelope Format

Every message uses a standard envelope:

```json
{
  "id": "1708123456789-0",
  "timestamp": "2026-02-22T10:30:00+00:00",
  "type": "email.new",
  "source": "email-sync",
  "actor": "robothor",
  "payload": "{\"from\": \"alice@example.com\", \"subject\": \"Meeting\"}",
  "correlation_id": "trace-abc-123",
  "tenant_id": "default"
}
```

The `payload` field is a JSON string (Redis Streams require flat field values).

`tenant_id` is the tenant the event belongs to. `publish()` stamps it when the
caller passes none: the enclosing `tenant_scope`, else the tenant the process
operates as (`ROBOTHOR_TENANT_ID`, then `ROBOTHOR_DEFAULT_TENANT`), the same
order an engine identifies itself by. A process with neither variable set
publishes untagged events, which go to the root engine. A service that acts
for several tenants from one process (the bridge) passes `tenant_id=` on every
call.

## One engine per tenant

Several engines (one per tenant) can share one Redis. Each reads the streams
with a consumer group of its own, `GENUS_EVENT_CONSUMER_GROUP`, because Redis
hands each stream entry to only one reader in a group: engines sharing a group
would split the events between them. The root tenant's engine keeps the
historical group `engine`, so its stream offsets survive the upgrade. Each
child engine's deployment must give it a group of its own, for example
`engine-<tenant>`.

A child engine left on the root's group would take about half of the root's
events and drop them, so the engines on a group are not equals:

- **Only a root tenant may hold the root group.** On every check an engine
  looks up its tenant in `crm_tenants`, so a row created or re-parented later
  takes effect without a restart. A tenant with a parent never claims or reads
  `engine`, whatever its setting says. A tenant with no row counts as a root,
  so a single-engine install keeps working, and the engine logs that once at
  WARNING. If the lookup fails, an engine already verified keeps its last
  verdict for up to two consecutive failures, so a database blip does not
  stop it. On the third, or at once if it was never verified, it does not
  claim or read `engine`, and asks again on the next check.
- **Among roots, the recorded owner holds it.** A root claims `engine` in
  Redis (`robothor:events:group-owner:engine`) if nobody has, even while a
  child is reading it, unless its own `ROBOTHOR_TENANT_ID` and
  `ROBOTHOR_DEFAULT_TENANT` disagree. Only the owner reads `engine`. The
  claim has a 180-second TTL. The owner refreshes it from its own task every
  60 seconds, separately from the read loop, so a slow read cannot let it
  lapse. An owner that is re-parented, or that fails closed after repeated
  lookup failures, stops refreshing and deletes the key on its next check, but
  only while the key still names its own tenant. A dead owner's claim lapses
  within one TTL. Either way, another root then takes the group. To hand it
  over at once, delete the key.
- **An engine always reads its own `engine-<tenant>` group.** On any other
  group it reads only while no other tenant is reading.
- **The engine that is not entitled to the group stops.** It logs an ERROR
  telling it to set `GENUS_EVENT_CONSUMER_GROUP=engine-<tenant>`. The entitled
  engine keeps reading and logs an ERROR naming the intruder.

Consumer names carry the tenant (`engine-<tenant>`), and a consumer counts as
reading if it read in the last minute. Every engine checks again every minute
while it runs, so an engine that joins later is caught too. Replicas of one
engine share a consumer name and are not affected.

Every engine therefore sees every event, and acts only on those whose
`tenant_id` is its own `ROBOTHOR_TENANT_ID`. The others are acknowledged and
dropped (logged at DEBUG, counted in `EventHooks.foreign_events_dropped`). An
event with no `tenant_id` was published before tagging and belongs to the
root: only the engine on the `engine` group takes it.

Retry and busy-requeue copies don't go back onto the shared stream. Each
engine writes them to its own retry stream, `robothor:events:<stream>:retry:<group>`,
which only that engine reads, so other engines never see them. An event whose
retries run out goes to `robothor:events:<stream>:dlq`, which no engine reads.

## Email and calendar event contract

The `email.new` and `calendar.*` payloads are written down as JSON Schemas in
`robothor/events/schemas/`. Load and check them with
`robothor.events.contract` (`schema(name)`, `validate(name, payload)`). The
Google sync scripts and the Microsoft 365 ingest worker
(`robothor/workspace/ingest/`) both publish to this contract, so a consumer
does not need to know which provider sent an event.

**`email.new`** on the `email` stream (`email_new.json`). One event per new
inbound message, published once:

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string, required | Provider message id. The dedup key, and the key of the message's `email-log.json` entry |
| `from` | string or null, required | The From header (`Name <address>` or a bare address) |
| `subject` | string or null, required | |
| `date` | string or null, required | The Date header (RFC 2822) |
| `labels` | string array, required | Gmail label ids. Microsoft 365 builds them: `UNREAD`, `INBOX`, `STARRED`, `IMPORTANT`, then Outlook categories |
| `threadId` | string, optional | Conversation id |
| `provider` | `google` or `microsoft365`, optional | Absent means google |

**`calendar.*`** on the `calendar` stream (`calendar_event.json`). The
meeting fields are the `calendar-log.json` meeting shape:

| Field | Type | Meaning |
|-------|------|---------|
| `id` | string, required | Provider event id |
| `change_type` | required | `created` (`calendar.new`), `updated` (`calendar.modified`), `rescheduled` (`calendar.rescheduled`), `cancelled` (`calendar.cancellation`) |
| `title` | string, required | |
| `start`, `end` | string, required | ISO 8601 UTC, or a date for all-day events. Empty when a deleted event can't be read |
| `attendees` | string array, required | Attendee email addresses |
| `hangoutLink` | string, optional | Online-meeting join URL |
| `provider` | optional | As above |

`calendar.new`, `calendar.modified` and `calendar.rescheduled` trigger the
calendar pipeline. `calendar.cancellation` is what the calendar consumer
handles.

**`email-log.json`** (`email_log.json`) is
`{"lastCheckedAt": ..., "entries": {<id>: entry}}`. An entry carries `id`,
`threadId`, `fetchedAt`, the envelope (`from`, `subject`, `date`, `labels`)
and the triage stages (`readAt`, `categorizedAt`, `urgency`, `category`,
`actionRequired`, `actionCompletedAt`, `pendingReviewAt`, `reviewedAt`), all
null when the entry is new. A writer merges into the file and never truncates
it: an entry is keyed by message id and added once, and the entries it didn't
write keep every field.

**`triage-inbox.json`** (`triage_inbox.json`) is
`{"preparedAt", "counts": {"emails", "calendar", "jira", "total"}, "items",
"activeEscalationIds"}`: what the triage agents still have to look at,
rebuilt after each mail sync. An item has a `source` (`email`, `calendar` or
`jira`) and a `type`. Email items are `new` (not yet categorized: `id`,
`threadId`, `from`, `subject`, `date`, `labels`, `snippet`, `messageCount`)
or `follow-up` (a due `pendingReviewAt`); calendar items are `meeting` or
`change`; jira items are `pending-action`. `activeEscalationIds` lists the
thread ids already escalated, which are left out of `items`. A rebuild with
items is announced as **`triage.refreshed`** on the `email` stream, payload
`{"total": <items>, "emails": <email items>}`.

## A task falls due: `task.due`

When an open CRM task's `follow_up_at` passes, the engine publishes one
`task.due` on the `crm` stream, tagged with the task's tenant:

```json
{
  "task_id": "<uuid>",
  "tags": ["example"],
  "assigned_to_agent": "example-agent",
  "person_id": "<uuid or null>",
  "company_id": "<uuid or null>",
  "follow_up_at": "2026-01-05T09:00:00+00:00"
}
```

The engine's watchdog checks every minute (one indexed query for its tenant),
as do the scout and drain beats. Publishing clears `follow_up_at` and the task
comes back into the queues, so the event fires once per follow-up time: across
repeated checks, engine replicas and restarts (a task that fell due while the
engine was down fires on the first check after start). Setting a new
`follow_up_at` arms it again; clearing it, resolving the task or deleting it
means no event. If Redis does not take the event, the task stays armed and the
next check retries.

A workflow starts on it with a hook on stream `crm`, event `task.due`.

## Publishing

```python
from robothor.events.bus import publish

# Basic publish
msg_id = publish("email", "email.new", {
    "from": "alice@example.com",
    "subject": "Q3 Planning",
    "urgency": "normal",
}, source="email-sync")

# With RBAC enforcement (checks agent_capabilities.json)
msg_id = publish("crm", "crm.create", {
    "entity": "person",
    "name": "Alice Smith",
}, source="crm-steward", agent_id="crm-steward")

# Returns None on failure (never raises)
```

Publish is fire-and-forget. If Redis is down, the call returns `None` and logs a warning. Services should not depend on publish success for correctness.

## Webhook ingress

External services reach the bus through `POST /api/webhooks/{channel}`
(`robothor/engine/webhooks.py`). Channels are defined in
`$ROBOTHOR_WORKSPACE/docs/webhooks.yaml`, plus every `*.yaml` drop-in in
`docs/webhooks.d/` (instance files, merged in name order after the base file, so a plugin can
ship its own channels). The base file is strict: if it does not parse, or a
number in it is not one, the engine fails to start, as before. Drop-ins are lenient: a
drop-in that does not parse, a bad channel in one, or a channel it declares again is
logged as an error naming the file and skipped, and every other channel is still
served. Each channel names the stream it publishes to, the environment variable that holds its signing secret, and how the event
type is derived. A request is checked in this order: signature, rate limit,
JSON body, delivery id, then published.

| Field | Default | Meaning |
|-------|---------|---------|
| `signature_scheme` | `hmac_hex` | `hmac_hex`: hex HMAC-SHA256 of the raw body (an optional `sha256=` prefix is accepted). `stripe_t_v1`: a header of the form `t=<unix seconds>,v1=<hex>[,v1=<hex>...]`, valid when the timestamp is within the tolerance and some `v1` equals HMAC-SHA256 of `"<t>."` followed by the raw body. `hmac_ts_hex`: the signature header carries a hex HMAC-SHA256 of `"<timestamp>."` followed by the raw body (an optional `sha256=` prefix, in any case, is accepted), and `timestamp_header` carries the timestamp in integer unix seconds, which must be within the tolerance. `header_secret`: the signature header carries the shared secret itself, compared in constant time, for senders that cannot sign a body but can send a custom header (Datadog; see [Datadog alerts into Genus](OBSERVABILITY.md#datadog-alerts-into-genus)). A wrong value is refused as `secret mismatch`, a missing one as `missing secret header`. `google_oidc`: see below. |
| `signature_header` | _(unset)_ | Read the signature from this header only. Unset tries `X-Hub-Signature-256`, `X-Signature-256` and `X-Webhook-Signature`, in that order, or, for `header_secret`, `X-Webhook-Secret`. |
| `timestamp_tolerance_seconds` | `300` | `stripe_t_v1` and `hmac_ts_hex`: how far the signed timestamp may be from the receiver's clock, either way. |
| `timestamp_header` | `X-Webhook-Timestamp` | `hmac_ts_hex` only: the header carrying the signed timestamp. Seconds only: a millisecond value is refused as stale. |
| `oidc_audience` | _(unset)_ | `google_oidc` only, required: the audience the push's ID token must carry (the push subscription's audience, usually this channel's URL). |
| `oidc_service_account` | _(unset)_ | `google_oidc` only, required: the service account the push subscription signs as. The token's `email` claim must equal it and `email_verified` must be true. |
| `delivery_id_header` | _(unset)_ | When set and present, the id is recorded in Redis for 24 hours (`robothor:webhook:delivery:<channel>:<id>`). A repeat answers `200 {"status": "duplicate"}` and is not published again. If Redis cannot be reached the request is refused with `503`, as the rate limiter refuses it, so the sender retries. |

A bad, stale or malformed signature answers `401 {"error": "Invalid
signature"}` whatever the scheme; the reason is logged, the secret never is.
For `hmac_ts_hex` the logged reason names the check that failed: `missing
timestamp`, `malformed timestamp`, `stale timestamp`, `missing signature`,
`malformed signature` (not 64 hex characters after the optional prefix) or
`bad digest` (well formed, but no match). The signed string uses the timestamp
as a plain integer, so a sender that zero-pads it is refused.

**`google_oidc`** is for Google Cloud Pub/Sub push subscriptions with
authentication on. There is no shared secret, so `secret_env` is not used;
instead the `Authorization: Bearer <ID token>` header is verified with
google-auth (Google's signing certificates, the channel's `oidc_audience`),
then the `email` claim is checked against `oidc_service_account`. A channel
missing either field answers `503`, as an HMAC channel without its secret
does. Because verification is the costly step, a `google_oidc` request is
rate-limited first, and a bearer that is not a three-segment JWT is refused
before any verification. Tokens are verified on a dedicated pool of four
threads, and Google's signing certificates are reused for 30 minutes (fetched
with a 5 second timeout). Since the rate limit counts requests before they
are verified, a flood of forged tokens can spend a channel's budget. Real
pushes are then answered `429`, which Pub/Sub retries with backoff, and the
Gmail ingest works from its history cursor, so the first push that gets
through catches up on everything. The body must be a Pub/Sub push envelope: `message.data` is
base64-decoded and, when it is a JSON object, its keys become the published
payload (otherwise `{"data": "<text>"}`), with a `pubsub` object beside them
(`message_id`, `publish_time`, `attributes`, `subscription`). A body that is
not an envelope, or data that is not base64, answers `400`. The Pub/Sub
`messageId` is the delivery id unless the channel names a
`delivery_id_header`, so Pub/Sub's at-least-once redeliveries are answered as
duplicates. With no event type header or field, `event_type_prefix` is the
event type (`gmail.push` below).

The delivery id is a redelivery filter, not replay protection: it is not
covered by the signature, so a captured request resent under another id is
caught only by the `stripe_t_v1` or `hmac_ts_hex` timestamp window. If the event cannot be
written to the stream the request answers `503` so the sender retries; a
claimed delivery id is released first.

A webhook event's envelope carries `event_type` (the same value as `type`) and,
when the channel has a delivery id header, `delivery_id`, next to `payload`. An
agent hook with `include_payload: true` gets both, plus the payload, appended
to its trigger message, inside an `<untrusted_content>` boundary since the
sender is external. `requeue_if_busy: true` re-adds an event that arrived
while the agent was already running, for that agent only, after a pause that
starts at 5 seconds and backs off to a minute, for up to about 50 minutes
before it is parked in `<stream>:dlq`. Each event is handled off the consumer
loop, up to 100 at a time: the event's workflows start first, its agents run
side by side, and one agent's hook runs take turns. Hook agent runs share the
fleet's `max_concurrent_agents` limit and take a background lane slot (see
[Configuration](configuration.md)). A long run holds up only later events
for the same agent, unless 100 of them pile up, when the consumer waits. An
event read but not yet acknowledged when the engine stops or crashes stays
pending in Redis and is handled again at the next start if it is under an hour
old and has been tried fewer than three times; otherwise it goes to
`<stream>:dlq`. A handler may therefore see an event twice and should be
idempotent. Under HA (`ROBOTHOR_HA_LEADER_ENABLED`) the replicas share one
consumer name, so nothing is replayed at start, and a crashed replica's
entries stay pending. `include_payload` and `requeue_if_busy` are documented
with the other hook fields in `docs/agents/schema.yaml`.

A hook (an agent's, or a workflow's `hook` trigger) can be narrowed to some
events of its type with `match:`, a mapping of payload field to value. Every
entry must equal the event's payload field exactly; a key may be a dotted path
into nested objects (`order.site.region`). A list field such as `tags` matches
when it holds the value, or every value of a list given as the value:
`match: {tags: example-tag}`. A missing field, or a payload that is not JSON,
does not match. Without `match` the hook fires on stream and event
type alone.

```yaml
hooks:
  - stream: platform
    event_type: platform.order.created
    match: {kind: refill, order.site.region: north}
```

#### A task assigned to an agent starts it

The CRM publishes `task.assigned` on the `crm` stream when a task is created
with an agent, or its agent is set or changed later (not when another field
changes). Its payload is `task_id`, `assigned_to_agent`, `tags`, `person_id`,
`company_id` and `created_by_agent`; the envelope's `actor` is who assigned it.
An agent that hooks it for itself is started with the task id in its message,
followed by the event inside an `<untrusted_content>` boundary (as with
`include_payload`):

```yaml
hooks:
  - stream: crm
    event_type: task.assigned
    match: {assigned_to_agent: example-agent}
    message: Work the task assigned to you.
```

A task the engine files for a run it is already making (an agent's
`auto_task`) publishes no `task.assigned`, so it never starts that agent
again, and a run started for an assigned task files no `auto_task` of its own.
A requeued copy (the agent was busy) reads the task again first and does not
run if the task was closed or given to another agent meanwhile. While the agent
is switched `off` (shadow and off modes), an assignment does not spend its
attempts and raises no alert: it waits, looked at again every 5 minutes, and
starts once the agent is on.

It is started exactly once per assignment. Duplicate events, a restart replay,
a requeued copy and the sweep below all take the same run key in Redis just
before the run, and only one gets it. Identical hooks declared twice on one
agent load as one hook. A run that does not complete is not retried at once.
That includes one that failed, timed out or was cancelled, one reaped after an
engine restart, and one left running with no live engine under it.

Who owns a running assignment decides whether it is still alive. Each engine
has a boot id that is new at every start. While it runs, it keeps the Redis key
`robothor:hooks:engine-alive:<boot id>` (90 s, refreshed every 30 s), and it
deletes the key the moment it is told to stop, before it drains its runs; a run still finishing
then cannot set the key again. Every claim records its owner's boot id.

- **Owned by this engine:** the run's own row decides.
- **Owned by another engine whose key exists (a live replica):** left alone, never taken over.
- **Owned by an engine with no key:** dead now. Its run row is marked `cancelled` with a reason naming the
  restart, and the attempt counts.

So a restart is noticed at the sweep that runs at start. A crash, which leaves
the key to lapse, is noticed at the sweep that follows 95 s later. If Redis
cannot say whether an owner is alive, nothing is changed and the next sweep
asks again. A claim still running after six hours is retried whatever its owner
says. With `ROBOTHOR_RESUME_IN_FLIGHT` on, a run resumed after a restart is a
new row continuing the old one. The assignment follows it: a resumed run that
is still running belongs to the engine that resumed it, and is not retried. A
resume that has been charged but not started yet is waited for.

The sweep below tries it again after 5
minutes, then after 15, so an assignment gets at most 3 runs. The attempt count
is kept in Redis across restarts, and a completed run ends the cycle. After
the third failure the task stays assigned, `agent-failed` is added to its tags
(the others are kept), and one critical alert pages the operator, by the same
route as a workflow that keeps failing.
Reassigning the task starts a fresh cycle. A run that completes after earlier
failed attempts removes `agent-failed` and `failed` from the task's tags,
keeping the rest. A task reassigned
away and back is a new assignment. An agent that assigns a task to itself is
not started by it. When the agent is busy, or its circuit breaker is open, the
event waits as with `requeue_if_busy`, whatever the hook says. An assignment the
engine saw but has not run is never dropped. At start, and every five minutes,
the engine starts each such assignment whose task is still open and still
assigned to that agent, oldest first. This applies only to assignments a hook
took when they were seen: an agent that gains the hook later is not started for
older tasks. This covers a requeue lost on a restart
and one whose requeue budget ran out. Assignments are remembered for seven
days. Any other `crm` event whose payload names a `task_id` assigned to the hook's
agent (such as `task.due`, with `match: {assigned_to_agent: <its id>}`) starts
a run attached to that task. The run's message names the task id and says what
the event means, and the event is wrapped as data. If the agent is busy, the run
waits like an assignment. It does not take the assignment's one-run claim: the
assignment has had its run, and this is new work on the same task. The
`escalate_case` tool ([Tools](TOOLS.md#escalation-escalate_case))
creates such a task for the manifest's `escalates_to` agent.

A workflow with a `hook` trigger gets the event as its run's `event` context
(`type`, `stream`, `delivery_id`, the parsed `payload`, and `id` for webhook
events), so its steps
can template it (an `agent` step's message receives each templated value
inside an `<untrusted_content>` boundary too), and its trigger takes the same `requeue_if_busy` option, or
`concurrent: true` to let its runs overlap (with `max_concurrent_runs: N` to
bound them, which also lets the workflow run agent steps in parallel), or a
workflow-level `concurrency_key` to run one event per key at a time and
different keys at once. A workflow's event is written to
that workflow's backlog in Redis before it is acknowledged, and runs from there
in arrival order, at the workflow's tool-call rate limit, across restarts,
rather than being re-added after a pause. See
[Agent Builder](AGENT_BUILDER.md#triggered-by-an-event).

### Running the webhook receiver separately

The engine runs as a single writer, so while it restarts its webhook route
answers nothing. The handler itself keeps no state of its own (the delivery
ids and rate-limit counters live in Redis), so it can also run as its own
process, with as many replicas as you like, and keep accepting deliveries
while the engine is down:

```bash
python -m robothor.engine.hooks_server
```

It serves exactly three routes: `POST /api/webhooks/{channel}` (the same
handler, the same checks, the same stream and dedupe keys as the engine),
`GET /live` (200 while the process serves) and `GET /ready` (200 when Redis
answers a ping, 503 otherwise). There is no engine authentication in front of
it, because each delivery is authenticated by its channel's own scheme, and the
`GET /api/webhooks` channel listing the engine serves behind its auth is left
out. Events wait in their streams until the engine is back and reads them.
Each delivery logs one line (`webhook delivery channel=... outcome=accepted|duplicate|refused
status=... reason=...`), never the payload.

| Variable | Default | Meaning |
|----------|---------|---------|
| `ROBOTHOR_WEBHOOKS_CONFIG` | _(unset)_ | Where the channels are read from: a YAML file (its sibling `<stem>.d/` drop-ins are merged after it), or a directory holding `webhooks.yaml` and `webhooks.d/`. Unset, `$ROBOTHOR_WORKSPACE/docs/webhooks.yaml`. The engine honours it too. |
| `ROBOTHOR_HOOKS_HOST` | `0.0.0.0` | Address the receiver binds to. |
| `ROBOTHOR_HOOKS_PORT` | `18801` | Port the receiver listens on. |

The receiver needs the same Redis settings as the engine and each channel's
`secret_env` variable. Point the public webhook path at the receiver instead of
the engine; the engine's own route keeps working, so either can take a delivery
during the switch.

## Gmail push

A Google instance can ingest the assistant's Gmail on push instead of from a
sync script (`robothor/workspace/ingest/gmail_push.py`,
`robothor/workspace/ingest/google.py`). It is off by default.

1. Gmail's `users.watch` sends a notification to a Pub/Sub topic whenever
   the inbox changes. With `gmail_push_topic` set, the engine calls it at
   start and daily (a watch lapses after seven days) and logs the expiration.
2. A push subscription POSTs each notification to a `google_oidc` webhook
   channel, which publishes `{emailAddress, historyId, pubsub}` to its stream
   (`gmail_push_stream`, default `gmail`).
3. The engine reads that stream as consumer group `gmail-push`. A push for
   `gmail_push_mailbox` runs one round of the Gmail history ingestor: it
   reads `users.history.list` (inbox additions) from the saved `historyId`
   and publishes `email.new` (`provider: google`) for each new unread inbox
   message, after merging it into `email-log.json` and logging it to the CRM.
   A burst of pushes costs at most two rounds, the one in flight and one
   more. The push's own `historyId` is not used; the saved cursor is.

The first round, and a round whose cursor Gmail has expired (`404` from
`history.list`), publish nothing and start again at the mailbox's current
`historyId`, so old mail is never replayed. A message id is published once,
whatever the rounds re-read; seen ids are purged after 45 days, hourly, as
on Microsoft 365. With HA leader election on, only the leader watches and
ingests.

Setup, for the operator:

1. In the Google Cloud project, create a Pub/Sub topic and grant
   `gmail-api-push@system.gserviceaccount.com` the Pub/Sub Publisher role on
   it.
2. Create a service account for the push (it needs no roles of its own), and
   a push subscription on the topic to
   `https://<engine host>/api/webhooks/<channel>`, with authentication on:
   that service account, and the endpoint URL as the audience.
3. Add the channel to `$ROBOTHOR_WORKSPACE/docs/webhooks.yaml`
   (`signature_scheme: google_oidc`, `oidc_audience`, `oidc_service_account`,
   `stream`, `event_type_prefix: "gmail.push"`; see the commented example in
   `docs/webhooks.yaml`).
4. Set `ROBOTHOR_GMAIL_PUSH_ENABLED=true`, `ROBOTHOR_GMAIL_PUSH_TOPIC` to the
   topic's full name (`projects/<project>/topics/<topic>`),
   `ROBOTHOR_GMAIL_PUSH_MAILBOX` to the address gws is signed in as, and
   `ROBOTHOR_GMAIL_PUSH_STREAM` if the channel's stream is not `gmail`. The
   gws account needs a Gmail read scope. Restart the engine.
5. Turn off the instance sync script's mail half (its `email.new`, email log
   and CRM logging), or every message is published twice.

The settings are in [Configuration](reference/configuration.md).

## Subscribing

```python
from robothor.events.bus import subscribe

def handle_email(event):
    payload = event["payload"]  # Already parsed from JSON
    print(f"New email from {payload['from']}: {payload['subject']}")

# Blocking consumer loop with auto-ack
subscribe(
    "email",                    # Stream name
    "classifier-group",         # Consumer group
    "classifier-worker-1",      # Consumer name
    handler=handle_email,
    batch_size=10,              # Messages per read
    block_ms=5000,              # Block timeout
)

# With RBAC check
subscribe("email", "my-group", "worker-1",
    handler=handle_email,
    agent_id="email-classifier",  # Must have read access to "email" stream
)
```

Consumer groups are created automatically. Messages are auto-acknowledged after successful handler execution. Failed messages remain pending for retry.

## Reading Without Groups

For dashboards and monitoring, read recent events without a consumer group:

```python
from robothor.events.bus import read_recent, stream_info, stream_length

# Last 10 events
events = read_recent("system", count=10)

# Stream metadata
info = stream_info("email")
# {"length": 1523, "first_entry": ..., "last_entry": ..., "groups": 2}

length = stream_length("email")
```

## Agent RBAC

Define per-agent permissions in `agent_capabilities.json`:

The bridge refuses a request carrying an agent's service token (for example
`log_interaction`) with 403 `agent not authorized` unless that agent is listed
under `agents`; `default_policy` does not apply to it.

```json
{
  "default_policy": "allow",
  "agents": {
    "email-classifier": {
      "tools": ["search_memory", "log_interaction"],
      "streams_read": ["email", "agent"],
      "streams_write": ["email", "agent"],
      "bridge_endpoints": ["GET /api/*"]
    },
    "vision-monitor": {
      "tools": ["look", "who_is_here"],
      "streams_read": ["vision"],
      "streams_write": ["vision"],
      "bridge_endpoints": []
    }
  }
}
```

Check access programmatically:

```python
from robothor.events.capabilities import (
    check_tool_access,
    check_stream_access,
    check_endpoint_access,
    get_agent_tools,
    list_agents,
)

# Tool access
check_tool_access("vision-monitor", "list_people")    # False
check_tool_access("email-classifier", "search_memory") # True

# Stream access
check_stream_access("vision-monitor", "email", "read")  # False
check_stream_access("vision-monitor", "vision", "write") # True

# Endpoint access (supports wildcards)
check_endpoint_access("email-classifier", "GET", "/api/people/123")  # True
check_endpoint_access("vision-monitor", "POST", "/api/people")       # False
```

Unknown agents get full access when `default_policy` is `"allow"` (backward compatible).

## Building Consumers

Use the base consumer class for event-driven workers:

```python
from robothor.events.consumers.base import BaseConsumer

class MyConsumer(BaseConsumer):
    stream = "email"
    group = "my-processor"
    consumer_name = "worker-1"

    async def handle(self, event: dict) -> None:
        payload = event["payload"]
        # Process the event
        print(f"Processing: {event['type']}")

# Run the consumer
consumer = MyConsumer()
consumer.run()  # Blocks, handles signals for graceful shutdown
```

## Connection

The bus connects with the same Redis settings as the rest of the engine:
`ROBOTHOR_REDIS_HOST`, `ROBOTHOR_REDIS_PORT`, `ROBOTHOR_REDIS_DB` and
`ROBOTHOR_REDIS_PASSWORD` (the password is percent-encoded into the URL, so any
character is safe). `REDIS_URL`, when set, is an explicit override that wins
for the bus alone; leave it unset unless the bus must reach a different server
from everything else. Under pytest the resolved destination, whichever way it
was reached, must be the test namespace (`ROBOTHOR_TEST_REDIS_URL`) or listed
in `ROBOTHOR_EVENT_BUS_ALLOW`.

The dashboard reads the same streams (its live event views) and resolves its
connection in the same order: `REDIS_URL` when set, otherwise
`ROBOTHOR_REDIS_HOST`, `ROBOTHOR_REDIS_PORT` and `ROBOTHOR_REDIS_PASSWORD`,
otherwise `redis://localhost:6379`; in both of the latter it selects the DB
from `ROBOTHOR_REDIS_DB` (default 0), as the Python services do. On Kubernetes
the Helm chart supplies the host, port and password variables to the dashboard
when the in-chart cache is enabled.

## Feature Flag

Disable the event bus entirely by setting `EVENT_BUS_ENABLED=false`. All publish calls return `None`, subscribe calls return immediately. Useful for testing or minimal deployments without Redis.

## Testing

```python
from robothor.events.bus import set_redis_client, reset_client, cleanup_stream

# Inject a mock Redis client
set_redis_client(mock_redis)

# Clean up after tests
cleanup_stream("email")
reset_client()
```
