"""Constants for the tool registry."""

from __future__ import annotations

#: How many characters of one tool's result are PERSISTED with the run step.
#:
#: Precisely: ``robothor.engine.tracking._truncate_json`` cuts to this, head
#: and tail with a ``[... truncated N chars ...]`` marker in the middle, on the
#: two paths that write the ``steps`` row. It is NOT applied to the message the
#: model sees — that is built in ``AgentSession.record_tool_call``, where the
#: only shortening is ``tool_offload_threshold``, which defaults to 0 and is
#: therefore off.
#:
#: A handler still has to fit inside it — for narrower reasons than the first
#: two corrections claimed, both of which were also wrong. Resume reads
#: ``agent_run_checkpoints.messages`` and persistent history reads
#: ``chat_messages.message``; neither selects this column. Nor does the run
#: viewer: ``crm/bridge/routers/runs.py`` lists the step columns it wants and
#: ``tool_output`` is not among them.
#:
#: Two things do read it back:
#:
#: * ``scripts/cleanup_benchmark_crm_debris.py`` parses ``tool_output->>'id'``
#:   to find the CRM rows a benchmark left behind. A row cut mid-JSON is debris
#:   the cleanup cannot identify, so cannot remove — the one place where
#:   truncation does real damage today;
#: * ``bench/wildclaw/run_one.py`` selects it per step when grading a run.
#:
#: Cutting blind also lands the hole wherever the character count falls:
#: ``gws_gmail_get`` returned the raw Gmail API JSON with the body as one
#: base64 string, so the stored record of every long email was two halves of a
#: base64 blob. A handler that caps itself keeps the beginning intact and says
#: ``body_truncated``.
#:
#: Defined here, in the leaf module, because both the writer (``tracking``) and
#: the handlers that fit inside it need it, and a second copy of a number is a
#: second number.
MAX_TOOL_OUTPUT_CHARS = 4000

# Sub-agent spawning tools
SPAWN_TOOLS = frozenset({"spawn_agent", "spawn_agents"})

# Git tools (Nightwatch system)
GIT_TOOLS = frozenset(
    {"git_status", "git_diff", "git_branch", "git_commit", "git_push", "create_pull_request"}
)

# Claude Code driver (robothor/engine/coding/). Opt-in: listed in OPT_IN_TOOLS.
CLAUDE_CODE_TOOLS = frozenset(
    {
        "claude_code_start",
        "claude_code_status",
        "claude_code_wait",
        "claude_code_followup",
        "claude_code_cancel",
        # Clone an allowlisted remote; push a verified job and open a draft PR.
        "claude_code_repo_prepare",
        "claude_code_publish",
    }
)

# pr-reviewer suite (robothor/pr_review/). Opt-in: listed in OPT_IN_TOOLS.
PR_REVIEW_TOOLS = frozenset(
    {
        "pr_review_intake",
        "pr_review_prepare",
        "pr_review_finalize",
        "pr_review_work",
        "pr_review_status",
    }
)

# ── Workspace tool families (mail, calendar, chat) ──────────────────────
#
# The ONE place a Workspace tool name is spelled. Every guard, accounting and
# verification table elsewhere derives from these, so a tool keeps every guard
# whichever provider serves it. ``test_tool_families.py`` fails on a literal
# Workspace tool name anywhere else in the package.

MAIL_SEARCH_TOOL = "gws_gmail_search"
MAIL_GET_TOOL = "gws_gmail_get"
MAIL_ATTACHMENT_TOOL = "gws_gmail_get_attachment"
MAIL_SEND_TOOL = "gws_gmail_send"
MAIL_REPLY_TOOL = "gws_gmail_reply"
MAIL_MODIFY_TOOL = "gws_gmail_modify"
CALENDAR_LIST_TOOL = "gws_calendar_list"
CALENDAR_CREATE_TOOL = "gws_calendar_create"
CALENDAR_UPDATE_TOOL = "gws_calendar_update"
CALENDAR_ADD_ATTENDEES_TOOL = "gws_calendar_add_attendees"
CALENDAR_RESPOND_TOOL = "gws_calendar_respond"
CALENDAR_DELETE_TOOL = "gws_calendar_delete"
CHAT_SEND_TOOL = "gws_chat_send"
CHAT_LIST_SPACES_TOOL = "gws_chat_list_spaces"
CHAT_LIST_MESSAGES_TOOL = "gws_chat_list_messages"

