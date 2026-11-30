"""Stuck-loop and emergency per-run spend circuit-breakers.

Extracted from ``loop_guards.py`` so circuit-breaker state tracking and alert
dispatch stay cohesive while ``loop_guards.py`` stays focused on loop-guard
ordering.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from robothor.engine import budget_stops

logger = logging.getLogger(__name__)


@dataclass
class GuardState:
    """One-shot notices and circuit-breaker state retained across iterations."""

    runaway_alerted: bool = False
    runaway_cap_observed: bool = False  # the hard cap records once
    #: Whether the agent has already been told a credential was found. The
    #: REDACTION that accompanies it is not latched — only the notice is.
    secret_notified: bool = False
    #: Stuck-loop detector: last ``(tool_name, args_hash, result_hash)`` signature.
    last_tool_signature: tuple[str, str, str] | None = None
    consecutive_identical_calls: int = 0
    stuck_loop_tripped: bool = False
    runaway_cost_tripped: bool = False
    spend_velocity_observed: bool = False
    spend_velocity_tripped: bool = False
    #: High-water cumulative ``cost_usd`` seen per external ``job_id`` so polling
    #: tools (e.g. ``claude_code_wait`` / ``claude_code_status``) add only deltas.
    job_cost_high_water: dict[str, float] = field(default_factory=dict)


#: Polling tools whose repeated identical responses while a background job is
#: actively queued/running are expected waiting, not a stuck loop.
_ACTIVE_POLL_TOOLS: frozenset[str] = frozenset({"claude_code_wait", "claude_code_status"})
_ACTIVE_POLL_STATUSES: frozenset[str] = frozenset({"queued", "running"})


def tool_cost_delta(state: Any, tool_name: str, result: Any) -> float:
    """Return the incremental USD spend reported by ``result``.

    External job-polling tools (e.g. ``claude_code_status`` / ``claude_code_wait``)
    report the job's *cumulative* ``cost_usd`` alongside ``job_id`` on every call.
    Tracking a high-water mark per ``job_id`` ensures repeated polls add only new
    spend deltas instead of multiplying the job's cost on every poll.
    """
    del tool_name
    if not isinstance(result, dict):
        return 0.0
    raw_cost = result.get("cost_usd")
    if not isinstance(raw_cost, (int, float)) or isinstance(raw_cost, bool) or raw_cost <= 0:
        return 0.0
    cost = float(raw_cost)
    job_id = result.get("job_id")
    if state is not None and isinstance(job_id, str) and job_id:
        prev = float(state.job_cost_high_water.get(job_id, 0.0))
        if cost <= prev:
            return 0.0
        state.job_cost_high_water[job_id] = cost
        return cost - prev
    return cost


def _stable_hash(value: Any) -> str:
    """Deterministic digest for tool args/results in stuck-loop detection."""
    try:
        encoded = json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        encoded = repr(value)
    return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()[:16]


def record_tool_outcome(
    state: Any,
    tool_name: str,
    tool_args: Any,
    result: Any,
) -> int:
    """Track consecutive identical ``(tool_name, args_hash, result_hash)`` calls.

    Returns the updated consecutive identical call count (0 if ``state`` is None).
    Active background-job polls (``queued`` / ``running``) do not increment the
    stuck-loop counter.
    """
    if state is None:
        return 0
    if (
        tool_name in _ACTIVE_POLL_TOOLS
        and isinstance(result, dict)
        and str(result.get("status", "")).lower() in _ACTIVE_POLL_STATUSES
    ):
        return int(state.consecutive_identical_calls)
    signature = (tool_name, _stable_hash(tool_args), _stable_hash(result))
    if signature == state.last_tool_signature:
        state.consecutive_identical_calls += 1
    else:
        state.last_tool_signature = signature
        state.consecutive_identical_calls = 1
    return int(state.consecutive_identical_calls)


def record_tool_step(
    state: Any,
    session: Any,
    tool_name: str,
    tool_args: Any,
    result: Any,
    error_msg: str | None,
) -> None:
    """Update stuck-loop state and propagate incremental tool cost deltas."""
    record_tool_outcome(state, tool_name, tool_args, result)
    if not error_msg:
        delta = tool_cost_delta(state, tool_name, result)
        if delta > 0:
            session.run.total_cost_usd += delta
            try:
                from robothor.engine.fleet_breakers import get_fleet_breakers

                agent_id = str(getattr(session.run, "agent_id", "") or "unknown")
                run_id = getattr(session, "run_id", None)
                get_fleet_breakers().spend_breaker.record_spend(agent_id, delta, run_id=run_id)
            except Exception:  # noqa: BLE001 - spend tracking must never break a run
                logger.debug("Spend velocity recording failed", exc_info=True)


def check_stuck_loop(session: Any, agent_config: Any, state: Any) -> bool:
    """Stop when the agent repeats identical (tool, args, result) calls with zero progress."""
    if state.stuck_loop_tripped or state.consecutive_identical_calls <= 0:
        return False
    threshold = 5
    try:
        from robothor.settings import get_settings

        threshold = int(get_settings().engine.stuck_loop_threshold)
    except Exception:  # noqa: BLE001 - fall back to safe default
        threshold = 5
    if threshold <= 0 or state.consecutive_identical_calls < threshold:
        return False

    tool_name = state.last_tool_signature[0] if state.last_tool_signature else "unknown"
    reason = (
        f"stuck_loop_circuit_breaker ({tool_name} repeated "
        f"{state.consecutive_identical_calls}/{threshold} times with identical args and result)"
    )
    logger.error(
        "Stuck-loop circuit-breaker tripped: agent=%s run=%s tool=%s count=%d/%d",
        agent_config.id,
        session.run_id,
        tool_name,
        state.consecutive_identical_calls,
        threshold,
    )
    state.stuck_loop_tripped = True
    try:
        from robothor.engine.fleet_breakers import emit_breaker_trip

        emit_breaker_trip(
            breaker=budget_stops.STUCK_LOOP,
            scope=agent_config.id,
            mode="enforce",
            reason=reason,
            observed=state.consecutive_identical_calls,
            limit=threshold,
        )
    except Exception:  # noqa: BLE001 - telemetry must not prevent the stop
        logger.debug("Stuck-loop trip telemetry failed", exc_info=True)
    budget_stops.stop_at_circuit_breaker(
        session,
        stop=budget_stops.STUCK_LOOP,
        setting="ROBOTHOR_STUCK_LOOP_THRESHOLD",
        limit=threshold,
        observed=state.consecutive_identical_calls,
        reason=reason,
        answer=budget_stops.STUCK_LOOP_ANSWER,
    )
    return True


def check_runaway_cost(session: Any, agent_config: Any, state: Any) -> bool:
    """Emergency per-run USD spend circuit-breaker (default $25; 0 disables).

    Honors larger explicit per-agent ``max_cost_usd`` ceilings and does not
    clip ``continuous`` agents that declare no per-run dollar cap.
    """
    if state.runaway_cost_tripped:
        return False
    cap = 25.0
    try:
        from robothor.settings import get_settings

        cap = float(get_settings().providers.runaway_cost_usd)
    except Exception:  # noqa: BLE001 - fall back to safe default
        cap = 25.0
    if cap <= 0:
        return False

    agent_max = float(getattr(agent_config, "max_cost_usd", 0.0) or 0.0)
    if getattr(agent_config, "continuous", False) and agent_max <= 0:
        return False
    effective_cap = max(cap, agent_max)

    cost = float(getattr(session.run, "total_cost_usd", 0.0) or 0.0)
    if cost < effective_cap:
        return False

    reason = f"runaway_cost_circuit_breaker (${cost:.2f}/${effective_cap:.2f})"
    logger.error(
        "Runaway-cost circuit-breaker tripped: agent=%s run=%s cost=$%.4f cap=$%.2f",
        agent_config.id,
        session.run_id,
        cost,
        effective_cap,
    )
    _spawn_runaway_cost_alert(session, agent_config, cost, effective_cap)
    state.runaway_cost_tripped = True
    try:
        from robothor.engine.fleet_breakers import emit_breaker_trip

        emit_breaker_trip(
            breaker=budget_stops.RUNAWAY_COST_CAP,
            scope=agent_config.id,
            mode="enforce",
            reason=reason,
            observed=round(cost, 4),
            limit=effective_cap,
        )
    except Exception:  # noqa: BLE001 - telemetry must not prevent the stop
        logger.debug("Runaway-cost trip telemetry failed", exc_info=True)
    budget_stops.stop_at_circuit_breaker(
        session,
        stop=budget_stops.RUNAWAY_COST_CAP,
        setting="ROBOTHOR_RUNAWAY_COST_USD",
        limit=effective_cap,
        observed=round(cost, 4),
        reason=reason,
        answer=budget_stops.RUNAWAY_COST_ANSWER,
    )
    return True


def check_spend_velocity(session: Any, agent_config: Any, state: Any) -> bool:
    """Check rolling 1h/24h fleet and per-agent spend caps between iterations."""
    if state.spend_velocity_tripped:
        return False
    try:
        from robothor.engine.fleet_breakers import get_fleet_breakers

        spend_breaker = get_fleet_breakers().spend_breaker
        total_cost = float(getattr(session.run, "total_cost_usd", 0.0) or 0.0)
        if total_cost > 0:
            spend_breaker.sync_run_cost(
                getattr(session, "run_id", None), agent_config.id, total_cost
            )
        decision = spend_breaker.check(agent_config.id)
    except Exception:  # noqa: BLE001 - spend check must never crash a run
        logger.debug("Spend-velocity breaker check failed", exc_info=True)
        return False

    if decision.state != "open":
        return False

    if decision.mode == "enforce":
        state.spend_velocity_tripped = True
        budget_stops.stop_at_circuit_breaker(
            session,
            stop=budget_stops.SPEND_VELOCITY_CAP,
            setting=decision.setting,
            limit=decision.limit,
            observed=decision.observed,
            reason=decision.reason,
            answer=budget_stops.SPEND_VELOCITY_ANSWER,
        )
        return True

    if not state.spend_velocity_observed:
        state.spend_velocity_observed = True
        budget_stops.record(
            session,
            stop=budget_stops.SPEND_VELOCITY_CAP,
            reason=decision.reason,
            setting=decision.setting,
            limit=decision.limit,
            observed=decision.observed,
            mode="observe",
        )
    return False


def check_circuit_breakers(session: Any, agent_config: Any, state: Any) -> bool:
    """Return True if stuck-loop, emergency spend, or spend-velocity breaker tripped."""
    return (
        check_stuck_loop(session, agent_config, state)
        or check_runaway_cost(session, agent_config, state)
        or check_spend_velocity(session, agent_config, state)
    )


def _spawn_runaway_cost_alert(session: Any, agent_config: Any, cost: float, cap: float) -> None:
    """Fire-and-forget critical alert for emergency spend circuit-breaker."""
    try:
        from robothor.engine import alerts
        from robothor.engine.task_registry import get_task_registry

        get_task_registry().spawn(
            alerts.alert(
                "critical",
                f"Runaway-cost circuit breaker: {agent_config.id}",
                f"run_id={session.run_id} cost=${cost:.2f} cap=${cap:.2f} "
                f"model={session.run.model_used}. Run stopped cleanly.",
                **alerts.run_scope(session),
            ),
            name=f"runaway-cost-alert:{agent_config.id}",
        )
    except Exception:
        logger.debug("Runaway-cost alert dispatch failed", exc_info=True)
