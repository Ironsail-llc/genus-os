"""
Data models for the Agent Engine.

All models are plain dataclasses — no ORM, no Pydantic. Matches the
frozen-dataclass pattern in robothor.config.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from robothor.constants import DEFAULT_TENANT

if TYPE_CHECKING:
    from datetime import datetime

    from robothor.engine.spawn_limits import SpawnAllowance
    from robothor.identity import IdentityContext


class TriggerType(StrEnum):
    CRON = "cron"
    HOOK = "hook"
    EVENT = "event"
    MANUAL = "manual"
    TELEGRAM = "telegram"
    WEBCHAT = "webchat"
    SLACK = "slack"
    WORKFLOW = "workflow"
    SUB_AGENT = "sub_agent"
    FEDERATION = "federation"
    WEBHOOK = "webhook"
    IDE = "ide"
    CHANNEL_EVENT = "channel_event"  # Main wakes after fleet surfaces to the channel
    # An inbound message on a channel the platform does not own — every
    # plugin channel. A member of its own rather than reusing SLACK or
    # WEBHOOK: accounting reads this column to say where a run came from,
    # and "a Teams message" recorded as "slack" is a wrong answer stated
    # confidently. Plugin channels share one value because the enum cannot
    # grow a member per installed distribution; the channel name is on the
    # run's own session key and identity.
    CHANNEL = "channel"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    # Suspended waiting on a human decision. Deliberately NOT a variant of
    # RUNNING: a run that occupies no worker and no deadline is a different
    # thing from one that does, and every "why is this still running" query
    # would otherwise flag patient waiting as a stall.
    AWAITING_APPROVAL = "awaiting_approval"


class ErrorType(StrEnum):
    UNCERTAIN_OUTCOME = "uncertain_outcome"
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    NOT_FOUND = "not_found"
    DEPENDENCY = "dependency"
    TIMEOUT = "timeout"
    PERMISSION = "permission"
    API_DEPRECATED = "api_deprecated"
    LOGIC = "logic"
    # A guard of OURS refused the call (e.g. web_fetch's SSRF block). Distinct
    # from AUTH on purpose: nothing upstream is broken and no credential will
    # fix it, so the degradation detector must not page about it as an outage.
    BLOCKED = "blocked"
    # The peer's certificate could not be verified. Also not AUTH: retrying,
    # re-authenticating and backing off are all useless.
    TLS = "tls"
    UNKNOWN = "unknown"


class StepType(StrEnum):
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ERROR = "error"
    PLANNING = "planning"
    VERIFICATION = "verification"
    CHECKPOINT = "checkpoint"
    SCRATCHPAD = "scratchpad"
    ESCALATION = "escalation"
    GUARDRAIL = "guardrail"
    SPAWN_AGENT = "spawn_agent"
    PLAN_PROPOSAL = "plan_proposal"
    REPLAN = "replan"
    ERROR_RECOVERY = "error_recovery"
    DEEP_REASON = "deep_reason"
    COMPACTION = "compaction"
    WARMUP_PHASE = "warmup_phase"
    #: A budget, cap or stop refused, ended or degraded the run -- or, in
    #: observe mode, would have. Detail in tool_input; see budget_stops.py.
    BUDGET_STOP = "budget_stop"
    #: An operator steer the run took mid-flight; ``tool_input`` holds its text.
    STEER = "steer"


class DeliveryMode(StrEnum):
    ANNOUNCE = "announce"
    NONE = "none"
    LOG = "log"


@dataclass
class AgentHook:
    """Event hook — triggers an agent run when a matching Redis Stream event arrives."""

    stream: str  # Redis Stream name (e.g., "email", "calendar")
    event_type: str  # Event type filter (e.g., "email.new")
    message: str = ""  # Initial prompt sent to agent when triggered
    # Append the event type, delivery id and JSON payload to the message
    include_payload: bool = False
    # When the agent is already running, retry the event instead of dropping it
    requeue_if_busy: bool = False
    # Payload fields (dotted paths allowed) the event must carry with these
    # exact values; empty fires on stream and event type alone
    match: dict[str, Any] = field(default_factory=dict)


@dataclass
class HeartbeatConfig:
    """Override configuration for periodic heartbeat runs.

    When attached to an AgentConfig, the scheduler creates a separate cron job
    that runs with these overrides (instruction file, delivery, warmup, etc.).
    Model can be overridden per-beat; if not set, inherits from parent agent.
    """

    cron_expr: str = ""
    timezone: str = "America/New_York"
    # Optional model override for heartbeat runs. When empty, inherits from
    # the parent agent. Set to e.g. "openrouter/xiaomi/mimo-v2-pro" to pin
    # the beat to a specific (cheaper) model independent of the parent.
    model_primary: str = ""
    model_fallbacks: list[str] = field(default_factory=list)
    instruction_file: str = ""
    session_target: str = "isolated"
    max_iterations: int = 15  # soft check-in interval (not a hard cap)
    safety_cap: int = 0  # optional max iterations (0 = disabled)
    # Wall-clock kills are off by default. Runs complete when the agent
    # finishes its work. Set a positive value only if you explicitly want
    # a circuit-breaker for this agent (not recommended).
    timeout_seconds: int = 0
    # Progress-based hang detector, off by default. When enabled, fires
    # only if no completed LLM response / tool call / stream content
    # arrives for this many seconds — i.e. a truly wedged provider.
    stall_timeout_seconds: int = 0
    # Pre-output stall guard, off by default. Trips when more than this
    # many seconds have elapsed AND zero llm_response steps / streaming
    # deltas have been seen — i.e. setup completed but the model never
    # started talking. Distinct from stall_timeout_seconds, which only
    # fires after at least one progress signal. Designed to catch the
    # heartbeat wedge pattern (session_started → 1800s of silence →
    # 30-min reaper) without re-introducing the mid-thought-garbage
    # regression: by definition, no output has been produced yet, so the
    # save-gate refuses to persist it. Conservative defaults: 0 = off,
    # 90-180s recommended for chatty agents.
    early_stall_timeout_seconds: int = 0

    # ── Cross-run persistent journal (multi-session research agents) ──
    journal_file: str = ""  # workspace-relative path to cross-run journal JSON
    journal_checkpoint_interval: int = 5  # write journal every N iterations (0 = end-of-run)
    resume_on_start: bool = False  # inject journal as startup preamble if exists

    # Delivery (typically announce for heartbeat)
    delivery_mode: DeliveryMode = DeliveryMode.ANNOUNCE
    delivery_channel: str = ""
    delivery_to: str = ""

    # Warmup context for heartbeat runs
    warmup_context_files: list[str] = field(default_factory=list)
    warmup_peer_agents: list[str] = field(default_factory=list)
    warmup_memory_blocks: list[str] = field(default_factory=list)

    # Bootstrap files loaded into system prompt
    bootstrap_files: list[str] = field(default_factory=list)

    # Budget overrides
    token_budget: int = 0
    cost_budget_usd: float = 0.0  # hard cost ceiling per run (0 = inherit from v2)

    # Persistent session history limit (messages to replay at the top of
    # each heartbeat run). Smaller = cheaper first LLM call; larger =
    # more continuity across beats. Default 20 matches the prior
    # hardcoded value in scheduler.py.
    persistent_history_limit: int = 20

    # Scout-specific tool restriction. When non-empty, overrides the parent
    # agent's `tools_allowed` for heartbeat runs only. The scout beat should
    # scan and file (create_task/update_task) — it must NOT spawn_agent or
    # execute work inside the beat. Leave empty to inherit parent's list.
    tools_allowed: list[str] = field(default_factory=list)

    # Override author identity for tasks created/updated during this beat.
    # When set, DAL writes `created_by_agent`/`updated_by_agent` to this
    # value instead of the run's agent_id. Lets the CRM timeline attribute
    # beat-filed tasks to "scout" while the underlying run_id stays "main".
    task_authorship_agent: str = ""

    #: Whether THIS override's runs file the agent's operator-facing
    #: `auto_task` CRM row. Deliberately its own field rather than inherited
    #: from the agent: `auto_task` costs one operator-visible task per run, and
    #: an agent whose interactive work is worth tracking usually has a
    #: heartbeat and a drain that are not. Off unless the block asks.
    auto_task: bool = False


@dataclass
class WorkerConfig:
    """Override configuration for periodic drain/worker runs.

    Symmetric to HeartbeatConfig but for the drain cycle: main running every
    few hours with full tools to execute the tasks the scout filed. Shares
    the same agent identity ('main') but runs in a distinct session
    ('cron:main:worker') so it doesn't poison the scout's context.
    """

    cron_expr: str = ""
    timezone: str = "America/New_York"
    instruction_file: str = ""
    session_target: str = "persistent"
    max_iterations: int = 30
    safety_cap: int = 0  # optional max iterations (0 = disabled)
    timeout_seconds: int = 0
    stall_timeout_seconds: int = 0
    early_stall_timeout_seconds: int = 0

    # Delivery (typically announce for drain so operator sees completions)
    delivery_mode: DeliveryMode = DeliveryMode.ANNOUNCE
    delivery_channel: str = ""
    delivery_to: str = ""

    # Warmup context for drain runs
    warmup_context_files: list[str] = field(default_factory=list)
    warmup_peer_agents: list[str] = field(default_factory=list)
    warmup_memory_blocks: list[str] = field(default_factory=list)

    # Bootstrap files loaded into system prompt
    bootstrap_files: list[str] = field(default_factory=list)

    # Budget overrides
    token_budget: int = 0
    cost_budget_usd: float = 0.0

    # Persistent session history limit
    persistent_history_limit: int = 20

    # Tool restriction for drain runs. When empty, inherits parent's full
    # `tools_allowed` — drain should have full execution capability.
    tools_allowed: list[str] = field(default_factory=list)

    #: Whether THIS override's runs file the agent's operator-facing
    #: `auto_task` CRM row. Deliberately its own field rather than inherited
    #: from the agent: `auto_task` costs one operator-visible task per run, and
    #: an agent whose interactive work is worth tracking usually has a
    #: heartbeat and a drain that are not. Off unless the block asks.
    auto_task: bool = False


@dataclass
class ChannelBusConfig:
    """Main-agent-only — governs wake-on-surface behaviour.

    Non-main agents never consume this; the channel bus filters them out
    by authorship before a wake would ever reach them.
    """

    wake_on_surface: bool = False  # Off by default; flip on after observing Phase 1+2 clean
    wake_debounce_seconds: int = 15
    # Wake runs are not cost-gated. Rate limit + cooldown control
    # frequency; cost is observed but not enforced.
    wake_cost_budget_usd: float = 0.0
    per_agent_rate_limit_per_hour: int = 20
    main_wake_cooldown_seconds: int = 300  # at most one wake per 5 min
    wake_preamble_history_lines: int = 8


@dataclass
class AmbientConfig:
    """The manifest's ``ambient:`` block — ambient follow-ups, opt-in per agent.

    Parsed by :func:`robothor.engine.ambient.parse_ambient`; ``None`` on the
    agent means not opted in. ``tiers`` maps each action kind
    (``nudge_thread``, ``send_digest``, ``reply_on_behalf``) to ``auto``,
    ``approve`` or ``never``. See ``docs/AMBIENT.md``.
    """

    watch: list[str] = field(default_factory=list)
    stalled_after: str = ""
    stalled_after_seconds: int = 0
    digest_at: str = ""
    tiers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class A2ASkillConfig:
    """One skill advertised on an agent's A2A v1.0 AgentCard."""

    id: str
    name: str
    description: str = ""
    tags: tuple[str, ...] = ()
    input_modes: tuple[str, ...] = ("text/plain", "application/json")
    output_modes: tuple[str, ...] = ("text/plain", "application/json")
    examples: tuple[str, ...] = ()


