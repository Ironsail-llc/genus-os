# Views

A view is a live screen made of blocks: tables, boards, records, numbers,
charts, timelines, text and forms. This page describes what a view may contain,
who may do what in one, and the API that serves it.

## What you can do in a view

- **Sort, search, filter, choose columns.** The server does it over every
  record, not only the page on screen.
- **Edit in place and act.** Which cells you can edit and which actions you see
  depend on your role. The server checks again when you press.
- **Save it**, privately or shared. A shared view shows each person only the
  records they may see.

| You are | You can |
|---|---|
| **Viewer** | Open, sort, filter and search. No edits, no saved views of your own |
| **Member** | Everything a viewer can, edit people, companies and tasks, complete a task, save and share views |
| **Owner or admin** | Everything a member can, see agents and runs, approve a task or send it back, finish a task that needs a person, change a shared view |

If a record changed since it was read, an edit is refused (409), so nobody's
change is overwritten unseen. No agent tool runs a record's action, and the
routes refuse a service token.

## The shape of a view

```json
{ "version": 1, "title": "Open tasks", "blocks": [
  { "id": "b1", "component": "render_data_table",
    "source": { "name": "tasks", "params": {
      "filters": [{ "field": "status", "op": "in", "value": ["TODO", "IN_PROGRESS"] }],
      "sort": [{ "field": "due_at", "dir": "asc" }], "search": "", "limit": 50, "offset": 0 } },
    "props": { "columns": ["title", "status", "owner", "due_at"] },
    "actions": ["task.complete", "open"] } ] }
```

A block has a live `source`, or fixed data in `props`, never both. A block of a
published workspace report is a valid fixed block. A view with fixed figures
stays private: only live blocks, text and forms can be shared, because live
blocks are read again as the person who opens them. Text is shown as written.

| Source | Who may read it |
|---|---|
| `people`, `companies`, `tasks` | Everyone in the company |
| `workspaces` | Your own; all of them for an owner or admin |
| `agents`, `runs` | Owner and admin |

Filters are `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `contains` and
`is_null`. A date may be relative (`today`, `today-7d`, `now`), so a saved view
keeps its meaning. `group` (`{field, measure, of, bucket}`) counts or sums over
every matching record, for charts and numbers.

## The API

All under `/api/views`, for a signed-in person. A service token is refused.

| Route | What it does |
|---|---|
| `POST /query` | `{source, params}` to `{columns, rows: [{ref, rev, cells}], total, actions}` |
| `POST /action` | `{action, target: {type, id}, input, expectedRev?}` |
| `GET /catalog` | The sources and actions this person has |
| `GET /`, `GET /{id}`, `GET /current` | Saved and shared views, one view, the draft last shown |
| `POST /`, `PUT /{id}`, `DELETE /{id}` | Keep, change or delete a view; changes carry `expectedRev` |

A refusal is `{"detail": {"error", "message", "field"}}`: 403 when the role
does not allow it, 404 when the record is not there for this person, 409 with
`currentRev` when it changed, 422 when the request names something that is not
on the server's lists.

## Adding a source or an action

A source is one entry in `robothor/views/sources.py`: a fixed `FROM`, a scope
that names the caller's company, and a list of fields. An action is one entry
in `robothor/views/actions.py`: its label, inputs, confirmation, roles and the
function that does it. A request can only name what is listed there; no text
from a request becomes part of a query.
