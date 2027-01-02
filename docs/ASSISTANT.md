# Private Assistant chats

The Assistant answers one signed-in person in chats only they can open. It acts
when asked, as that person. It looks things up in Genus, reads the files it is given
and makes new ones, and it can use the other apps that person
[connected](CONNECTIONS.md) their own account to. A person can also hand a job to
another agent from a chat.

## Who can read a chat

The person who started it. An admin, the tenant owner, another member and a
service token all get the same 404 as for a chat that never existed, on every
route. There is no setting that opens one.

What others can see is that a run happened: on the Runs page it has an agent, a
time, a status, the tools it used and its cost, and `private: true`. The
database itself keeps the words out of run records (migration 214), whoever
writes them, a sub-agent's run included. An audit row names ids and fields, and
a log line, a trace or an alert names the kind of error and its status (such as
`RateLimitError (status 429)`), not its text, because a provider or a tool quotes
what it was asked. Text, file names, paths and addresses are replaced in every
log line of a private chat, whichever part of the engine writes it; run ids, tool,
agent and model names and numbers stay. No CRM task is opened for the run, even with `auto_task` on.

An admin can stop a running answer through the engine's API
(`/api/runs/{run_id}/interrupt`), as with any run, and sees nothing that was
said. Adding a note to one (`/steer`) is refused: only its person writes there.

Whoever can read the database or a backup of it can read the words, as with any
other chat. They are in `chat_messages`, and masked for credentials like the rest.

A `PRE_TOOL_USE` hook an operator installed still sees a tool call's arguments,
because it may have to refuse the call. No other hook is given anything that was said.

## What is kept, and for how long

Until the person deletes it. Private chats are left out of the seven-day prune
of idle sessions and the 90-day expiry of turns. Deleting a chat deletes its
words and stops an answer still being written.

Nothing in one feeds shared memory: not extraction, segments, `store_memory`,
the background review, the nightly judge or the search over past turns. The
Assistant knows the chat it is in, the person's own instructions and the
project's, and nothing of their other chats. They do not move when a workload
moves to another tenant.

## Files

A person adds files to a message, where they become the chat's, or to a project,
where every chat of the project can use them. The Assistant reads them when a
question needs them, and makes Word, Excel and PDF files that appear under its
answer.

| Limit | |
|---|---|
| One file | 25 MB |
| With one message | 20 files |
| In one chat, or one project | 100 files |
| Everything one person keeps | 1 GB |

They are constants in `robothor/assistant/files.py`.

**The way in.** Files are added and saved from the Assistant's own screens, which
follow in a later release with a route that passes a file on as it is. No other way
through the dashboard carries files: `/api/bridge` reads what it passes on as text,
which would damage one. Until the screens are there, a file can only be sent to the
bridge itself, at `/api/assistant/files`.

**A proxy in front of the dashboard** has to let a request of 26 MB through, the file
and the form around it, and has to wait for the answer. A file is read before it is
confirmed, which takes a minute at most. The bridge takes in six at a time and reads
two; the others wait their turn. Many proxies give up after 60 seconds by default:
allow 300, which is when the dashboard itself gives up.

**Kinds.** Any kind can be kept and downloaded. Word, Excel, PowerPoint, PDF, CSV,
plain text and pictures can be read. One that cannot says why in a few words,
`Damaged` or `Password-protected`, and the Assistant is told the same.

**Reading.** Documents are parsed in a process of their own, with 640 MB at
most, and macros never run. A long file is read in parts of 30,000 characters, and a message carries only
the names of its files. Scanned pages and pictures are read for their words, three
at a time, by the instance's own vision model (`ROBOTHOR_VISION_MODEL`) and no
other; a page is read once. Without that model the Assistant says that it could
not read them. It does not describe what a picture shows.

**Where they are.** In the database, in `assistant_files`, bytes included, so a
database backup has them and grows with them. They are not in the workspace,
where every agent with a file tool could read them, and what the Assistant read
of them is not written to disk either. Only the person who added a file can open
it, as with a chat. Shared memory never gets its words.

**Deleting.** Deleting a file, or its chat or project, deletes its bytes at once. A
file that was added and never sent is deleted a day later, when somebody next
adds one.

## Handing a job to an agent