@dataclass(frozen=True)
class A2AConfig:
    """The manifest's ``a2a:`` block — A2A v1.0 exposure and delegation policy."""

    exposed: bool = False
    visibility: str = "local"  # local | federation | public
    accepts_from: tuple[str, ...] = ()
    skills: tuple[A2ASkillConfig, ...] = ()


@dataclass
class AgentConfig:
    """Configuration for a single agent, loaded from YAML manifest."""

    id: str
    name: str
    description: str = ""
    # "live" (acts), "shadow" (runs; outward tool calls are recorded, not run)
    # or "off" (does not run). See robothor/engine/agent_mode.py.
    mode: str = "live"

    # Models
    model_primary: str = ""
    model_fallbacks: list[str] = field(default_factory=list)
    # The chain member compaction should summarise with first (manifest
    # ``model.compaction``), typically its small/fast model. Honoured only when it
    # names a member of the chain.
    model_compaction: str = ""
    response_format: str = "text"  # text | json_object; final content, not tool arguments
    provider_order: dict[str, list[str]] = field(default_factory=dict)

    # Schedule
    cron_expr: str = ""
    # Whether the scheduler registers this agent's jobs at all — cron,
    # heartbeat and worker together. False is "silenced", not "retired": the
    # manifest stays, reconcile drops the jobs. The ``agent_schedules.enabled``
    # column that the Helm fleet view and the doctor have displayed since long
    # before anything wrote a value other than True now carries this.
    schedule_enabled: bool = True
    timezone: str = "America/New_York"
    timeout_seconds: int = 600
    session_target: str = "isolated"
    catch_up: str = "coalesce"  # coalesce | skip_if_stale
    stale_after_minutes: int = 120

    # Delivery
    delivery_mode: DeliveryMode = DeliveryMode.NONE
    delivery_channel: str = ""
    delivery_to: str = ""
    # Channel bus: when an outbound delivery succeeds, dual-write it into main's
    # canonical session so main has visibility. Default on for fleet agents; main
    # is skipped at runtime by authorship filter.
    surface_to_channel: bool = True
    # delivery.line_filter: a regex. When set, only output lines matching it are
    # delivered, and a run left with none is silent. For agents whose output
    # contract is "these lines or nothing" (the pr-reviewer's digest lines), so
    # the model's narration never reaches the operator. Failed runs are exempt.
    delivery_line_filter: str = ""

    # Tools
    tools_allowed: list[str] = field(default_factory=list)
    tools_denied: list[str] = field(default_factory=list)
    # Opt-in tools (OPT_IN_TOOLS) added on top of the DEFAULT set. Only
    # meaningful when tools_allowed is empty; an explicit tools_allowed names
    # its opt-in tools directly.
    tools_opt_in: list[str] = field(default_factory=list)
    # Always in a deferred run's advertised core, recent history or not. Cut to
    # what the agent may use, like the rest of the core.
    tools_eager: list[str] = field(default_factory=list)
    #: The skills this agent may see and run (manifest ``skills:``). None: every
    #: skill, as before; an empty tuple: none. Intersected with the tool filters.
    skills: tuple[str, ...] | None = None

    # Credential tier (manifest key `v2.credentials`). "operator" lets this
    # agent use the vault tools; empty refuses them. Deliberately NOT the
    # `role:` field, which feeds RBAC: keying the vault gate on `role` meant
    # the prescribed opt-in (`role: main`) denied the agent every tool, because
    # no role_permissions row seeds `main`. Two postures, two fields.
    credential_tier: str = ""

    # Credential NAMES this agent's `exec` children may see (manifest key
    # `secrets:`). Empty is the default and the safe one: an agent's shell
    # gets no credential at all unless its OWN manifest names one, which is
    # also why a spawned sub-agent inherits nothing — the grant is read from
    # the child's manifest, not handed down. See robothor/engine/exec_env.py.
    secret_grants: list[str] = field(default_factory=list)

    # Instructions
    instruction_file: str = ""
    bootstrap_files: list[str] = field(default_factory=list)
    # Set only by the verified fleet snapshot loader, never parsed from YAML
    # (no `fleet_release_id` key exists in schema/agent_manifest.yaml), so an
    # ordinary agent carries None and delegates from live manifests.
    #
    # `None`, NOT `""`. This must stay identical to SpawnContext.fleet_release_id
    # below, which make_spawn_context copies it into: the two defaults disagreed
    # once, and because `""` is falsy but is not None, every root spawn on every
    # instance took the fleet-snapshot branch and was refused. See
    # tests/test_spawn_context_root.py, which pins both defaults together.
    fleet_release_id: str | None = None
    knowledge_snapshot: tuple[tuple[str, str], ...] | None = field(default=None, repr=False)

    # Metadata
    reports_to: str = ""
    # The agent escalate_case hands a case to ("" when the manifest names none)
    escalates_to: str = ""
    department: str = ""
    task_protocol: bool = False
    auto_task: bool = False  # Engine auto-creates/manages CRM task per run
    review_workflow: bool = False
    notification_inbox: bool = False
    shared_working_state: bool = False
    status_file: str = ""

    # SLA
    sla: dict[str, str] = field(default_factory=dict)

    # Goals — measurable success criteria for self-improvement loop
    goals: list[dict[str, Any]] = field(default_factory=list)

    # Streams
    streams_read: list[str] = field(default_factory=list)
    streams_write: list[str] = field(default_factory=list)

    # Warmup — pre-loaded context for cron/hook runs
    warmup_memory_blocks: list[str] = field(default_factory=list)
    warmup_context_files: list[str] = field(default_factory=list)
    warmup_peer_agents: list[str] = field(default_factory=list)

    # LLM parameters
    # None: unset in the manifest, so the endpoint's default for the model
    # applies, else the engine's (endpoints.request_temperature).
    temperature: float | None = None
    max_iterations: int = 20  # soft check-in interval (not a hard cap)
    safety_cap: int = 0  # optional max iterations (0 = disabled unless manifest opts in)
    # Progress-based hang detector, off by default. See HeartbeatConfig
    # for the semantics; stall_timeout fires only when no actual progress
    # (completed LLM response / tool / stream bytes) has occurred for
    # this many seconds. Not a "your run took too long" kill.
    stall_timeout_seconds: int = 0
    # Pre-output stall guard. Trips when elapsed > threshold AND no
    # llm_response/streaming-delta has been seen. Off by default (0).
    early_stall_timeout_seconds: int = 0

    # ── Cross-run persistent journal (multi-session research agents) ──
    journal_file: str = ""  # workspace-relative path to cross-run journal JSON
    journal_checkpoint_interval: int = 5  # write journal every N iterations (0 = end-of-run)
    resume_on_start: bool = False  # inject journal as startup preamble if exists

    # How many prior messages to replay at the top of a session-resumed
    # cron/heartbeat run. Only honoured when session_target=persistent.
    persistent_history_limit: int = 20

    # Downstream agents to trigger after successful cron run
    downstream_agents: list[str] = field(default_factory=list)

    # Event hooks — triggers from Redis Streams (parsed from manifest hooks field)
    hooks: list[AgentHook] = field(default_factory=list)

    # Heartbeat — periodic health-check runs with overrides (the "scout beat")
    heartbeat: HeartbeatConfig | None = None

    # Task authorship override: when non-empty, tool handlers write this
    # identity to CRM `created_by_agent` / `updated_by_agent` instead of the
    # run's agent_id. Used so scout beats (running as agent_id='main') file
    # tasks attributed to 'scout' for CRM timeline clarity.
    task_author_override: str = ""

    # Worker — periodic queue-drain runs (the "drain cycle"). Symmetric to
    # heartbeat: same agent identity, different trigger, own session.
    worker: WorkerConfig | None = None

    # Channel bus — wake-on-surface (main only)
    channel_bus: ChannelBusConfig | None = None

    # Ambient follow-ups — stalled threads and digests (opt-in per manifest)
    ambient: AmbientConfig | None = None

    # A2A v1.0 exposure and skill advertisement
    a2a: A2AConfig = field(default_factory=A2AConfig)

    # ── v2 enhancements (all default off for backward compat) ──
    # Sub-agent spawning
    can_spawn_agents: bool = False
    spawn_allowed_agents: list[str] = field(default_factory=list)
    max_spawn_total: int = 0  # 0 = no additional total-attempt limit
    #: Tell the agent what files are in its workspace during warmup.
    #: Off by default — an operator's workspace listing is neither small
    #: nor useful, so this is opted into per agent.
    workspace_inventory: bool = False
    #: Suppress the platform capability block for lean/single-shot agents
    #: (e.g. zero-tool classifiers or minimal workers).
    prompt_minimal: bool = False
    max_nesting_depth: int = 2  # absolute cap: 3
    sub_agent_max_iterations: int = 10
    # Wall-clock cap for spawned child agents — 0 means no cap, child
    # runs until it finishes. Callers of spawn_agent may still pass an
    # explicit timeout_seconds argument for a narrowed task.
    sub_agent_timeout_seconds: int = 0
    max_concurrent_spawns: int = 0  # 0 = use engine default
    max_spawn_batch: int = 0  # 0 = use engine default

    # MCP client — external MCP servers agents can call
    mcp_servers: list[dict[str, Any]] = field(default_factory=list)

    error_feedback: bool = True
    token_budget: int = 0  # token tracking (observability only, not enforced)
    planning_enabled: bool = False
    planning_model: str = ""  # separate cheap model for planning
    scratchpad_enabled: bool = False
    todo_list_enabled: bool = False  # In-conversation todo list (Claude Code-style)
    guardrails: list[str] = field(default_factory=list)
    # Per-minute tool-call ceiling for this agent. 0 = platform default.
    # A tool-heavy agent (batch file reads, many greps) can legitimately
    # burst well past the fleet norm; a narrow one can be held tighter.
    rate_limit_per_minute: int = 0
    # v2.child_tenant_access: this agent's UNATTENDED runs (cron, hook, event)
    # may reach its tenant's child tenants -- only when the tenant's own
    # crm_tenants.child_data_access is TRUE as well (run_identity.py).
    child_tenant_access: bool = False
    guardrails_opt_out: bool = False  # Skip default guardrails for this agent
    # RBAC service role for system/cron/heartbeat runs (which have no interactive
    # user). Resolves against the role_permissions table. Default "service" maps
    # to (service, *, allow) so the fleet is unconstrained until an operator
    # tightens a role and enables ROBOTHOR_RBAC_ENABLED (see permissions.py).
    service_role: str = "service"
    # Reasoning effort (low/medium/high/max) → extended-thinking token budget,
    # via model_registry.reasoning_budget_tokens. Default medium = the prior
    # global THINKING_BUDGET_TOKENS, so omitting it changes nothing.
    reasoning_effort: str = "medium"
    # Service tier (default/priority) for providers that sell a faster lane per
    # request. Sent only to routes that have one; see llm_client.apply_service_tier.
    service_tier: str = "default"
    exec_allowlist: list[str] = field(
        default_factory=list
    )  # regex patterns for allowed exec commands
    write_path_allowlist: list[str] = field(
        default_factory=list
    )  # glob patterns for allowed write paths
    checkpoint_enabled: bool = False
    verification_enabled: bool = False
    verification_prompt: str = ""
    verification_model: str = ""
    difficulty_class: str = ""  # simple, moderate, complex, or empty (auto)
    lifecycle_hooks: list[dict[str, Any]] = field(default_factory=list)
    sandbox: str = "local"  # "local" (policy default) | "docker" (force) | "host" (opt out)
    # When True, runtime guards refuse every tool outside
    # benchmark_readonly_tools() (see robothor/engine/tools/handlers/benchmark.py).
    # Set by _benchmark_run on the child_config it passes to runner.execute().
    is_benchmark: bool = False
    eager_tool_compression: bool = False  # disabled: infinite loop bug when read_file re-offloads
    tool_offload_threshold: int = 0  # disabled: 0 means no offloading

    # ── Tool execution ──
    tool_timeout_seconds: int = 120  # per-tool call timeout (0 = unlimited)

    # ── Continuous execution mode ──
    continuous: bool = False  # raises caps for sustained multi-hour runs
    progress_report_interval: int = 50  # iterations between Telegram progress updates
    max_cost_usd: float = 0.0  # dollar-cost cap (0 = unlimited)
    hard_budget: bool = False  # hard stop on budget exhaustion (vs soft nudge)

    # ── Human-in-the-loop (opt-in per agent) ──
    human_approval_tools: list[str] = field(
        default_factory=list
    )  # tool name patterns requiring approval
    # DENY after N seconds with no answer — not auto-approve, which is what
    # this said. `permission_escalation.py` sets `request.approved = False` on
    # `TimeoutError` and returns it, and
    # `test_timeout_with_no_operator_response_denies` has pinned that all along.
    # The two comments in this block used to contradict each other, and the
    # other one described the SAFE behaviour as the default when it is not.
    human_approval_timeout: int = 300
    # Whether an agent proceeds when no approval channel is reachable
    # (cron/workflow/degraded boot).
    #
    # False here is NOT "fails closed by default": with the engine's approval
    # gate off — which is the default, and was the Helm path's state until the
    # chart started setting both variables — an approval-gated tool is simply
    # ALLOWED. `fail_closed_on_missing_manager()` returns False unless BOTH
    # `ROBOTHOR_APPROVAL_FAILCLOSED_ENABLED` and `ROBOTHOR_APPROVAL_MODE=enforce`
    # are set, and `test_failclosed_approval.py::test_off_auto_approves` pins
    # exactly that.
    #
    # Setting this True defeats `enforce` for this agent even when the gate IS
    # armed, so it is the one per-agent bypass of the whole mechanism.
    # `genus doctor --category agents` reports it.
    human_approval_fail_open: bool = False
    # Opt-in floor on what this agent may park on a person. When non-empty,
    # the engine's create_task/update_task tools refuse `requiresHuman: true`
    # on a task whose tags include none of these (lower-cased; match is
    # case-insensitive). Empty — the default — leaves the flag unrestricted.
    # See robothor/engine/tools/handlers/crm.py::requires_human_denial.
    requires_human_tags: list[str] = field(default_factory=list)

    # ── Config validation ──
    validation_warnings: list[str] = field(default_factory=list)