MAIL_READ_TOOLS: frozenset[str] = frozenset({MAIL_SEARCH_TOOL, MAIL_GET_TOOL, MAIL_ATTACHMENT_TOOL})
#: Tools that put a message in someone's inbox.
MAIL_SEND_TOOLS: frozenset[str] = frozenset({MAIL_SEND_TOOL, MAIL_REPLY_TOOL})
MAIL_WRITE_TOOLS: frozenset[str] = MAIL_SEND_TOOLS | {MAIL_MODIFY_TOOL}

CALENDAR_READ_TOOLS: frozenset[str] = frozenset({CALENDAR_LIST_TOOL})
CALENDAR_CREATE_TOOLS: frozenset[str] = frozenset({CALENDAR_CREATE_TOOL})
#: Edits to an existing event (the effect-ledger journalled writes).
CALENDAR_EDIT_TOOLS: frozenset[str] = frozenset(
    {CALENDAR_UPDATE_TOOL, CALENDAR_ADD_ATTENDEES_TOOL, CALENDAR_RESPOND_TOOL}
)
CALENDAR_WRITE_TOOLS: frozenset[str] = (
    CALENDAR_CREATE_TOOLS | CALENDAR_EDIT_TOOLS | {CALENDAR_DELETE_TOOL}
)

CHAT_READ_TOOLS: frozenset[str] = frozenset({CHAT_LIST_SPACES_TOOL, CHAT_LIST_MESSAGES_TOOL})
CHAT_SEND_TOOLS: frozenset[str] = frozenset({CHAT_SEND_TOOL})
CHAT_TOOLS: frozenset[str] = CHAT_READ_TOOLS | CHAT_SEND_TOOLS

WORKSPACE_TOOLS: frozenset[str] = (
    MAIL_READ_TOOLS | MAIL_WRITE_TOOLS | CALENDAR_READ_TOOLS | CALENDAR_WRITE_TOOLS | CHAT_TOOLS
)

# Google Workspace tools (gws CLI). Kept as the historical name.
GWS_TOOLS = WORKSPACE_TOOLS

# Browser automation tool
BROWSER_TOOLS = frozenset({"browser"})

# In-conversation todo list
TODO_TOOLS = frozenset({"todo_write"})

# Long-running per-agent goals
GOAL_TOOLS = frozenset({"create_goal", "get_goal", "update_goal"})

# Desktop control tools (computer use)
DESKTOP_TOOLS = frozenset(
    {
        "desktop_screenshot",
        "desktop_click",
        "desktop_double_click",
        "desktop_right_click",
        "desktop_mouse_move",
        "desktop_drag",
        "desktop_scroll",
        "desktop_type",
        "desktop_key",
        "desktop_window_list",
        "desktop_window_focus",
        "desktop_launch",
        "desktop_describe",
    }
)

# Federation tools
FEDERATION_TOOLS = frozenset({"federation_query", "federation_trigger", "federation_sync_status"})

# A2A v1.0 agent delegation & discovery tools
A2A_OPT_IN_TOOLS = frozenset({"a2a_delegate", "a2a_reply", "a2a_task_status"})
A2A_TOOLS = frozenset({"a2a_discover"}) | A2A_OPT_IN_TOOLS

# Skill tools
SKILL_TOOLS = frozenset({"invoke_skill", "list_skills", "create_skill", "update_skill"})

# MCP client tools (call external MCP servers)
MCP_CLIENT_TOOLS = frozenset(
    {"mcp_list_servers", "mcp_list_tools", "mcp_call_tool", "mcp_read_resource"}
)

# Workflow approval relay tools (delivery agent relays operator decisions from
# chat into the engine; legacy agent_messages/team_scratchpad tools retired in
# favor of A2A_TOOLS).
MESSAGING_TOOLS = frozenset(
    {
        "list_pending_approvals",
        "approve_workflow_step",
        "reject_workflow_step",
    }
)

# AutoResearch experiment tools
EXPERIMENT_TOOLS = frozenset(
    {"experiment_create", "experiment_measure", "experiment_commit", "experiment_status"}
)

