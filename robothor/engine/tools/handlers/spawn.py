"""Sub-agent spawn tool handlers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from robothor.engine.models import SpawnContext
from robothor.engine.sanitize import sanitize_log
from robothor.engine.spawn_cancel import ChildRunWatch, finalize_abandoned_child
from robothor.engine.task_completion import worker_delegation
from robothor.engine.tools.constants import OPT_IN_TOOLS

_TASK_HOLD = "Verify pending work before resolving. Arrange follow-up if unfinished."

if TYPE_CHECKING:
    from robothor.engine.config import EngineConfig
    from robothor.engine.models import AgentRun
    from robothor.engine.runner import AgentRunner
    from robothor.engine.tools.dispatch import ToolContext

logger = logging.getLogger(__name__)

HANDLERS: dict[str, Any] = {}

# ─── Runner reference (for spawn_agent tool) ─────────────────────────
_runner_ref: AgentRunner | None = None
_engine_config: EngineConfig | None = None


def set_runner(runner: AgentRunner, engine_config: EngineConfig | None = None) -> None:
    """Register the runner instance (called by daemon on startup)."""
    global _runner_ref, _engine_config
    _runner_ref = runner
    _engine_config = engine_config


def get_runner() -> AgentRunner | None:
    """Get the registered runner instance."""
    return _runner_ref


# ─── Spawn context (async-safe via contextvars) ──────────────────────
_current_spawn_context: ContextVar[SpawnContext | None] = ContextVar(
    "_current_spawn_context", default=None
)

# ─── Concurrency semaphore for sub-agent spawns ──────────────────────
_spawn_semaphore: asyncio.Semaphore | None = None
_spawn_semaphore_size: int = 0
DEFAULT_MAX_CONCURRENT_SPAWNS = 10

#: Set once at daemon boot from the mode policy — what THIS device can run,
#: rather than the cloud-shaped constant in `config.py`. None means "not sized
#: yet", which keeps the CLI and every test on the configured value.
_spawn_limit_override: int | None = None


def set_max_concurrent_spawns(limit: int) -> None:
    """Bound sub-agent fan-out to the device's inference capacity.

    The spawn path deliberately does NOT ask fleet admission: a child queueing
    for a slot its parent is already holding is a deadlock, not backpressure.
    So the only honest control here is a LIMIT, and it has to be the device's
    — ten sub-agents against one GPU slot is nine runs of queue depth wearing
    the costume of parallelism.
    """
    global _spawn_limit_override
    _spawn_limit_override = max(1, int(limit))


def max_concurrent_spawns() -> int:
    """The fan-out ceiling in force: device bound first, then engine config."""
    if _spawn_limit_override is not None:
        return _spawn_limit_override
    return _engine_config.max_concurrent_spawns if _engine_config else DEFAULT_MAX_CONCURRENT_SPAWNS


def _get_spawn_semaphore() -> asyncio.Semaphore:
    """Get or create the spawn concurrency semaphore.

    Uses the device bound set at boot, else the engine config's
    max_concurrent_spawns, else DEFAULT_MAX_CONCURRENT_SPAWNS.
    """
    global _spawn_semaphore, _spawn_semaphore_size
    target = max_concurrent_spawns()
    if _spawn_semaphore is None or _spawn_semaphore_size != target:
        _spawn_semaphore = asyncio.Semaphore(target)
        _spawn_semaphore_size = target
    return _spawn_semaphore


def _build_parent_context_block(parent_task_id: str, tenant_id: str = "") -> str | None:
    """Fetch the parent task and render the --- PARENT TASK --- header block.

    Returned string is prepended to the child's message so workers drive the
    parent objective, not the local thread. Returns None if the task can't
    be found or has no objective/next_action set.
    """
    from robothor.crm.dal import get_task

    try:
        task = (
            get_task(parent_task_id, tenant_id=tenant_id) if tenant_id else get_task(parent_task_id)
        )
    except Exception as e:
        logger.warning("Failed to load parent task %s: %s", sanitize_log(parent_task_id), e)
        return None
    if not task:
        return None

    objective = task.get("objective") or ""
    next_action = task.get("nextAction") or ""
    question = task.get("questionForOperator") or ""
    autonomy = task.get("autonomyBudget") or {}
    if not objective and not next_action and not question:
        # Nothing structured to inject — don't spam an empty header.
        return None

    autonomy_summary = (
        autonomy.get("summary")
        if isinstance(autonomy, dict) and autonomy.get("summary")
        else "ask-before-commit"
    )
    lines = [f"--- PARENT TASK {parent_task_id} ---"]
    if objective:
        lines.append(f"Objective: {objective}")
    if next_action:
        lines.append(f"Next action: {next_action}")
    if question:
        lines.append(f"Question pending to operator: {question}")
    lines.append(f"Autonomy: {autonomy_summary}")
    lines.append("DO NOT offer options that contradict the objective.")
    lines.append("--- END PARENT TASK ---")
    return "\n".join(lines)


def _narrow_child_config(
    child_config: Any,
    args: dict[str, Any],
    spawn_ctx: SpawnContext,
    child_depth: int,
) -> None:
    """Narrow the child's manifest config to what this spawn may grant.

    Extracted from `_handle_spawn_agent` rather than pinning that function
    past the decomposition ratchet: every branch here answers one question —
    what the caller is allowed to loosen (nothing) and tighten (iterations,
    timeout, tools). Mutates in place; the config is a per-spawn copy.
    """
    from robothor.engine.models import DeliveryMode

    # Apply tools_override if provided
    tools_override = args.get("tools_override")
    if tools_override is not None and (
        not isinstance(tools_override, list)
        or any(not isinstance(tool, str) or not tool for tool in tools_override)
    ):
        raise ValueError("tools_override must be a list of tool names")
    if tools_override:
        if child_config.tools_allowed:
            if not set(tools_override) <= set(child_config.tools_allowed):
                raise ValueError("tools_override cannot expand the child manifest's tools_allowed")
        else:
            # A child that declares no allowlist is NOT unbounded, and this
            # branch used to skip the check entirely — which is the common
            # case, so the guarantee only held for the minority of children.
            # An undeclared child's effective set is the default one, and the
            # default one excludes OPT_IN_TOOLS by construction. Naming an
            # ordinary tool here is still a narrowing (the child would have
            # been offered it anyway); naming an opt-in one is a grant, which
            # is the one thing this argument may never be.
            # The child's own `tools_opt_in` is part of its default set, so
            # naming one of those is a narrowing too.
            own_opt_in = set(getattr(child_config, "tools_opt_in", None) or ())
            granted = sorted((set(tools_override) & OPT_IN_TOOLS) - own_opt_in)
            if granted:
                raise ValueError(
                    "tools_override cannot grant a tool the child's manifest never asked "
                    "for: " + ", ".join(granted)
                )
        child_config.tools_allowed = tools_override

    # Apply max_iterations override (never increase beyond parent's sub_agent_max_iterations)
    child_max_iters = child_config.max_iterations
    requested_iters = args.get("max_iterations")
    if requested_iters is not None:
        child_max_iters = min(child_max_iters, int(requested_iters))
    child_max_iters = min(child_max_iters, 30)
    # Floor at 1 — a 0 override (e.g. caller passed max_iterations=0) would
    # produce a zero-iteration run that can never reach the LLM. Observed in
    # live `main` sub-agent spawns at Apr 23 00:14+.
    child_max_iters = max(1, child_max_iters)
    child_config.max_iterations = child_max_iters

    # Apply timeout override. 0 on either side means "no cap"; otherwise
    # the stricter positive value wins. Previously min() treated 0 as the
    # strictest — that killed spawned children immediately once the
    # default moved to 0 (no cap).
    requested_timeout = args.get("timeout_seconds")
    if requested_timeout is not None:
        req = int(requested_timeout)
        cur = int(child_config.timeout_seconds)
        if req <= 0:
            pass  # caller said "no cap"; respect current value
        elif cur <= 0:
            child_config.timeout_seconds = req
        else:
            child_config.timeout_seconds = min(cur, req)

    # Force delivery to NONE — sub-agents never message the owner
    child_config.delivery_mode = DeliveryMode.NONE

    # Disable spawning on child unless explicitly configured
    if child_depth >= spawn_ctx.max_nesting_depth:
        child_config.can_spawn_agents = False


async def _handle_spawn_agent(
    args: dict[str, Any],
    ctx: ToolContext | None = None,
    *,
    agent_id: str = "",
    _runner: AgentRunner | None = None,
    _system_prompt_override: str | None = None,
) -> dict[str, Any]:
    """Spawn a single child agent and wait for its result.

    ``args["mode"]`` is optional. The default ``"normal"`` is a
    standard sub-agent spawn. ``"background_review"`` (Rip 1)
    installs the REVIEW_TOOL_WHITELIST via a per-task ContextVar
    before the child runs, restricting the child's tool dispatch to
    memory + skill CRUD only. The whitelist is async-safe — it
    applies only to the spawned task and any tasks it inherits from.
    """
    from robothor.engine.models import TriggerType
    from robothor.engine.spawn_limits import extend_limits, try_claim
    from robothor.engine.spawn_release import load_child_config

    # Support both ToolContext and direct agent_id kwarg
    if ctx and not agent_id:
        agent_id = ctx.agent_id

    runner = _runner or get_runner()
    if runner is None:
        return {"error": "Runner not available — spawn_agent requires a running engine"}

    spawn_ctx = _current_spawn_context.get()
    if spawn_ctx is None:
        return {"error": "No spawn context — spawn_agent can only be called during an agent run"}

    child_agent_id = args.get("agent_id", "")
    message = args.get("message", "")
    if not child_agent_id or not message:
        return {"error": "agent_id and message are required"}
    if spawn_ctx.allowed_agents is not None and child_agent_id not in spawn_ctx.allowed_agents:
        return {"error": "Child agent is outside the inherited spawn_allowed_agents allowlist"}

    parent_task_id = args.get("parent_task_id")
    if parent_task_id:
        tenant_id = ctx.tenant_id if ctx else ""
        header = _build_parent_context_block(parent_task_id, tenant_id=tenant_id)
        if header:
            message = f"{header}\n\n{message}"

    # Depth check
    child_depth = spawn_ctx.nesting_depth + 1
    if child_depth > spawn_ctx.max_nesting_depth:
        return {
            "error": (
                f"Max nesting depth exceeded: depth {child_depth} > limit {spawn_ctx.max_nesting_depth}. "
                "Handle this task directly instead of spawning."
            )
        }

    # Load child agent config. `_or_reason`: a child whose manifest the schema
    # refuses is an error the PARENT can read and act on, not a raise inside
    # the parent's tool dispatch.
    child_config, reason = await load_child_config(
        child_agent_id, runner.config, spawn_ctx.fleet_release_id
    )
    if child_config is None:
        return {"error": reason}

    try:
        _narrow_child_config(child_config, args, spawn_ctx, child_depth)
        child_limits = extend_limits(spawn_ctx.spawn_limits, child_config.max_spawn_total)
    except ValueError as exc:
        return {"error": str(exc)}
    if not try_claim(spawn_ctx.spawn_limits):
        return {"error": "Total child-attempt allowance exhausted for this spawn tree"}

    # Every generation may narrow the ancestor's target set, never expand it.
    child_targets = frozenset(child_config.spawn_allowed_agents) or None
    if spawn_ctx.allowed_agents is not None:
        child_targets = (
            spawn_ctx.allowed_agents
            if child_targets is None
            else spawn_ctx.allowed_agents & child_targets
        )

    child_spawn_ctx = SpawnContext(
        parent_run_id=spawn_ctx.parent_run_id,
        parent_agent_id=agent_id,
        correlation_id=spawn_ctx.correlation_id,
        nesting_depth=child_depth,
        max_nesting_depth=spawn_ctx.max_nesting_depth,
        max_spawn_batch=spawn_ctx.max_spawn_batch,
        allowed_agents=child_targets,
        fleet_release_id=spawn_ctx.fleet_release_id,
        spawn_limits=child_limits,
        delegation=spawn_ctx.delegation,
        remaining_token_budget=spawn_ctx.remaining_token_budget,
        remaining_cost_budget_usd=spawn_ctx.remaining_cost_budget_usd,
        parent_trace_id=spawn_ctx.parent_trace_id,
        parent_span_id=spawn_ctx.parent_span_id,
        parent_task_id=parent_task_id,  # Stage 5 — lift unfinished todos back to this task
        identity=spawn_ctx.identity,
    )

    # Namespaced dedup key — includes message hash so the same agent can be
    # spawned multiple times with different messages (wide research pattern)
    msg_hash = hashlib.sha256(message.encode()).hexdigest()[:8]
    dedup_key = f"sub:{spawn_ctx.parent_run_id}:{child_agent_id}:{msg_hash}"
    from robothor.engine.dedup import release, try_acquire

    if not await try_acquire(dedup_key):
        return {
            "error": f"Agent {child_agent_id} with this exact message is already running as a sub-agent"
        }

    # Rip 1: background-review mode installs a per-task tool whitelist
    # that restricts the child to memory + skill CRUD. The ContextVar
    # is set inside the asyncio.create_task scope (via the semaphore
    # async-with block below) so the whitelist applies to the child
    # run and is cleared on exit. Sibling spawns and the parent task
    # see no whitelist.
    mode = (args.get("mode") or "normal").lower()
    review_whitelist_token = None
    if mode == "background_review":
        from robothor.engine.background_review import REVIEW_TOOL_WHITELIST
        from robothor.engine.tools.dispatch import set_tool_whitelist

        review_whitelist_token = set_tool_whitelist(REVIEW_TOOL_WHITELIST)

    start_time = time.monotonic()
    # The child is awaited INLINE, in the parent's task, under whatever
    # deadline the parent carries — normally registry.py's 600s per-tool
    # asyncio.timeout. When that fires it cancels this task and the child's
    # run row is left `running` with nothing to explain it (run 0a78ed9f,
    # 2026-09-03, and 16 more before it). The watch learns which run the child
    # got; the except arm finalises it and lets the cancellation continue.
    watch = ChildRunWatch(child_agent_id, spawn_ctx.parent_run_id)
    try:
        sem = _get_spawn_semaphore()
        async with sem:
            with watch:
                # Only trusted internal callers may pass _system_prompt_override
                # (never read from model-facing tool args).
                run = await runner.execute(
                    agent_id=child_agent_id,
                    message=message,
                    trigger_type=TriggerType.SUB_AGENT,
                    trigger_detail=f"spawned_by:{agent_id}",
                    correlation_id=spawn_ctx.correlation_id,
                    agent_config=child_config,
                    spawn_context=child_spawn_ctx,
                    user_id=ctx.user_id if ctx else "",
                    user_role=ctx.user_role if ctx else "",
                    tenant_id=ctx.tenant_id if ctx else "",
                    system_prompt_override=_system_prompt_override,
                )
    except (asyncio.CancelledError, TimeoutError):
        # Synchronous on purpose: no suspension point means nothing can
        # interrupt the write. And it re-raises — absorbing the cancel would
        # turn the parent's deadline into a suggestion.
        finalize_abandoned_child(
            runner,
            watch.session,
            parent_run_id=spawn_ctx.parent_run_id,
            elapsed_s=time.monotonic() - start_time,
            agent_config=child_config,
            spawn_context=child_spawn_ctx,
        )
        raise
    finally:
        if review_whitelist_token is not None:
            from robothor.engine.tools.dispatch import clear_tool_whitelist

            clear_tool_whitelist(review_whitelist_token)
        await release(dedup_key)

    elapsed_ms = int((time.monotonic() - start_time) * 1000)

    # Deduct child's usage from parent's remaining budget
    if spawn_ctx.remaining_token_budget > 0:
        spawn_ctx.remaining_token_budget = max(
            0, spawn_ctx.remaining_token_budget - run.input_tokens - run.output_tokens
        )
    if spawn_ctx.remaining_cost_budget_usd > 0:
        spawn_ctx.remaining_cost_budget_usd = max(
            0.0, spawn_ctx.remaining_cost_budget_usd - run.total_cost_usd
        )

    return _worker_result(run, child_agent_id, child_spawn_ctx, elapsed_ms)


def _worker_result(
    run: AgentRun, child_agent_id: str, child_spawn_ctx: SpawnContext, elapsed_ms: int
) -> dict[str, Any]:
    """Keep the actionable fields visible even when the result is shortened."""
    result: dict[str, Any] = {
        "agent_id": child_agent_id,
        "run_id": run.id,
        "status": run.status.value,
        "output_text": run.output_text or "",
        "duration_ms": elapsed_ms,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "total_cost_usd": run.total_cost_usd,
        "steps": len(run.steps),
    }
    owner = worker_delegation(run, child_spawn_ctx)
    if owner is not None and owner.pending:
        # Retained summaries show three fields. Keep the hold, agent and status visible.
        result = {
            "task_hold": _TASK_HOLD,
            "agent_id": child_agent_id,
            "status": run.status.value,
            **result,
        }
    if run.error_message:
        result["error"] = run.error_message

    return result


async def _handle_spawn_agents(
    args: dict[str, Any],
    ctx: ToolContext | None = None,
    *,
    agent_id: str = "",
    _on_result: Any = None,
    _child_scope: Any = None,
) -> dict[str, Any]:
    """Spawn multiple agents in parallel and wait for all results."""
    if ctx and not agent_id:
        agent_id = ctx.agent_id

    agents_list = args.get("agents", [])
    if not agents_list:
        return {"error": "agents list is required and must not be empty"}

    # Batch limit: per-agent config > engine config > default 10
    spawn_ctx = _current_spawn_context.get()
    max_batch = DEFAULT_MAX_CONCURRENT_SPAWNS
    if _engine_config:
        max_batch = _engine_config.max_spawn_batch
    # Per-agent override (if caller's agent config specifies it)
    if spawn_ctx and spawn_ctx.max_spawn_batch > 0:
        max_batch = spawn_ctx.max_spawn_batch

    if len(agents_list) > max_batch:
        return {"error": f"Max {max_batch} parallel sub-agents allowed, got {len(agents_list)}"}

    async def run_child(index: int, spawn_args: dict[str, Any]) -> Any:
        from contextlib import nullcontext

        with _child_scope(index) if _child_scope is not None else nullcontext():
            result = await _handle_spawn_agent(spawn_args, ctx=ctx, agent_id=agent_id)
        if _on_result is not None:
            await _on_result(index, result)
        return result

    coros = []
    for index, spec in enumerate(agents_list):
        spawn_args = {
            "agent_id": spec.get("agent_id", ""),
            "message": spec.get("message", ""),
        }
        if "tools_override" in spec:
            spawn_args["tools_override"] = spec["tools_override"]
        if "parent_task_id" in spec:
            spawn_args["parent_task_id"] = spec["parent_task_id"]
        coros.append(run_child(index, spawn_args))

    raw_results = await asyncio.gather(*coros, return_exceptions=True)

    results = []
    completed = 0
    failed = 0

    for i, r in enumerate(raw_results):
        if isinstance(r, BaseException):
            failed += 1
            results.append(
                {
                    "agent_id": agents_list[i].get("agent_id", "unknown"),
                    "status": "failed",
                    "error": str(r),
                }
            )
        elif isinstance(r, dict) and r.get("error"):
            failed += 1
            results.append(r)
        else:
            completed += 1
            if isinstance(r, dict):
                results.append(r)
            else:
                results.append({"status": "completed", "result": str(r)})

    summary: dict[str, Any] = {
        "results": results,
        "total": len(agents_list),
        "completed": completed,
        "failed": failed,
    }
    if any(isinstance(r, dict) and r.get("task_hold") == _TASK_HOLD for r in results):
        summary = {
            "task_hold": _TASK_HOLD,
            "completed": completed,
            "total": len(agents_list),
            **summary,
        }
    return summary


# Register handlers — wrap to extract agent_id from ctx
async def _spawn_agent_handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return await _handle_spawn_agent(args, ctx, agent_id=ctx.agent_id)


async def _spawn_agents_handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return await _handle_spawn_agents(args, ctx, agent_id=ctx.agent_id)


HANDLERS["spawn_agent"] = _spawn_agent_handler
HANDLERS["spawn_agents"] = _spawn_agents_handler
