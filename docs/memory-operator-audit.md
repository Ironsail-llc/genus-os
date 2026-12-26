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
| `target_id` | Events whose target or replacement has this ID |
| `action` | Exact action such as `correct`, `forget`, or `propose_procedure` |

The response has `events`, `count`, and `next_cursor`. Events are ordered by
descending audit ID. Pass `next_cursor` back until it is `null`; keyset
pagination avoids duplicates when new events arrive during review.

Each event includes its action, target and replacement IDs, timestamp, and a
small allowlist of metadata such as actor, reason, and procedure name. Claim
text, raw procedure steps, and unknown payload keys are withheld. Credential,
email, and phone shapes in visible text are redacted; control characters are
escaped. The full audit payload remains in the tenant-scoped database table.

This route reads `memory_orchestrator_audit` from migration 205. It repeats
the verified tenant in the SQL predicate. With the application role, the
database connection must carry an explicit tenant. An unbound or empty
tenant cannot select or append audit history. Run the bridge with tenant
scoping enabled and verify the acting tenant before investigating an empty
page. No audit entries are created by viewing a page. Only governed writes
produce events, so an installation without a writer starts with an empty
history.