# AutoAgent benchmark tools
BENCHMARK_TOOLS = frozenset(
    {
        "benchmark_define",
        "benchmark_run",
        "benchmark_compare",
        "benchmark_run_for_agent",
        "benchmark_run_fleet",
    }
)

# JIRA Cloud API tools (dev team operations)
JIRA_TOOLS = frozenset(
    {
        "jira_search",
        "jira_get_issue",
        "jira_get_sprint",
        "jira_get_board_velocity",
        "jira_list_boards",
        "jira_create_issue",
        "jira_add_comment",
        "jira_transition_issue",
        "jira_update_issue",
    }
)

# JIRA write tools: they create, edit, comment on and move tickets as the
# instance's account, so they are OPT_IN_TOOLS (below): offered only to a
# manifest that names them. Migration 153 is the RBAC half.
JIRA_WRITE_TOOLS = frozenset(
    {
        "jira_create_issue",
        "jira_add_comment",
        "jira_transition_issue",
        "jira_update_issue",
    }
)

# Settings tools (GEN-42): the owner's assistant reads and changes the
# instance's declared settings through robothor.settings.operator — the same
# functions `genus config` and the bridge call. Owner-only in the handler and
# in RBAC (migration 152).
CONFIG_TOOLS = frozenset({"config_get", "config_set"})

# GitHub REST API tools (dev team operations)
GITHUB_API_TOOLS = frozenset(
    {
        "github_list_prs",
        "github_get_pr",
        "github_pr_stats",
        "github_commit_activity",
        "github_review_stats",
        "github_pr_diff",
        "github_pr_files",
        "github_compare",
        "github_search_code",
        "github_read_file",
    }
)

# GitHub review-posting tools: they write to someone else's pull request, so
# they are OPT_IN_TOOLS (below): offered only to a manifest that names them.
GITHUB_REVIEW_WRITE_TOOLS = frozenset(
    {
        "github_create_review",
        "github_reply_review_comment",
        "github_resolve_threads",
    }
)

# DevOps metrics storage tools
DEVOPS_METRICS_TOOLS = frozenset(
    {
        "devops_store_metric",
        "devops_query_metrics",
    }
)

# n8n monitor tools: read the snapshot the n8n poller keeps (never n8n itself)
N8N_TOOLS = frozenset(
    {
        "n8n_list_workflows",
        "n8n_recent_failures",
    }
)

# Datadog tools (handlers/datadog_logs.py, handlers/datadog_more.py): a tenant
# reads its own logs, spans, traces, monitors and metrics in a shared Datadog
# account, each bounded by its part of the scope. Read-only, but log lines and
# span resources carry what customers typed, so the family is OPT_IN_TOOLS.
DATADOG_TOOLS = frozenset(
    {
        "datadog_logs_search",
        "datadog_logs_aggregate",
        "datadog_spans_search",
        "datadog_trace_get",
        "datadog_monitors_list",
        "datadog_metrics_query",
    }
)

# Identity mapping tools (CRM contact_identifiers)
IDENTITY_TOOLS = frozenset(
    {
        "link_identity",
        "resolve_identities",
    }
)

# Report rendering tools
REPORT_TOOLS = frozenset(
    {
        "render_report",
        "render_devops_report",
    }
)

# Workspace tools (robothor/engine/tools/handlers/rooms.py). Opt-in: listed in
# OPT_IN_TOOLS, and always given to the main agent (registry._get_filtered_names).
ROOM_TOOLS = frozenset(
    {
        "room_create",
        "room_update",
        "room_list",
        "room_read",
        "room_share",
        "room_unshare",
        "room_archive",
        "room_duplicate",
        "room_restore_revision",
        "room_admin_reassign",
        "room_run",
        # Tasks in workspaces (handlers/room_tasks.py).
        "room_task_accept",
        "room_task_dismiss",
        "room_open_task",
        # Proposes an email for the person to approve; never sends.
        "room_propose_email",
        # Review list workspaces (handlers/room_review.py); never exposes decide.
        "room_review_list_items",
        "room_review_get_item",
        "room_review_upsert_item",
        "room_review_set_view",
    }
)

# View tools (robothor/engine/tools/handlers/views.py): draw on the screen of the
# person being talked to. Opt-in and the main agent's, like ROOM_TOOLS. None can
# act on a record: that is a signed-in person's request to the bridge.
VIEW_TOOLS = frozenset({"view_list", "view_read", "view_show", "view_update", "view_save"})

