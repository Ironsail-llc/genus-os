# Governed memory audit

`GET /api/audit/memory` lists recent governed memory events for the tenant in
the caller's verified bridge session. It is read only. Human `owner`, `admin`,
and `auditor` roles may use it; service tokens and other roles are refused.
An operator acting in a child tenant sees that tenant's events only.

Query parameters:

| Parameter | Meaning |
|---|---|
| `limit` | Page size, 1–100; default 50 |
| `cursor` | `next_cursor` from the preceding page |
| `target_id` | Opaque ID of an event target or its replacement |
| `action` | `correct`, `forget`, `remember_rejected`, `propose_procedure` or `propose_procedure_rejected` |

An unknown event code appears as `unknown`. Filters accept only the listed
actions and opaque target IDs. Other values return HTTP 422.

The response has `events`, `count`, and `next_cursor`. Events are ordered by
descending audit ID. Pass `next_cursor` back until it is `null`; keyset
pagination avoids duplicates when new events arrive during review.

Each event includes its action, opaque target and replacement IDs when
available, recording time and a small set of typed metadata. The projection
allows recognized reason, authority and visibility codes, opaque principal
IDs, timestamps, cascade status and support counts. It omits free-form
reasons, source references, procedure names, steps and claim text. The full
audit payload remains in the tenant-scoped database table.

The route reads `memory_orchestrator_audit` from migration 205. It checks
the session tenant against the database tenant in the same query. Run with
the application role. With tenant scoping enabled, the checkout supplies
the acting tenant. A single-tenant installation with checkout scoping off
must set `ROBOTHOR_TENANT_ID` or `ROBOTHOR_DEFAULT_TENANT`. Only a matching
process tenant can bind a transaction. A mismatch is forbidden. An empty
database tenant cannot select or append events under the application role.
Check these bindings before investigating an empty page.

Viewing a page creates no audit records. Only governed writes produce events,
so an installation without a writer starts with an empty history. Preserve
this table on application rollback. Removing audit history requires a separate
retention decision.
