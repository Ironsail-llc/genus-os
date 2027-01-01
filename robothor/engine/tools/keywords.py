"""What a tool is FOR, in the words an operator would use for it.

A tool schema is written for the model that will call it, so its description
says what the tool does in the platform's vocabulary: ``gws_gmail_search``
"searches Gmail messages". Nobody asks for that. They ask to "check my email",
to "schedule a meeting", to "cancel the meeting" — and none of "email",
"meeting" or "cancel" appears anywhere in the schemas those requests should
reach. Measured on 2026-09-16 against the live registry:

    'check my email'              -> browser, gws_gmail_reply, gws_gmail_send
    'read my emails'              -> memory_block_read, read_file, ...
    'cancel the meeting'          -> []

``browser`` won the first because its description contains "check" and
"email" is not a substring of ``gws_gmail_*``. The calendar ones returned
nothing at all. Under deferred tool loading (Rip 16) ``tool_search`` is the
ONLY way the agent reaches a Gmail or Calendar tool, so a ranking that cannot
find them is the difference between replying to an email and shelling out to a
CLI the instance docs ban.

This module is the vocabulary layer: one table, keyed by registered tool name,
carrying

* ``keywords`` — the words a person uses for this capability. The ranker
  treats a keyword hit like a hit on the tool's own name, so "email" reaches
  ``gws_gmail_*`` and "meeting" reaches ``gws_calendar_*``.
* ``rank_bias`` — a tie-breaking nudge between siblings whose vocabulary is
  necessarily identical.
* ``when_to_use`` — one sentence, the FIRST sentence of the tool's
  description, for the tools that compete with a sibling (reply vs send, list
  vs create). Search returns it whole, so the disambiguating sentence is never
  the half that the length cap drops.

Why a table here rather than the keywords inline in each schema: the CRM mail
tools (``list_messages``, ``get_conversation``, ``get_inbox``) come from
``robothor.api.mcp.get_tool_definitions()``, not from ``get_engine_schemas()``,
and they were the other half of the defect — they rank for mail queries while
being ingested CRM conversations and the agent's own notification queue. One
table reaches both sources; two tables would drift.

Nothing here reaches the wire. :func:`robothor.engine.tools.registry.builtin_schemas`
stamps these onto the registry's copy of each schema, and the registry strips
them again before the schemas are advertised to a model, because ``keywords``
and ``when_to_use`` are not part of the OpenAI function-schema contract and a
strict provider rejects a request carrying an unknown key.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "ABSENT_CAPABILITIES",
    "TOOL_HINTS",
    "ToolHint",
    "absent_capability_note",
    "hint_for",
]


@dataclass(frozen=True)
class ToolHint:
    """The search vocabulary for one registered tool."""

    #: Single lowercase words a person would use for this capability. Matched
    #: after the same crude singularisation the query gets, so "email" covers
    #: "emails" and "meeting" covers "meetings" — list the singular.
    keywords: tuple[str, ...] = field(default_factory=tuple)

    #: One sentence saying when to pick THIS tool over its sibling. Must be the
    #: opening sentence of the tool's own description (a test asserts it), so
    #: the model reads it in the schema and search can return it uncut.
    when_to_use: str = ""

    #: A small nudge, added to the score of a tool that already matched.
    #:
    #: A family's tools necessarily share a vocabulary — every Gmail tool is
    #: about email — so the word "email" cannot order them and the tie fell out
    #: alphabetically, putting ``gws_gmail_get`` (which needs a message id the
    #: agent does not have yet) ahead of ``gws_gmail_search`` (which needs only
    #: a query). Positive for the one tool in a family an agent holding no ids
    #: must call first. Deliberately smaller than a single keyword hit, so it
    #: breaks near-ties and decides nothing else.
    rank_bias: float = 0.0


# ── The table ─────────────────────────────────────────────────────────
#
# Keywords are the *object* words as much as the verb words: the ranker will
# not credit an intent verb ("read", "check", "cancel") to a tool whose
# vocabulary does not mention the object the query named, which is what kept
# `read_file` and `memory_block_read` ahead of Gmail for "read my emails".

_MAIL: tuple[str, ...] = ("email", "mail", "gmail", "message")
_CALENDAR: tuple[str, ...] = (
    "calendar",
    "meeting",
    "event",
    "appointment",
    "schedule",
    "call",
)
_CHAT: tuple[str, ...] = ("chat", "space", "room", "hangout")
_CODING: tuple[str, ...] = (
    "code",
    "coding",
    "claude",
    "bug",
    "fix",
    "test",
    "repo",
    "commit",
    "job",
)
_PR: tuple[str, ...] = ("github", "pr", "pull", "code")
_DATADOG: tuple[str, ...] = (
    "datadog",
    "logs",
    "log",
    "errors",
    "error",
    "exceptions",
    "observability",
    "incident",
    "outage",
    "service",
    "production",
)

TOOL_HINTS: dict[str, ToolHint] = {
    "exec": ToolHint(keywords=("run", "shell", "command", "terminal", "execute")),
    # ── Claude Code driver ────────────────────────────────────────────
    "claude_code_start": ToolHint(
        keywords=(*_CODING, "delegate", "implement", "build", "write", "refactor", "start"),
        rank_bias=1.0,
        when_to_use=(
            "Use this to delegate a coding task to Claude Code, which edits, tests and "
            "commits in its own git worktree while you wait."
        ),
    ),
    "claude_code_wait": ToolHint(keywords=(*_CODING, "wait", "finish", "result", "done")),
    "claude_code_status": ToolHint(keywords=(*_CODING, "status", "progress", "check")),
    "claude_code_followup": ToolHint(keywords=(*_CODING, "followup", "follow", "correct", "retry")),
    "claude_code_cancel": ToolHint(keywords=(*_CODING, "cancel", "stop", "abort")),
    "claude_code_repo_prepare": ToolHint(
        keywords=(*_CODING, "clone", "checkout", "fetch", "prepare")
    ),
    "claude_code_publish": ToolHint(keywords=(*_CODING, *_PR, "publish", "push", "open", "draft")),
    # ── Live Gmail ────────────────────────────────────────────────────
    "gws_gmail_search": ToolHint(
        keywords=(
            *_MAIL,
            "inbox",
            "unread",
            "new",
            "sender",
            "sent",
            "received",
            "from",
            "read",
            "check",
            "search",
            "find",
            "thread",
            "sender",
        ),
        rank_bias=1.0,
        when_to_use=(
            "Use this first for any question about live email — it is the only tool that "
            "finds messages in the real mailbox."
        ),
    ),
    "gws_gmail_get": ToolHint(
        keywords=(*_MAIL, "read", "open", "body", "text", "thread", "attachment", "content"),
        when_to_use=(
            "Use this when you already have a message or thread id and need the text of "
            "the email itself."
        ),
    ),
    "gws_gmail_get_attachment": ToolHint(
        keywords=(
            *_MAIL,
            "attachment",
            "attached",
            "file",
            "download",
            "pdf",
            "spreadsheet",
            "excel",
            "word",
            "document",
            "open",
        ),
        when_to_use=(
            "Use this to open or read a file attached to an email, once gws_gmail_get "
            "has listed its attachment_id."
        ),
    ),
    "gws_gmail_reply": ToolHint(
        keywords=(*_MAIL, "reply", "respond", "answer", "thread", "follow"),
        when_to_use="Use this instead of gws_gmail_send for every reply to an existing thread.",
    ),
    # A workspace member's email for approval. Named for "email", so without a
    # counterweight it out-ranked the mail READ tools for "what did alice say
    # in her email"; it is the right tool only in a task workspace, where the
    # words below find it.
    "room_propose_email": ToolHint(
        keywords=("workspace", "task", "approve", "approval", "propose"),
        rank_bias=-20.0,
    ),
    "room_review_list_items": ToolHint(
        keywords=("workspace", "review", "list", "queue", "candidates", "filter", "sort"),
    ),
    "room_review_get_item": ToolHint(
        keywords=("workspace", "review", "item", "detail", "evidence", "history"),
    ),
    "room_review_upsert_item": ToolHint(
        keywords=("workspace", "review", "upsert", "add", "update", "queue"),
    ),
    "room_review_set_view": ToolHint(
        keywords=("workspace", "review", "filter", "sort", "show", "view", "select"),
    ),
    "gws_gmail_send": ToolHint(
        keywords=(
            *_MAIL,
            "send",
            "compose",
            "write",
            "draft",
            "forward",
            "outbound",
            "cc",
            "bcc",
            "recipient",
        ),
        when_to_use=(
            "Use this only to start a NEW conversation; for anything that answers an "
            "existing thread use gws_gmail_reply, which threads it correctly."
        ),
    ),
    "gws_gmail_modify": ToolHint(
        keywords=(*_MAIL, "label", "archive", "mark", "star", "move", "spam"),
        when_to_use=(
            "Use this to change an email's state — mark read or unread, archive, add or "
            "remove labels — never to read or send one."
        ),
    ),
    # ── Calendar ──────────────────────────────────────────────────────
    "gws_calendar_list": ToolHint(
        keywords=(
            *_CALENDAR,
            "agenda",
            "today",
            "tomorrow",
            "week",
            "busy",
            "free",
            "availability",
            "upcoming",
        ),
        rank_bias=1.0,
        when_to_use=(
            "Use this to READ the calendar — what is on it today, when someone is free, "
            "or to find the event id another calendar tool needs."
        ),
    ),
    "gws_calendar_create": ToolHint(
        keywords=(*_CALENDAR, "book", "invite", "attendee", "invitation", "arrange", "set"),
        when_to_use=(
            "Use this only to put a NEW event on a calendar. With guests it goes on YOUR "
            "calendar (you organize and own the notes/transcript; the operator is "
            "invited); with none, on the OPERATOR's."
        ),
    ),
    "gws_calendar_delete": ToolHint(
        keywords=(*_CALENDAR, "cancel", "delete", "remove", "drop"),
        when_to_use=(
            "Use this to cancel or remove an event you already have the id for; find the "
            "id with gws_calendar_list."
        ),
    ),
    "gws_calendar_add_attendees": ToolHint(
        keywords=(
            "calendar",
            "meeting",
            "event",
            "add",
            "attendee",
            "invite",
            "guest",
            "existing",
        ),
        when_to_use="Use this to add attendees to an EXISTING meeting while preserving existing guests and RSVPs.",
    ),
    "gws_calendar_update": ToolHint(
        keywords=(
            "calendar",
            "meeting",
            "event",
            "appointment",
            "update",
            "edit",
            "change",
            "move",
            "reschedule",
            "postpone",
            "rename",
            "existing",
            "remove",
            "guest",
        ),
        when_to_use=(
            "Use this to change an EXISTING event — move it to another time, rename it, edit "
            "its notes or place, or add or remove guests."
        ),
    ),
    "gws_calendar_respond": ToolHint(
        keywords=(
            "calendar",
            "meeting",
            "event",
            "invite",
            "rsvp",
            "accept",
            "decline",
            "tentative",
            "respond",
            "reply",
            "invitation",
        ),
        when_to_use="Use this to RSVP to an invitation: accept, decline or tentatively accept.",
    ),
    # ── Google Chat ───────────────────────────────────────────────────
    "gws_chat_send": ToolHint(
        keywords=(*_CHAT, "send", "post", "message", "notify"),
        when_to_use=(
            "Use this for Google Chat spaces only — it is not email and not the "
            "operator's own channel."
        ),
    ),
    "gws_chat_list_spaces": ToolHint(
        keywords=(*_CHAT, "list", "member", "channel"),
    ),
    "gws_chat_list_messages": ToolHint(
        keywords=(*_CHAT, "message", "history", "read", "conversation", "thread"),
    ),
    # ── CRM-ingested mail: NOT the live mailbox ───────────────────────
    #
    # These three came back for mail queries and for "look at my inbox" beside
    # the Gmail tools with nothing to tell them apart. Their vocabulary
    # deliberately omits "email", "mail" and "gmail": what they hold is the
    # CRM's ingested record of a conversation, which can be days stale and
    # never contains an unread message. The when_to_use sentence names the
    # tool to use instead, because search returns it whole. "contact" is not
    # among them either: "add a contact" is a CRM person, not a conversation —
    # and neither is "archive", which in operator speech is the Gmail label
    # action and never a CRM noun. With it here, "archive that email" returned
    # these two at positions 2 and 3, which is the masquerade this table exists
    # to end.
    "list_messages": ToolHint(
        keywords=("crm", "conversation", "correspondence", "history", "record", "ingested"),
        when_to_use=(
            "Use this for the CRM's stored record of past correspondence with a contact; "
            "for live email use gws_gmail_search."
        ),
    ),
    "get_conversation": ToolHint(
        keywords=("crm", "conversation", "transcript", "history", "record", "ingested"),
        when_to_use=(
            "Use this for one stored CRM conversation thread; for a live Gmail thread use "
            "gws_gmail_get."
        ),
    ),
    # ── Tasks: a family of eight that ties on the noun ──
    #
    # "my google tasks" put `approve_task` first — eight *_task tools tie on
    # the `task` keyword with no intent verb to separate them, and the answer
    # fell out alphabetically. The same entry-point rule the mail and calendar
    # families use: the tool an agent with no task id must call first wins the
    # tie. It also stops the absent-capability note, which names list_my_tasks,
    # from contradicting the ranking printed beside it.
    "list_my_tasks": ToolHint(
        keywords=("task", "todo", "queue", "assigned", "work", "backlog"),
        rank_bias=1.0,
    ),
    # The filtered list: "the five most urgent open tasks" is a question about
    # priority and status across every task, which only this tool answers.
    "list_tasks": ToolHint(
        keywords=("task", "urgent", "priority", "important", "open", "status", "overdue"),
    ),
    # ── Companies: a family of six, on a noun the sales tools now share ──
    #
    # "look up a company by name" returned `view_image`, `list_companies` and
    # `look`: the first and third both claim the verb "look", and `company`
    # stopped discriminating between them and the CRM family once ten sales_*
    # schemas started mentioning companies too. IDF is doing its job — the term
    # really did become common — so the family needs vocabulary of its own, and
    # the entry point an agent holding no id must call first needs the same
    # tie-break the task family uses.
    "get_company": ToolHint(
        keywords=(
            "company",
            "organisation",
            "organization",
            "business",
            "account",
            "employer",
            "firm",
            "crm",
            # "look up a company": the affiliation tools (set_affiliation,
            # list_company_children, find_company_by_identifier) made the noun
            # commoner again, so the entry point carries the verb people use.
            "look",
        ),
        rank_bias=1.0,
    ),
    "get_inbox": ToolHint(
        keywords=("notification", "alert", "agent", "queue", "pending", "unacked"),
        when_to_use=(
            "Use this for the agent's own notification queue, which is not email; for the "
            "operator's mailbox use gws_gmail_search."
        ),
    ),
    # ── Images: one picture, or a folder of them ──────────────────────
    #
    # Two tools that necessarily share a vocabulary, and the reason this table
    # exists: under deferred loading `tool_search` is how the agent reaches
    # either, and "sort these photos" matched neither name. No `rank_bias` on
    # either, because the vocabularies already separate — "sort", "label",
    # "categorise", "many" and "each" reach only the batch tool, while "look",
    # "read", "chart" and "diagram" reach only the single one. A bias here
    # would distort a query the keywords already answer.
    "view_image": ToolHint(
        keywords=(
            "image",
            "picture",
            "photo",
            "screenshot",
            "chart",
            "diagram",
            "graph",
            "figure",
            "scan",
            "look",
            "see",
            "view",
            "show",
            "read",
            "visual",
            "png",
            "jpg",
            "jpeg",
        ),
        when_to_use="Look at ONE image file — a photo, screenshot, chart, diagram or scan.",
    ),
    "analyze_image": ToolHint(
        keywords=(
            "image",
            "picture",
            "photo",
            "screenshot",
            "sort",
            "label",
            "categorise",
            "categorize",
            "classify",
            "filter",
            "search",
            "folder",
            "batch",
            "many",
            "each",
            "which",
            "caption",
            "describe",
            "visual",
            "png",
            "jpg",
            "jpeg",
        ),
        when_to_use="Ask one question about up to 200 images at once.",
    ),
    # The words a model reaches for when it is ABOUT to write fifty turns of
    # the same call. Measured 2026-09-16: the three benchmark tasks we scored
    # zero on are the three where the competing harness looped its tools from
    # inside code, and none of "loop", "batch", "for each" or "every" appeared
    # anywhere in a schema that could have answered.
    "execute_code": ToolHint(
        keywords=(
            "loop",
            "batch",
            "each",
            "every",
            "many",
            "bulk",
            "iterate",
            "repeat",
            "script",
            "python",
            "code",
            "programmatic",
            "automate",
            "ids",
            "list",
            "fetch",
            "process",
            "parse",
            "transform",
        ),
        when_to_use=(
            "Use this when the SAME tool call repeats over many items — loop over ids, "
            "fetch each page, check every file."
        ),
    ),
    # ── The browser, and the words it lost ────────────────────────────
    #
    # `browser`'s description used to be 8,410 characters because the
    # delegated-execution wording was appended to it. Splitting that back out
    # (every agent on every instance was paying ~2,100 schema tokens for a
    # feature nobody had enabled) also removed the only occurrences of words
    # that have nothing to do with a grant. Measured over the whole registry,
    # browser's rank before the split -> after it:
    #
    #     'submit a web form'              3 -> not in top 10
    #     'enter credit card details'      4 -> gone
    #     'fill in a payment form'         1 -> 8
    #     'purchase something online'      1 -> gone
    #     'pay for a subscription'         1 -> gone
    #     'take a screenshot of a website' 4 -> 7
    #     'log in to a website'            2 -> gone
    #
    # Restoring them HERE rather than in the description is the whole point of
    # this table: the ranker reads them, `wire_schema` strips them, and the
    # model pays nothing. Every word describes what a browser does with no
    # grant at all — reaching a checkout page is Playwright; being allowed to
    # pay at it is the broker's question, asked at execution time.
    #
    # Deliberately NOT here: "check", "read", "find", "open". `browser` won
    # "check my email" on the word "check" before this table existed, and
    # `test_browser_schema_paths_and_ranking.py` pins that it stays out of the
    # mail, calendar and CRM queries.
    "browser": ToolHint(
        keywords=(
            "web",
            "website",
            "site",
            "page",
            "url",
            "form",
            "submit",
            "login",
            "signin",
            "checkout",
            "cart",
            "shop",
            "order",
            "purchase",
            "buy",
            "pay",
            "payment",
            "card",
            "subscription",
            "browse",
        ),
    ),
    # ── GitHub pull-request review ────────────────────────────────────
    "github_pr_diff": ToolHint(
        keywords=(*_PR, "diff", "change", "patch", "read", "review"),
        rank_bias=0.5,
    ),
    "github_pr_files": ToolHint(keywords=(*_PR, "diff", "file", "patch", "change", "review")),
    "github_compare": ToolHint(
        keywords=(*_PR, "diff", "compare", "commit", "since", "rereview", "review")
    ),
    "github_create_review": ToolHint(
        keywords=(*_PR, "review", "approve", "comment", "request", "change", "post", "inline")
    ),
    "github_reply_review_comment": ToolHint(
        # Not "respond"/"thread": "respond to the thread" means email first.
        keywords=(*_PR, "review", "reply", "comment")
    ),
    "github_resolve_threads": ToolHint(
        keywords=(*_PR, "review", "resolve", "thread", "close", "comment")
    ),
    "github_search_code": ToolHint(
        keywords=("github", "code", "search", "repo", "repository", "grep", "find", "source"),
    ),
    "github_read_file": ToolHint(
        keywords=("github", "code", "file", "read", "repo", "repository", "source", "directory"),
    ),
    # ── pr-reviewer suite ─────────────────────────────────────────────
    "pr_review_intake": ToolHint(keywords=(*_PR, "review", "intake", "poll", "queue", "chat")),
    "pr_review_prepare": ToolHint(
        keywords=(*_PR, "review", "prepare", "checkout", "start", "task")
    ),
    "pr_review_finalize": ToolHint(
        keywords=(*_PR, "review", "finalize", "post", "verdict", "result")
    ),
    "pr_review_work": ToolHint(keywords=(*_PR, "review", "worker", "run", "queue", "drain")),
    "pr_review_status": ToolHint(
        keywords=(*_PR, "review", "status", "report", "queue", "latency", "stuck", "how")
    ),
    "n8n_list_workflows": ToolHint(
        keywords=("n8n", "automation", "workflow", "list", "active", "health", "status")
    ),
    "n8n_recent_failures": ToolHint(
        keywords=("n8n", "automation", "workflow", "failure", "failed", "error", "broken", "run")
    ),
    # ── Datadog (the organization's own, read-only) ───────────────────
    "datadog_logs_search": ToolHint(
        keywords=(*_DATADOG, "search", "read", "lines", "message", "find", "show")
    ),
    "datadog_logs_aggregate": ToolHint(
        keywords=(*_DATADOG, "count", "how", "many", "group", "breakdown", "rate", "spike"),
    ),
    "datadog_spans_search": ToolHint(
        keywords=(*_DATADOG, "apm", "spans", "span", "traces", "latency", "slow", "requests"),
    ),
    "datadog_trace_get": ToolHint(
        keywords=(*_DATADOG, "apm", "trace", "traces", "spans", "request", "tree", "follow"),
    ),
    "datadog_monitors_list": ToolHint(
        keywords=(*_DATADOG, "monitors", "monitor", "alerts", "alerting", "firing", "paging"),
    ),
    "datadog_metrics_query": ToolHint(
        keywords=(*_DATADOG, "metrics", "metric", "timeseries", "graph", "cpu", "throughput"),
    ),
    # ── The tenant tree ───────────────────────────────────────────────
    # An agent looking for this searches "tenant", "organization", "portfolio",
    # "holdings", "cross-tenant", "rollup". "Company", "organisation" and
    # "business" are deliberately absent: they are the CRM company family's
    # words (see `get_company`), and claiming them here pushed that getter out
    # of "look up a company by name". An agent with child tenants holds this
    # tool directly and its context names it, so search needs only these.
    "org_overview": ToolHint(
        keywords=(
            "tenant",
            "portfolio",
            "holding",
            "subsidiary",
            "child",
            "parent",
            "cross",
            "org",
            "fleet",
            "overview",
            "rollup",
        ),
        rank_bias=1.0,
    ),
    # A child company's OWN tools (its connectors), through the bridge. The
    # words are the ones an agent uses when the parent lacks a connector the
    # child has: "connector", "integration", "plugin", "remote".
    "org_tools": ToolHint(
        keywords=("tenant", "child", "connector", "integration", "plugin", "remote", "catalogue"),
    ),
    "org_tool_read": ToolHint(
        keywords=("tenant", "child", "connector", "integration", "remote", "read"),
    ),
    "org_tool_write": ToolHint(
        keywords=("tenant", "child", "connector", "integration", "remote", "write", "change"),
    ),
    # ── How an agent behaves ──────────────────────────────────────────
    # An owner says what an agent did wrong, not "standing instructions". Not
    # "correct", "wrong" or "change": a contact or a task can be those too.
    "read_agent_instructions": ToolHint(
        keywords=("behavior", "behaviour", "behave", "prompt"),
    ),
    "update_agent_instructions": ToolHint(
        keywords=("behavior", "behaviour", "behave", "prompt", "rule", "mistake", "teach"),
    ),
    "restore_agent_instructions": ToolHint(
        keywords=("undo", "revert", "earlier"),
    ),
    # ── A person's own connected apps ─────────────────────────────────
    "list_my_apps": ToolHint(
        keywords=("connected", "account", "app", "apps", "connection"),
    ),
    "use_my_app": ToolHint(
        keywords=("connected", "account", "app", "external", "connection"),
    ),
    # ── When a workflow runs, and what it does ────────────────────────
    "pause_workflow": ToolHint(
        keywords=("stop", "hold", "suspend", "disable", "halt", "workflow"),
    ),
    "resume_workflow": ToolHint(
        keywords=("unpause", "again", "continue", "enable", "workflow"),
    ),
    "reschedule_workflow": ToolHint(
        keywords=("schedule", "time", "later", "earlier", "cron", "hour", "workflow"),
    ),
    "read_workflow": ToolHint(
        keywords=("text", "step", "steps", "yaml", "definition", "version", "workflow"),
    ),
    "edit_workflow": ToolHint(
        keywords=("change", "update", "rewrite", "step", "message", "text", "workflow"),
    ),
    "restore_workflow": ToolHint(
        keywords=("undo", "revert", "earlier", "back", "version", "shipped", "workflow"),
    ),
}


# ── Capabilities this platform does not have ──────────────────────────
#
# An agent that searches for a Drive or Sheets tool gets whatever ranked
# least badly — `find_procedure` for "find a document in google drive",
# CRM list_* tools for "my google tasks" — and then calls it. Saying so
# outright is cheaper than any ranking change, and it is the same answer
# docs/TOOLS.md gives a human.
#: ``(trigger words, the sentence search adds)``. Every trigger must match for
#: the note to fire, so "drive" alone does not accuse a disk of being Google's.
ABSENT_CAPABILITIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("google", "drive"),
        "There is no Google Drive tool on this platform. Use exec with a Workspace CLI.",
    ),
    (
        ("google", "doc"),
        "There is no Google Docs tool on this platform. Use exec with a Workspace CLI.",
    ),
    (
        ("google", "sheet"),
        "There is no Google Sheets tool on this platform. Use exec with a Workspace CLI.",
    ),
    (
        ("google", "task"),
        "There is no Google Tasks tool on this platform. The task tools here are the "
        "CRM's own — list_my_tasks to read them, create_task to add one. Use exec "
        "with a Workspace CLI for Google Tasks.",
    ),
    (
        ("google", "contact"),
        "There is no Google Contacts tool on this platform. The contact tools here are "
        "the CRM's own (list_people, get_person, create_person). Use exec with a "
        "Workspace CLI.",
    ),
    (
        ("spreadsheet",),
        "There is no spreadsheet tool on this platform. Use exec with a CLI, or "
        "read_file / write_file for a CSV.",
    ),
)


def hint_for(name: str) -> ToolHint | None:
    """The search vocabulary for one tool, or ``None`` if it has none."""
    return TOOL_HINTS.get(name)


def absent_capability_note(query: str) -> str:
    """A sentence naming a capability this platform does not have, or ``""``.

    Matched on the raw lowercased query rather than the ranker's content words
    so that "docs" and "document" both reach the Docs answer.
    """
    lowered = query.lower()
    for triggers, note in ABSENT_CAPABILITIES:
        if all(trigger in lowered for trigger in triggers):
            return note
    return ""
