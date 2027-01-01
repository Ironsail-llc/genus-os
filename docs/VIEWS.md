# Views

A view is a live screen made of blocks: tables, boards, records, numbers,
charts, timelines, text and forms. The assistant draws one beside the chat when
you ask to see something, and changes it as you talk. You sort, filter, select,
open and act in it yourself. Keep one to come back to it, or share it with your
company.

## What you can do in a view

- **Sort, search, filter, choose columns.** The server does it over every
  record, not only the page on screen.
- **Trust the numbers.** The count on a board's column, a number and a chart are
  of every matching record, not of the cards or rows loaded so far. A board says
  how many cards it has loaded and loads more; a chart or timeline that leaves
  something out says so.
- **Open a record** beside the list, or over it when there is not enough room.
  Back returns you to the same place in the list.
- **Edit in place and act.** Which cells you can edit and which actions you see
  depend on your role. The server checks again when you press.
- **Select rows.** The assistant is told which records you selected, so "email
  these two" works.
- **Save it**, privately or shared. A shared view shows each person only the
  records they may see.

| You are | You can |
|---|---|
| **Viewer** | Open, sort, filter and search. No edits, no saved views of your own |
| **Member** | Everything a viewer can, edit people, companies and tasks, complete a task, save and share views |
| **Owner or admin** | Everything a member can, see agents and runs, approve a task or send it back, finish a task that needs a person, change a shared view |

If something changed since your screen drew it, your edit is refused and the
view reloads, so nobody's change is overwritten unseen.

## Where a view opens

| Where you ask | Where it opens |
|---|---|
| **Agent chat** | On the canvas beside it. On a phone the canvas takes the screen, and **Chat** at the top goes back |
| **A workspace** | Beside that conversation, or over it when both do not fit |
| **The chat docked beside another place** | Over the page, when you press the view under the reply |

**Saved views**, a tab in **Work**, lists your own and the ones shared with
you. A list of people or companies in **Records** becomes one with **Save as
view**. The view keeps the search, every filter and the order, and is named
after them, such as "People: creator at Acme Clinic".

| Link | Opens |
|---|---|
| `/?v=work&tab=views&view=<id>` | A saved view, in Work |
| `/?v=chat&view=<id>` | The same view on the canvas, beside the chat |

**Open page** on a record leads to its own page: a person or company in
Records, a task or workspace in Work, an agent in Agents, a run in Admin.

## What the assistant can do

It can show a view, change it and, when you ask, save it. It cannot press
anything in it: no agent tool runs a record's action. It is not sent the rows
either; your browser reads them, as you. See
[the view tools](TOOLS.md#views-view_).

With each message the app sends the ids of what you have open and selected.
The server reads those records again as you, leaves out anything you may not
see, and tells the assistant their names for that one turn. For a view of your
own it adds its blocks, so the assistant can change it without reading it first.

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
keeps its meaning. Words are compared in any case. A field with a fixed set of
values, such as a task's `status`, refuses any other. `group` (`{field, measure, of, bucket}`) counts or sums over
every matching record, for charts and numbers.

`people` and `companies` are matched and searched as in Records, so both show
the same rows and total:

- `role`, `company` and `company_id` match any of a person's current company
  links; the two company fields also match the company on the person's own row.
  A role together with a company means that role at that company. `company_id`
  with `is_null` finds people linked to no company.
- `last_activity_at` is the last contact. Below owner and admin, assistant chats
  do not count. `gte` `now-30d` finds people active in the last 30 days. `lt`
  finds those whose last contact is older; people never contacted have no date,
  so `is_null` finds them.
- `people` on a company counts everyone linked to it; `eq` `0` finds companies
  without people.
- A search needs every word, in any of the fields Records searches.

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

When a tool description or field changes, measure whether a model still draws the
right rows: `scripts/dev/measure_view_tools.py` asks 20 everyday requests of any
OpenAI-compatible server and checks the drawn views against made-up records in a
test database.

A source is one entry in `robothor/views/sources.py`: a fixed `FROM`, a scope
that names the caller's company, and a list of fields. Where a screen already
lists the same records, use its own conditions, as `people` and `companies` use
those in `robothor/crm/records.py`. An action is one entry
in `robothor/views/actions.py`: its label, inputs, confirmation, roles and the
function that does it. A request can only name what is listed there; no text
from a request becomes part of a query.
