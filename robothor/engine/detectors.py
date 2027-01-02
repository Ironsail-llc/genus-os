"""Targeted failure-mode detectors — run periodically from the daemon watchdog.

These are **read-only observers**. They never kill runs. Each detector queries
the DB for a specific signal, compares against a threshold, and fires an
alert through `robothor.engine.alerts.alert()` when the signal crosses
(warning-level alerts land in the crm_agent_notifications digest, not a
Telegram page). In-process dedup prevents alert storms on repeated signals.

Detectors included:
    - repeat_error_detector             — same (agent, error_type) ≥3 in last hour
    - tool_degradation_detector         — tool failure volume or rate spike
    - tool_outage_detector              — tool ~totally dead over a multi-day window
    - primary_model_unreached_detector  — runs served by a non-primary model
    - runaway_burn_detector             — runs with >500K tokens still running
    - zombie_runner_detector            — running rows with no recent step activity
    - stuck_workflow_detector           — workflow_runs 'running' beyond timeout+grace
    - workflow_failure_streak_detector  — same workflow failing ≥3 consecutive runs

None of these are global timeouts. They alert so the operator (or an agent
with self-diagnosis tools) can decide whether to intervene.

Disable them all via env: ROBOTHOR_DETECTORS_ENABLED=0
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from psycopg2.extras import RealDictCursor

from robothor.constants import (
    DEFAULT_TENANT,
    GUARDRAIL_BLOCKED_ERROR_TYPE,
    REFUSAL_GATES_NOT_DEGRADATION,
    SANDBOX_DENIED_ERROR_TYPE,
)

logger = logging.getLogger(__name__)

# Tools served by the vision service (tools/handlers/vision.py proxies these
# over HTTP). When the operator has administratively disabled that service,
# their failures are expected — paging about them is noise nobody can act on.
_VISION_TOOLS = frozenset(
    {
        "look",
        "who_is_here",
        "enroll_face",
        "enroll_face_from_image",
        "list_enrolled_faces",
        "unenroll_face",
        "set_vision_mode",
    }
)


def _sandbox_tenant() -> str:
    """The benchmark sandbox tenant id; its runs never count toward outages."""
    try:
        from robothor.engine.benchmark_sandbox import sandbox_tenant_id

        return str(sandbox_tenant_id())
    except Exception:  # noqa: BLE001 - detectors must never fail on a config import
        return "benchmark-sandbox"


def _vision_service_disabled() -> bool:
    """True when the vision service is administratively disabled.

    Reads the mode file the vision service persists its mode to
    (``<state_dir>/vision_mode.txt`` — see robothor/vision/service.py
    ``_mode_file``). The ~5 lines of path convention are deliberately
    duplicated here instead of imported: the engine must not import the
    vision package (heavy cv2/numpy deps, separate service boundary).
    """
    try:
        state_dir = Path(
            os.environ.get("STATE_DIR")
            or os.environ.get("ROBOTHOR_MEMORY_DIR")
            or (Path.home() / "robothor" / "memory")
        )
        mode_file = state_dir / "vision_mode.txt"
        return mode_file.is_file() and mode_file.read_text().strip() == "disabled"
    except Exception:
        return False


# Env var declaring tool outages the operator has already decided about:
# "tool_name:reason,tool_name:reason". See declared_tool_outages().
_DECLARED_OUTAGES_ENV = "ROBOTHOR_DECLARED_TOOL_OUTAGES"


def declared_tool_outages() -> dict[str, str]:
    """Return ``{tool_name: reason}`` for outages that are already known.

    A sustained-outage alert is only worth sending for an outage nobody has
    decided about yet. Suppression therefore has exactly two sources, both
    explicit, and both carrying a reason that gets logged when they fire:

    * ``ROBOTHOR_DECLARED_TOOL_OUTAGES`` — ``"tool:reason,tool:reason"``, set on
      the engine unit when a dependency is knowingly dead (contract ended,
      credential revoked pending rotation). Declaring it silences the alert and
      records why.
    * The vision tool set, but only while the vision service reports itself
      administratively disabled (``_vision_service_disabled``). That suppression
      expires on its own when the service is re-armed — it is not a permanent
      exemption, and no other tool gets one.

    Anything not returned here alerts. There is no third, silent path.

    Returns:
        Mapping of tool name to the declared reason for its outage.
    """
    declared: dict[str, str] = {}
    raw = os.environ.get(_DECLARED_OUTAGES_ENV, "")
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        name, _, reason = entry.partition(":")
        name = name.strip()
        if not name:
            continue
        declared[name] = reason.strip() or f"declared in {_DECLARED_OUTAGES_ENV} (no reason given)"
    if _vision_service_disabled():
        for tool in _VISION_TOOLS:
            declared.setdefault(tool, "vision service is administratively disabled")
    return declared


# ── Dedup store ─────────────────────────────────────────────────────────
#
# In-process {fingerprint: epoch_ts}. Keeping it in the daemon's memory is
# fine — a daemon restart clears it and that's OK, because any ongoing
# condition will re-trigger on the next tick.
_DEDUP_TTL_SECONDS = 3600
# Slow-moving signals (a tool dead for two weeks, a primary model unreachable
# for days) re-evaluate to the same conclusion on every tick. Repeating them
# hourly would be a pager storm for a condition that changes on a scale of
# days, so they dedup for a day instead of an hour.
_SLOW_DEDUP_TTL_SECONDS = 86400
# Calmed cooldown for zombie-runner and stuck-workflow signals so legitimate
# long-running local model runs never alarm repeatedly.
_STALE_RUN_DEDUP_TTL_SECONDS = 6 * 3600
_dedup: dict[str, float] = {}


def _should_fire(fingerprint: str, ttl_seconds: int = _DEDUP_TTL_SECONDS) -> bool:
    """Return True if this alert fingerprint has not fired within ``ttl_seconds``."""
    now = time.time()
    last = _dedup.get(fingerprint, 0.0)
    if now - last < ttl_seconds:
        return False
    _dedup[fingerprint] = now
    # Opportunistic cleanup — prevent unbounded growth on long uptimes. The
    # cutoff uses the longest TTL in play so a day-scale fingerprint is never
    # evicted early (which would let its alert re-fire).
    if len(_dedup) > 500:
        cutoff = now - max(ttl_seconds, _SLOW_DEDUP_TTL_SECONDS)
        for k in list(_dedup):
            if _dedup[k] < cutoff:
                del _dedup[k]
    return True


def detectors_enabled() -> bool:
    return os.environ.get("ROBOTHOR_DETECTORS_ENABLED", "1") != "0"


# ── 1. Repeat-error detector ────────────────────────────────────────────


def check_repeat_errors(
    tenant_id: str = DEFAULT_TENANT,
    hours: int = 1,
    threshold: int = 3,
) -> list[dict[str, Any]]:
    """Return clusters of (agent_id, error_type) with count >= threshold.

    Reuses analytics.get_failure_patterns — we just filter by count.
    """
    from robothor.engine.analytics import get_failure_patterns

    data = get_failure_patterns(hours=hours, tenant_id=tenant_id)
    return [p for p in data.get("patterns", []) if int(p.get("count", 0)) >= threshold]


async def repeat_error_detector(tenant_id: str = DEFAULT_TENANT) -> int:
    """Fire alerts for repeat (agent, error_type) clusters. Returns alerts fired."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        clusters = check_repeat_errors(tenant_id=tenant_id)
    except Exception as e:
        logger.debug("repeat_error_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    for c in clusters:
        agent = str(c.get("agent_id") or "unknown")
        error_type = str(c.get("error_type") or "unknown")
        count = int(c.get("count") or 0)
        fingerprint = f"repeat:{agent}:{error_type}"
        if not _should_fire(fingerprint):
            continue
        samples = c.get("sample_messages") or []
        sample_text = samples[0][:200] if samples else ""
        body = (
            f"{agent} hit {error_type} {count}× in last hour.\n"
            f"last: {c.get('last_occurrence', '?')}\n"
            f"sample: {sample_text}"
        )
        if not await alert_about_run("warning", f"Repeat errors: {agent}", body):
            logger.warning("Alert delivery failed for %s", fingerprint)
        fired += 1
    return fired


# ── 2. Tool-dependency degradation ──────────────────────────────────────


def check_tool_degradation(
    hours: int = 1,
    min_failures: int = 5,
    min_calls_for_rate: int = 10,
    failure_rate: float = 0.5,
) -> list[dict[str, Any]]:
    """Return tools with significant failure volume or rate in last hour."""
    from robothor.db.connection import get_connection
    from robothor.engine.models import ErrorType

    _UNCERTAIN_OUTCOME = ErrorType.UNCERTAIN_OUTCOME.value

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                tool_name,
                COUNT(*) AS total,
                SUM(CASE WHEN success THEN 0 ELSE 1 END) AS failures
            FROM agent_tool_events
            WHERE created_at > NOW() - make_interval(hours := %s)
              AND tool_name IS NOT NULL
              AND (error_type IS NULL OR (
                    error_type NOT IN (%s, %s, %s)
                    AND split_part(error_type, '.', 1) <> ALL(%s::text[])
                  ))
            GROUP BY tool_name
            HAVING COUNT(*) > 0
            """,
            (
                hours,
                SANDBOX_DENIED_ERROR_TYPE,
                GUARDRAIL_BLOCKED_ERROR_TYPE,
                _UNCERTAIN_OUTCOME,
                list(REFUSAL_GATES_NOT_DEGRADATION),
            ),
        )
        rows = [dict(r) for r in cur.fetchall()]

    flagged: list[dict[str, Any]] = []
    for r in rows:
        total = int(r["total"] or 0)
        fails = int(r["failures"] or 0)
        if total <= 0:
            continue
        rate = fails / total
        hit_volume = fails >= min_failures
        hit_rate = total >= min_calls_for_rate and rate > failure_rate
        if hit_volume or hit_rate:
            flagged.append(
                {
                    "tool_name": r["tool_name"],
                    "total": total,
                    "failures": fails,
                    "failure_rate": round(rate, 3),
                }
            )
    return flagged


async def tool_degradation_detector() -> int:
    """Alert on degraded tool dependencies."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        bad_tools = check_tool_degradation()
    except Exception as e:
        logger.debug("tool_degradation_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    vision_disabled: bool | None = None  # lazy — one stat() per tick at most
    for t in bad_tools:
        name = t["tool_name"]
        if name in _VISION_TOOLS:
            if vision_disabled is None:
                vision_disabled = _vision_service_disabled()
            if vision_disabled:
                logger.info(
                    "Suppressing tool-degradation alert for %s — "
                    "vision service is administratively disabled",
                    name,
                )
                continue
        fingerprint = f"tool_deg:{name}"
        if not _should_fire(fingerprint):
            continue
        body = (
            f"{name}: {t['failures']}/{t['total']} failed in last hour "
            f"(rate {t['failure_rate'] * 100:.0f}%)"
        )
        if not await alert_about_run("warning", f"Tool degradation: {name}", body):
            logger.warning("Alert delivery failed for %s", fingerprint)
        fired += 1
    return fired


# ── 3. Runaway burn (out-of-band) ───────────────────────────────────────


def check_runaway_burn(
    token_threshold: int = 500_000,
) -> list[dict[str, Any]]:
    """Find running agent_runs that have crossed the token alert threshold.

    Complements the in-loop check in runner._run_loop — this catches runs
    that accumulated tokens in a single very large LLM call between loop
    iterations, or where the in-loop check was bypassed for any reason.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, agent_id, model_used, input_tokens, output_tokens,
                   started_at, trigger_detail,
                   EXTRACT(EPOCH FROM (NOW() - started_at))::int AS elapsed_s
            FROM agent_runs
            WHERE status = 'running'
              AND (COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)) >= %s
            ORDER BY (COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)) DESC
            LIMIT 10
            """,
            (token_threshold,),
        )
        return [dict(r) for r in cur.fetchall()]


async def runaway_burn_detector() -> int:
    """Disabled — token-count alerting produced noise on legitimate local/cloud runs."""
    return 0


# ── 4. Zombie runner (no step activity) ─────────────────────────────────


def check_zombie_runners(
    stale_minutes: int = 45,
    step_idle_minutes: int = 20,
) -> list[dict[str, Any]]:
    """Running rows older than stale_minutes with no recent step activity.

    Calmed defaults (45m age, 20m step-idle) avoid false-alarming on
    legitimate long-running local model calls (which carry up to 600s LLM
    timeouts). Callers also exclude runs actively tracked in-process via
    ``session_registry.active_run_ids()``.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT r.id, r.agent_id, r.started_at, r.trigger_detail,
                   EXTRACT(EPOCH FROM (NOW() - r.started_at))::int AS age_s,
                   (SELECT MAX(created_at) FROM agent_run_steps s
                      WHERE s.run_id = r.id) AS last_step_at
            FROM agent_runs r
            WHERE r.status = 'running'
              AND r.started_at < NOW() - make_interval(mins := %s)
              AND NOT EXISTS (
                  SELECT 1 FROM agent_run_steps s
                  WHERE s.run_id = r.id
                    AND s.created_at > NOW() - make_interval(mins := %s)
              )
            ORDER BY r.started_at ASC
            LIMIT 10
            """,
            (stale_minutes, step_idle_minutes),
        )
        return [dict(r) for r in cur.fetchall()]