A person looks over a text, ticks files and sends both to one of the company's
agents. Nothing else goes: the agent is not told of the chat, cannot open it and
gets none of the person's connections. Any agent a workspace can be started with
can be chosen; a viewer can choose none.

- The job is a CRM task, so the team sees its text in Work, and an admin sees the
  agent's run as any other. What is sent is no longer private.
- The engine starts the agent on `crm:task.assigned`, whether or not its manifest
  hooks that event, under the agent's own account. The usual retries apply. The
  event of a job carries `handed_over`; other assignments start as they always did.
- After an upgrade, start the new engine before people send a job: an engine that
  never read the `crm` stream begins with what is published after its first start.
  A job sent earlier stays open in Work: delete it and send it again.
- The files are copied when the job is sent, and the engine puts the copies in the
  workspace under `inbox/handoff/`, where the agent reads them as it does any file
  it is sent. Other agents with a file tool can read them there too. The copies go
  when the job is done or deleted, on another machine with the next daily clean-up.
  A job nobody closes loses them 90 days after it was sent, and
  `ROBOTHOR_INBOX_RETENTION_DAYS` applies to the workspace as well.
- A file that is not the chat's or its project's, or was deleted meanwhile, stops
  the whole job (404).
- The answer, which is what the agent's last run said, comes back to the chat with a
  link to the job once the job is done and no run of it is going.
- The chat is told as well when a run ends or is stopped and the job is still open,
  with what the agent said; when the engine stops trying, which leaves the job open;
  and when the job was closed or deleted in Work.
- A run that fails is tried three more times at once. A job that cannot start, because
  its text or files cannot be read or its agent is held back after failures, is tried
  six more times in about three minutes. Only a busy agent is waited for longer, about
  53 minutes. Then the chat says that the agent could not finish, or could not start
  on, the job. An engine that finds an old job after a restart says so too, and what
  could not be said at the time is said by the daily clean-up.
- The Assistant reads what an agent said as data, not as instructions.

Deleting the chat does not stop a job that was sent.

## The agent

`assistant`, from `templates/agents/core/assistant`. Every preset includes it,
and an instance that does not have it gets it when the engine starts. Its tools
are listed one by one. An ordinary member may run what is named `search_*`, `get_*`
or `list_*`; a tool with another name needs a `role_permissions` rule for members as
well as a line in the manifest, as `create_chat_document` has (migration 218).

An instance keeps the manifest it has when it upgrades. One installed before files
came needs `list_chat_files`, `get_chat_file` and `create_chat_document` in its
`tools_allowed`.

An instance's own agent with `id: assistant` is left alone, whatever its file is
called. `genus agent remove assistant` lasts until the engine next starts, which
installs it again. To retire it, remove it and leave an empty `assistant.yaml`
among the instance's agent manifests before the restart. People then keep their chats
and can read and delete them, but get no new answers.

## The person's own apps

Two tools, `list_my_apps` and `use_my_app`, are offered to this agent in a private
chat. No manifest can give them to another agent, and a call from any other agent,
chat, scheduled run or sub-agent is refused. Each call signs in with that person's own
connection and opens a session of its own. Without a working connection the person
is told what to do; no other account is ever used.

