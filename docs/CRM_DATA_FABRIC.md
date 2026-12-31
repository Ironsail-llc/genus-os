# CRM Data Fabric — Contact 360

The kernel-level layer that guarantees every signal touching any human gets
attached to that human's record, durably and queryably. Every channel write
is mirrored into this fabric at the moment of I/O.

## Reference designs

- **Twenty CRM** — `messaging/`, `calendar/`, `match-participant/`,
  `contact-creation-manager/`, `timeline/`. Per-channel tables with
  participant junctions and a denormalized timeline.
- **HubSpot** — Emails `0-49`, Calls `0-48`, Meetings `0-47`, Notes `0-46`,
  Tasks `0-27`. Separate engagement objects joined by the Associations API.

We follow this pattern.

## Shape

```
crm_people ───┬── contact_identifiers (channel × identifier → person_id)
              ├── crm_affiliations ── crm_companies ── crm_company_identifiers
              │        (role)            └─ parent_company_id → crm_companies
              │
              ├── message_participant ── message ── message_thread
              │                             │
              │                             └── message_attachment
              │
              ├── calendar_event_participant ── calendar_event
              ├── call_log
              ├── crm_tasks, crm_notes, crm_conversations, crm_messages
              ├── agent_runs           (person_id FK for telegram/chat triggers)
              ├── chat_sessions        (person_id FK stamped at first sight)
              ├── channel_message_map  (person_id FK stamped by channel_bus)
              ├── memory_facts         (person_id FK for unambiguous entities)
              │
              └── timeline_activity    (denormalized feed; indexed read path)
```

`connected_account` sits to the side — each tenant's connected
mailbox / phone number / bot is one row, and every `message` /
`calendar_event` / `call_log` FK's to it so the origin account is always
known.

## Tables

### Identity (pre-existing)
| Table | Purpose |
|---|---|
| `crm_people` | Canonical person record, one UUID per human |
| `crm_companies` | Organizations; `parent_company_id` nests them (see Organization structure) |
| `contact_identifiers` | `(channel, identifier) → person_id` resolver store |

### Messaging (new, migration 047)
| Table | Purpose |
|---|---|
| `connected_account` | Tenant mailbox / phone / bot — FK target for messages |
| `message_thread` | Conversation thread, unique on `(tenant, channel, external_thread_id)` |
| `message` | One message per row, unique on `(tenant, channel, external_message_id)` |
| `message_participant` | Junction `(message × role × person)` — supports to/cc/bcc/from |
| `message_attachment` | Files attached to a message |

### Voice + calendar (new, migration 048)
| Table | Purpose |
|---|---|
| `call_log` | Voice call (Twilio) — direct `person_id` FK (calls are 1:1) |
| `calendar_event` | Shadow of calendar events, unique on `(tenant, provider, external_event_id)` (migration 148) |
| `calendar_event_participant` | Junction `(event × role × person)` |