async def zombie_runner_detector() -> int:
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        zombies = check_zombie_runners()
    except Exception as e:
        logger.debug("zombie_runner_detector query failed: %s", e)
        return 0
    from robothor.engine import session_registry
    from robothor.engine.alerts import alert_about_run

    active_ids = set(session_registry.active_run_ids())
    for z in zombies:
        run_id = str(z["id"])
        if run_id in active_ids:
            logger.debug("Skipping active in-process run %s in zombie_runner_detector", run_id)
            continue
        fingerprint = f"zombie:{run_id}"
        if not _should_fire(fingerprint, _STALE_RUN_DEDUP_TTL_SECONDS):
            continue
        body = (
            f"agent={z.get('agent_id')} run_id={run_id} "
            f"age={z.get('age_s')}s last_step_at={z.get('last_step_at')}"
        )
        if not await alert_about_run(
            "warning",
            "Zombie runner (no recent steps)",
            body,
            trigger_detail=z.get("trigger_detail"),
            alert_id=fingerprint,
            kind="zombie_runner",
        ):
            logger.warning("Alert delivery failed for %s", fingerprint)
        fired += 1
    return fired


# ── 5. Stuck workflow runs ──────────────────────────────────────────────


def _workflow_timeout_seconds(workflow_id: str, default: int = 900) -> int:
    """The workflow's own ``timeout_seconds`` from its YAML, or ``default``.

    Per-workflow timeouts live in YAML, not the DB. The daemon registers its
    ``WorkflowEngine`` in ``workflow_registry``; when no engine is registered
    (CLI, tests, a worker without workflows) the caller's default stands.
    """
    try:
        from robothor.engine.workflow_registry import get_workflow_engine

        engine = get_workflow_engine()
        if engine is not None:
            wf = engine.get_workflow(workflow_id)
            configured = getattr(wf, "timeout_seconds", None)
            if configured:
                return int(configured)
    except Exception as e:
        logger.debug(
            "workflow timeout lookup failed for %s, using %ss: %s", workflow_id, default, e
        )
    return default