@dataclass
class LLMMessage:
    """A single message in an LLM conversation."""

    role: str  # system, user, assistant, tool
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None


@dataclass
class RunStep:
    """A single step in an agent run (LLM call, tool call, or error)."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str = ""
    step_number: int = 0
    step_type: StepType = StepType.LLM_CALL

    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_output: dict[str, Any] | None = None

    model: str | None = None
    input_tokens: int | None = None
    # Runtime provenance only; persisted historical rows require a separate
    # schema change before they can be classified as measured or estimated.
    input_tokens_estimated: bool = False
    output_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_read_tokens: int | None = None

    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None

    error_message: str | None = None

    #: When several of one turn's tool calls ran at the same time, the id they
    #: shared and this call's position in the MODEL's order. Both are NULL on
    #: a turn that ran one call at a time, which is what lets the ledger answer
    #: "which turns fanned out, and did the results come back in order?" —
    #: a question no amount of timestamp arithmetic can answer, because two
    #: calls that overlap are indistinguishable from two that merely queued.
    batch_id: str | None = None
    batch_position: int = 0


@dataclass
class TaskDelegation:
    """One task on one run. Workers may report pending work but never clear it."""

    run_id: str
    tenant_id: str
    task_id: str
    pending: bool = False


@dataclass
class AgentRun:
    """Represents a single agent execution attempt."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    tenant_id: str = field(default_factory=lambda: DEFAULT_TENANT)
    user_id: str = ""
    user_role: str = ""
    # The capability tier user_role maps to (robothor/engine/capability_tier.py)
    # and why; stamped by the runner once the run's identity is resolved.
    capability_tier: str = ""
    capability_tier_reason: str = ""
    # The run's effective agent mode, "live" / "shadow" / "off" (agent_mode.py),
    # once resolved; "" for a run refused before that. Persisted in
    # runtime_context["mode"] and handed to later workflow steps as steps.<id>.mode.
    agent_mode: str = ""
    agent_id: str = ""

    trigger_type: TriggerType = TriggerType.MANUAL
    trigger_detail: str | None = None
    correlation_id: str | None = None

    status: RunStatus = RunStatus.PENDING

    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None

    model_used: str | None = None
    models_attempted: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    total_cost_usd: float = 0.0

    system_prompt_chars: int = 0
    user_prompt_chars: int = 0
    # The originating prompt itself (migration 123), redacted and capped at
    # TASK_TEXT_MAX_CHARS. `user_prompt_chars` is a count, and a count cannot
    # be read for the deliverable contract the task stated. None when the run
    # had no user text, which makes the contract require nothing.
    task_text: str | None = None
    tools_provided: list[str] = field(default_factory=list)

    output_text: str | None = None
    error_message: str | None = None
    error_traceback: str | None = None

    delivery_mode: str | None = None
    delivery_status: str | None = None
    delivered_at: datetime | None = None
    delivery_channel: str | None = None

    # v2 budget tracking
    token_budget: int = 0
    cost_budget_usd: float = 0.0
    budget_exhausted: bool = False

    # Checkpoint lineage is distinct from delegated parent/child work.
    resume_from_run_id: str | None = None

    # Sub-agent tracking
    parent_run_id: str | None = None
    nesting_depth: int = 0

    # Benchmark sandbox marker — copied from agent_config.is_benchmark at run
    # start. Side-effect tool wrappers (gws CLI, in-runner allow-list guard)
    # check this flag and refuse mutations when True.
    is_benchmark: bool = False

    # Hierarchical tenant access (resolved at run start)
    accessible_tenant_ids: tuple[str, ...] = ()

    # CRM task linkage (auto-task)
    task_id: str | None = None

    # Contact 360 linkage — set when trigger_detail carries a chat_id we can
    # resolve via contact_identifiers, or inherited from a parent SpawnContext.
    person_id: str | None = None

    # Outcome assessment (interactive runs only)
    outcome_assessment: str | None = None  # "successful" | "partial" | "incorrect" | "abandoned"
    outcome_notes: str | None = None

    # Claim verification against the tool trace (migration 100, flag-gated by
    # ROBOTHOR_RUN_VERIFICATION_*). verified_status is one of
    # run_verification.VERIFICATION_STATUSES; verification is that module's
    # Verdict.to_payload(). Both stay None while the flag is off.
    verified_status: str | None = None
    verification: dict[str, Any] | None = None

    # Host snapshot for task finalization, including todos restored from a
    # checkpoint. Durable todo steps/checkpoints and the task's next_action
    # retain the evidence.
    pending_task_items: list[str] = field(default_factory=list)
    delegation: TaskDelegation | None = field(default=None, repr=False)

    # Set when the agent_runs INSERT was rejected deterministically (CHECK/FK/
    # unique violation). The run itself keeps executing — tracking must never
    # break the run — but dependent DB writes (steps, which FK to the missing
    # run row) are skipped, and spawned children record parent_run_id=NULL
    # instead of failing their own insert on the parent FK.
    tracking_disabled: bool = False

    # Files this run wants delivered WITH its announcement. Paths, never bytes:
    # the run row is not where a PDF belongs, and the channel reads the file at
    # send time so a run that rewrote its report ships the final version.
    #
    # A scheduled run has nobody watching while it works, so `send_file` queues
    # into this instead of pushing a document into the operator's chat minutes
    # before the report that explains it — or hours before nothing at all, if
    # the run then fails.
    attachments: list[str] = field(default_factory=list)

    steps: list[RunStep] = field(default_factory=list)
    # Index of the first not-yet-persisted step. Bumped as the session
    # flushes steps mid-run so _persist_run_sync doesn't re-insert
    # already-committed rows (which would hit PK collisions).
    persisted_step_count: int = 0