# The files of a private Assistant chat (robothor/engine/tools/handlers/chat_files.py).
# The assistant agent's and no other's: naming one in another manifest adds nothing
# (registry._get_filtered_names), and the handlers answer in a private chat only.
CHAT_FILE_TOOLS = frozenset({"list_chat_files", "get_chat_file", "create_chat_document"})

# Tools that change how an agent or a workflow behaves, for an owner or admin who
# asks in the chat (robothor/engine/operator_access.py; each handler asks that
# rule first).
# The main agent has them and no other agent can: naming one in a manifest adds
# nothing (registry._get_filtered_names).
OPERATOR_ACCESS_TOOLS = frozenset(
    {
        # An agent's standing instructions (handlers/operator_instructions.py).
        "read_agent_instructions",
        "update_agent_instructions",
        "restore_agent_instructions",
        # A workflow's pause, schedule and text (handlers/workflow_control.py).
        "pause_workflow",
        "resume_workflow",
        "reschedule_workflow",
        "read_workflow",
        "edit_workflow",
        "restore_workflow",
    }
)

#: A person's own connected apps (``personal_apps``). The Assistant has them in a
#: private chat; no other agent or run does, whatever its manifest names.
PERSONAL_APP_TOOLS = frozenset({"list_my_apps", "use_my_app"})

#: What a refusal of one of them advises: neither an allow row for the role nor an
#: entry in a manifest opens it.
OPERATOR_ACCESS_UNLOCK = "an owner or admin asks the main agent for it in a chat of their own"

# Branches that agents are NEVER allowed to push to or commit on
PROTECTED_BRANCHES = frozenset({"main", "master"})

# ── Deny-list entries that name no registered tool, on purpose ─────────
#
# A tool name in an ALLOW table has to resolve or the table is a lie: the agent
# is advertised a tool that does not exist, or a manifest's entry is dropped
# after one journald warning. A name in a DENY table is different — denying
# something that does not exist costs nothing and covers the day a plugin, an
# adapter or a rename brings it into being. That is a real defence and it is
# also indistinguishable from rot, which is how `gws_calendar_update` (a
# real tool now),
# `gws_gmail_draft` and `send_email` survived in four engine tables for months
# while an agent read them in the source and hallucinated calls to them.
#
# So the deliberate ones are written down HERE, once, and
# ``test_registered_tool_names.py`` enforces both directions: a deny table may
# only name a tool that is dispatchable or is listed below, and nothing listed
# below may be dispatchable — the moment one of these becomes a real tool, this
# entry has to go, and the suite says so.
UNREGISTERED_DENY_GUARDS: frozenset[str] = frozenset(
    {
        # Filesystem verbs other harnesses use; this engine has write_file.
        "append_file",
        "create_file",
        "edit_file",
        # Channel sends. Delivery here is the run's delivery_mode, and the
        # Telegram tools belong to a plugin that may or may not be installed.
        "message",
        "send_message",
        "send_telegram",
        "telegram_send",
        # A browser sub-verb and a voice verb, neither of them a tool name.
        "browser_navigate",
        "speak",
        # The vault writer is `vault_set`; `vault_put` is the name people try.
        "vault_put",
        # Scheduler verbs: the registered one is `register_user_cron`.
        "create_schedule",
        "register_cron",
        "update_schedule",
    }
)