def check_stuck_workflow_runs(
    timeout_seconds: int = 900,
    grace_seconds: int = 1200,
) -> list[dict[str, Any]]:
    """workflow_runs still 'running' beyond their own timeout + grace.

    Per-workflow timeouts live in YAML (not the DB), so the threshold is the
    workflow's configured ``timeout_seconds`` — falling back to the platform
    default when the workflow is unknown — plus a grace period. A pr-review-run
    declaring ``timeout_seconds: 3600`` legitimately runs ~30 min; the old
    global 900s default flagged it as stuck. Anything 'running' past its own
    budget + grace is an orphan — usually an engine restart mid-run whose
    CancelledError finalizer could not persist. Alert-only: the daemon reaper
    owns the state transition.
    """
    from robothor.db.connection import get_connection

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, workflow_id, started_at,
                   EXTRACT(EPOCH FROM (NOW() - GREATEST(started_at, resume_claimed_at)))::int AS age_s
            FROM workflow_runs
            WHERE status = 'running'
              AND GREATEST(started_at, resume_claimed_at) < NOW() - make_interval(secs => %s)
            ORDER BY GREATEST(started_at, resume_claimed_at) ASC
            """,
            (grace_seconds,),
        )
        rows = [dict(r) for r in cur.fetchall()]

    # Each workflow's budget is applied before the cap: a row limit in SQL
    # would let older healthy long-budget runs hide an overdue short one.
    stuck: list[dict[str, Any]] = []
    for row in rows:
        age = row.get("age_s")
        if age is None:
            continue
        limit = _workflow_timeout_seconds(row["workflow_id"], timeout_seconds) + grace_seconds
        if age > limit:
            stuck.append(row)
    return stuck[:10]


async def stuck_workflow_detector() -> int:
    """Alert on workflow_runs stuck 'running' beyond timeout + grace."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        stuck = check_stuck_workflow_runs()
    except Exception as e:
        logger.debug("stuck_workflow_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    for s in stuck:
        run_id = str(s["id"])
        fingerprint = f"workflow-stuck:{run_id}"
        if not _should_fire(fingerprint, _STALE_RUN_DEDUP_TTL_SECONDS):
            continue
        body = (
            f"workflow={s.get('workflow_id')} run_id={run_id} "
            f"age={s.get('age_s')}s started_at={s.get('started_at')}"
        )
        await alert_about_run(
            "warning",
            "Stuck workflow run",
            body,
            alert_id=fingerprint,
            kind="stuck_workflow_run",
        )
        fired += 1
    return fired


# ── 6. Workflow failure streaks ─────────────────────────────────────────


#: How close to the cap counts as "died at the cap". A run killed by a 120s
#: budget lands at 119.9-120.4s depending on where the check fell; exact
#: equality would miss every one of them.
_CAP_JITTER_MS = 600

#: Below this, a cluster is chance. buddy_review_pass showed 8 of 10.
_MIN_CAPPED_CALLS = 3


def find_tools_capped_at_timeout(
    calls: list[dict[str, Any]],
    cap_seconds: int,
    *,
    min_capped: int = _MIN_CAPPED_CALLS,
) -> list[dict[str, Any]]:
    """Tools whose calls pile up at exactly the timeout cap.

    When a tool's durations cluster at the cap and NONE exceed it, the cap is
    what is failing, not the tool. `_LONG_RUNNING_TOOLS` in runner.py is a
    hand-maintained set and has been wrong three times: benchmark_run_fleet and
    benchmark_run_for_agent (#330), then buddy_review_pass, deep_reason and look
    -- measured 2026-08-22, with buddy_review_pass dying at 120s on 8 of its
    last 10 calls and never once completing above it.

    Adding names fixes today; this reports the next drift on its own. A tool
    whose calls DO exceed the cap is not being capped by it, so it is silent.
    """
    cap_ms = cap_seconds * 1000
    by_tool: dict[str, list[int]] = {}
    for call in calls:
        tool = (call.get("tool") or "").strip()
        duration = call.get("duration_ms")
        if not tool or not isinstance(duration, int | float):
            continue
        by_tool.setdefault(tool, []).append(int(duration))

    findings: list[dict[str, Any]] = []
    for tool, durations in by_tool.items():
        capped = [d for d in durations if abs(d - cap_ms) <= _CAP_JITTER_MS]
        if len(capped) < min_capped:
            continue
        # Anything meaningfully past the cap means this cap is not the killer.
        if any(d > cap_ms + _CAP_JITTER_MS for d in durations):
            continue
        findings.append(
            {
                "tool": tool,
                "capped_calls": len(capped),
                "total_calls": len(durations),
                "cap_seconds": cap_seconds,
                "detail": (
                    f"{tool}: {len(capped)} of {len(durations)} calls died at the "
                    f"{cap_seconds}s cap and none exceeded it — the cap is too low, "
                    "not the tool too slow"
                ),
            }
        )
    return sorted(findings, key=lambda f: -f["capped_calls"])


def check_workflow_failure_streaks(
    threshold: int = 3,
    window_days: int | None = None,
) -> list[dict[str, Any]]:
    """Workflows whose last ``threshold`` terminal runs all failed/timed out.

    Only runs started within the recency window count: a workflow whose last
    failure is older than the window is dormant (retired or paused), not
    failing, and re-alerting forever on a frozen streak is noise. Window is
    configurable via ROBOTHOR_WORKFLOW_STREAK_WINDOW_DAYS (default 14).

    'cancelled' and 'skipped' rows are excluded from the window — a shutdown
    mid-run says nothing about the workflow's health either way.
    """
    from robothor.db.connection import get_connection

    if window_days is None:
        window_days = int(os.environ.get("ROBOTHOR_WORKFLOW_STREAK_WINDOW_DAYS", "14"))

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT workflow_id,
                   COUNT(*) AS streak,
                   (ARRAY_AGG(error_message ORDER BY rn))[1] AS last_error
            FROM (
                SELECT workflow_id, status, error_message,
                       ROW_NUMBER() OVER (
                           PARTITION BY workflow_id ORDER BY started_at DESC
                       ) AS rn
                FROM workflow_runs
                WHERE status IN ('completed', 'failed', 'timeout')
                  AND started_at >= NOW() - (%s || ' days')::interval
            ) recent
            WHERE rn <= %s
            GROUP BY workflow_id
            HAVING COUNT(*) >= %s
               AND BOOL_AND(status IN ('failed', 'timeout'))
            LIMIT 10
            """,
            (window_days, threshold, threshold),
        )
        return [dict(r) for r in cur.fetchall()]


async def workflow_failure_streak_detector() -> int:
    """Alert when the same workflow has failed several consecutive runs."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        streaks = check_workflow_failure_streaks()
    except Exception as e:
        logger.debug("workflow_failure_streak_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    for s in streaks:
        workflow_id = str(s.get("workflow_id") or "unknown")
        fingerprint = f"workflow-failing:{workflow_id}"
        if not _should_fire(fingerprint):
            continue
        last_error = str(s.get("last_error") or "")[:300]
        body = f"last {s.get('streak')} runs all failed/timed out.\nlast error: {last_error}"
        await alert_about_run("warning", f"Workflow failing repeatedly: {workflow_id}", body)
        fired += 1
    return fired


# ── 7. Sustained tool outage ────────────────────────────────────────────
#
# The complement of detector 2. `tool_degradation_detector` looks at one hour
# and needs ~5 failures in it, so it only ever sees an *acute* problem: a busy
# tool that started erroring. A tool called twice a day can be 100% dead
# forever without ever putting 5 failures in the same hour — which is exactly
# how a low-traffic external-search tool failed 32/32 (error_type=auth) across
# 14 days with nothing alerting. This detector trades resolution for reach: a
# long window, a volume floor so it cannot fire on noise, and a failure ratio
# so high that firing means "this dependency is gone", not "this is flaky".

_OUTAGE_WINDOW_HOURS = 168  # 7 days — long enough for a twice-a-day tool
_OUTAGE_MIN_CALLS = 8  # below this the sample says nothing
_OUTAGE_FAILURE_RATIO = 0.95  # ~total failure, not degradation
_OUTAGE_LOOKBACK_DAYS = 14  # horizon for "when did it last work?"
_OUTAGE_CRITICAL_DAYS = 3.0  # dead this long stops being a warning


def check_tool_outage(
    window_hours: int = _OUTAGE_WINDOW_HOURS,
    min_calls: int = _OUTAGE_MIN_CALLS,
    failure_ratio: float = _OUTAGE_FAILURE_RATIO,
    lookback_days: int = _OUTAGE_LOOKBACK_DAYS,
    critical_days: float = _OUTAGE_CRITICAL_DAYS,
) -> list[dict[str, Any]]:
    """Return tools that are ~totally failing over a multi-day window.

    One grouped scan of ``agent_tool_events`` over ``lookback_days`` (indexed on
    ``created_at``, and the group cardinality is the tool count). The window
    counters decide whether it is an outage; the lookback columns decide how
    old it is. Thresholds are applied in Python so they stay testable without a
    database — same split as :func:`check_tool_degradation`.

    Args:
        window_hours: Window whose calls decide outage vs. healthy.
        min_calls: Minimum calls in the window before any verdict is possible.
        failure_ratio: Failure share at or above which the tool counts as out.
        lookback_days: How far back to look for the last successful call.
        critical_days: Outage age at or beyond which severity is 'critical'.

    Returns:
        One dict per outage: tool_name, total, failures, failure_rate,
        error_type (dominant), outage_days, last_success_at, severity.
    """
    from robothor.db.connection import get_connection, read_every_tenant_in_transaction

    with get_connection() as conn:
        # Deliberately widened: benchmark runs write to the
        # benchmark-sandbox tenant, so RLS hides them from a
        # production-scoped read.  Without this the LEFT JOIN to
        # agent_runs returns NULL and both benchmark-exclusion
        # filters silently pass, leaking every sandbox event into
        # results as a false-positive experiment_status outage.
        # See robothor/engine/analytics.py::_benchmark_spend for the
        # same widening on the spend queries.
        read_every_tenant_in_transaction(conn)
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                e.tool_name,
                COUNT(*) FILTER (
                    WHERE e.created_at > NOW() - make_interval(hours => %(hours)s)
                ) AS total,
                COUNT(*) FILTER (
                    WHERE e.created_at > NOW() - make_interval(hours => %(hours)s)
                      AND NOT e.success
                ) AS failures,
                MODE() WITHIN GROUP (ORDER BY COALESCE(e.error_type, 'unknown'))
                    FILTER (
                        WHERE e.created_at > NOW() - make_interval(hours => %(hours)s)
                          AND NOT e.success
                    ) AS error_type,
                MAX(e.created_at) FILTER (WHERE e.success) AS last_success_at,
                EXTRACT(EPOCH FROM (NOW() - COALESCE(
                    MAX(e.created_at) FILTER (WHERE e.success),
                    MIN(e.created_at) FILTER (WHERE NOT e.success)
                ))) / 86400.0 AS outage_days
            FROM agent_tool_events e
            LEFT JOIN agent_runs r ON r.id = e.run_id
            WHERE e.created_at > NOW() - make_interval(days => %(lookback_days)s)
              AND e.tool_name IS NOT NULL
              AND (
                  e.error_type IS NULL
                  OR e.error_type NOT IN (%(sandbox_denied_type)s, %(guardrail_blocked_type)s)
              )
              -- Benchmark children are graded on fixtures that do not exist
              -- in production (resolve_identities "dead 13d": every call was
              -- a harness task looking up a fixture person). Their failures
              -- are the benchmark's business, not a tool outage to page on.
              AND COALESCE(r.trigger_detail, '') NOT LIKE 'benchmark:%%'
              AND COALESCE(r.tenant_id, '') <> %(sandbox_tenant)s
            GROUP BY e.tool_name
            HAVING COUNT(*) FILTER (
                WHERE e.created_at > NOW() - make_interval(hours => %(hours)s)
            ) > 0
            """,
            {
                "hours": window_hours,
                "lookback_days": lookback_days,
                "sandbox_denied_type": SANDBOX_DENIED_ERROR_TYPE,
                "guardrail_blocked_type": GUARDRAIL_BLOCKED_ERROR_TYPE,
                "sandbox_tenant": _sandbox_tenant(),
            },
        )
        rows = [dict(r) for r in cur.fetchall()]

    out: list[dict[str, Any]] = []
    for r in rows:
        total = int(r["total"] or 0)
        failures = int(r["failures"] or 0)
        if total <= 0 or total < min_calls:
            continue
        rate = failures / total
        if rate < failure_ratio:
            continue
        # Clamped at the lookback horizon: a tool dead longer than that reads
        # as exactly lookback_days old, which is already well past critical.
        outage_days = float(r["outage_days"] or 0.0)
        out.append(
            {
                "tool_name": r["tool_name"],
                "total": total,
                "failures": failures,
                "failure_rate": round(rate, 3),
                "error_type": r["error_type"] or "unknown",
                "last_success_at": r["last_success_at"],
                "outage_days": round(outage_days, 2),
                # Always warning (digest/dashboard only) — an unused or optional
                # tool failing over days must never page Telegram critical.
                "severity": "warning",
            }
        )
    out.sort(key=lambda t: (-t["outage_days"], t["tool_name"]))
    return out


async def tool_outage_detector() -> int:
    """Alert on tools that have been ~totally failing for days. Returns alerts fired."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        outages = check_tool_outage()
    except Exception as e:
        logger.debug("tool_outage_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    declared = declared_tool_outages()
    for t in outages:
        name = str(t["tool_name"])
        if name in declared:
            logger.info(
                "Suppressing tool-outage alert for %s — declared outage: %s",
                name,
                declared[name],
            )
            continue
        # Stable fingerprint and alert_id (never embedding the day count) with
        # 24h cooldown, always downgraded to warning (log/digest only).
        stable_id = f"tool_dead:{name}"
        if not _should_fire(stable_id, _SLOW_DEDUP_TTL_SECONDS):
            continue
        window_days = _OUTAGE_WINDOW_HOURS // 24
        last_ok = t.get("last_success_at") or "never in the lookback window"
        body = (
            f"{name}: {t['failures']}/{t['total']} calls failed "
            f"({t['failure_rate'] * 100:.0f}%) over the last {window_days}d.\n"
            f"dominant error_type: {t['error_type']}\n"
            f"out for {t['outage_days']:.1f} days (last success: {last_ok})"
        )
        title = f"Tool outage: {name}"
        if not await alert_about_run(
            "warning",
            title,
            body,
            alert_id=stable_id,
            kind="tool_dead",
        ):
            logger.warning("Alert delivery failed for %s", stable_id)
        fired += 1
    return fired


# ── 8. Primary model unreached ──────────────────────────────────────────
#
# `llm_client` logs "PRIMARY model failed, falling back" at warning level and
# the run then completes normally, so a fleet can spend days on its fallback
# chain with every run green. `agent_runs` records what actually served the
# run; nothing read it until now.

_MODEL_WINDOW_HOURS = 168  # 7 days
_MODEL_MIN_RUNS = 10  # below this a share means nothing
_MODEL_MIN_SHARE = 0.5  # most runs never reaching the primary is a fault


def _configured_primaries() -> dict[str, str]:
    """Return ``{agent_id: configured primary model}`` from the manifests.

    Manifests are the source of truth for model assignments. Agents that
    declare no primary are omitted, which makes them invisible to the
    detector — there is nothing to compare against.
    """
    from robothor.engine.config import EngineConfig, load_all_manifests

    primaries: dict[str, str] = {}
    try:
        manifest_dir = EngineConfig.from_env().manifest_dir
        for manifest in load_all_manifests(manifest_dir):
            agent_id = str(manifest.get("id") or "")
            primary = str((manifest.get("model") or {}).get("primary") or "")
            if agent_id and primary:
                primaries[agent_id] = primary
    except Exception as e:  # pragma: no cover - manifest dir missing/unreadable
        logger.debug("could not load configured primaries: %s", e)
    return primaries


_DEFAULTS_STEM = "_defaults"


def _primary_changed_at(manifest_dir: Path | None = None) -> dict[str, str]:
    """Return ``{agent_id: RFC3339 timestamp}`` of each manifest's last change.

    Uses filesystem ``mtime`` rather than git history: in this deployment the
    manifests under ``docs/agents/`` are git-ignored operational state, so
    their git history is stale or absent while their mtimes track real edits
    (e.g. the 2026-08 fleet-wide Ox Alpha switch rewrote every manifest).
    A manifest inherited from ``_defaults.yaml`` takes the later of the two
    mtimes -- the effective primary is a function of both files.

    Best effort by design. When no timestamps can be read the mapping is
    empty and :func:`check_primary_model_unreached` keeps whole-window
    semantics.
    """
    try:
        if manifest_dir is None:
            from robothor.engine.config import EngineConfig

            manifest_dir = EngineConfig.from_env().manifest_dir
        paths = sorted(Path(manifest_dir).glob("*.yaml"))
    except Exception as e:  # pragma: no cover - manifest dir missing/unreadable
        logger.debug("could not stat manifest directory: %s", e)
        return {}

    def _iso(p: Path) -> str | None:
        try:
            return datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat()
        except OSError as e:  # pragma: no cover - raced deletion
            logger.debug("could not stat %s: %s", p, e)
            return None

    defaults_ts = None
    for p in paths:
        if p.stem == _DEFAULTS_STEM:
            defaults_ts = _iso(p)
            break

    changed: dict[str, str] = {}
    for p in paths:
        ts = _iso(p)
        if ts is None:
            continue
        if defaults_ts is not None and defaults_ts > ts:
            ts = defaults_ts
        changed[p.stem] = ts
    return changed


def check_primary_model_unreached(
    tenant_id: str = DEFAULT_TENANT,
    window_hours: int = _MODEL_WINDOW_HOURS,
    min_runs: int = _MODEL_MIN_RUNS,
    min_share: float = _MODEL_MIN_SHARE,
    primaries: dict[str, str] | None = None,
    primaries_changed_at: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return agents whose runs mostly never reached their configured primary.

    A run "reached" its primary when the primary appears in
    ``models_attempted`` — that column lists the models that actually served an
    LLM call, so a run that started on a fallback and recovered still counts as
    reached. Ids are compared through
    :func:`robothor.engine.model_registry.canonical_model_id`: manifests
    configure ``openrouter/xiaomi/mimo-v2.5`` while the provider reports back
    ``xiaomi/mimo-v2.5``, and comparing raw strings would flag every healthy
    run in the fleet.

    Args:
        tenant_id: Tenant whose runs to examine.
        window_hours: How far back to count runs.
        min_runs: Minimum runs in the window before any verdict is possible.
        min_share: Share of runs missing the primary at which to report.
        primaries: ``{agent_id: primary model}``; loaded from the manifests
            when omitted.
        primaries_changed_at: ``{agent_id: RFC3339 timestamp}`` of each
            agent's latest primary change; runs older than their agent's
            timestamp are excluded so a recent switch is not judged by
            pre-switch traffic. Loaded from manifest mtimes
            (:func:`_primary_changed_at`) when omitted; an empty mapping
            disables the exclusion entirely.

    Returns:
        One dict per affected agent: agent_id, primary, total_runs,
        unreached_runs, unreached_share, served ({model: run count}).
    """
    from robothor.db.connection import get_connection
    from robothor.engine.model_registry import canonical_model_id

    if primaries is None:
        primaries = _configured_primaries()
    if not primaries:
        return []
    if primaries_changed_at is None:
        primaries_changed_at = _primary_changed_at()
    # An empty mapping means "no switch times known" -- keep whole-window
    # semantics rather than excluding everything.
    cutoffs_json = json.dumps(primaries_changed_at) if primaries_changed_at else None

    with get_connection() as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT agent_id,
                   model_used,
                   COALESCE(models_attempted, ARRAY[]::TEXT[]) AS models_attempted,
                   COUNT(*) AS runs
            FROM agent_runs
            WHERE tenant_id = %(tenant_id)s
              AND started_at > NOW() - make_interval(hours => %(hours)s)
              AND status IN ('completed', 'failed', 'timeout')
              AND model_used IS NOT NULL
              AND (
                    %(cutoffs)s::jsonb IS NULL
                    OR started_at > COALESCE(
                        (%(cutoffs)s::jsonb ->> agent_id)::timestamptz,
                        '-infinity'::timestamptz
                    )
              )
            GROUP BY agent_id, model_used, models_attempted
            """,
            {"tenant_id": tenant_id, "hours": window_hours, "cutoffs": cutoffs_json},
        )
        rows = [dict(r) for r in cur.fetchall()]

    totals: dict[str, int] = {}
    unreached: dict[str, int] = {}
    served: dict[str, dict[str, int]] = {}
    for r in rows:
        agent_id = str(r["agent_id"])
        primary = primaries.get(agent_id)
        if not primary:
            continue
        runs = int(r["runs"] or 0)
        model_used = str(r["model_used"] or "")
        attempted = [str(m) for m in (r["models_attempted"] or [])] or [model_used]
        canonical_attempted = {canonical_model_id(m) for m in attempted}
        totals[agent_id] = totals.get(agent_id, 0) + runs
        served.setdefault(agent_id, {})
        served[agent_id][model_used] = served[agent_id].get(model_used, 0) + runs
        if canonical_model_id(primary) not in canonical_attempted:
            unreached[agent_id] = unreached.get(agent_id, 0) + runs

    out: list[dict[str, Any]] = []
    for agent_id, total in totals.items():
        missed = unreached.get(agent_id, 0)
        if total < min_runs or missed / total < min_share:
            continue
        out.append(
            {
                "agent_id": agent_id,
                "primary": primaries[agent_id],
                "total_runs": total,
                "unreached_runs": missed,
                "unreached_share": round(missed / total, 3),
                "served": dict(
                    sorted(served[agent_id].items(), key=lambda kv: -kv[1]),
                ),
            }
        )
    out.sort(key=lambda a: (-a["unreached_share"], a["agent_id"]))
    return out


async def primary_model_unreached_detector(tenant_id: str = DEFAULT_TENANT) -> int:
    """Alert when agents are mostly running on a fallback model."""
    if not detectors_enabled():
        return 0
    fired = 0
    try:
        affected = check_primary_model_unreached(tenant_id=tenant_id)
    except Exception as e:
        logger.debug("primary_model_unreached_detector query failed: %s", e)
        return 0
    from robothor.engine.alerts import alert_about_run

    window_days = _MODEL_WINDOW_HOURS // 24
    for a in affected:
        agent_id = str(a["agent_id"])
        primary = str(a["primary"])
        if not _should_fire(f"model_unreached:{agent_id}:{primary}", _SLOW_DEDUP_TTL_SECONDS):
            continue
        served = ", ".join(f"{model}={count}" for model, count in a["served"].items())
        body = (
            f"{agent_id}: {a['unreached_runs']}/{a['total_runs']} runs "
            f"({a['unreached_share'] * 100:.0f}%) never reached primary {primary} "
            f"in the last {window_days}d.\n"
            f"served by: {served}"
        )
        if not await alert_about_run("warning", f"Primary model unreached: {agent_id}", body):
            logger.warning("Alert delivery failed for model_unreached:%s", agent_id)
        fired += 1
    return fired