@dataclass
class SpawnContext:
    """Context passed from parent agent to spawned child agents.

    Carries budget constraints, trace linkage, and nesting depth
    through the agent execution tree.
    """

    parent_run_id: str
    parent_agent_id: str
    correlation_id: str
    nesting_depth: int  # this run's depth; the next child adds one
    user_id: str = ""
    user_role: str = ""
    max_nesting_depth: int = 2  # absolute cap: 3
    max_spawn_batch: int = 0  # 0 = use engine default
    # None is unrestricted; an empty set denies every descendant target.
    allowed_agents: frozenset[str] | None = None
    remaining_token_budget: int = 0
    remaining_cost_budget_usd: float = 0.0
    # Contact 360 linkage — propagates from parent run to all spawned children.
    person_id: str | None = None
    # Unified identity context (robothor.identity) — propagates from parent
    # run to all spawned children for person_id/user_id attribution. Children
    # never render the CURRENT USER prompt block themselves (their
    # trigger_type is SUB_AGENT, which the runner never treats as
    # interactive), so this is attribution-only, not prompt content.
    identity: IdentityContext | None = None
    parent_trace_id: str = ""
    parent_span_id: str = ""
    # Stage 5 — CRM task this child is advancing. Set when a caller spawns
    # with parent_task_id. At run end, unfinished todo_write items are
    # lifted back to this task so the planner picks up next beat.
    parent_task_id: str | None = None
    # Child manifests and knowledge must resolve from this same reviewed artifact.
    fleet_release_id: str | None = None
    spawn_limits: tuple[SpawnAllowance, ...] = field(default_factory=tuple, repr=False)
    delegation: TaskDelegation | None = field(default=None, repr=False)