# Tools a call may point at another tenant with a `tenant` argument
# (robothor/engine/tools/cross_tenant.py). Dispatch strips the argument and runs
# the handler inside `tenant_scope(target)` with `ctx.tenant_id` set to the
# target, so a tool belongs here only when EVERYTHING its handler reads comes
# from the database through `ctx.tenant_id` and a connection checked out during
# the call. Each was read before it was added. Left out on purpose:
#   classify_run_failure  compares the run with THIS engine's boot time; a
#                         child's runs belong to another engine process.
#   search_memory         appends installed memory providers' recall, which
#                         is not tenant-scoped, and writes a fact-access row.
#   list_my_tasks, get_inbox, list_agent_tasks
#                         "this agent's own" queue; the agent's id means
#                         nothing in another tenant. list_tasks covers it.
#   get_metadata_objects, get_object_metadata
#                         schema metadata, the same for every tenant.
#   buddy_*, get_fleet_achievement_score, get_accretion_ledger
#                         compute or write; not plain tenant reads.
CROSS_TENANT_READS: frozenset[str] = frozenset(
    {
        # Observability (agent_runs, agent_schedules, agent_reviews, benchmark_results).
        "list_agent_runs",
        "get_agent_run",
        "list_agent_schedules",
        "get_agent_stats",
        "list_agent_reviews",
        "get_agent_review",
        "get_agent_performance_summary",
        # CRM, through the DAL with tenant_id=ctx.tenant_id.
        "list_tasks",
        "get_task",
        "list_tasks_summary",
        "list_notes",
        "get_note",
        "list_people",
        "get_person",
        "list_companies",
        "get_company",
        "list_conversations",
        "get_conversation",
        "list_messages",
        "search_records",
        "get_contact_360",
        "list_contact_messages",
        # devops_metrics_snapshots.
        "devops_query_metrics",
        # Datadog: the scope comes from scope_for(ctx.tenant_id) alone.
        *DATADOG_TOOLS,
    }
)

# Writes a call may point at another tenant with `tenant` (and describe with
# `dry_run: true`). Each keeps its own approval tier and RBAC check: those key
# on the tool name, which does not change. Every one is a CRM mutator, so its
# handler also refuses a benchmark run (handlers/crm.py _CRM_MUTATING_TOOLS).
# No agent tool enables or disables a schedule, so none is listed.
CROSS_TENANT_WRITES: frozenset[str] = frozenset(
    {
        "create_task",
        "update_task",
        "create_note",
        "update_note",
        "send_notification",
    }
)

# The only cross-tenant writes a run without the verified owner may make:
# leaving work for a child's team, not changing what it already has.
UNATTENDED_CROSS_TENANT_WRITES: frozenset[str] = frozenset({"create_task", "send_notification"})

# A child company's OWN tools, run in its engine through the bridge
# (handlers/org_remote.py). Not on the lists above: they take `tenant` in their
# own schema, admit the call themselves, and never run under tenant_scope.
ORG_REMOTE_TOOL_NAMES: frozenset[str] = frozenset({"org_tools", "org_tool_read", "org_tool_write"})