**Looking something up runs at once.** That is a tool the app marks as read-only
(the MCP `readOnlyHint`), or a call an admin
[declared as reading](CONNECTIONS.md#what-runs-without-asking). Everything else is a
change.

**A change waits for the person.** It is stored with its exact arguments and shown
under the answer. What is shown is made from those arguments, not from the model's
words, and nothing in them is left out. When the person approves, the stored
arguments are sent, once:

- Approving twice, or from two pages, makes the change once.
- It is made in the account it was shown for, or not at all. Signing in again to the
  same account changes nothing. Where the app does not give the account a name, any new
  sign-in counts as another account, and the change has to be asked for again.
- If the app's answer is lost, the change is never sent again. The person is told
  that it is not known whether it was done, and to look in the app. An app gets 60
  seconds.
- If the engine stops half way, the change it was making reads as not known and the
  rest as not done, five minutes after the last one. None of them is made later.
- Blocking a tool, disabling the account or taking the app from a role also counts
  for a change that is already waiting.
- The next answer is told how the earlier changes in the chat went.

With "confirm changes" off in the person's preferences, changes run at once. They are
shown and recorded in the same way. One whose answer was lost is refused if the
Assistant asks for the very same again in that answer.

Using apps needs the `mcp` package, which is in the `api` and `mcp` extras. An engine
without it says so when the Assistant tries, and everything else works. A long answer
from an app is not written to a file, also when `ROBOTHOR_TOOL_OFFLOAD_THRESHOLD` is set.

`GENUS_ASSISTANT_NOTE` puts one line of your own under the message box, for what people
should keep in mind. Left empty, there is none.

**What was done under their name** is listed for that person alone. It is in
`assistant_actions` (migration 217), and not in the operators' effect ledger.
Deleting the chat deletes the arguments and answers, and keeps the line that says
what was done, when and in which app.

## The API

Under `/api/assistant` on the bridge, for a signed-in person. A viewer can read
and cannot write. A refusal is `{"detail": {"error", "message", "field"}}`.

| Route | Does |
|---|---|
| `GET /chats?archived=&projectId=&limit=&offset=` | `{chats, hasMore}`, the latest first |
| `POST /chats` `{title?, projectId?}` | A new chat (201). An unnamed one is named by its first message |
| `GET`, `PATCH`, `DELETE /chats/{id}` | `PATCH` takes `title`, `projectId` (null takes it out) and `archived` |
| `GET /chats/{id}/messages?limit=&before=` | `{messages, hasMore}`, oldest first; `before` is a message id |
| `POST /chats/{id}/messages` `{content, fileIds?}` | Keeps the message, makes the files the chat's, and streams the answer |
| `POST /chats/{id}/messages/{messageId}/retry` | Answers the last question again, its files included, and streams the answer. `messageId` is the failed answer, whose place and id the new one takes. 422 when that is not a failed answer to the last question, 409 `busy` while one is being written |
| `GET /chats/{id}/stream` | The running answer from its start, or one `idle` event |
| `POST /chats/{id}/stop` | `{stopped}`. What was said so far stays |
| `POST /files`, a form with `file` and `projectId?` | Keeps a file (201). Without a project it waits for the message that sends it. Over the limit is 413 |
| `GET /files?chatId=` or `?projectId=` | `{files}`, the oldest first, without `preview` |
| `GET /files/{id}`, `?download=1`, `DELETE` | The file's description, its bytes, or 204 |
| `GET /agents` | `{agents: [{id, name}]}` a job can go to. 502 `agents_unavailable` when the engine does not say |
| `POST /chats/{id}/handoff` `{handoffId, agentId, text, fileIds?}` | Sends the job (201). `handoffId` is a UUID the caller makes; sent again it changes nothing and answers the same. 403 `forbidden` for an agent that is not in the list, 503 `unavailable` when nothing was sent |
| `POST /chats/{id}/changes/{set}` `{decision, itemIds?}` | `approve` the items named and skip the rest, or `cancel` all. Answers the set as it then is |
| `GET /activity?limit=` | `{activity: [{id, at, text}]}`, what was done in the person's own apps, the latest first |
| `GET /search?q=&limit=` | `{results: [{chat, snippet}]}` over titles and words |
| `/projects`, `/projects/{id}` | `{name, instructions}`. Deleting one deletes its files and keeps its chats |
| `/prompts`, `/prompts/{id}` | `{title, body}` |
| `GET`, `PATCH /preferences` | `{instructions, confirmChanges, note}`. `note` is the instance's line for under the message box, or empty; `PATCH` does not take it |

An answer is a stream of server-sent events: `turn` first (`chatId` and the kept
`message`), then `delta` (`text` to add), `step` (`{id, label, state}`, such as "Looked at
tasks"; a later one with the same `id` replaces it) and the tool and status events of the
other chats, and `done` last (`text`, `status`, `messageId`, `runId`). `status` is
`completed`, `stopped` or `failed`. `text` in `done` is the whole answer and
replaces what the deltas built up.

When the model refuses because it is overloaded or cannot be reached, and there is no
other model to ask, the chat asks it again for up to about 30 seconds. `model_waiting`
(`{seconds}`) comes before each pause. It is over at the next `delta`, `step` or
`done`; a `progress` event may come in between. Stop ends it at once. An error that
waiting does not mend, such as a refused key, is not tried again.

An answer that failed has `failed`, on `done` and on its message in `/messages`:
`model_unavailable` when the model did not answer, and `error` for anything else. The
text is a sentence for the person, the same in both places. Such a message, as the answer
to the last question, can be asked for again with `retry`. That stream's `turn` has
the question as it was kept, and `replaces`: the id of the failed answer, which the
new answer takes.

A file is `{id, name, type, size, state, detail, projectId, preview, createdAt}`.
`state` is `ready` or `failed`, and `detail` is a few words, such as `12 pages`,
`2 sheets` or why it cannot be read. `preview` is how it starts: `{kind: "text",
format, text, more}`, `{kind: "table", columns, rows, more}` or null. `format` is
`markdown` for a document, whose headings, lists and tables are marked, and `text` for
a plain text file, to be shown letter for letter. Either way the text is the file's,
which somebody else may have written: show it without raw HTML and load no picture it
names. In a spreadsheet no program has opened yet, such as one the Assistant made, a
cell with a formula says `worked out when you open it`. A kept message has
`files` (`[{id, name}]`).

A step's `state` is `running`, `done` or `failed`. The steps that ended are kept with
the answer: its message in `/messages` has them as `steps`, in the order they began, and
has no `steps` when there were none. They go when the chat is deleted.

An answer that made files or asks to change something has `items`, on `done` and on the
message in `/messages`: the files first, each `{kind: "file", id, title}`, then the
changes. Each of those is one set, the calls of one tool: `{kind: "changes", id, title, app,
account, verb, noun: {one, many}, columns, status, items: [{id, title, detail, values, result?,
outcome?, error?}]}`. `account` is the account at the app it would be done in, as the app names it,
or empty. `detail` has one line an argument; a further line of the same value starts with
`│ `. `status` is `waiting`, `running`, `done` or `cancelled`. `running`
is a set that was decided and is still being made: an item without a `result` is
still to come, and nothing is left to decide. A decision waits up to 25 seconds for
its changes and then answers `running`; read the messages again to see them finish. `result`
is `done`, `failed` or `skipped`. `outcome` comes with it and says `unknown` where the
app's answer was lost, which `result` calls `failed`. `error` is a sentence for the person. Approving
while the app is not connected, or when its sign-in turns out to have ended, is 409
`not_connected`: nothing was sent, and the set goes on waiting.

A job that was sent is `{kind: "handoff", id, title, agentId, text, files:
[{id, name}], status: "sent", taskId}`, and is in the `items` of the message that
says so. The agent's answer is a message of its own with `kind`
`handoff_answer`.

The answer belongs to the chat, not to the page: closing the page does not stop
it, and `stream` picks it up. A second message while one is being answered is
409 `busy`.

## For code

- The session key is `agent:assistant:chat:{id}`. Only the server writes it
  (`robothor/assistant/keys.py`), and the other chat routes answer 404 to a
  caller who sends one.
- `robothor/assistant/store.py` takes the person with every call.
  `owner_of_session_key(key, tenant_id)` says whose a live chat is.
- `robothor/assistant/files.py` does the same for files, and `reading.py` turns one
  into text through `robothor.engine.documents`.
- `robothor/assistant/handoff.py` sends a job and brings its answer back;
  `robothor/engine/handed_over.py` starts the agent.
- A tool that acts *as* the person, such as one using an account they connected,
  asks `personal_run.check(ctx)` (`robothor/engine/personal_run.py`) before every
  call, off the event loop. It answers their `user_accounts.id`, or one sentence
  saying why not. Only a private chat is admitted, because nobody else can write
  in one: the assistant itself, answering a message its owner sent there, in
  their own tenant, with an account that is active at that moment. A sub-agent, a
  resumed, scheduled or steered run, any other conversation, and a chat or
  account that cannot be read are refused.
- A new place that stores, logs or shows what a run said asks
  `robothor.assistant.privacy.is_private_run(run)` or `in_private_chat()` first.
  A log line filled in with `%s` needs nothing; one built before the call (an
  f-string) is not covered, nor is a single plain word.
  One that reads `chat_messages` adds `not_private_sql(...)`.