@dataclass
class RecoveryAction:
    """Describes how to recover from a classified error."""

    action: str  # "spawn", "retry", "backoff", "inject"
    agent_id: str = ""  # for spawn actions
    message: str = ""  # context message (spawn prompt or injection text)
    delay_seconds: int = 0  # for backoff actions


# ─── Plan Mode ────────────────────────────────────────────────────────

PLAN_TTL_SECONDS = 1800  # 30 minutes — stale plans auto-expire


@dataclass
class PlanState:
    """State of a pending plan awaiting approval.

    Created when an agent runs in plan mode (readonly tools only).
    The operator reviews the plan via Telegram inline keyboard or Helm approval card,
    then approves, rejects (with feedback), or iterates with text feedback.
    """

    plan_id: str
    plan_text: str  # Markdown plan the agent produced
    original_message: str  # User's original request
    status: str = "pending"  # pending | approved | rejected | expired | superseded
    created_at: str = ""  # ISO timestamp
    exploration_run_id: str = ""  # Run ID of the read-only phase
    rejection_feedback: str = ""  # Why the operator rejected (fed back to agent on re-plan)
    task_context: dict[str, Any] = field(default_factory=dict)
    plan_hash: str = ""  # SHA-256 of plan_text for integrity verification on approval

    # Deep plan mode — when True, approval routes to execute_deep() instead of execute()
    deep_plan: bool = False

    # Iterative refinement
    revision_count: int = 0
    revision_history: list[dict[str, Any]] = field(
        default_factory=list
    )  # [{plan_text, feedback, timestamp}]

    # Execution tracking
    execution_run_id: str = ""  # Run ID of the execution phase (after approval)
    approval_request_id: str = ""  # Durable webchat approval identity

    # Creator identity (Task 4 Finding 1 fix) — the per-message resolved
    # sender dict (same shape as TelegramBot._resolve_user()'s return value)
    # captured at the moment the plan was CREATED (in plan mode), frozen for
    # the lifetime of the plan. Approval/execution/iteration read this
    # instead of re-resolving "whoever is cached for this chat_id right
    # now" — a value any other sender in a group chat can overwrite between
    # plan creation and a later approval click or revision message. Whoever
    # clicks "Approve" does not change who the execution is attributed to;
    # the plan's author owns it end to end.
    creator_sender_info: dict[str, Any] | None = None

    # Webchat saves the request again alongside the execution result.
    # This is storage-only provenance, never the authority to approve.
    request_service_id: str | None = None
    request_room_author: dict[str, str] | None = None