# Read-only tools for plan mode — tools with no side effects.
READONLY_TOOLS: frozenset[str] = frozenset(
    {
        # File/system
        "read_file",
        "list_directory",
        # Regex over workspace file contents; opens files read-only.
        "search_files",
        # Sleeps up to 300s and returns; touches nothing. A wait cut short was
        # journalled as an uncertain write and fenced every later wait.
        "wait_seconds",
        # Looking at an image reads a file and mutates nothing. Asking a
        # vision model about a batch of them spends tokens, which is a cost
        # and not a side effect: nothing on this box or anywhere else changes.
        "view_image",
        "analyze_image",
        # The deferred-loading meta-tools that only look: a search and a schema
        # lookup change nothing. Journalled as writes, every search on a
        # deferred run cost a durable reservation and was refused when the
        # effect store was unreachable. `tool_call` is NOT here: it is judged
        # as the call it wraps (wrapped_call.is_read_only_call).
        "tool_search",
        "tool_describe",
        # Web
        "web_fetch",
        "web_render",
        "web_search",
        # Skills and procedures: reading one bumps only this instance's usage
        # counter. Journalled as writes, concurrent runs of one workflow reading
        # the same skill refused each other as "outcome unknown".
        "skill_view",
        "find_procedure",
        # CRM task listings.
        "list_agent_tasks",
        "list_tasks_summary",
        # Memory read-only tools
        "search_memory",
        "get_entity",
        "get_knowledge_gaps",
        "memory_block_read",
        "memory_block_list",
        # Knowledge Vault: search is read-only (caption-only, no value).
        # memory_vault_get is deliberately NOT readonly — it reveals values
        # and writes an audit row, so plan-mode cannot exfiltrate via it.
        "memory_vault_search",
        # Intent memory: search/list are read-only.
        "intent_search",
        "intent_list",
        # Knowledge base: search and list read curated documents.
        "kb_search",
        "kb_list_collections",
        # Symbolic memory: reads a stored tool-output file.
        "recall_node",
        # CRM read
        "list_conversations",
        "get_conversation",
        "list_messages",
        "list_people",
        "get_person",
        "list_companies",
        "get_company",
        "list_notes",
        "get_note",
        "list_tasks",
        "list_my_tasks",
        "get_task",
        "get_contact_360",
        "list_contact_messages",
        "list_affiliations",
        "list_company_children",
        "find_company_by_identifier",
        "find_person_by_identifier",
        "search_records",
        "get_metadata_objects",
        "get_object_metadata",
        "get_inbox",
        # Vision read-only tools
        "look",
        "who_is_here",
        "list_enrolled_faces",
        # Engine status
        "list_agent_runs",
        "get_agent_run",
        "classify_run_failure",
        "list_agent_schedules",
        "get_agent_stats",
        "get_agent_performance_summary",
        "get_goal",
        "get_pursuit_goal",
        "list_pursuit_goals",
        "report_pursuit_goal",
        # Buddy's per-run reviews and the fleet roll-up — SELECT-only.
        # Added 2026-08-21: agent-architect's instructions require citing a
        # review_id, and the benchmark harness (which derives its allow-list
        # from this set) was stripping the only tools that can produce one.
        "list_agent_reviews",
        "get_agent_review",
        "get_fleet_achievement_score",
        # Memory corpus statistics (SELECT-only aggregate).
        "get_stats",
        # Memory write-status probe (read-only)
        "memory_write_status",
        # Settings read (GEN-42): value, source, restart flag; secrets masked.
        "config_get",
        # What each installed plugin contributes (tools, agents, workflows...).
        "plugins_overview",
        # An agent's standing instructions, a workflow's text, and their history.
        "read_agent_instructions",
        "read_workflow",
        # Every reachable tenant's health (handlers/org.py); SELECT-only.
        "org_overview",
        # A child company's tool catalogue, and one of its read tools, through
        # the bridge (handlers/org_remote.py). `org_tool_write` is not here.
        "org_tools",
        "org_tool_read",
        # Vault read-only tools
        "vault_get",
        "vault_list",
        # Reasoning
        "deep_reason",
        # PDF
        "analyze_pdf",
        # The files of a private chat (handlers/chat_files.py).
        "list_chat_files",
        "get_chat_file",
        # Federation read-only tools
        "federation_query",
        "federation_sync_status",
        # A2A v1.0 read-only discovery (`a2a_task_status` is conditionally
        # read-only when cancel is false; see wrapped_call._read_only_by_arguments).
        "a2a_discover",
        # Git read-only tools
        "git_status",
        "git_diff",
        # Google Workspace (read-only)
        *MAIL_READ_TOOLS,
        *CALENDAR_READ_TOOLS,
        *CHAT_READ_TOOLS,
        # Desktop read-only tools
        "desktop_screenshot",
        "desktop_window_list",
        "desktop_describe",
        # Experiment read-only tools
        "experiment_status",
        # Benchmark read-only tools
        "benchmark_compare",
        # Skill tools (list is read-only; invoke_skill writes usage metadata)
        "list_skills",
        # MCP client read-only tools
        "mcp_list_servers",
        "mcp_list_tools",
        # JIRA read-only tools
        "jira_search",
        "jira_get_issue",
        "jira_get_sprint",
        "jira_get_board_velocity",
        "jira_list_boards",
        # GitHub API read-only tools
        "github_list_prs",
        "github_get_pr",
        "github_pr_stats",
        "github_commit_activity",
        "github_review_stats",
        "github_pr_diff",
        "github_pr_files",
        "github_compare",
        "github_search_code",
        "github_read_file",
        # DevOps metrics read-only tools
        "devops_query_metrics",
        # n8n monitor: the poller's snapshot, read-only
        "n8n_list_workflows",
        "n8n_recent_failures",
        # Datadog: logs, spans, traces, monitors, metrics; never a write anywhere
        *DATADOG_TOOLS,
        # Identity read-only tools
        "resolve_identities",
        # Report rendering (pure output, no side effects)
        "render_report",
        "render_devops_report",
        # Claude Code driver: reading a coding job's state changes nothing.
        # Unclassified until 2026-10-05, so a claude_code_wait cut short by its
        # deadline was journalled as an UNCERTAIN write, and the effects guard
        # then refused every later wait for that principal across runs.
        "claude_code_status",
        "claude_code_wait",
        # Workflow status: definitions plus SELECT-only run history.
        # `run_workflow` is deliberately NOT here — it starts a real run.
        "list_workflows",
        "workflow_runs",
        # Workspaces: listing and reading one changes nothing.
        "room_list",
        "room_read",
        # Views: likewise.
        "view_list",
        "view_read",
        "list_my_apps",
        "room_review_list_items",
        "room_review_get_item",
    }
)