`calendar_event.provider` (`google` by default) plus `external_event_id` (the
provider's own event id) identify an event, so a Microsoft 365 event can sit
next to a Google one. `google_event_id` and its `(tenant, google_event_id)`
unique constraint remain as a dual-write: Google events still fill it, other
providers leave it NULL. A trigger copies `google_event_id` into
`external_event_id` when a pre-148 writer sets only the old column.
`get_person_events` returns `provider`, `external_event_id` and
`google_event_id`.

### Existing tables with new FK (migration 046)
| Table | Added |
|---|---|
| `chat_sessions.person_id` | Stamped on first inbound; indexed `(tenant, person, last_active)` |
| `agent_runs.person_id` | Stamped from `trigger_detail` for telegram/chat triggers |
| `channel_message_map.person_id` | Stamped by `channel_bus` write-through |
| `memory_facts.person_id` | Stamped when a single-entity fact unambiguously maps |

### Unified feed (new, migration 049)
`timeline_activity` — the denormalized append-only index. One row per
touch with `(tenant, person, occurred_at, activity_type, source_table,
source_id, channel, direction, title, snippet, agent_id, metadata)`.
Unique on `(tenant, source_table, source_id)` — the same source row can
only produce one feed entry.

## Write-through hooks

Each channel's entry point emits a `timeline_activity` row at the moment
of I/O. No batch reconciler, no nightly sync — the feed is current because
the channel path is current.

| Channel | File | Function |
|---|---|---|
| Telegram in/out | `robothor/engine/channel_bus.py` | `record_inbound`, `record_outbound` |
| Agent runs | `robothor/engine/runner.py` + `robothor/engine/run_person_link.py` | `resolve_run_person_id`, `emit_run_timeline_activity` |
| Email send/reply | `robothor/engine/tools/handlers/gws.py` | `_record_sent_email` |
| Calendar create | `robothor/engine/tools/handlers/gws.py` | `_record_calendar_event` |
| Notes / tasks | `robothor/crm/dal.py` | inline in `create_note` / `create_task` |

All hooks are best-effort: a CRM-side hiccup must not break the primary
channel flow. Errors are logged and swallowed.

## Resolver

`robothor/crm/dal.py:resolve_contact(channel, identifier, name, tenant_id)`
is the one canonical function that maps a channel identifier to a
`person_id`. Owner-priority, tenant-aware. Every write-through goes
through this — no ad-hoc contact matching anywhere.

**`resolve_contact` falls back to a name.** When the identifier has no
mapping, it takes the first `search_people` match for the name (or for the
identifier itself when no name is given), so two different people who share a
name can end up on one row. Its callers still take that path:
`robothor/crm/interactions.py::log_interaction` (the bridge's
`/log-interaction`, the MCP and engine `log_interaction` tools), the bridge's
`/resolve-contact`, and `get_contact_360(identifier=…)`.

**Identifier only.** `resolve_person_by_identifier(system, identifier, *,
first_name=None, last_name=None, email=None, phone=None)` and
`resolve_company_by_identifier(system, identifier, *, name=None,
domain_name=None)` find or create by the outside id alone and never match a
name: the same id gives one row, the same name with different ids gives two.
An existing row is returned unchanged (they are the upserts below with
`update_existing=False`); a soft-deleted one comes back `deleted: true` and is
not restored. Each returns `{"id", "created", "deleted", "person"|"company"}`.
New code that has an outside id should use these.

## Conversations keyed by an outside id

A ticket or thread in another system maps to one `crm_conversations` row,
using existing columns only:

| What | Where |
|---|---|
| The reference `{system, id}` | `additional_attributes.externalRef` |
| Subject | `additional_attributes.subject` |
| Company (no column of its own) | `additional_attributes.companyId` |
| Channel or source label | `inbox_name` |
| A message's outside id → `crm_messages.id` | `additional_attributes.messageRefs` |
| A message's author | `crm_messages.sender_type`, `sender_name`; direction is `message_type` |

`open_conversation_by_reference(system, external_id, *, subject,
person_id=None, company_id=None, channel="agent")` takes a transaction-scoped
advisory lock on `(tenant, system, external_id)`, looks the reference up in
the tenant and inserts only when it is absent, so a retry or a concurrent call
returns the first row with `created: False`. The person and company must be
live rows of the tenant. `send_message(..., sender_type=None,
sender_name=None, external_id=None)` locks the conversation row (refusing one
outside the tenant), and with an `external_id` already in `messageRefs`
returns that message with `created: False`. Both are keyed per tenant: a
second tenant with the same reference gets its own row. There is no unique
index on the reference; every writer goes through these functions.

Effects: an uncertain call of one of these writes fences only a repeat on the
same reference (conversation and message id, ticket id, contact id), and the
engine reads it back by that reference (`robothor/engine/runtime/crm_ref_recovery.py`,
through `get_message_by_external_id`, `get_conversation_by_reference`,
`get_person_by_identifier` and `get_company_by_identifier`). Tool results are
made JSON-safe (`robothor.crm.models.json_safe`) because the engine stores each
write's result as its receipt. See `docs/TOOLS.md`, "Writes whose outcome is
unknown".

Data scoping: a restricted session sees a conversation when it is its own
person's, or when it has neither a person nor a company (org-general). A
company's conversation with no person is not org-general. The same rule gates
`list_conversations`, `get_conversation`, `list_messages`, `send_message` and
the existing-reference branch of `open_conversation_by_reference`, which
refuses a reference the session cannot see rather than returning it.

Notes and tasks carry no conversation column. The case note and the open task
are linked by the conversation's person or company plus the conversation id in
the note's title and the task's tag `conversation:<id>`; see `docs/TOOLS.md`.

## Do-not-contact

`crm_people.do_not_contact` (migration 113, BOOLEAN NOT NULL DEFAULT FALSE
with a partial index on the TRUE rows) is the outreach opt-out. Set it when
someone asks to be removed; clear it if they come back.

**Where it is enforced:** `robothor/engine/tools/handlers/gws.py::_dnc_refusal`,
called at the head of all three branches of `_handle_gws_tool` that put a
message in someone's inbox:

| Tool | Addresses checked |
|---|---|
| `gws_gmail_send` | its `to` and `cc` |
| `gws_gmail_reply` | the reply-all set derived from the thread — the branch that can address someone the agent never typed |
| `gws_calendar_create` | its `attendees`; Google emails an invitation to each on insert and again on every edit |

Nothing reaches the `gws` CLI until the check passes — for a calendar event
that includes the dedup read. The lookup is
`robothor/crm/dal.py::do_not_contact_emails`, which matches an address three
ways — `crm_people.email`, the `additional_emails` JSONB list, and
`contact_identifiers` rows on the `email` channel — so an opt-out cannot be
sidestepped by using a person's secondary address.

**Scope: email and calendar invitations only.** Telegram, SMS and chat are
NOT enforced. A person flagged `do_not_contact` can still be reached on those
channels, because the guard lives in the gws handler and matches on email
addresses; extending it means resolving a person from a chat id or phone
number at each of those senders. Anyone reading this row as "we will not
contact them" is reading more than the control delivers.

**What a block looks like:** the tool returns an error naming the address,
and a row lands in `agent_guardrail_events` with
`guardrail_name='do_not_contact'`, `action='blocked'`, `mode='enforce'` and
the tool name. That row is the evidence the control is live; the guardrail
health surface reads it. A send made outside an agent run still refuses, but
files nothing (`run_id` is NOT NULL and references `agent_runs`).

**Edges, all deliberate:**

- A recipient absent from the CRM is **allowed**. This is an opt-out list,
  not an allow-list.
- A call carrying no tenant **refuses**. The list is per-tenant, and reading
  `default`'s list on a call that could not say whose it is would clear a
  recipient who is flagged in the tenant the send actually belongs to.
- A lookup that fails **refuses** the send, after one bounded retry (0.5s,
  on a connection-level `OperationalError` only — a query error gets the
  same answer the second time). "We could not read the opt-out list" is not
  "nobody opted out". No `agent_guardrail_events` row is written on this
  branch: that write goes to the database that just failed, so it only
  produces a second traceback. The ERROR log line is its evidence.
- The one exception is a missing `do_not_contact` column, which means the
  deploy beat `robothor migrate`. Nobody can have been flagged before 113
  applies, so the send proceeds and the skipped check is logged at ERROR.
  The carve-out is matched on the column NAME, not on the exception class —
  the same SQL reads `deleted_at`, `tenant_id`, `additional_emails` and
  `contact_identifiers`, and any of those going missing is an unreadable
  list, not a pending migration.

**The lever — `ROBOTHOR_DNC_MODE`:** `enforce` (default) or `observe`. It is a
governed flag (`robothor/flags/store.py::GOVERNED_FLAGS`), so it resolves
DB-store-first and falls back to the environment, read at call time via
`robothor/engine/feature_flags.py::do_not_contact_mode` — which means a flip
shows up in `/api/controls`, can be made from the dashboard, and lands in the
flag audit log instead of being an untraceable edit on a box. In `observe`
every refusal above becomes a WARNING plus an `agent_guardrail_events` row
with action `observed` and mode `observe`, and the message goes out — except
the unreadable-list branch, which files nothing for the reason given above.
The ladder is two rungs: there is no `off` (an opt-out that can be switched
off entirely is not a control) and no `alert` (`observe` already writes the
row an alert rung would page on). It is documented in `infra/flags.yaml` and
`infra/systemd/robothor.env.example`. **`observe` disables a compliance
control** — people who asked not to be contacted will be contacted. It exists
because a fail-closed default with no lever is one nobody can respond to: the
alternative an operator reaches for at 3am is commenting out the call, and a
guard that is watching and logging is strictly better than a guard that has
been deleted. Anything unrecognised enforces, so a typo cannot switch the
control off.

**Setting it:** `PATCH /api/people/{id}` with `{"doNotContact": true}`, the
`update_person` tool (`doNotContact`) on the MCP and engine surfaces, or
`dal.update_person(person_id, do_not_contact=True)`. Reads come back as
`doNotContact` on the person shape. Every write is audit-logged like any
other person edit, and the post-condition checker re-reads the row, so an
opt-out that reported success without taking is caught rather than believed.

## Organization structure

People and companies are not flat lists: a company can sit under a parent
company, a company can carry its ids in outside systems, and a person can hold
a role at a company (migration 196). A plugin that syncs an organization chart
from another system writes through these, keyed by that system's ids.

| Table / column | Purpose |
|---|---|
| `crm_companies.parent_company_id` | The company directly above. Same tenant only; a company can never be placed under itself or a descendant (a trigger refuses it, serialized per tenant so two concurrent re-parents cannot close a loop). Deleting the parent, hard or soft, clears it: the children move to the top level. Every DAL write that changes the hierarchy (re-parent, upsert with a parent, merge, delete) takes the tenant's hierarchy lock before it locks any company row, so they cannot deadlock against each other. |
| `crm_company_identifiers` | `(tenant, system, identifier) → company`. A company may have several. |
| `crm_affiliations` | `(tenant, person, company, role)`, unique, with `attributes` (JSON object), `is_active`, `since`, `until`. A foreign key on `(tenant, person)` keeps the person in the affiliation's tenant: moving a person with affiliations to another tenant is refused. |
| `contact_identifiers` | People's outside ids, as before: `channel` is the system name. |

All three are tenant-scoped and carry the forced `tenant_isolation` policy; an
identifier or affiliation must belong to the tenant of the rows it links.

DAL (`robothor.crm.dal`, every function takes `tenant_id`):

```python
upsert_company_by_identifier(system, identifier, *, name, parent_company_id=None, fields=None, restore=False)
upsert_person_by_identifier(system, identifier, *, first_name, last_name=None, email=None, phone=None, fields=None, restore=False)
get_company_by_identifier(system, identifier)
get_person_by_identifier(system, identifier)
set_company_parent(company_id, parent_company_id_or_None)
list_company_children(company_id)
get_company_parent_chain(company_id)        # nearest first
list_company_identifiers(company_id)
set_affiliation(person_id, company_id, role, *, attributes=None, is_active=True)
close_affiliation(person_id, company_id, role)
list_affiliations(*, person_id=None, company_id=None, role=None, active_only=True, limit=500, offset=0)
list_affiliations_page(...)                 # same filters: {affiliations, total, offset, limit, hasMore}
count_affiliations(...)                     # same filters: the total alone
get_company_view(company_id, *, person_id=None)  # company, parent, chain, children, people by role, ids;
                                            # person_id narrows the people and their total to one person
```

How the upserts behave:

- **Matched by outside id only, never by name or email.** A renamed company
  stays one row; two companies sharing a name stay two.
- **Idempotent.** A repeat with the same values writes nothing (`updated_at`
  does not move); a changed value updates the same row. Each upsert returns
  `{"id", "created", "updated", "deleted"}`.
- **Safe under concurrent calls.** The unique keys decide the race; the loser
  re-reads the winner's row.
- **No silent resurrection.** If the id maps to a soft-deleted row, the upsert
  leaves it deleted and returns `deleted: true`. Pass `restore=True` to
  undelete it and apply the values.
- `parent_company_id=None` on an upsert leaves an existing parent alone;
  `set_company_parent(id, None)` clears one. `fields` takes only the columns in
  `COMPANY_UPSERT_FIELDS` / `PERSON_UPSERT_FIELDS`; anything else, a blank key,
  a row in another tenant or a hierarchy loop raises `ValueError`. A person
  upsert never changes `do_not_contact`.

Affiliations: roles are stored trimmed and lower-case. `set_affiliation` is
idempotent and returns the row plus `created` and `changed`; `attributes`
replaces the stored object when given and is left alone when omitted.
`close_affiliation` (or `is_active=False`) sets `is_active = false` and
`until`; nothing is deleted, and setting it active again re-opens it with a
fresh `since`. `get_contact_360` returns the person's affiliations, each with
its company's `parentChain`.

Merges carry the new rows: `merge_people` moves the loser's affiliations to
the keeper and folds a duplicate (same company and role) into the keeper's row
(active if either was, the earlier `since`, attributes combined with the
keeper's keys winning). `merge_companies` moves the loser's identifiers and
affiliations the same way and re-parents its children onto the keeper; a
keeper that sat under the loser first takes the loser's place, and a keeper
with no parent takes the loser's unless that would make a loop. A merge of a
record into itself is refused before anything is written.

Merges and the sync writes take their locks in one order, so neither loses
the other's work. The order is the tenant's hierarchy lock, then companies,
then people. A company merge locks its keeper and loser, then the loser's
child companies, before it moves any person; `set_affiliation` share-locks
the company, then the person, before it writes. A merge's row locks are
`FOR NO KEY UPDATE`, the strength of its own updates, so a foreign key check
on the keeper (a person moving to it meanwhile) is not held up. An affiliation written while its company is being merged away
either lands before the merge moves the links, or is refused once the company
is gone. An upsert by outside id reads the mapping again after it locks the
row and follows the id to the merge's keeper. Every sync write is audited
under the tenant it changed.

## Read path — DAL

```python
from robothor.crm.dal import (
    get_person_timeline,      # merged feed, one indexed scan
    get_person_summary,       # counts per activity_type + last touch
    get_person_messages,      # full bodies via participant junction
    get_person_calls,
    get_person_events,
    get_person_tasks,
    get_person_notes,
    get_person_runs,
    get_person_memory,
    get_contact_360,          # holistic one-call view
)
```

## Read path — Bridge API

All at `http://localhost:9100`:

```
GET /api/people/page?search=&role=&companyId=&unaffiliated=&activeWithinDays=&doNotContact=&sort=&direction=&limit=50&offset=0
GET /api/companies/page?search=&withoutPeople=&sort=&direction=&limit=50&offset=0
GET /api/affiliations/roles                 # the roles in use, with how many people hold each
POST /api/companies                         {name, domainName?, address?, employees?}
PATCH /api/people/{id}, PATCH /api/companies/{id}   {...fields, expectedUpdatedAt?}
GET /api/people/{id}/duplicates, GET /api/companies/{id}/duplicates
GET /api/companies/{id}/timeline, GET /api/companies/{id}/tasks
GET /api/people/{id}
GET /api/people/{id}/timeline?limit=&channels=email&channels=sms
GET /api/people/{id}/summary
GET /api/people/{id}/messages?channel=email
GET /api/people/{id}/threads
GET /api/people/{id}/calls
GET /api/people/{id}/events
GET /api/people/{id}/tasks
GET /api/people/{id}/notes
GET /api/people/{id}/runs
GET /api/people/{id}/memory
GET /api/people/{id}/contact-360
GET /api/people/{id}/affiliations?activeOnly=true&limit=100&offset=0
POST /api/people/{id}/affiliations          {companyId, role, attributes?, isActive?}
POST /api/people/{id}/affiliations/close    {companyId, role}
GET /api/people/by-identifier?system=&identifier=
GET /api/companies/by-identifier?system=&identifier=
GET /api/companies/{id}/children
GET /api/companies/{id}/affiliations?role=&activeOnly=true&limit=100&offset=0   # a blank role lists every role
GET /api/companies/{id}/structure           # parent, chain, children, people by role, ids
```

The affiliation routes answer 400 with `{"error"}` for a person or company id
that is not a UUID (any spelling Python reads as one is passed on in canonical
form), and when the DAL refuses the input (a person or company
outside the tenant, a blank role). A refusal's error text is fixed; the DAL's
own message goes to the bridge log, never to the caller. Every route
is pinned to the request's tenant like the rest of `/api/people` and
`/api/companies`. The two affiliation lists answer one page,
`{affiliations, total, offset, limit, hasMore}` (`limit` at most 500), so a
caller can tell a list was cut; the company view's `affiliations` stops at
500 and carries `affiliationsTotal`.

The two `/page` routes are what the Records screen reads. They search, filter
and sort in the database and answer `{people | companies, total, offset, limit,
hasMore}` (`limit` at most 200). People sort by `name`, `company`,
`lastActivity`, `updated` or `created`; companies by `name`, `people`,
`updated` or `created`. A person counts as linked to a company by an active
affiliation or by the company on their own row; `unaffiliated=true` keeps those
with neither. A meeting still to come does not count as recent activity. Each row says when it is a `possibleDuplicate`: the same email or
the same full name for people, the same name for companies. The `/duplicates`
routes name the look-alikes and why.

With `includeBelow=true`, an owner or admin of an organization (tenant) with
others below it gets one list over all of them, in one order. `organization=<id>`
keeps one of them, and one the caller cannot reach is a 404. Both also work on
`/affiliations/roles`. The two pages then add `organizations` (those covered),
`unreadable` (those that could not be read, left out of `total`), an
`organization` of `{id, name, kind}` on every row, and `depthLimit` when the
pages stop before `total` (an offset past it answers 422). Any other caller,
every service token included, gets their own tenant alone, and without the two
parameters the replies are unchanged. A person who opens one record also gets
its `organization`. See
[Tenant hierarchy](runbooks/TENANT_HIERARCHY.md#records-of-the-organizations-below).

A `PATCH` with `expectedUpdatedAt` (the `updatedAt` the edit was made on)
saves only if the record is still that version. Otherwise it answers 409 with
`{error, current}` and changes nothing. A field that does not pass answers 422
with `{error, fields}`, one reason per field. `""` clears a field.

**What each role reads.** Every signed-in role reads people and companies in
its own tenant; viewers and auditors cannot change them. Agent runs, remembered
facts and private assistant chats are operator records on their own screens, so
a person's `/runs` and `/memory` answer 403 below admin, and the timeline,
summary, messages and contact-360 leave those entries out. What they may show is
named (email, text messages, calls, meetings, notes, tasks and older CRM
conversations), so a chat on a new channel starts out hidden. A trimmed timeline
carries `limited: true`. Service tokens read everything, as before.

## Agent tools

Delivery agents can call these directly:

- `get_contact_360(id=..., timeline_limit=50)` — one-call holistic view
- `get_contact_360(identifier="jane@example.com", channel="email")` —
  resolve first, then fetch
- `list_contact_messages(id=..., channel=?, limit=?)` — full bodies
- `get_contact_360(companyId=...)` — a company's parent, chain, children,
  people by role and outside ids
- `set_affiliation(personId, companyId, role, attributes?, isActive?)`,
  `list_affiliations(personId? | companyId?, role?, activeOnly?)`,
  `list_company_children(companyId)`,
  `find_company_by_identifier(system, identifier)`,
  `find_person_by_identifier(system, identifier)` — see
  [Organization structure](#organization-structure) and `docs/TOOLS.md`
- `resolve_person_by_identifier(system, identifier, firstName?, …)`,
  `resolve_company_by_identifier(system, identifier, name?, domainName?)`,
  `create_conversation(subject, externalSystem, externalId, personId?,
  companyId?, channel?)`, `create_message(…, senderType?, senderName?,
  externalId?)` — see [Conversations keyed by an outside id](#conversations-keyed-by-an-outside-id)

Every id argument is validated at the tool boundary before the query runs:
person, company, note, task and notification ids must be UUIDs and
conversation ids integers. A hallucinated id (`{"id": "jane@example.com"}`,
`{"personId": "85105"}`) comes back as `{"error": "person id … is not a valid
id — expected a UUID; use search_people or list_people to find real person
ids"}` — a recoverable instruction to the model, where the unguarded call was
an `InvalidTextRepresentation` crash. Surrounding whitespace is stripped
rather than refused; the `urn:uuid:` form is refused, because Python parses it
and Postgres does not. `get_contact_360` says so in its own error: it takes an
email or phone as `identifier`, so it points there instead of at
`search_people`.

The check is `id_argument_error` in **`robothor/crm/tool_ids.py`**, and both
dispatchers of these tools call it — the engine handlers
(`robothor/engine/tools/handlers/crm.py`, in the decorator every handler
passes through) and the MCP surface
(`robothor/api/mcp.py::handle_tool_call`, which the operator's own Claude
sessions use). The argument classification cannot drift: a test reads every
`…Id` literal out of both modules and fails on any that is not classified as
a uuid id, an integer id, or explicitly not an id.

**Short ids** (`robothor/crm/short_ids.py`). Through the engine, a task,
note, person or company id may also be a prefix of at least 8 hex characters
(with dashes where a full id has them). If exactly one live record of that
type in the tenant starts with it, the call acts on that record and the result
carries `resolved_ids: {"<argument>": {"given": …, "used": "<full id>"}}`.
The prefix is replaced before the call is admitted, so a short and a full id
are the same action to the effect journal.

- **Several matches, or none:** refused with `candidates` (at most five, each
  with its full id, the shortest prefix that tells it apart, and its title),
  from the same tenant only.
- **A full-length id that does not exist** but whose first 8 characters match a
  live record: refused naming that record, never replaced. The lookup runs only
  after the call failed, so an id that exists costs nothing extra.
- **Every refusal** says `applied: false, outcome_unknown: false`: nothing was
  done, so nothing is fenced.
- **Delete and merge tools** keep demanding the full id.
- **Not covered:** conversations, whose ids are integers; a call into another
  tenant; a session whose CRM reads are scoped.

The lookup is a range scan on the primary key, so it stays cheap on a large
tenant.

## Cases

A **case** is any piece of open work an agent or the operator has to see
through: a reply owed, a document to chase, a decision to make. The platform
has no separate case table. A case is a CRM task (`crm_tasks`), created with
`create_task` and closed with `resolve_task` or `approve_task`, and every agent
that sets `task_protocol: true` in its manifest already works its inbox this
way (`list_my_tasks`, then IN_PROGRESS, then `resolve_task`).

### Field mapping

| Case | Task field | Notes |
|---|---|---|
| Id | `id` | The task UUID. Quote it in every message about the case. |
| Domain | `tags` | One tag per domain, e.g. `domain:billing`. |
| Entity references | `person_id`, `company_id` | The person or company the case is about. Other references (an order, a ticket in another system) go in `body` as links. |
| State | `status` | `TODO`, `IN_PROGRESS`, `REVIEW`, `DONE`. |
| Owner | `assigned_to_agent`, or `requires_human` | An agent id, or `requires_human: true` when a person has to act; the question goes in `question_for_operator`. |
| Next action | `next_action`, `next_action_agent` | One sentence: what happens next and who does it. |
| Due | `due_at` | When the case must be done by. The priority's SLA is kept apart, in `sla_deadline_at`. |
| Level | `tags` | e.g. `level:2`, when the deployment grades its cases. |
| Blockers | `blockers` | What the case is waiting on. |
| Evidence | `body` | Links to the messages, documents and runs that support the case. Task history records every transition and who made it. |

`next_action`, `blockers` and `question_for_operator` are written through the
DAL (`create_task`, `set_next_action`, `set_question` in
`robothor/crm/dal.py`); the agent-facing `create_task` and `update_task` tools
do not take them, so an agent states the next action in `body`.

### Hand-off

A hand-off is a reassignment plus a written reason. `update_task` with a new
`assignedToAgent` (or `requiresHuman: true` to hand it to a person) and a
`body` line that names **who** takes it, **what** they need to do and **by
when**, with `dueAt` moved if the deadline changed. Every automated hand-off
says all three; a hand-off that only changes the assignee leaves the next owner
to reconstruct the case from its history.

### Finding cases nobody is working

`list_tasks` takes two case filters:

- `overdue: true` keeps open tasks whose `due_at` has passed, oldest due first;
- `unowned: true` keeps open tasks no agent owns, or that wait on a person
  (`requires_human`).

Either filter excludes resolved tasks even when `status` is passed, and keeps a
task with no status. Together they list, for the caller's tenant, what the
`crm.cases_overdue` doctor check counts:

```bash
genus doctor --only crm.cases_overdue
```

`list_tasks` returns at most `limit` rows (50 by default) and its `count` is
the length of that page, so on a large backlog the doctor's total can be higher
than the listing. Ordering by due time keeps the oldest case, the one the
doctor names, on the first page.

The check warns (severity `recommended`) with a count of overdue unowned cases
and of overdue cases that need a person, each with the oldest task id and its
tenant, and passes when there are none. It counts every tenant its database
connection can see. With row-level security on (`ROBOTHOR_RLS_ENABLED=1` and a
role that does not bypass it), that is the one tenant bound to the connection,
and the detail says `in RLS scope <tenant>`. Otherwise it says `in any tenant`.
A scoped pass says nothing about other tenants. Run the check from an unscoped
session to cover them all.

An overdue case an agent owns is not counted: it is in that agent's inbox. A
task snoozed until a future `follow_up_at` is not overdue for the check or for
`list_tasks`; it comes back when the follow-up time passes, and the engine
publishes one `task.due` event for it ([Event bus](event-bus.md#a-task-falls-due-taskdue)). Answering the
operator's question (`answer_question`) clears `requires_human`, so an answered
case leaves the count.

## Testing

**Every change is TDD.** Per-channel write-through tests live in
`robothor/engine/tests/`. DAL and schema tests live in `tests/`. Mark
integration tests `@pytest.mark.integration`.

```bash
# Integration (real DB)
ROBOTHOR_TEST_DB_DSN="dbname=robothor_test user=$USER host=/var/run/postgresql" \
  venv/bin/python -m pytest tests/ robothor/engine/tests/ -m integration

# Unit (mocked DB)
venv/bin/python -m pytest tests/ robothor/engine/tests/ -m "not integration"
```

The `mock_get_connection` fixture in `tests/conftest_integration.py`
patches `get_connection` across every module and swallows `commit()` so
per-test rollback stays intact.

## Migration files

| File | Adds |
|---|---|
| `crm/migrations/046_person_linkage.sql` | person_id FKs on chat_sessions, agent_runs, channel_message_map, memory_facts + backfills |
| `crm/migrations/046b_orphan_cleanup.sql` | NULLs stale contact_identifiers.person_id pointers (one-time) |
| `crm/migrations/047_messaging_kernel.sql` | connected_account, message_thread, message, message_participant, message_attachment |
| `crm/migrations/048_voice_calendar.sql` | call_log, calendar_event, calendar_event_participant |
| `crm/migrations/049_timeline_activity.sql` | timeline_activity + initial backfill |
| `crm/migrations/113_add_do_not_contact.sql` | `crm_people.do_not_contact` + partial index on the opted-out rows |
| `crm/migrations/148_calendar_event_provider_identity.sql` | `calendar_event.provider` + `external_event_id` (backfilled), unique on `(tenant, provider, external_event_id)` |
| `crm/migrations/197_crm_find_tools_read_only.sql` | lets viewer and member roles use the two `find_*_by_identifier` reads |
| `crm/migrations/196_crm_affiliations.sql` | `crm_companies.parent_company_id`, `crm_company_identifiers`, `crm_affiliations`, with the tenant and hierarchy guards |

## Open work

- Twilio voice + SMS write-through (tables exist; hooks not yet wired)
- Memory facts extraction write-through (schema supports it; extraction
  path not yet updated)
- Helm Contact 360 detail page (API is ready; frontend not yet built)
- Consistency metric in health dashboard (orphan-row detection)

## Production rollout

Apply migrations to `robothor_memory` in order: 046, 046b, 047, 048, 049.
Each is additive — no service restart required. Backfills filter to
`deleted_at IS NULL` people, so they're safe against historical drift.