# ─── Deep Mode ─────────────────────────────────────────────────────────


@dataclass
class DeepRunState:
    """State of an active /deep reasoning session.

    Created when a user invokes /deep from any surface.  The RLM runs
    synchronously in a background thread; progress is pushed to UIs
    via elapsed-time heartbeats.
    """

    deep_id: str
    query: str
    status: str = "running"  # running | completed | failed
    started_at: str = ""
    completed_at: str = ""
    response: str = ""
    execution_time_s: float = 0.0
    cost_usd: float = 0.0
    context_chars: int = 0
    trajectory_file: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        """For JSON responses: every field, as stored."""
        from dataclasses import asdict

        return asdict(self)


# ─── Workflow Engine Models ────────────────────────────────────────────


class WorkflowStepType(StrEnum):
    AGENT = "agent"
    TOOL = "tool"
    CONDITION = "condition"
    TRANSFORM = "transform"
    NOOP = "noop"
    PARALLEL = "parallel"
    APPROVAL = "approval"
    LLM = "llm"
    CLASSIFY = "classify"


class WorkflowStepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    # Reached, asked, and neither running nor finished. The step-level mirror
    # of RunStatus.AWAITING_APPROVAL.
    WAITING = "waiting"
    # In flight when the WORKFLOW's budget ran out. The step-level mirror of
    # RunStatus.TIMEOUT: without it, a step that never returned had to be left
    # 'running' forever (the immortal-orphan shape the run-level finalizer
    # exists to prevent) or deleted, and the 2026-09-13 diagnosis of
    # email-pipeline had to reconstruct which step hung by joining agent_runs
    # to workflow_runs on timestamps.
    TIMEOUT = "timeout"


