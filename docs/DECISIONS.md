# Decisions in the Inbox

The Inbox lists everything that waits on a person, in one place: proposed
actions, questions an agent asked, workflow approvals, and tasks marked as
needing a person. This page says what is in the list, whose each item is, and
what happens when nobody decides. The rules live in `robothor/decisions/`; the
routes in `crm/bridge/routers/decisions.py`.

## What is listed

| Kind | What it is | How it is settled |
|------|------------|-------------------|
| `action` | A proposed effect in review ([Operations ledger](OPERATIONS.md)) | Approve or reject |
| `question` | A question an agent asked | Answer |
| `workflow` | An approval step in a workflow | Approve or reject, with an optional note |
| `task` | An open task with `requires_human`, not snoozed and not a dismissed suggestion | Approve, send back, answer or mark done, depending on its status |

A review list ([Workspaces](WORKSPACES.md)) is one more line, which opens the
list instead of being answered here. The proposals behind its items are not
listed or counted again.

A task that is sent back to its agent keeps `requires_human`, so it stays
listed until it is finished.

Totals count every match, not the page. The number on **Inbox** in the sidebar
and on Today is the count of open items, whatever is searched for or filtered. Items come in groups (for example one
group per kind of proposal), the group with the nearest deadline first.

An owner or administrator sees every item of the tenant. A member sees only the
actions they may decide themselves, as described under "Who may decide" in the
[Operations ledger](OPERATIONS.md). Nobody else is admitted.

## Practice activity

A plugin can run in practice mode: it records what it *would* have proposed, so
people can compare. That is activity, not a decision. It is listed under
**Practice**, to read only. It is never counted, never reminded about and never
deleted, and a person cannot approve it.

A payload is practice when it is an object with `mode` equal to `"observe"`, a
non-empty `plugin` name, and a `payload` key. Nothing else about the plugin
matters. See "Practice mode" in [Plugins](PLUGINS.md#practice-mode).

## Owner, backup and due date

Every item has all three without anybody setting them:

| | Default |
|---|---|
| Owner | The person it is for, if that person can decide it: the one a proposal was made for, the one whose run asked, or the task's assignee. Otherwise the administrators. |
| Backup | The administrators, or the tenant's owner when the administrators already own it. |
| Due | When it expires. For a task: its due date, else its deadline, else three days after it was created. |

An owner or administrator can change them on an open item. Naming an owner
grants nothing: only somebody who could already decide the item can be named.
A due date must be before the item expires. If two people change the same item
from the same view, the second is told to look again. If an owner's account is
closed, the item goes back to the administrators.

**Unassigned** means that no person is named, only a role.

## Reminders

The engine checks every minute, for its own tenant:

- The owner is reminded when half the time is left, at most 24 hours before the
  item is due.
- The backup is reminded when a quarter is left, at most 4 hours before.

One reminder covers everything due for that person, and links to it. It arrives
under Notifications in the Inbox. Nothing is sent after the due time, or for an
item that had less than 30 minutes to begin with. A restart sends nothing twice.

Each person can also turn on a daily summary, at an hour in their own time
zone. It is off until they do, and no summary is sent on a day when nothing
waits.

## Expired items

An item nobody decided in time moves to **Expired**, with the reason, and is
listed there for 90 days. After that a link still opens it. It can never be
approved: the check is made when the decision is recorded, not only in the list.
Nothing was done, with one exception. A workflow does what its approval step
sets as `on_timeout`: by default it stops, but it can be set to go on. **Runs**
shows what happened.

- **Dismiss** puts it away. The record itself is kept.
- **Propose again** makes a new proposal with the same content, which needs its
  own decision. It is offered only when the proposer declared that safe
  (`renewable`), and for emails from workspaces, whose mailbox and recipients
  are checked again when they are sent.
- An expired question can still be answered. The agent reads the answer on its
  next run.

## Deciding several at once

By default items are decided one by one. A group can be reviewed together only
when every chosen item was proposed with `groupable=True`. Emails are never
groupable, whatever the proposer says.

You select items, read a preview of each one, and then decide. The server checks
every item again and answers for each: one that expired or was decided meanwhile
is reported and changes nothing for the others. At most 100 items at a time.

## Routes

All are scoped to the tenant the session acts in. An id outside the caller's
reach is a 404.

| Route | Who | Does |
|-------|-----|------|
| `GET /api/decisions?state=&owner=&group=&q=&limit=&offset=` | Operators; members for their own | `{decisions, total, counts, groups, scope}`. `state` is `open`, `expired` or `practice`; `owner` is `all`, `mine` or `unassigned` |
| `GET /api/decisions/item/{kind}/{id}` | Same | One item in any state, `done` included |
| `GET /api/decisions/people` | Operators | Who can be named as an owner |
| `PUT /api/decisions/item/{kind}/{id}/owner` | Operators | Change `owner`, `backup` or `dueAt`; send `expectedRev` to refuse an out-of-date change (409) |
| `POST /api/decisions/item/{kind}/{id}/dismiss` | Operators; members for their own | Put an expired item away |
| `POST /api/decisions/item/action/{id}/renew` | Same | Propose an expired action again |
| `POST /api/decisions/group/preview` | Operators | What `{groupKey, ids}` would cover |
| `POST /api/decisions/group` | Operators | Decide `{groupKey, ids, approved}`, one result per item |
| `GET`, `PUT /api/decisions/settings` | Anyone the Inbox admits | The caller's own daily summary |

One item is still settled with `POST /api/approvals/{kind}/{id}`, or with
`POST /api/tasks/{id}/approve`, `reject`, `answer` or `resolve`.
`GET /api/approvals` keeps working for its callers: `count` is the true number
of approvals, questions and actions, and `waiting` adds the tasks.

The link to an item is `/?v=inbox&item=<kind>:<id>`.
