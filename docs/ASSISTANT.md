# Private Assistant chats

The Assistant answers one signed-in person in chats only they can open. It acts
when asked, as that person, and today it looks things up; it changes nothing.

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

## The agent

`assistant`, from `templates/agents/core/assistant`. Every preset includes it,
and an instance that does not have it gets it when the engine starts. Its tools
are listed one by one and are all named `search_*`, `get_*` or `list_*`, which is
what an ordinary member may run. A tool with another name needs a
`role_permissions` rule for members as well as a line in the manifest.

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
| `POST /chats/{id}/messages` `{content}` | Keeps the message and streams the answer |
| `GET /chats/{id}/stream` | The running answer from its start, or one `idle` event |
| `POST /chats/{id}/stop` | `{stopped}`. What was said so far stays |
| `GET /search?q=&limit=` | `{results: [{chat, snippet}]}` over titles and words |
| `/projects`, `/projects/{id}` | `{name, instructions}`. Deleting one keeps its chats |
| `/prompts`, `/prompts/{id}` | `{title, body}` |
| `GET`, `PATCH /preferences` | `{instructions, confirmChanges}` |

An answer is a stream of server-sent events: `turn` first (`chatId` and the kept
`message`), then `delta` (`text` to add) and the tool and status events of the
other chats, and `done` last (`text`, `status`, `messageId`, `runId`). `status` is
`completed`, `stopped` or `failed`. `text` in `done` is the whole answer and
replaces what the deltas built up.

The answer belongs to the chat, not to the page: closing the page does not stop
it, and `stream` picks it up. A second message while one is being answered is
409 `busy`.

## For code

- The session key is `agent:assistant:chat:{id}`. Only the server writes it
  (`robothor/assistant/keys.py`), and the other chat routes answer 404 to a
  caller who sends one.
- `robothor/assistant/store.py` takes the person with every call.
  `owner_of_session_key(key, tenant_id)` says whose a live chat is.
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
  One that reads `chat_messages` adds `not_private_sql(...)`.
