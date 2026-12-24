"""Prometheus metrics for the Agent Engine.

Provides pre-defined counters, histograms, and gauges for agent runs, LLM calls,
tool usage, and connection pool health. Instrumentation points call these from
runner.py, tools, and db/connection.py.

The ``/metrics`` endpoint is registered in health.py.
"""

from __future__ import annotations

import logging

from prometheus_client import Counter, Gauge, Histogram

logger = logging.getLogger(__name__)

# ── Agent Runs ──────────────────────────────────────────────────────────

AGENT_RUNS_TOTAL = Counter(
    "robothor_agent_runs_total",
    "Total agent runs",
    ["agent_id", "status"],
)

AGENT_RUN_DURATION = Histogram(
    "robothor_agent_run_duration_seconds",
    "Agent run duration in seconds",
    ["agent_id"],
    buckets=[5, 15, 30, 60, 120, 300, 600, 1200, 3600],
)

ACTIVE_AGENTS = Gauge(
    "robothor_active_agents",
    "Number of agents currently running",
)

# ── Execution mode ─────────────────────────────────────────────────────

#: Which economics are in force. A gauge per mode rather than one numeric code,
#: so a dashboard can graph "time spent local" without decoding an enum.
EXECUTION_MODE = Gauge(
    "robothor_execution_mode",
    "1 for the execution mode currently in force, 0 for the others",
    ["mode"],
)

#: Work the admission gate held back. Labelled by mode so a SHADOW deferral in
#: observe is countable separately from a real one in enforce -- that
#: distinction is the evidence a promotion decision rests on.
ADMISSION_DEFERRALS_TOTAL = Counter(
    "robothor_admission_deferrals_total",
    "Runs deferred (or, in observe, that would have been) by admission control",
    ["mode", "priority"],
)

#: What `ROBOTHOR_MANIFEST_SCHEMA_MODE=enforce` would have refused, counted
#: while the ladder is still on `observe`. The promotion decision is "is this
#: zero on my own fleet", and that question needs a number from a running
#: instance, not from the repo's templates.
MANIFEST_SCHEMA_WOULD_REJECT = Counter(
    "robothor_manifest_schema_would_reject_total",
    "Manifest loads that would have been refused under ROBOTHOR_MANIFEST_SCHEMA_MODE=enforce",
    ["agent_id"],
)

_EXECUTION_MODES = ("cloud", "local")


def set_execution_mode(mode: str) -> None:
    """Record the mode in force, clearing the others.

    Both modes reading 1 would make every dashboard built on this lie, so this
    always writes all of them. Never raises: telemetry must not be able to
    break the thing it observes.
    """
    try:
        for known in _EXECUTION_MODES:
            EXECUTION_MODE.labels(mode=known).set(1 if known == mode else 0)
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not set execution mode gauge", exc_info=True)


def record_admission_deferral(mode: str | None, priority: str | None) -> None:
    """Count one deferral. Never raises."""
    try:
        ADMISSION_DEFERRALS_TOTAL.labels(
            mode=str(mode or "unknown"), priority=str(priority or "unknown")
        ).inc()
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record admission deferral", exc_info=True)


# ── Inference Plane & Hybrid Spillover ─────────────────────────────────

INFERENCE_SPILLOVERS_TOTAL = Counter(
    "robothor_inference_spillovers_total",
    "Hybrid inference turns reordered away from local due to thermal or queue pressure",
    ["reason", "target_locality"],
)

INFERENCE_PROFILE_GAUGE = Gauge(
    "robothor_inference_profile",
    "1 for the effective inference profile in force, 0 for others",
    ["profile"],
)

_INFERENCE_PROFILES = ("cloud", "hybrid", "local")


def set_inference_profile(profile: str) -> None:
    """Record the effective inference profile gauge. Never raises."""
    try:
        for known in _INFERENCE_PROFILES:
            INFERENCE_PROFILE_GAUGE.labels(profile=known).set(1 if known == profile else 0)
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not set inference profile gauge", exc_info=True)


def record_inference_spillover(reason: str, target_locality: str) -> None:
    """Count one hybrid spillover event. Never raises."""
    try:
        INFERENCE_SPILLOVERS_TOTAL.labels(
            reason=str(reason or "unknown"),
            target_locality=str(target_locality or "unknown"),
        ).inc()
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record inference spillover", exc_info=True)


# ── LLM Calls ──────────────────────────────────────────────────────────

LLM_CALLS_TOTAL = Counter(
    "robothor_llm_calls_total",
    "Total LLM API calls",
    ["model", "status"],
)

LLM_CALL_DURATION = Histogram(
    "robothor_llm_call_duration_seconds",
    "LLM call duration in seconds",
    ["model"],
    buckets=[1, 2, 5, 10, 30, 60, 120],
)

LLM_TOKENS_TOTAL = Counter(
    "robothor_llm_tokens_total",
    "Total LLM tokens consumed",
    ["model", "direction"],  # direction: input, output
)

# ── Tool Calls ──────────────────────────────────────────────────────────

TOOL_CALLS_TOTAL = Counter(
    "robothor_tool_calls_total",
    "Total tool invocations",
    ["tool_name", "status"],
)

TOOL_CALL_DURATION = Histogram(
    "robothor_tool_call_duration_seconds",
    "Tool call duration in seconds",
    ["tool_name"],
    buckets=[0.1, 0.5, 1, 2, 5, 10, 30, 60],
)

# ── Execution lanes ────────────────────────────────────────────────────

LANE_ACTIVE = Gauge(
    "robothor_lane_active",
    "Runs holding a slot in each execution lane",
    ["lane"],
)

LANE_WAITING = Gauge(
    "robothor_lane_waiting",
    "Runs waiting for a slot in each execution lane",
    ["lane"],
)