@dataclass
class ConditionBranch:
    """A single branch in a condition step."""

    when: str | None = None  # Python expression (value = input)
    otherwise: bool = False
    goto: str = ""  # Step ID to jump to


@dataclass
class WorkflowStepDef:
    """Parsed step definition from workflow YAML."""

    id: str
    type: WorkflowStepType = WorkflowStepType.NOOP

    # Agent step
    agent_id: str = ""
    message: str = ""

    # Tool step
    tool_name: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)
    tool_timeout_seconds: int = 120  # Still bounded by the enclosing workflow deadline.

    # Condition step
    input_expr: str = ""  # {{ steps.X.output_text }}
    branches: list[ConditionBranch] = field(default_factory=list)

    # Transform step
    transform_expr: str = ""

    # Parallel step — nested full step definitions executed concurrently.
    # Flow control stays at the top level: branches may not be condition or
    # parallel steps (enforced at parse), and a branch's result lands in
    # run.context["steps"][branch.id] exactly like a top-level step's.
    parallel_steps: list[WorkflowStepDef] = field(default_factory=list)
    max_concurrent: int = 0  # 0 = unbounded

    # Approval / LLM / Classify step
    prompt: str = ""  # Rendered from run context at run time
    system_prompt: str = ""  # Optional system prompt for llm / classify steps
    model: str = ""  # Explicit model ID or tier name (fast/standard/reasoning)
    categories: list[str] = field(default_factory=list)  # Allowed labels for classify step
    output_schema: dict[str, Any] | None = None  # Optional JSON schema for llm step
    temperature: float = 0.0
    max_tokens: int = 512
    approval_timeout_hours: int = 24
    # What to do when nobody answers by the deadline. "abort" is the default
    # because an unanswered "should I send this?" is not a yes; auto-approve
    # exists for low-stakes gates where the operator's silence is genuinely
    # consent, and it is opt-in per step so that choice is visible in the YAML.
    on_timeout: str = "abort"  # abort, approve, reject
    # Where a rejection goes. Empty = abort the run (the common case: the
    # operator said no, so the thing must not happen). A step id routes to a
    # cleanup or notify branch instead.
    on_reject: str = ""

    # Error handling
    on_failure: str = "abort"  # abort, skip
    retry_count: int = 0

    # Flow control
    next: str = ""  # Explicit next step ID (overrides sequential)


