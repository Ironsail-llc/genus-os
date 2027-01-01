# Private Assistant chats

The Assistant answers one signed-in person in chats only they can open. It acts
when asked, as that person. Today it looks things up, reads the files it is given
and makes new ones; it changes no record. A person can also hand a job to another
agent from a chat.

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
what it was asked. No CRM task is opened for the run, even with `auto_task` on.

An admin can stop a run from the Runs page, as with any run. That shows them
nothing that was said.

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

They are constants in `robothor/assistant/files.py`. A proxy in front of the
dashboard has to let a request of 25 MB through.

**Kinds.** Any kind can be kept and downloaded. Word, Excel, PowerPoint, PDF, CSV,
plain text and pictures can be read. One that cannot says why in a few words,
`Damaged` or `Password-protected`, and the Assistant is told the same.

**Reading.** Documents are parsed in a process of their own, and macros never
run. A long file is read in parts of 30,000 characters, and a message carries only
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
  with what the agent said; when the agent gave up, which leaves the job open; and
  when the job was closed or deleted in Work.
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
installs it again. To retire it, remove it and leave an empty file in its place
(`docs/agents/assistant.yaml`) before the restart. People then keep their chats
and can read and delete them, but get no new answers.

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
| `GET /chats/{id}/stream` | The running answer from its start, or one `idle` event |
| `POST /chats/{id}/stop` | `{stopped}`. What was said so far stays |
| `POST /files`, a form with `file` and `projectId?` | Keeps a file (201). Without a project it waits for the message that sends it. Over the limit is 413 |
| `GET /files?chatId=` or `?projectId=` | `{files}`, the oldest first, without `preview` |
| `GET /files/{id}`, `?download=1`, `DELETE` | The file's description, its bytes, or 204 |
| `GET /agents` | `{agents: [{id, name}]}` a job can go to. 502 `agents_unavailable` when the engine does not say |
| `POST /chats/{id}/handoff` `{handoffId, agentId, text, fileIds?}` | Sends the job (201). `handoffId` is a UUID the caller makes; sent again it changes nothing and answers the same. 403 `forbidden` for an agent that is not in the list, 503 `unavailable` when nothing was sent |
| `GET /search?q=&limit=` | `{results: [{chat, snippet}]}` over titles and words |
| `/projects`, `/projects/{id}` | `{name, instructions}`. Deleting one deletes its files and keeps its chats |
| `/prompts`, `/prompts/{id}` | `{title, body}` |
| `GET`, `PATCH /preferences` | `{instructions, confirmChanges}` |

An answer is a stream of server-sent events: `turn` first (`chatId` and the kept
`message`), then `delta` (`text` to add) and the tool and status events of the
other chats, and `done` last (`text`, `status`, `messageId`, `runId`). `status` is
`completed`, `stopped` or `failed`. `text` in `done` is the whole answer and
replaces what the deltas built up.

A file is `{id, name, type, size, state, detail, projectId, preview, createdAt}`.
`state` is `ready` or `failed`, and `detail` is a few words, such as `12 pages`,
`2 sheets` or why it cannot be read. `preview` is how it starts: `{kind: "text",
text, more}`, `{kind: "table", columns, rows, more}` or null. A kept message has
`files` (`[{id, name}]`), an answer that made files has `items` (`[{kind: "file",
id, title}]`), and so has its `done`.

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
- A new place that stores, logs or shows what a run said asks
  `robothor.assistant.privacy.is_private_run(run)` or `in_private_chat()` first.
  One that reads `chat_messages` adds `not_private_sql(...)`.