# ── Deferred / searchable tool loading (Rip 16 / G4) ──────────────────────
# The meta-tools that drive tools-as-code. Excluded from the normal advertised
# set; injected only when an agent's toolset is deferred (see registry).
# Declared in ``robothor.engine.wrapped_call``, which dispatch imports while
# this package initialises, so it cannot import from here.
from robothor.engine.wrapped_call import TOOLSEARCH_TOOLS as TOOLSEARCH_TOOLS  # noqa: E402

# Workflow control tools that start work. `list_workflows` and `workflow_runs`
# are reads and are not in this family.
WORKFLOW_WRITE_TOOLS: frozenset[str] = frozenset({"run_workflow"})

# Registered, but never part of the default "everything" set an agent with no
# `tools_allowed` receives. An agent gets one of these only by naming it in its
# manifest — the same opt-in shape as SPAWN_TOOLS (gated on can_spawn_agents)
# and TODO_TOOLS (gated on todo_list_enabled), and for the same reason.
#
# The ten sales tools are a subsystem most instances never deploy; advertising
# them cost every agent on every instance ~6.5k characters of schema and two
# unbounded CRM writes (`sales_discover`, `sales_propose_email`) it had no
# business being offered. `web_render` drives a headless browser, which is a
# separate capability from `web_fetch` and should be asked for. The
# `claude_code_*` tools start a whole autonomous coding agent that spends real
# money; only an agent whose manifest names them (`tools_allowed`, or
# `tools_opt_in` on top of the default set) is offered them. The
# `pr_review_*` tools post reviews and read a chat space; same rule.
#
# Advertisement is only half the gate. RBAC is the other half: the `__default__`
# `service`/`user` roles hold a `*` allow, so migration 138 adds the matching
# explicit denies. Both halves are needed — a tool an agent cannot see is still
# a tool it can name.
#
# The three GitHub review-posting tools post, reply and resolve on pull
# requests other people own; an agent reviews code only when its manifest
# says so. Their RBAC half is NOT added yet: a `service`-role deny would also
# stop the reviewer agent that names them, so it waits for a dedicated role.
#
# The four JIRA write tools create, edit, comment on and transition tickets as
# the instance's account; same rule. Migration 153 denies them to `user` and
# `member`; `service` keeps them, so an unattended agent that names them works.
#
# The Datadog tools read the instance's shared Datadog account, bounded by
# the tenant's scope. Log lines carry what customers and staff typed, so an
# agent reads them only when its manifest says so (or an owner or admin is
# driving the run). No RBAC half: they write nothing.
#
# `run_workflow` starts any declared workflow, which can do anything its steps
# do; the HTTP route it mirrors needs `engine:control`. Same rule again:
# migration 157 denies it to `user` and `member`. Its two reads stay default.
#
# The workspace tools (`room_*`) are the main agent's: it is given them whatever
# its manifest says (registry._get_filtered_names), and another agent only by
# naming them. Their RBAC half is the role seed of migration 169 (members and
# users get `room_*` but not `room_admin_*`, viewers `room_list` and
# `room_read`), and every handler re-checks the room's own access.
#
# The view tools (`view_*`) follow the workspace tools: the main agent's, with
# their RBAC half in migration 210 (a viewer is shown views but keeps none).
#
# The chat file tools are the assistant agent's alone. Members already run get_*
# and list_*; migration 218 gives them create_chat_document.
#
# Spelled out rather than imported from robothor.sales so this module stays
# import-light; test_opt_in_tools_are_not_default pins the two together.
OPT_IN_TOOLS: frozenset[str] = frozenset(
    {
        "web_render",
        *GITHUB_REVIEW_WRITE_TOOLS,
        *JIRA_WRITE_TOOLS,
        "sales_create_request",
        "sales_discover",
        "sales_get_context",
        "sales_get_prospect",
        "sales_get_report",
        "sales_get_request",
        "sales_get_workspace",
        "sales_process_queue",
        "sales_propose_email",
        "sales_research_parallel",
        *CLAUDE_CODE_TOOLS,
        *PR_REVIEW_TOOLS,
        *WORKFLOW_WRITE_TOOLS,
        *A2A_OPT_IN_TOOLS,
        *ROOM_TOOLS,
        *VIEW_TOOLS,
        *CHAT_FILE_TOOLS,
        *DATADOG_TOOLS,
    }
)