for _lane in ("interactive", "background"):
    LANE_ACTIVE.labels(lane=_lane).set(0)
    LANE_WAITING.labels(lane=_lane).set(0)


def set_lane_occupancy(lane: str, active: int, waiting: int) -> None:
    """Record one lane's occupancy. Never raises."""
    try:
        LANE_ACTIVE.labels(lane=lane).set(active)
        LANE_WAITING.labels(lane=lane).set(waiting)
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record lane occupancy", exc_info=True)


# ── Database Pool ───────────────────────────────────────────────────────

DB_POOL_CONNECTIONS = Gauge(
    "robothor_db_pool_connections",
    "Database connection pool size",
    ["state"],  # state: used, free
)

# ── Adapter ─────────────────────────────────────────────────────────────

ADAPTER_FAILURES = Counter(
    "robothor_adapter_failures_total",
    "Adapter connection failures",
    ["adapter_name"],
)

# ── Thread Planner ──────────────────────────────────────────────────────

PLANNER_ACTIONS_TOTAL = Counter(
    "robothor_planner_actions_total",
    # Incremented at action dispatch in apply_plan, before the DAL write.
    # An execute with missing next_action, or set_next_action returning
    # False, still increments — so the counter measures attempted decisions
    # ("the planner chose this action this beat"), NOT successful writes.
    # Dashboards keying off this for write-success rates need to also pull
    # task.created / task.updated events.
    "Forward-planner actions attempted per beat (dispatch attempts, not successful writes)",
    ["action", "tenant"],  # action: execute | ask | wait | close
)

PLANNER_RUN_DURATION = Histogram(
    "robothor_planner_run_duration_seconds",
    "Wall-clock time per plan_all_stalled invocation",
    ["tenant"],
    buckets=[0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 30],
)

# ── Circuit Breakers & Spend ────────────────────────────────────────────

CIRCUIT_BREAKER_TRIPS_TOTAL = Counter(
    "robothor_circuit_breaker_trips_total",
    "Total circuit-breaker trips by breaker, scope, and mode",
    ["breaker", "scope", "mode"],
)

CIRCUIT_BREAKER_STATE = Gauge(
    "robothor_circuit_breaker_state",
    "Current circuit-breaker state (0=closed, 1=open, 2=half_open)",
    ["breaker", "scope"],
)

BUDGET_STOPS_TOTAL = Counter(
    "robothor_budget_stops_total",
    "Total structured budget and circuit-breaker stops recorded",
    ["stop", "mode"],
)

SPEND_USD_TOTAL = Counter(
    "robothor_spend_usd_total",
    "Cumulative USD spend recorded per agent",
    ["agent_id"],
)

_BREAKER_STATE_CODES = {"closed": 0, "open": 1, "half_open": 2}


def record_circuit_breaker_trip(breaker: str, scope: str, mode: str) -> None:
    """Increment the circuit-breaker trip counter. Never raises."""
    try:
        CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
            breaker=str(breaker or "unknown"),
            scope=str(scope or "unknown"),
            mode=str(mode or "unknown"),
        ).inc()
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record circuit-breaker trip", exc_info=True)


def set_circuit_breaker_state(breaker: str, scope: str, state: str | int) -> None:
    """Record a circuit-breaker's current state gauge. Never raises."""
    try:
        code = _BREAKER_STATE_CODES.get(state, 0) if isinstance(state, str) else int(state)
        CIRCUIT_BREAKER_STATE.labels(
            breaker=str(breaker or "unknown"),
            scope=str(scope or "unknown"),
        ).set(code)
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not set circuit-breaker state gauge", exc_info=True)


def record_budget_stop(stop: str, mode: str) -> None:
    """Increment the structured budget-stop counter. Never raises."""
    try:
        BUDGET_STOPS_TOTAL.labels(
            stop=str(stop or "unknown"),
            mode=str(mode or "unknown"),
        ).inc()
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record budget_stop metric", exc_info=True)


def record_spend_usd(agent_id: str, cost_usd: float) -> None:
    """Add positive incremental USD spend for an agent. Never raises."""
    if cost_usd <= 0:
        return
    try:
        SPEND_USD_TOTAL.labels(agent_id=str(agent_id or "unknown")).inc(float(cost_usd))
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record spend metric", exc_info=True)


# ── A2A Protocol ────────────────────────────────────────────────────────

A2A_TASKS_TOTAL = Counter(
    "robothor_a2a_tasks_total",
    "Total A2A tasks by agent, direction, and state",
    ["agent_id", "direction", "state"],
)

A2A_TASK_DURATION = Histogram(
    "robothor_a2a_task_duration_seconds",
    "A2A task execution duration in seconds",
    ["agent_id", "direction"],
    buckets=[0.5, 1, 5, 15, 30, 60, 120, 300, 600],
)


def record_a2a_task(agent_id: str, direction: str, state: str) -> None:
    """Increment the A2A task counter. Never raises."""
    try:
        A2A_TASKS_TOTAL.labels(
            agent_id=str(agent_id or "unknown"),
            direction=str(direction or "local"),
            state=str(state or "TASK_STATE_UNSPECIFIED"),
        ).inc()
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record A2A task metric", exc_info=True)


def record_a2a_task_duration(agent_id: str, direction: str, duration_seconds: float) -> None:
    """Observe an A2A task's execution duration in seconds. Never raises."""
    if duration_seconds < 0:
        return
    try:
        A2A_TASK_DURATION.labels(
            agent_id=str(agent_id or "unknown"),
            direction=str(direction or "local"),
        ).observe(float(duration_seconds))
    except Exception:  # pragma: no cover - metrics are never load-bearing
        logger.debug("Could not record A2A task duration metric", exc_info=True)