@dataclass
class WorkflowTriggerDef:
    """Trigger definition for a workflow."""

    type: str = ""  # hook, cron
    stream: str = ""
    event_type: str = ""
    cron: str = ""
    timezone: str = "America/New_York"
    requeue_if_busy: bool = False  # hook only: re-add an event that found the workflow running
    concurrent: bool = False  # runs of the workflow take no run lock and never skip as busy
    match: dict[str, Any] = field(default_factory=dict)  # hook only: payload fields that must equal


@dataclass
class WorkflowDef:
    """Complete workflow definition parsed from YAML."""

    id: str
    name: str = ""
    description: str = ""
    version: str = ""
    triggers: list[WorkflowTriggerDef] = field(default_factory=list)
    steps: list[WorkflowStepDef] = field(default_factory=list)
    timeout_seconds: int = 900
    #: Tool calls a minute across this workflow's steps; 0 is the fleet default.
    rate_limit_per_minute: int = 0
    delivery_mode: str = "none"
    delivery_channel: str = ""
    delivery_to: str = ""
    #: A template rendered against each run's context (``{{ event.payload.x }}``):
    #: one run per rendered key at a time, different keys at once. Empty: unkeyed.
    concurrency_key: str = ""
    #: The text it was read from; empty for one that came from no file.
    source: str = field(default="", repr=False)

    @property
    def concurrent(self) -> bool:
        """Whether runs of this workflow may overlap: any trigger sets ``concurrent``."""
        return any(t.concurrent for t in self.triggers)


@dataclass
class WorkflowStepResult:
    """Result of executing a single workflow step."""

    step_id: str
    step_type: WorkflowStepType = WorkflowStepType.NOOP
    status: WorkflowStepStatus = WorkflowStepStatus.PENDING
    output_text: str | None = None
    agent_run_id: str | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_output: dict[str, Any] | None = None
    condition_branch: str | None = None
    error_message: str | None = None
    # An agent step's effective mode (AgentRun.agent_mode); None for other types.
    mode: str | None = None
    duration_ms: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass
class WorkflowRun:
    """Complete workflow execution."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    workflow_id: str = ""
    tenant_id: str = field(default_factory=lambda: DEFAULT_TENANT)
    user_id: str = ""
    user_role: str = ""
    trigger_type: str = "manual"
    trigger_detail: str = ""
    correlation_id: str | None = None
    status: RunStatus = RunStatus.PENDING
    step_results: list[WorkflowStepResult] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    error_message: str | None = None
    duration_ms: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None
    #: Deferred before it was recorded: the tool-call rate limit would have
    #: blocked its first step. Never persisted.
    rate_limited: bool = False
    #: Not started because the workflow is paused. Never persisted.
    paused: bool = False
    #: The workflow as it was when the run started, which the run finishes on
    #: (``workflow_texts``). In memory only.
    definition: WorkflowDef | None = field(default=None, repr=False)
    #: Queued hook run deferred before its start receipt was committed. In memory only.
    start_unrecorded: bool = False
    #: A waiting checkpoint could not be confirmed. Never a terminal breaker outcome.
    approval_checkpoint_unverified: bool = False
    #: The database assigns this token for one pickup of a decided gate.
    approval_claimed_at: datetime | None = None
    # Loaded rows audit every attempt. The checkpoint already accounts for
    # retries and skipped failures. Add only results from this continuation.
    checkpoint_rows: int = 0
    checkpoint_counts: tuple[int, int, int] = (0, 0, 0)

    def step_counts(self) -> tuple[int, int, int]:
        """Logical completions, failures and skips across approval waits."""
        completed, failed, skipped = self.checkpoint_counts
        for result in self.step_results[self.checkpoint_rows :]:
            completed += result.status == WorkflowStepStatus.COMPLETED
            failed += result.status == WorkflowStepStatus.FAILED
            skipped += result.status == WorkflowStepStatus.SKIPPED
        return completed, failed, skipped