# The always-advertised tool set of a deferred agent. Chosen as the
# highest-frequency tools so most turns never need a tool_search round-trip;
# everything else loads on demand via tool_search → tool_describe → tool_call.
# GOAL_TOOLS are force-added by the registry filter, so they're omitted here.
CORE_TOOLS: frozenset[str] = frozenset(
    {
        # Durable operator goal controls must remain directly reachable.
        "create_pursuit_goal",
        "get_pursuit_goal",
        "list_pursuit_goals",
        "report_pursuit_goal",
        "update_pursuit_goal",
        # Calendar: the operator's meetings are everyday work, not a deferred
        # niche. Deferring them behind tool_search is how "add Bob to the 3pm"
        # became a capability gap.
        *CALENDAR_READ_TOOLS,
        *CALENDAR_WRITE_TOOLS,
        # File / shell
        "read_file",
        "write_file",
        "list_directory",
        "exec",
        # Web
        "web_fetch",
        "web_search",
        # Memory reads
        "search_memory",
        "memory_block_read",
        "memory_block_list",
        # Skills (the on-demand workflow layer)
        "invoke_skill",
        "list_skills",
        # CRM essentials (the operator's domain)
        "list_my_tasks",
        "get_task",
        "create_task",
        "search_records",
        # NOT org_tools / org_tool_read / org_tool_write: only a run that
        # reaches another tenant is offered them up front (toolset_prep); any
        # other run finds them through tool_search.
        # NOTE: no "message" here. It was listed for months and has never been
        # a registered schema, so under deferral the advertised set was one
        # shorter than it looked and an agent reading CORE_TOOLS in the source
        # would believe in a tool that does not exist. Delivery back to the
        # operator is the run's delivery_mode, not a tool.
        # Waiting / polling
        "wait_seconds",
    }
)

# Built-in tools that act OUTSIDE the platform: a message to a person, or a
# write in an external system. An agent in `shadow` mode records a call to one
# of these instead of running it (robothor/engine/agent_mode.py). Built from
# the existing families wherever one exists, so a tool added to a family is
# classified with it. Internal records (CRM, memory, knowledge, notifications
# between agents) are not here: a shadow agent still makes them. `exec` and
# `execute_code` are judged per call (robothor/engine/tools/outward.py), and a
# plugin names its own outward tools in its `genus.tools` payload.
OUTWARD_TOOLS: frozenset[str] = frozenset(
    {
        # Mail, calendar invitations and chat in the connected workspace.
        *MAIL_WRITE_TOOLS,
        *CALENDAR_WRITE_TOOLS,
        *CHAT_SEND_TOOLS,
        # Trackers and code hosts.
        *JIRA_WRITE_TOOLS,
        *GITHUB_REVIEW_WRITE_TOOLS,
        "git_push",
        "create_pull_request",
        "claude_code_publish",
        # The review suite's steps that post a review and announce it in chat.
        "pr_review_finalize",
        "pr_review_work",
        # A person, reached directly.
        "make_call",
        "send_file",
        # An escalation or A2A handoff starts or messages another agent (often in another cell).
        "escalate_case",
        "a2a_delegate",
        "a2a_reply",
        # Another system's tools: an MCP server, a connected instance, a child
        # tenant's write tools. Each may itself send.
        "mcp_call_tool",
        "federation_trigger",
        "org_tool_write",
        "use_my_app",
        # A workflow's tool steps belong to no agent and are not shadowed, so
        # starting one from a shadow run would act through it.
        *WORKFLOW_WRITE_TOOLS,
        # A real browser and the host's keyboard and mouse can submit a form or
        # type into any application.
        "browser",
        "desktop_click",
        "desktop_double_click",
        "desktop_right_click",
        "desktop_drag",
        "desktop_type",
        "desktop_key",
    }
)
