"""
Main daemon entry point — starts all engine subsystems.

Runs as: python -m robothor.engine.daemon

Subsystems:
- Telegram bot (long-polling)
- Cron scheduler (APScheduler)
- Event hooks (Redis Stream consumers)
- Health endpoint (FastAPI on port 18800)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
import socket
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from robothor.engine.config import EngineConfig
from robothor.engine.health import serve_health, validate_engine_auth_configuration
from robothor.engine.hooks import EventHooks
from robothor.engine.lanes import install_lane_executor
from robothor.engine.room_outbound import start_room_outbound
from robothor.engine.runner import AgentRunner
from robothor.engine.sanitize import sanitize_log as _sanitize
from robothor.engine.scheduler import CronScheduler
from robothor.engine.shutdown_budget import (
    ANNOUNCE_TIMEOUT_SECONDS,
    DRAIN_TIMEOUT_SECONDS,
    EVENT_WRITER_FLUSH_TIMEOUT_SECONDS,
    POLLING_STOP_TIMEOUT_SECONDS,
)
from robothor.engine.startup import (
    StartupClock,
    freeze_startup_gc,
    warm_db_pool,
    warm_system_prompts,
)
from robothor.engine.telegram import TelegramBot
from robothor.engine.workflow import WorkflowEngine
from robothor.engine.workflow_registry import set_workflow_engine
from robothor.logging_setup import configure_structured_logging, select_log_renderer
from robothor.plugins import reload_plugins

if TYPE_CHECKING:
    from collections.abc import Callable

    from robothor.engine.resume import ResumeCandidate
    from robothor.engine.schedule_reconcile import ReconcileResult

logger = logging.getLogger(__name__)


def _sd_notify(state: str) -> None:
    """Send a notification to systemd via $NOTIFY_SOCKET (sd_notify protocol).

    No-ops silently if NOTIFY_SOCKET is not set or the socket is unreachable.
    Uses stdlib only — no external dependencies.
    """
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    try:
        # Abstract socket (starts with @) or filesystem path
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.sendto(state.encode(), addr)
        finally:
            sock.close()
    except Exception as e:  # noqa: BLE001 - never crash the daemon for sd_notify
        # Best-effort, but not invisible: losing sd_notify means systemd stops
        # seeing the watchdog ping and will eventually restart the engine, so
        # the reason belongs in the log that gets read afterwards.
        logger.debug("sd_notify failed (%s): %s", state, e)


# Set on daemon startup so the reaper can distinguish runs killed by a daemon
# restart from runs where the runner process itself crashed. ISO8601 string.
_DAEMON_START_TS: str | None = None

#: Head-room between a run's own wall-clock ceiling and the moment the reaper
#: is willing to call it dead. Sized to cover FINALIZATION_TOTAL_BUDGET (a run
#: may still be writing its summary after the loop ends) plus row-write latency.
REAP_GRACE_SECONDS = 300


#: Cheap floor for the candidate scan. The real decision is per-agent below;
#: this only keeps the query from returning every young row.
REAP_MIN_SCAN_SECONDS = 300

#: A live `running` row that has recorded NO step by this age is reaped
#: regardless of its agent's ceiling. The first step lands within seconds of
#: a start when the runner is alive; a row with none after fifteen minutes is
#: a runner that died in setup. Live, 2026-09-14: one such row sat 104
#: minutes under main's two-hour ceiling, outlived a deploy's drain, and the
#: deploy restarted nothing after the app bundle had already been rebuilt.
NO_STEP_REAP_SECONDS = 15 * 60


def _is_orphan(started_at: Any, daemon_start_ts: str | None) -> bool:
    """Did this run start before the current daemon booted?

    If so nothing is executing it, whatever its age, and it can be reaped at
    once — strictly faster than the flat 30 minutes this replaced. 60s of slack
    so a run started during boot is not mistaken for one that outlived the
    previous daemon. Unknown timestamps are NOT orphans: the age-based gate is
    the safe default, because guessing here destroys live work.
    """
    if not daemon_start_ts or started_at is None:
        return False
    try:
        boot = datetime.fromisoformat(daemon_start_ts)
        if boot.tzinfo is None:
            boot = boot.replace(tzinfo=UTC)
        return bool(started_at < boot - timedelta(seconds=60))
    except Exception:  # noqa: BLE001 - a malformed stamp must not reap anything
        return False


def _started_before_boot(started_at_iso: str, daemon_start_ts: str | None) -> bool:
    """Did this run start before the daemon booted? Compared as INSTANTS.

    This was `started_at_iso < daemon_start_ts` — a lexicographic compare of
    two ISO-8601 strings carrying DIFFERENT UTC offsets. `daemon_start_ts` is
    always UTC (`datetime.now(UTC).isoformat()`); `started_at_iso` comes off
    the psycopg2 row in the session's local offset. On 2026-09-03 that filed
    run 0a78ed9f as `daemon_restart` because "…T03:00…" sorts below
    "…T06:51…" — while 03:00:16−04:00 is 07:00:16Z, nine minutes AFTER the
    06:51:20Z boot. The run was blamed on a restart it postdated, and the
    truthful category (`post_tool_crash`, from its last step) never got a say.

    `_is_orphan` above has always parsed first; this is the one place that
    skipped it, so delegate rather than write the comparison twice — its 60s
    of slack is the same property wanted here, for the same reason.
    """
    if not daemon_start_ts or not started_at_iso:
        return False
    try:
        started_at = datetime.fromisoformat(started_at_iso)
    except (TypeError, ValueError):
        # An unparseable stamp is not evidence of a restart. Fall through to
        # the step history, which is first-hand.
        return False
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    return _is_orphan(started_at, daemon_start_ts)


def stale_run_cutoff_seconds(agent_id: str | None = None) -> int:
    """How old a LIVE `running` row must be before the reaper touches it.

    Previously a hardcoded 30 minutes. On the local tier `main`'s SUCCESSFUL
    runs average 33.5 minutes and reach 47.3, so the reaper was tombstoning
    healthy work and `classify_reap_reason` was filing it as a crash — while
    the watchdog that owns the run's clock believed it had up to 7200s.

    PER AGENT, because a fleet-wide number cannot be right for a fleet whose
    ceilings span two orders of magnitude: `benchmark-runner` declares
    timeout_seconds: 28800 while `curator` declares 600. A single global cutoff
    either reaps the benchmark mid-run or lets a wedged curator sit for hours.

    With no agent (or an unloadable one) it falls back to the most generous
    ceiling any run could hold. Erring long is deliberate: a late reap costs a
    stale row, an early one destroys live work and lies about why.
    """
    from robothor.engine.run_budget import effective_wallclock_ceiling
    from robothor.engine.watchdog_budgets import chain_for, max_wallclock_ceiling

    if agent_id:
        try:
            from robothor.engine.config import load_agent_config

            cfg = load_agent_config(agent_id, EngineConfig.from_env().manifest_dir)
            if cfg is not None:
                return (
                    effective_wallclock_ceiling(cfg.timeout_seconds, models=chain_for(cfg))
                    + REAP_GRACE_SECONDS
                )
        except Exception as e:  # noqa: BLE001 - an unreadable manifest must not stop the reap
            logger.debug("Reap cutoff fell back to the fleet ceiling for %s: %s", agent_id, e)
    return max_wallclock_ceiling() + REAP_GRACE_SECONDS


#: Live resume tasks, held so the event loop cannot collect one mid-run.
_RESUME_TASKS: set[asyncio.Task[Any]] = set()

#: Mirrors resume.MAX_RESUME_ATTEMPTS for the log line.
MAX_RESUME_ATTEMPTS_DISPLAY = 3


def _charge_resume_attempt(run_id: str, tenant_id: str) -> bool:
    """Charge one resume attempt. False means do not resume this run.

    Separated from the loop so the loop's real work — executing the run — can
    be tested without a database.
    """
    from robothor.db.connection import get_connection

    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE agent_runs SET resume_attempts = COALESCE(resume_attempts, 0) + 1 "
                "WHERE id = %s AND tenant_id = %s "
                "AND NOT EXISTS (SELECT 1 FROM agent_runs resumed "
                "WHERE resumed.tenant_id=agent_runs.tenant_id "
                "AND resumed.runtime_context->>'resume_from_run_id'=agent_runs.id::text) ",
                (run_id, tenant_id),
            )
            charged = cur.rowcount == 1
            conn.commit()
        return bool(charged)
    except Exception as e:  # noqa: BLE001 - one uncharged run must not stop the rest
        logger.warning("Could not charge resume attempt for %s: %s", run_id, e)
        return False


async def _execute_resume(runner: Any, candidate: Any, claim: Any = None) -> None:
    """Actually continue the run. The step this function exists to perform.

    Same call shape as the operator-facing resume endpoint (health.py), so
    there is one way to resume a run rather than two that can drift.
    """
    from robothor.engine.models import TriggerType
    from robothor.engine.resume_claim import current

    claim_token = current.set(claim)

    try:
        # TriggerType.EVENT, not MANUAL. MANUAL is INTERACTIVE: runner.py:583
        # gates it on a verified identity and, finding none, REJECTS the run —
        # silently, returning normally without creating a row or raising. The
        # operator-facing endpoint in health.py can use MANUAL because it has
        # an authenticated caller to pass; the daemon at startup does not.
        # Resume is a system action, so it takes a system trigger and inherits
        # the service identity like every other daemon-initiated run.
        await runner.execute(
            agent_id=candidate.agent_id,
            message="Resume from checkpoint — continue where you left off.",
            trigger_type=TriggerType.EVENT,
            trigger_detail=f"resume:{candidate.run_id}",
            resume_from_run_id=candidate.run_id,
            tenant_id=candidate.tenant_id,
        )
    except Exception:  # noqa: BLE001 - one failed resume must not stop the others
        logger.exception("Resume of run %s failed", candidate.run_id)
    finally:
        current.reset(claim_token)
        if claim is not None:
            claim.close()


def _resume_scan(tenant_id: str) -> list[ResumeCandidate]:
    """Interrupted runs belonging to this daemon tenant. [] when the scan fails.

    A named seam, not just tidiness: this is the ONE step in resume that needs
    a database, and while it was inline the only way for a test to reach the
    rest of the function was to patch an attribute that did not exist. A
    `monkeypatch.setattr(..., raising=False)` on a missing name patches
    nothing, so the resume test ran this query against whatever database the
    test host happened to have configured.
    """
    from robothor.engine.resume import RESUMABLE_STATUSES, ResumeCandidate

    try:
        from robothor.db.connection import get_connection
        from robothor.engine.checkpoint import CheckpointManager

        with get_connection() as conn:
            cur = conn.cursor()
            # Both interrupted states, not just `running`. A hard kill leaves
            # a row `running`; a GRACEFUL restart writes `cancelled` on the way
            # down -- and that is the restart that actually happens. On
            # 2026-08-27 a normal `systemctl restart` tombstoned five in-flight
            # runs two seconds before the new daemon scanned, three of them
            # holding checkpoints, and resume recovered none of them.
            # error_message comes along because not every `cancelled` run is a
            # restart casualty: a workflow-budget kill is a DECISION, and
            # `resumable` needs the reason to tell them apart.
            cur.execute(
                # GoalController owns recovery for the entire delegated family,
                # including legacy children without their own runtime metadata.
                # UNION over IDs terminates even if parent links contain a cycle.
                "WITH RECURSIVE goal_family AS ("
                "SELECT id FROM agent_runs WHERE tenant_id=%s AND ("
                "runtime_context->>'goal_id' IS NOT NULL "
                "OR COALESCE(trigger_detail, '') LIKE 'goal:%%' "
                "OR EXISTS (SELECT 1 FROM pursuit_goal_attempts a "
                "WHERE a.tenant_id=agent_runs.tenant_id AND a.run_id=agent_runs.id)) "
                "UNION SELECT child.id FROM agent_runs child "
                "JOIN goal_family parent ON child.parent_run_id=parent.id "
                "WHERE child.tenant_id=%s), "
                # A workflow resumes its own agent steps, which spawn anew:
                # their spawned runs are never agent-resumed, whichever
                # resume runs first at start.
                "workflow_family AS ("
                "SELECT id FROM agent_runs WHERE tenant_id=%s AND trigger_type='workflow' "
                "UNION SELECT child.id FROM agent_runs child "
                "JOIN workflow_family parent ON child.parent_run_id=parent.id "
                "WHERE child.tenant_id=%s) "
                "SELECT id, agent_id, COALESCE(resume_attempts, 0), "
                "COALESCE(error_message, ''), tenant_id, COALESCE(trigger_type, '') "
                "FROM agent_runs "
                "WHERE tenant_id = %s AND status = ANY(%s) "
                "AND NOT EXISTS (SELECT 1 FROM goal_family g WHERE g.id=agent_runs.id) "
                "AND NOT EXISTS (SELECT 1 FROM workflow_family w WHERE w.id=agent_runs.id) "
                "AND NOT EXISTS (SELECT 1 FROM agent_runs resumed "
                "WHERE resumed.tenant_id=agent_runs.tenant_id "
                "AND resumed.runtime_context->>'resume_from_run_id'=agent_runs.id::text) "
                "ORDER BY id",
                (
                    tenant_id,
                    tenant_id,
                    tenant_id,
                    tenant_id,
                    tenant_id,
                    sorted(RESUMABLE_STATUSES),
                ),
            )
            rows = cur.fetchall()
        from robothor.engine.runtime.controls import stopped

        # Durable operator controls override restart eligibility before any
        # attempt is charged or a resume task is announced/scheduled.
        rows = [r for r in rows if not stopped(str(r[4]), str(r[0]))]
    except Exception as e:  # noqa: BLE001 - a failed scan resumes nothing; the reaper still runs
        logger.warning("Resume scan failed: %s", _sanitize(e))
        return []

    return [
        ResumeCandidate(
            run_id=str(r[0]),
            agent_id=str(r[1] or ""),
            resume_attempts=int(r[2] or 0),
            has_checkpoint=bool(CheckpointManager.load_latest(str(r[0]), tenant_id=str(r[4]))),
            error_message=str(r[3] or "") if len(r) > 3 else "",
            tenant_id=str(r[4]),
            trigger_type=str(r[5] or "") if len(r) > 5 else "",
        )
        for r in rows
    ]


def _close_resume_claim(claim: Any, task: asyncio.Task[Any]) -> None:
    claim.close()


async def resume_interrupted_runs(runner: Any = None) -> int:
    """Resume runs a restart interrupted, before the reaper reaches them.

    Off unless ROBOTHOR_RESUME_IN_FLIGHT is set: this changes what a restart
    does to live work. Returns how many were started.

    Ordering matters — this must run BEFORE `_cleanup_stale_runs`, which
    marks every still-`running` row as timed out. Reaping first would destroy
    exactly the runs this exists to save.
    """
    from robothor.engine.resume import resume_batch, resume_enabled

    if not resume_enabled():
        return 0

    if runner is None:
        # Without a runner there is nothing to resume WITH. Returning 0 rather
        # than counting is the whole point: this function used to charge the
        # attempt, log "Resuming run ...", and return a count, having executed
        # nothing — so the daemon reported "resumed 3 interrupted agent runs"
        # while all three stayed `cancelled` forever.
        logger.warning("Resume skipped: no runner available to execute with")
        return 0

    tenant = getattr(getattr(runner, "config", None), "tenant_id", None)
    if not isinstance(tenant, str) or not tenant:
        logger.warning("Resume skipped: runner tenant is unavailable")
        return 0
    batch = resume_batch([c for c in _resume_scan(tenant) if c.tenant_id == tenant])

    started = 0
    from robothor.engine.resume_claim import acquire

    for candidate in batch:
        claim = acquire(candidate.tenant_id, candidate.run_id)
        if claim is None:
            continue
        # Charge the attempt BEFORE resuming: a run that dies during resume
        # must still have paid, or a crash loop resumes forever.
        if not _charge_resume_attempt(candidate.run_id, candidate.tenant_id):
            claim.close()
            continue
        logger.info(
            "Resuming run %s (agent %s, attempt %d/%d)",
            candidate.run_id,
            _sanitize(candidate.agent_id),
            candidate.resume_attempts + 1,
            MAX_RESUME_ATTEMPTS_DISPLAY,
        )
        # Launched, not awaited: these are full agent runs and the daemon is
        # still coming up. Held in a module set because a bare create_task can
        # be garbage-collected mid-flight (this repo has been bitten before).
        work = _execute_resume(runner, candidate, claim)
        try:
            task = asyncio.create_task(work)
        except BaseException:  # noqa: BLE001 - release the claim, then re-raise
            work.close()
            claim.close()
            raise
        _RESUME_TASKS.add(task)
        task.add_done_callback(partial(_close_resume_claim, claim))
        task.add_done_callback(_RESUME_TASKS.discard)
        started += 1
    return started


def _set_daemon_start_ts() -> None:
    """Record the daemon's start time in-process and in env for reaper use."""
    global _DAEMON_START_TS
    from datetime import datetime

    now = datetime.now(UTC)
    ts = now.isoformat()
    _DAEMON_START_TS = ts
    os.environ["ROBOTHOR_DAEMON_START_TS"] = ts
    # Settings are cached before this runs, so workspace recovery is told directly.
    from robothor.rooms.recovery import record_boot

    record_boot(now)


def classify_reap_reason(
    run_id: str,
    started_at_iso: str,
    daemon_start_ts: str | None,
) -> tuple[str, str]:
    """Classify why a run was reaped. Returns (category, error_message).

    Categories:
        no_steps         — no agent_run_steps rows (likely crash during setup)
        post_llm_crash   — LLM was called; runner died after
        post_tool_crash  — last step was a tool_call / tool_result
        post_error_crash — last step was an 'error' step
        daemon_restart   — run started before current daemon boot
    """
    # daemon_restart wins if we know the daemon booted after this run started
    if _started_before_boot(started_at_iso, daemon_start_ts):
        return (
            "daemon_restart",
            f"Reaped by watchdog: likely cancelled by daemon restart at {daemon_start_ts}",
        )

    try:
        from robothor.engine.tracking import list_steps

        steps = list_steps(run_id)
    except Exception as e:  # noqa: BLE001 - no steps reads as no evidence, not as a crash
        logger.debug("classify_reap_reason: list_steps failed for %s: %s", run_id, e)
        steps = []

    if not steps:
        return (
            "no_steps",
            "Reaped by watchdog: no steps recorded (likely runner crash during setup)",
        )

    last = steps[-1]
    last_type = str(last.get("step_type") or "").lower()
    last_tool = last.get("tool_name")
    last_err = (last.get("error_message") or "").strip()

    if last_type == "error":
        msg = (
            f"Reaped by watchdog: runner crashed after error step (last_error={last_err[:160]})"
            if last_err
            else "Reaped by watchdog: runner crashed after error step"
        )
        return ("post_error_crash", msg)

    if last_type in ("tool_call", "tool_result"):
        return (
            "post_tool_crash",
            f"Reaped by watchdog: runner crashed after tool {last_tool or 'unknown'} "
            f"(last step_type={last_type})",
        )

    if last_type in ("llm_call", "llm_response"):
        return (
            "post_llm_crash",
            f"Reaped by watchdog: runner crashed after {last_type} (total steps={len(steps)})",
        )

    # Generic fallback — keep the category specific to what we saw
    return (
        "post_llm_crash"
        if any(s.get("step_type") in ("llm_call", "llm_response") for s in steps)
        else "no_steps",
        f"Reaped by watchdog: runner crashed after {last_type or 'unknown'} "
        f"(total steps={len(steps)})",
    )


def _cleanup_stale_workflow_runs(tenant_id: str | None = None) -> int:
    """Mark workflow_runs stuck 'running' for >2h, or queued 'pending' for >2h
    by an engine that has since died, as 'timeout'.

    Engine shutdown mid-run used to leave workflow_runs rows 'running'
    forever: retention excludes 'running' rows, so orphans were immortal
    (29 found in the 2026-08 diagnosis, oldest 171 days). The max workflow
    timeout is 900s, so anything 'running' for 2 hours is dead. Returns the
    number of rows reaped.
    """
    from robothor.constants import DEFAULT_TENANT

    tenant_id = tenant_id or DEFAULT_TENANT
    try:
        from robothor.db.connection import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            # A run queued for its lane slot is 'pending' with no start time;
            # an engine that died while it waited leaves that row behind too.
            # A running hook or cron run that records an owner (`_resume`,
            # not marked `resumable: false`) is not stuck: the workflow engine
            # resumes it once its owner is gone, or fails it. Any other run
            # left running is reaped here, as before.
            cur.execute(
                "UPDATE workflow_runs SET status='timeout', "
                "completed_at=NOW(), "
                "duration_ms=EXTRACT(EPOCH FROM (NOW()-started_at))*1000, "
                "error_message=CASE WHEN started_at IS NULL "
                "THEN 'Reaped: engine restarted while queued' "
                "ELSE 'Reaped: engine restarted mid-run' END "
                "WHERE tenant_id=%s AND ("
                "(status='running' AND started_at < NOW() - INTERVAL '2 hours' "
                "AND NOT COALESCE(context ? '_resume' "
                "AND context->'_resume'->>'resumable' IS DISTINCT FROM 'false', false)) "
                "OR (status='pending' AND started_at IS NULL "
                "AND created_at < NOW() - INTERVAL '2 hours'))",
                (tenant_id,),
            )
            reaped = cur.rowcount or 0
            conn.commit()
            if reaped:
                logger.warning("Cleaned up %d stale workflow runs", reaped)
            return reaped
    except Exception as e:  # noqa: BLE001 - housekeeping; the next pass retries
        logger.warning("Stale workflow run cleanup failed: %s", e)
        return 0


def _has_any_step(run_id: str) -> bool:
    """Whether the run has recorded a single step. Unknown (a failed read)
    counts as True: the reaper must never kill on a question it could not ask."""
    try:
        from robothor.engine.tracking import list_steps

        return bool(list_steps(run_id))
    except Exception as e:  # noqa: BLE001 - a read failure is not evidence of death
        logger.debug("_has_any_step: list_steps failed for %s: %s", run_id, e)
        return True


def _cleanup_stale_runs(tenant_id: str | None = None) -> int:
    """Mark stale 'running' agent_runs as 'timeout' with per-run classification.

    Called on startup and periodically by the watchdog. Instead of applying a
    single hardcoded error_message to every reaped row, this now inspects the
    run's step history to produce a truthful diagnosis (see classify_reap_reason).
    Also reaps workflow_runs stuck 'running' >2h (engine restarts mid-run).

    Returns the number of runs cleaned up (agent + workflow).
    """
    from robothor.constants import DEFAULT_TENANT

    tenant_id = tenant_id or DEFAULT_TENANT
    wf_reaped = _cleanup_stale_workflow_runs(tenant_id)
    try:
        from robothor.db.connection import get_connection

        daemon_start_ts = _DAEMON_START_TS or os.environ.get("ROBOTHOR_DAEMON_START_TS")

        with get_connection() as conn:
            cur = conn.cursor()
            # Two tiers, because one number cannot serve both cases.
            #
            # ORPHAN: a run that predates this daemon's boot has no process
            # behind it, by definition. Reaped at once — strictly faster than
            # the old flat 30 minutes. (60s of slack so a run started during
            # boot is not mistaken for one that outlived the previous daemon.)
            #
            # LIVE: a run this daemon is still executing is reaped only past
            # the ceiling its own watchdog would enforce, plus grace. Anything
            # shorter means the reaper overrules the watchdog and calls healthy
            # work a crash — which is exactly what the flat 30 minutes did to
            # main's 33.5-minute average local-tier run.
            cur.execute(
                "SELECT id, agent_id, started_at "
                "FROM agent_runs "
                "WHERE tenant_id=%(tenant)s AND status='running' AND ("
                "  (%(boot)s IS NOT NULL"
                "   AND started_at < %(boot)s::timestamptz - INTERVAL '60 seconds')"
                "  OR started_at < NOW() - make_interval(secs => %(cutoff)s)"
                ")",
                {"tenant": tenant_id, "boot": daemon_start_ts, "cutoff": REAP_MIN_SCAN_SECONDS},
            )
            stale = cur.fetchall()
            if not stale:
                return wf_reaped

            reaped_agents = []
            for run_id, agent_id, started_at in stale:
                # The scan floor is deliberately cheap; this is the real gate.
                # An orphan (predating this boot) is reaped whatever its age —
                # nothing is executing it. A live run is reaped only past ITS
                # OWN agent's ceiling, so the reaper can never overrule the
                # watchdog and call healthy work a crash.
                if not _is_orphan(started_at, daemon_start_ts):
                    age = (datetime.now(UTC) - started_at).total_seconds() if started_at else 0.0
                    if age < stale_run_cutoff_seconds(str(agent_id or "")) and not (
                        age >= NO_STEP_REAP_SECONDS and not _has_any_step(str(run_id))
                    ):
                        continue
                started_iso = started_at.isoformat() if started_at is not None else ""
                category, message = classify_reap_reason(str(run_id), started_iso, daemon_start_ts)
                cur.execute(
                    "UPDATE agent_runs SET status='timeout', "
                    "completed_at=NOW(), "
                    "duration_ms=EXTRACT(EPOCH FROM (NOW()-started_at))*1000, "
                    "error_message=%s, "
                    "reap_category=%s "
                    "WHERE id=%s AND tenant_id=%s AND status='running'",
                    (message, category, run_id, tenant_id),
                )
                if cur.rowcount != 1:
                    continue
                reaped_agents.append(agent_id)
                logger.warning(
                    "Cleaned up stale run %s (agent=%s, category=%s)",
                    run_id,
                    agent_id,
                    category,
                )

            conn.commit()

            # Release dedup locks for cleaned-up agents
            from robothor.engine.dedup import release_sync

            for agent_id in reaped_agents:
                release_sync(agent_id)

            return len(reaped_agents) + wf_reaped
    except Exception as e:  # noqa: BLE001 - housekeeping; the next pass retries
        logger.warning("Stale run cleanup failed: %s", e)
        return wf_reaped
    finally:
        from robothor.engine.runtime.effect_recovery import sweep_terminal

        sweep_terminal(tenant_id)


def _background_workers(tenant_id: str) -> list[asyncio.Task[Any]]:
    """Calendar write recovery, the workspace ingest, and the n8n monitor.

    The ingest starts no task unless workspace_provider=microsoft365, or the
    provider is google with Gmail push switched on: otherwise a Google
    instance's own sync scripts publish email.new / calendar.*. The n8n
    monitor starts no task unless ROBOTHOR_N8N_ENABLED is on.
    """
    from robothor.engine.calendar_recovery_worker import run as recover_calendar

    tasks: list[asyncio.Task[Any]] = [
        asyncio.create_task(recover_calendar(tenant_id), name="calendar-recovery")
    ]
    try:
        from robothor.workspace.ingest import worker as ingest_worker

        tasks.extend(ingest_worker.start_tasks(tenant_id))
    except Exception as e:  # noqa: BLE001 - ingest must never keep the engine down
        logger.warning("Workspace ingest not started: %s", type(e).__name__)
    try:
        from robothor.integrations.n8n import poller as n8n_poller

        tasks.extend(n8n_poller.start_tasks(tenant_id))
    except Exception as e:  # noqa: BLE001 - the n8n monitor must never keep the engine down
        logger.warning("n8n monitor not started: %s", type(e).__name__)
    return tasks


async def _start_federation(config: EngineConfig, runner: Any = None) -> Any:
    """Start federation NATS transport if connections exist.

    Returns the NATSManager (connected) or None. Backward-compatible no-op
    when no federation is configured. When ``runner`` is provided, also registers
    an inbound responder per active connection so peer federation_query/trigger
    calls are actually answered (not just sendable).
    """
    try:
        from robothor.federation.config import FederationConfig
        from robothor.federation.connections import load_connections
        from robothor.federation.models import ConnectionState
        from robothor.federation.nats import NATSManager

        # Resolve federation config: engine env vars → federation.yaml fallback
        fed_config = FederationConfig.from_env()
        instance_id = config.instance_id or fed_config.instance_id
        nats_url = config.nats_url or (fed_config.nats_url if fed_config.nats_enabled else "")

        if not instance_id:
            return None

        connections = load_connections()
        if not connections:
            logger.debug("Federation: no connections, skipping NATS")
            return None

        if not nats_url:
            # Configured-but-dead. This is NOT the quiet case above: rows exist,
            # so an operator believes this instance is federated. It has been in
            # exactly this state since 2026-03-09 with nothing louder than an
            # info line, which is why five months of total silence read as normal.
            await _alert_federation_dead(
                f"{len(connections)} federation connection(s) configured but no NATS "
                f"URL is set, so none can attach. This instance is NOT federated. "
                f"Set nats_url in federation.yaml or ROBOTHOR_NATS_URL."
            )
            return None

        # The transport owns every endpoint this instance holds. An instance
        # in the middle of an organisation is a child upward and a parent
        # downward, which one NATSManager cannot represent — so the manager is
        # now something the transport routes TO, not the thing held directly.
        from robothor.federation.transport import FederationTransport, set_transport

        # The engine's own credential for its own broker. Empty means an
        # unauthenticated server, which is only safe on loopback — and is what
        # this box ran until the leafnode listener was removed.
        hub_auth: dict[str, Any] = {}
        if fed_config.nats_user:
            hub_auth = {"user": fed_config.nats_user, "password": fed_config.nats_password}

        transport = FederationTransport(hub_url=nats_url, hub_options=hub_auth)

        nats_mgr = NATSManager(nats_url, **hub_auth)
        connected = await nats_mgr.connect()
        if connected:
            # Register the singleton HERE, not at the call site.
            # daemon.py:771 assigned the connected manager to a local variable
            # and nothing ever called set_nats_manager(), so
            # tools/handlers/federation.py's get_nats_manager() returned None
            # forever: a peer could query US (the responder below gets the
            # manager directly) but we could never query THEM. Outbound
            # federation was dead for five months and no test noticed, because
            # test_nats_request.py mocks the manager and calls the one function
            # production never reached. Registering inside the function that
            # creates it removes the possibility of forgetting.
            from robothor.federation.nats import set_nats_manager

            set_nats_manager(nats_mgr)
            set_transport(transport)
            logger.info(
                "Federation: NATS connected, %d connections loaded",
                len(connections),
            )

            # Attach every ACTIVE connection. Inbound peers are served on our
            # hub; outbound parents get their own dialled endpoint. A PENDING
            # row attaches nothing — activation is the handshake completing.
            from robothor.engine.federation_responder import make_command_handler
            from robothor.federation.connections import save_connection

            attached = 0
            pairing = 0
            for conn in connections:
                if conn.state not in (ConnectionState.ACTIVE, ConnectionState.PENDING):
                    continue

                # A PENDING inbound connection is admitted for pairing only:
                # the peer's hello is what activates it, so the parent has to
                # be listening first. The responder serves exactly one op in
                # that state.
                is_pairing = conn.state == ConnectionState.PENDING
                if is_pairing and conn.direction != "inbound":
                    continue  # we dial THEM to pair; that is `federation accept`

                handler = (
                    make_command_handler(
                        conn,
                        runner,
                        config=fed_config,
                        on_activate=save_connection,
                    )
                    if runner is not None
                    else None
                )
                if await transport.attach(conn, handler=handler, pending_ok=is_pairing):
                    if is_pairing:
                        pairing += 1
                    else:
                        attached += 1
                        # `last_seen_at` is the only honest answer to "is this
                        # link alive?", and it is written ONLY where the
                        # transport has actually been verified — here and in
                        # the heartbeat. Anything looser turns it into a record
                        # of the writer running.
                        from robothor.federation.connections import touch_last_seen

                        await asyncio.to_thread(touch_last_seen, conn.id)
                        if conn.direction == "inbound":
                            await nats_mgr.ensure_stream(conn.id)

            if pairing:
                logger.info(
                    "Federation: %d connection(s) listening for a pairing handshake", pairing
                )

            active = sum(1 for c in connections if c.state == ConnectionState.ACTIVE)
            if active and not attached:
                # Rows say active, the wire says nothing. This is the state the
                # box has been in since March, and it used to be a debug line.
                await _alert_federation_dead(
                    f"{active} federation connection(s) are marked ACTIVE but none "
                    f"could be attached to the transport. This instance is NOT "
                    f"federated despite what `federation status` reports."
                )
            elif attached < active:
                logger.warning("Federation: %d of %d active connections attached", attached, active)
        else:
            from robothor.federation.nats import set_nats_manager

            set_nats_manager(None)
            set_transport(None)
            await _alert_federation_dead(
                f"NATS connection to {nats_url} failed, so {len(connections)} "
                f"configured federation connection(s) are dead. This instance is "
                f"NOT federated."
            )
            return None

        return nats_mgr
    except Exception as e:  # noqa: BLE001 - federation is optional; the failure is alerted below
        # A crash here used to be a warning line. If connections are configured,
        # the operator needs to know federation is down, not find out months later.
        logger.exception("Federation startup failed (non-fatal)")
        await _alert_federation_dead(f"Federation startup raised {type(e).__name__}: {e}")
        return None


async def _federation_heartbeat() -> None:
    """Keep `last_seen_at` truthful, and page when a link drops.

    Runs unconditionally: an instance with no connections falls straight
    through, and an instance whose transport died is exactly the case that went
    unnoticed from 2026-03-09 to 2026-08-27.
    """
    from robothor.federation.heartbeat import heartbeat_loop

    try:
        await heartbeat_loop()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("Federation heartbeat stopped")


async def _alert_federation_dead(detail: str) -> None:
    """Page when federation is configured but not carrying traffic.

    Deliberately NOT fired when there are no connections at all -- an instance
    that was never federated is not broken, and paging every single-box install
    would train the operator to mute the channel. The signal is the gap between
    "rows exist" and "transport attached".
    """
    try:
        from robothor.engine.alerts import alert

        await alert(
            "critical",
            "Federation is configured but not connected",
            f"{detail}\n\nCheck: robothor federation status",
        )
    except Exception:  # noqa: BLE001 - an alert must never break daemon startup
        logger.exception("could not alert on dead federation")


async def _maybe_run_alert_selftest() -> None:
    """Optional live probe of the alert path (env-gated). It must NOT page.

    ROBOTHOR_ALERT_SELFTEST=1 fires one alert at ``info`` shortly after
    startup, which ``alerts.alert()`` routes to an ``alert_digest`` row the
    operator agent surfaces on its next heartbeat. What that proves is that
    ``alert()`` runs on this box and reaches durable storage; the write is
    checked, not assumed.

    This probe has been wrong in both directions, and the level is where both
    mistakes live:

    * It first fired at ``info`` while its docstring claimed to verify the
      ``alert() -> send_fn(chat_id, text)`` arity end-to-end — the one thing
      ``info`` cannot do. An operator set the flag, saw no error, and
      concluded pages worked while a revoked bot token stayed invisible.
    * Raising it to ``critical`` made it honest and made it a pager. The
      engine restarts; the flag therefore paged CRITICAL on every start —
      52 pages in 7 days, not one of them an incident. A self-test that
      trains the operator to scroll past red costs more than the blind spot
      it closed.

    So the probe no longer claims to prove Telegram delivery, and no longer
    interrupts anyone to do it. Real delivery is proved by the paths that page
    for real: ``scripts/send_failure_alert.sh`` verifies its own send by HTTP
    status and spools what it could not deliver, and the liveness watchdog
    checks the sender's exit code rather than assuming it.

    Best-effort: never raises into the caller, but it does not fail quietly
    either — silence was the original defect.
    """
    if os.environ.get("ROBOTHOR_ALERT_SELFTEST") != "1":
        return
    try:
        from robothor.engine.alerts import alert

        recorded = await alert(
            "info",
            "Alert delivery self-test",
            "Engine startup self-test — this is a digest row, not a page. It "
            "confirms alert() runs and reaches the notification inbox. Unset "
            "ROBOTHOR_ALERT_SELFTEST to stop it.",
        )
    except Exception as e:  # noqa: BLE001 - the self-test reports, it never blocks boot
        logger.error("Alert delivery self-test RAISED: %s — the alert path is broken", e)
        return
    if recorded:
        logger.info("Alert delivery self-test: alert() wrote its alert_digest row.")
    else:
        logger.error(
            "Alert delivery self-test did NOT record an alert_digest row — alert() "
            "reached no durable store, so warning/info alerts are being lost."
        )


def _log_task_results(done: set[asyncio.Task[Any]]) -> bool:
    """Log the outcome of each finished top-level subsystem task.

    Mirrors task_registry.py's ``_on_done``: a task that ended cancelled
    must be skipped BEFORE calling ``.exception()`` — on a cancelled task
    that call raises ``CancelledError`` (a BaseException), which sails past
    ``except Exception`` in ``run()``'s top-level handler and kills the
    daemon outright. This is the containment layer for an orphaned stall
    watchdog cancelling the wrong task (Aug 5/9 crashes); the sleep-inside-
    try fixes on the curiosity/curator loops are the primary fix, this is
    the backstop for any other task that ends up cancelled.

    Returns:
        True when any finished task ended with an exception — i.e. this
        shutdown was triggered by a subsystem crash, not a clean stop.
        ``run()`` threads this into the process exit code so systemd's
        OnFailure pager fires (a crash that exits 0 crash-loops silently
        behind Restart=always forever).
    """
    failed = False
    for task in done:
        if task.cancelled():
            logger.error("Task %s was cancelled externally", task.get_name())
            continue
        if task.exception():
            logger.error("Task %s failed: %s", task.get_name(), task.exception())
            failed = True
        else:
            logger.info("Task %s completed", task.get_name())
    return failed


#: The renderer choice lives in ``robothor.logging_setup`` so the bridge uses
#: the same one; the name stays here for callers and tests that import it.
_select_log_renderer = select_log_renderer


#: The running scheduler, so the SIGHUP handler can re-register plugin jobs.
#: A module-level handle rather than a parameter because a signal handler
#: takes no arguments and this is the only state it needs.
_ACTIVE_SCHEDULER: Any = None


def _reload_provider_secrets_quietly() -> None:
    """Re-read provider credentials, swallowing anything that goes wrong.

    Separate from the scheduling so both the threaded and the loop-less path
    share one definition of "never take the daemon down for this".
    """
    try:
        from robothor.engine.key_pool import reload_provider_keys

        reload_provider_keys()
    except Exception as exc:  # noqa: BLE001 - a reload must never kill the daemon
        logger.warning("Provider secrets could not be reloaded: %s", exc)


def _schedule_provider_secrets_reload() -> bool:
    """Start a provider-secrets reload without blocking the caller.

    A signal handler installed with ``add_signal_handler`` runs ON the event
    loop, and ``reload_provider_keys`` opens a psycopg2 connection and takes a
    lock. Calling it inline froze every agent turn, webhook and chat stream for
    the length of a database round trip — during a reload whose entire promise
    is that it does not disturb work in flight.

    Returns whether it was handed to a thread. Outside a running loop — the
    CLI, a test — there is nothing to protect, so it simply runs.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _reload_provider_secrets_quietly()
        return False
    # run_in_executor rather than create_task(to_thread(...)): this is called
    # from a signal handler, and it must not depend on a coroutine being
    # awaited by anyone.
    loop.run_in_executor(None, _reload_provider_secrets_quietly)
    return True


def perform_plugin_reload() -> int | None:
    """Re-discover plugins, without dropping in-flight work.

    Installing a plugin previously required restarting the engine, which
    cancels every running agent — on this fleet that shows up as a batch of
    runs filed as timeouts and a silent operator. A reload only invalidates
    the caches; the four registries rebuild lazily on their next read, so
    nothing in flight is disturbed.

    Never raises. A reload that fails must leave the daemon running on the
    plugins it already had, not take it down.
    """
    try:
        gen = reload_plugins()
    except Exception as exc:  # noqa: BLE001 - a reload must never kill the daemon
        logger.warning("Plugin reload failed, keeping the current set: %s", exc)
        return None

    # Credentials written to the vault by another process — the bridge's
    # Settings page, `genus vault set` — are the same kind of "re-read what is
    # on disk" this signal already means for plugins. Without this, an
    # operator who has just saved a provider key still has to restart the
    # engine, which cancels every running agent.
    _schedule_provider_secrets_reload()

    # Tools, schemas, guardrails, hooks and models rebuild lazily on next
    # use. Scheduled jobs cannot — nothing reads them again until they fire —
    # so the scheduler is told explicitly, or a job installed while the
    # engine is up would never run.
    scheduler = _ACTIVE_SCHEDULER
    if scheduler is not None:
        try:
            scheduler.register_plugin_jobs()
        except Exception as exc:  # noqa: BLE001 - keep the daemon up
            logger.warning("Plugin jobs could not be re-registered: %s", exc)
    return gen


#: SIGHUP and ``POST /api/admin/plugins/reload`` are the same act, so they
#: are the same function. This platform has shipped the opposite three
#: times -- a correct function with a second caller that diverged from it --
#: and both spellings looked like they worked.
_handle_plugin_reload_signal = perform_plugin_reload


def _force_exit(code: int) -> None:
    """End the process now. ``os._exit``, not ``sys.exit``: a SystemExit raised
    from a loop callback would still run asyncio's cancellation of every task
    on the way out — the very drain the second signal is escaping."""
    os._exit(code)


#: A second stop signal this soon after the first is the first one again,
#: echoed through the process — not a human insisting. 2026-09-17, one deploy
#: after the two-strikes handler shipped: systemd sent ONE SIGTERM, uvicorn's
#: ``capture_signals`` had recorded it with a ``signal.signal`` handler of its
#: own and re-raised it 138 ms later as ``serve()`` unwound, the handler saw
#: "a second signal", ``_force_exit(1)`` ran, OnFailure paged
#: (tests/test_daemon_signal_echo.py). Humans do not repeat a ``kill`` inside
#: two seconds; a library, a process group or a ``killpg`` can deliver the same
#: stop twice inside a few hundred milliseconds. Short, because the whole
#: drain has TimeoutStopSec=15 and a developer at a hung drain must not wait
#: long for the second strike to count.
STOP_SIGNAL_ECHO_WINDOW_SECONDS = 2.0


@dataclass
class _StopRequest:
    """What ``_request_stop`` is bound to: the stop flag ``main`` waits on, when
    the first signal landed (monotonic), and the clock that says so — a field
    so a test can move time rather than sleep through the window."""

    event: asyncio.Event
    first_at: float | None = None
    clock: Callable[[], float] = field(default=time.monotonic)


def _request_stop(req: _StopRequest, sig: signal.Signals) -> None:
    """Record the stop; decide what a repeat means.

    The first signal sets the event and nothing else — ``main`` turns it into
    the ordinary drain. A repeat within ``STOP_SIGNAL_ECHO_WINDOW_SECONDS`` is
    the same stop arriving again (see the constant): one info line, at most
    once per stop, and nothing else. A
    repeat later than that, during a drain that is still running, is a human
    insisting — a developer at a hung drain, an operator's second ``kill`` —
    and ends the process now rather than setting an already-set event and
    going quiet. It exits 0 for SIGTERM: a deliberate second kill is not a
    service failure, and exit 1 under systemd is OnFailure and a page. The
    page is for crashes; a drain that outlives TimeoutStopSec is still
    SIGKILLed by systemd and still pages on its own. SIGINT exits 130, the
    code a shell reports for a Ctrl-C death — a shell convention, kept.
    """
    now = req.clock()
    if not req.event.is_set():
        req.first_at = now
        logger.info("Received %s — stopping", sig.name)
        req.event.set()
        return
    if req.first_at is None:  # the event was set by someone else: the window starts now
        req.first_at = now
    since_first = now - req.first_at
    if since_first < STOP_SIGNAL_ECHO_WINDOW_SECONDS:
        logger.info(
            "Received %s again %.0f ms after the first — the same stop echoing "
            "through the process, not a second one; ignored",
            sig.name,
            since_first * 1000,
        )
        return
    code = 130 if sig == signal.SIGINT else 0
    logger.warning(
        "Received %s again %.1f s into the drain — second signal — exiting now (%d)",
        sig.name,
        since_first,
        code,
    )
    _force_exit(code)


def _install_shutdown_signals() -> asyncio.Event:
    """Own SIGTERM/SIGINT for the whole process; return the stop flag.

    systemd stops this service with SIGTERM on every deploy. Without a
    disposition of its own the daemon died on the spot: no drain of in-flight
    runs, no lease release, no announcement. (systemd files a MAIN process
    killed by SIGTERM as a clean stop, so this was never what paged; the
    2026-09-17 pages were a CONTROL process — ``ExecStartPre=load-secrets.sh``
    killed when a second restart superseded the first one's start job. See
    tests/test_pager_hardening.py. This is shutdown hygiene.)

    aiogram installs a handler of its own when polling starts, which is why
    the daemon sometimes drained and sometimes did not: that handler does not
    exist during startup, during a polling backoff, or on an instance with no
    bot token — and it is never removed, so it also outlives the window in
    which it does anything. ``TelegramBot.start_polling`` now passes
    ``handle_signals=False`` and this is the process's only disposition.

    uvicorn was the same disease one layer down: ``Server.serve`` wraps itself
    in ``capture_signals``, a ``signal.signal`` handler over the top of this
    one that re-raises what it caught when the server unwinds — so one SIGTERM
    reached ``_request_stop`` twice, 138 ms apart, on 2026-09-17. The health
    server now runs on ``health._health_server_class()``, whose ``capture_signals`` is
    inert, and ``_request_stop`` treats a repeat inside
    ``STOP_SIGNAL_ECHO_WINDOW_SECONDS`` as the echo it is either way.

    The handler does the least a handler can: it sets an event. ``main`` waits
    on that event alongside the subsystem tasks, so a signal takes the ordinary
    shutdown path — drain, stop, exit 0 — and nothing runs in signal context.
    Installing it also means a Ctrl-C no longer raises KeyboardInterrupt;
    ``run``'s handler for that stays for the two cases that still can raise it
    — a Ctrl-C before this runs, and a loop that cannot install handlers.
    """
    req = _StopRequest(event=asyncio.Event())
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # no loop (a test, the CLI): nothing to install on
        return req.event
    for sig in (signal.SIGTERM, signal.SIGINT):
        # Not every platform implements add_signal_handler. A daemon with no
        # handler is what we had; it must not be a daemon that fails to start.
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, _request_stop, req, sig)
    return req.event


def _register_channel_bus_main_hooks(hook_registry: Any) -> None:
    """Channel-bus main busy-state hooks, extracted from ``main``.

    AGENT_START/AGENT_END on the main agent flip a flag in the WakeDebouncer
    so wakes deferred during a concurrent interactive turn can re-fire cleanly
    when main goes idle.
    """

    async def _channel_bus_on_main_start(ctx: Any) -> Any:
        from robothor.engine.channel_bus import get_debouncer
        from robothor.engine.hook_registry import HookResult

        if ctx.agent_id == "main":
            deb = get_debouncer()
            if deb:
                deb.mark_main_started()
        return HookResult()

    async def _channel_bus_on_main_end(ctx: Any) -> Any:
        from robothor.engine.channel_bus import get_debouncer
        from robothor.engine.hook_registry import HookResult

        if ctx.agent_id == "main":
            deb = get_debouncer()
            if deb:
                await deb.mark_main_finished()
        return HookResult()

    hook_registry.register_python_handler("channel_bus.main_started", _channel_bus_on_main_start)
    hook_registry.register_python_handler("channel_bus.main_finished", _channel_bus_on_main_end)


async def _announce_startup(config: Any, scan: Any) -> None:
    """Tell the operator's chat the engine is online, best-effort.

    Extracted from ``main`` for the same reason as ``_announce_shutdown``: a
    cosmetic leaf with no ordering relationship to the steps around it.
    """
    try:
        from robothor.engine.config import manifest_to_agent_config

        scheduled = sum(1 for m in scan.manifests if manifest_to_agent_config(m).cron_expr)
        from robothor.engine.delivery import get_telegram_sender

        sender = get_telegram_sender()
        if sender and config.default_chat_id:
            await sender(
                config.default_chat_id,
                f"*Engine Online*\n\n"
                f"{scheduled} scheduled agents loaded.\n"
                f"Port {config.port} | Tenant {config.tenant_id}",
            )
    except Exception as e:  # noqa: BLE001 - a startup announcement is cosmetic
        logger.debug("Startup announcement failed: %s", e)


async def _announce_shutdown(config: Any) -> None:
    """Tell the operator's chat the engine is going down, best-effort.

    Extracted from ``main``: it is a leaf with no ordering relationship to the
    drain around it, and taking it out is what paid for the stop-signal wait
    going in rather than raising the function's cap. Bounded by
    ``ANNOUNCE_TIMEOUT_SECONDS``: the send used to be unbounded, and a Telegram
    that will not answer must not spend the stop budget (shutdown_budget.py).
    """
    try:
        from robothor.engine.dedup import running_agents
        from robothor.engine.delivery import get_telegram_sender

        active = running_agents()
        sender = get_telegram_sender()
        if sender and config.default_chat_id:
            active_str = ", ".join(active) if active else "none"
            await asyncio.wait_for(
                sender(
                    config.default_chat_id,
                    f"*Engine Shutting Down*\n\nActive agents: {active_str}",
                ),
                timeout=ANNOUNCE_TIMEOUT_SECONDS,
            )
    except Exception as e:  # noqa: BLE001 - shutdown continues regardless
        logger.debug("Shutdown announcement failed: %s", e)


def _install_plugin_reload_signal() -> bool:
    """Wire SIGHUP to a plugin reload. Returns whether it was installed.

    Extracted from ``main`` so a test can actually execute it. Left inline it
    ran only in a live daemon, and a NameError in these three lines would
    have surfaced as the engine failing to start — the suite was green with
    exactly that bug present.

    ``main`` calls this before anything that pages: a page can wait on every
    channel's timeout, and until the handler is in place a reload (SIGHUP)
    terminates the engine.
    """
    with contextlib.suppress(Exception):  # not every platform has SIGHUP
        asyncio.get_running_loop().add_signal_handler(signal.SIGHUP, _handle_plugin_reload_signal)
        return True
    return False


def _configure_structured_logging() -> None:
    """Route stdlib logging through structlog for the whole process.

    The body lives in ``robothor.logging_setup`` so the bridge configures its
    logging the same way; the engine always replaces whatever was there.
    """
    configure_structured_logging()


async def load_provider_secrets_at_startup() -> int:
    """Pull vault-held provider keys into this process before anything runs.

    Without this, a box whose only credential lives in the vault starts dark
    for every consumer that reads ``os.environ`` directly — memory generation
    asks for ``OPENROUTER_API_KEY``, finds nothing, logs one ERROR and stays
    local — until somebody happens to send SIGHUP. "The key is configured and
    half the fleet cannot see it" is the exact class of defect the providers
    API exists to remove, so it must not be reintroduced at boot.

    Runs in a thread (psycopg2 is synchronous) and never raises: a box with no
    vault is a supported configuration, not a failed start.
    """
    try:
        from robothor.engine.key_pool import reload_provider_keys

        result = await asyncio.to_thread(reload_provider_keys)
    except Exception as exc:  # noqa: BLE001 - an optional store never blocks boot
        logger.warning("Provider secrets could not be loaded at startup: %s", exc)
        return 0
    if result.slots:
        logger.info(
            "Provider secrets: %d slot(s) across %s loaded from the vault",
            result.slots,
            ", ".join(result.reloaded),
        )
    return result.slots


async def _start_channels(runner: Any, config: Any, tasks: list[asyncio.Task[Any]]) -> Any | None:
    """Bring up the non-Telegram channels and resolve the channel registry.

    Two things that belong together and both used to sit inline in ``main()``.

    Slack is gated here on :func:`~robothor.engine.channels.slack_credentials.
    slack_credentials`, the one reader the outbound channel and the doctor also
    use, and ``start()`` self-gates on the same call. It used to read
    ``os.environ`` directly, which meant the tokens `genus channel add slack`
    writes to the vault by default reached the outbound half and not this one:
    the bot silently never started, and this gate logs nothing when it declines.

    The registry is warmed *now*, off the delivery path: plugin discovery runs
    ``entry_points()`` and ``ep.load()``, which imports third-party modules, and
    ``deliver()`` is async — left to resolve lazily, the first delivery naming a
    plugin channel would block the event loop on a package import while a
    briefing was going out. ``warm_channels`` never raises, so a broken
    distribution cannot stop the daemon booting.

    Returns:
        The ``SlackBot`` if one was started, else None.
    """
    from robothor.engine.channels import warm_channels
    from robothor.engine.channels.slack_credentials import slack_credentials

    slack_bot = None
    if slack_credentials(live=True).can_listen:
        from robothor.engine.slack import SlackBot

        slack_bot = SlackBot(runner, config)
        tasks.append(asyncio.create_task(slack_bot.start(), name="slack"))
        logger.info("Slack channel enabled (Socket Mode)")

    await warm_channels()
    return slack_bot


#: What the startup check found, for ``_alert_pending_migrations``, so the
#: ledger is read once per start rather than twice.
_pending_at_startup: list[str] = []
#: Ledger verdicts ``genus migrate`` cannot fix (``"<id> (<STATUS>)"``).
_conflicts_at_startup: list[str] = []
#: The startup check found no ledger table at all: nothing was ever recorded.
_ledger_missing_at_startup = False

#: The read-only check the engine's own least-privilege role can run;
#: ``genus migrate --status`` calls the privileged ``status()`` and cannot.
_DOCTOR = "`genus doctor --only db.migrations`"

# Not "--adopt-baseline if restored from a snapshot": without a side-ledger
# that adopts only the first migration and executes the rest over live data.
_LEDGER_MISSING = (
    "The migration ledger has never been initialised, so no migration is recorded "
    "as applied. On an empty database, run `genus migrate` as the account that owns "
    "the schema. On a database that already holds data, first establish the last "
    "migration it applied, as the deployment guide describes (PostgreSQL: "
    "`--adopt-baseline` / `--adopt-through`), and check with " + _DOCTOR + "."
)


def _name_pending(pending: list[str]) -> str:
    return ", ".join(pending[:10]) + ("" if len(pending) <= 10 else f" (+{len(pending) - 10} more)")


def _conflict_text(conflicts: list[str], pending: list[str]) -> str:
    beside = f", beside {len(pending)} pending ({_name_pending(pending)})" if pending else ""
    return (
        f"The migration ledger and this release disagree: {_name_pending(conflicts)}{beside}. "
        f"`genus migrate` alone will not fix this; run {_DOCTOR} for the recovery steps."
    )


def _log_pending_migrations() -> list[str]:
    """Name the migrations this database has not taken. Never raises.

    An instance ran for days against a database five migrations behind: every
    agent write was refused, and nobody was told. This check existed and could
    not fire -- ``migrate.status()`` creates its ledger table and takes an
    advisory lock, the engine's least-privilege role may do neither, and the
    refusal was swallowed at DEBUG. ``status_with_fallback`` reads the ledger by
    SELECT for that role. ERROR, naming what it found: pending migrations; a
    ledger table that does not exist (the doctor's most serious migration
    finding); and verdicts ``genus migrate`` refuses or cannot repair (DRIFT,
    MISSING, an unadopted baseline, or AHEAD beside a pending migration --
    ``migrate.classify``, as the doctor reads them), which send the operator to
    the doctor instead. AHEAD alone, the state a rollback leaves, is a WARNING.
    A probe that fails for any other reason is a WARNING with a redacted reason.

    Deliberately not a refusal to start: an instance that will not boot is a
    worse failure than the one it is reporting. The page is
    ``_alert_pending_migrations``; this returns (and keeps) the pending list.
    """
    global _pending_at_startup, _conflicts_at_startup, _ledger_missing_at_startup
    _pending_at_startup, _conflicts_at_startup = [], []
    _ledger_missing_at_startup = False
    try:
        from robothor.db.migrate import LedgerNotInitialisedError, classify, status_with_fallback

        try:
            verdict = classify(status_with_fallback())
        except LedgerNotInitialisedError:
            _ledger_missing_at_startup = True
            logger.error("%s Until then, actions that write may be refused.", _LEDGER_MISSING)
            return []
    except Exception as exc:  # noqa: BLE001 - a status probe must not stop the engine
        from robothor.engine.log_fields import short_reason

        logger.warning(
            "Could not read the migration ledger at startup (%s: %s); pending "
            "migrations cannot be reported. Check with %s.",
            type(exc).__name__,
            short_reason(exc),
            _DOCTOR,
        )
        return []
    _pending_at_startup, _conflicts_at_startup = verdict.pending, verdict.conflicts
    if _conflicts_at_startup:
        logger.error(
            "%s Until then, actions that write may be refused.",
            _conflict_text(_conflicts_at_startup, _pending_at_startup),
        )
    elif _pending_at_startup:
        logger.error(
            "%d migration(s) pending on this database: %s. Run `genus migrate` as the "
            "account that owns the schema. Until then, actions that write may be refused.",
            len(_pending_at_startup),
            _name_pending(_pending_at_startup),
        )
    elif verdict.ahead:
        # A rollback: the migrator's own wording, at its level. Not a page.
        logger.warning(
            "Schema is ahead of this release: %s applied but not shipped here. Starting "
            "anyway; roll forward to clear this.",
            _name_pending(verdict.ahead),
        )
    return list(_pending_at_startup)


def _migration_page(pending: list[str] | None) -> tuple[str, str, str, str] | None:
    """(title, alert_id, body, condition) for what the startup check found."""
    if pending is None and _ledger_missing_at_startup:
        body = f"{_LEDGER_MISSING} Actions that write may be refused until then."
        return "Database migration ledger missing", "db-migration-ledger-missing", body, ""
    if pending is None and _conflicts_at_startup:
        body = f"{_conflict_text(_conflicts_at_startup, _pending_at_startup)} Actions that write may be refused until then."
        condition = (
            ",".join(sorted(_conflicts_at_startup)) + "|" + ",".join(sorted(_pending_at_startup))
        )
        return "Database migration ledger conflict", "db-migration-ledger-conflict", body, condition
    pending = _pending_at_startup if pending is None else pending
    if not pending:
        return None
    body = (
        f"{len(pending)} migration(s) pending on this database: {_name_pending(pending)}. "
        "Actions that write may be refused until they are applied.\n\n"
        "Fix: run `genus migrate` as the account that owns the schema."
    )
    return "Database migrations pending", "db-migrations-pending", body, ",".join(sorted(pending))


async def _alert_pending_migrations(pending: list[str] | None = None) -> None:
    """Page once when the engine started on a database behind its code.

    A log line is read by whoever goes looking; an engine whose writes are
    being refused needs someone to be told. ``pending`` defaults to what
    ``_log_pending_migrations`` found at startup; a ledger that was never
    initialised, or one ``genus migrate`` cannot fix, pages under its own id
    and says so instead of listing pending migrations. Never raises.

    The page is held across restarts: ``alert()``'s own cooldown is in memory
    and this runs once per start, so a crash-looping engine would page every
    few seconds. ``alert_stamps`` keeps "delivered at T" on disk, keyed on the
    alert id and the condition (pending set, and conflicts), so a changed
    condition pages at once and the same one pages again after
    ``ROBOTHOR_ALERT_COOLDOWN_SECONDS``. Only a delivered page is stamped; a
    stamp that cannot be read means a page.
    """
    page = _migration_page(pending)
    if page is None:
        return
    title, alert_id, body, condition = page
    try:
        from robothor.engine.alert_stamps import recently_paged, record_paged
        from robothor.engine.alerts import alert

        if await asyncio.to_thread(recently_paged, alert_id, condition):
            logger.info("%s already paged inside the alert cooldown; not paging again", alert_id)
            return
        kind = alert_id.replace("-", "_")
        if await alert("critical", title, body, alert_id=alert_id, kind=kind):
            await asyncio.to_thread(record_paged, alert_id, condition)
    except Exception as exc:  # noqa: BLE001 - an alert must never break daemon startup
        from robothor.engine.log_fields import short_reason

        logger.error("could not page %s: %s: %s", alert_id, type(exc).__name__, short_reason(exc))


def _harden_and_state_posture() -> None:
    """Apply the process-level defences, then say what this process's are.

    Three statements of the same kind, so they live together. ``harden_process``
    makes this process's ``/proc`` entries root-only — an ``exec`` child is a
    same-uid process with the engine as its parent, and could otherwise read
    ``/proc/$PPID/environ`` straight back out; ``log_security_posture`` prints
    the guardrail rungs, because the flags come from systemd ``Environment=``
    lines on one unit and a second daemon running this code inherits none of
    them, which happened here for four days silently; and the migration line
    names a schema this process is about to write against.

    Extracted rather than inlined because ``main`` is on a size ratchet, and
    the rule in that file is that a new step pays for itself.
    """
    from robothor.engine.feature_flags import log_security_posture
    from robothor.engine.process_hardening import drop_inherited_credentials, harden_process

    harden_process()
    drop_inherited_credentials()
    log_security_posture()
    _log_pending_migrations()


async def _create_runner_with_assets(config: Any) -> tuple[Any, Any]:
    # Create subsystems
    from robothor.engine.runtime_assets import RuntimeAssets

    # Capture before subsystem constructors import plugin contributions. Managed
    # releases may only use this cold process identity, never a later refresh.
    sales_runtime_assets = await asyncio.to_thread(RuntimeAssets.capture)
    runner = AgentRunner(config)

    return runner, sales_runtime_assets


def _attach_sales_runtime(scheduler: Any, config: Any, sales_runtime_assets: Any) -> None:
    from robothor.engine.sales_runtime import NativeSalesRuntime
    from robothor.sales.service import Sales

    scheduler.sales_runtime = NativeSalesRuntime(
        scheduler, Sales(config.tenant_id), config.workspace, sales_runtime_assets
    )


async def _bootstrap_owner_links() -> None:
    # Link the operator's CRM row to tenant_users.person_id (idempotent).
    # Driven by ~/.robothor/owner.yaml; no-op if not configured.
    try:
        from robothor.crm.dal import bootstrap_owner_person_links

        link_result = await asyncio.to_thread(bootstrap_owner_person_links)
        if link_result.get("linked"):
            logger.info(
                "Operator identity: linked tenant=%s → person_id=%s%s",
                link_result.get("tenant_id"),
                link_result.get("person_id"),
                " (created new person)" if link_result.get("created_person") else "",
            )
    except Exception:
        logger.exception("bootstrap_owner_person_links failed (non-fatal)")


async def _reap_room_editions(config: Any) -> None:
    """Fail workspace editions the previous process left ``building``: their
    run died with it, and each holds its period until it is failed."""
    try:
        from robothor.rooms.recovery import reap_stale_editions

        booted = datetime.fromisoformat(_DAEMON_START_TS) if _DAEMON_START_TS else None
        reaped = await asyncio.to_thread(reap_stale_editions, config.tenant_id, booted_at=booted)
        if reaped:
            logger.info("Startup: failed %d orphaned workspace editions", len(reaped))
    except Exception as e:  # noqa: BLE001 - recovery is best effort; the lazy reap remains
        logger.warning("Startup workspace edition sweep failed: %s", _sanitize(e))


async def _recover_interrupted_work(runner: Any, config: Any) -> None:
    """Resume interrupted runs, reap what is left, then recover repairs.

    Resume BEFORE reaping: `_cleanup_stale_runs` marks every interrupted row
    terminal, which would destroy exactly what resume recovers. This runs
    after the runner is constructed because resume needs something to resume
    WITH — when it ran earlier it had no runner, and quietly counted runs it
    never executed. Repair recovery comes last, so the runs it starts are
    never mistaken for stale ones.
    """
    try:
        resumed = await resume_interrupted_runs(runner)
        if resumed:
            logger.info("Startup: resumed %d interrupted agent runs", resumed)
    except Exception as e:
        logger.warning("Startup resume failed, continuing to reap: %s", _sanitize(e))

    cleaned = await asyncio.to_thread(_cleanup_stale_runs, config.tenant_id)
    if cleaned:
        logger.info("Startup: cleaned %d stale agent runs", cleaned)

    await _reap_room_editions(config)

    from robothor.engine.repair_recovery import recover as recover_repairs

    await recover_repairs(runner, config)


async def _scan_fleet_and_warm_prompts(config: Any, clock: StartupClock) -> Any:
    """Read the manifest directory once for the whole startup, off the loop.

    The one scan feeds the hook loader, the scheduler, the event hooks and the
    startup announcement, which each used to read the directory again. Then
    every installed agent's system prompt is built into the cache, so the
    first turn after a deploy does not pay for it.
    """
    from robothor.engine import config as config_mod

    scan = await asyncio.to_thread(config_mod.load_manifest_dir, config.manifest_dir)
    agent_ids = [str(m.get("id", "")) for m in scan.manifests if m.get("id")]
    await clock.step(
        "prompts",
        asyncio.to_thread(warm_system_prompts, agent_ids, config.manifest_dir, config.workspace),
    )
    return scan


async def _warm_fleet_breakers(tenant_id: str) -> int:
    """Best-effort warm-start of the rolling 24h SpendVelocityBreaker from agent_runs."""
    from robothor.engine.fleet_breakers import get_fleet_breakers

    seeded = await asyncio.to_thread(
        get_fleet_breakers().spend_breaker.seed_from_runs,
        tenant_id=tenant_id,
    )
    if seeded:
        logger.info("Startup: warmed SpendVelocityBreaker from %d recent run(s)", seeded)
    return seeded


async def _recover_scan_and_restore(runner: Any, config: Any, clock: StartupClock) -> Any:
    """The concurrent middle of startup; returns the one manifest scan.

    Recovery, coding jobs, the manifest scan (with the system-prompt warm),
    fleet spend-breaker warm-start, and the webchat session read do not depend
    on one another, so they run together. The sessions are then applied on the
    loop, with the chat config in place so the cache pins THIS engine's main
    session key: Telegram, Slack and inbound channels share that cache, and
    none of them has started yet.
    """
    from robothor.engine import chat, chat_restore

    _recovered, _coding, scan, sessions, _seeded = await clock.together(
        recovery=_recover_interrupted_work(runner, config),
        coding_jobs=_start_coding_jobs(),  # resume interrupted Claude Code jobs, reap old ones
        manifests=_scan_fleet_and_warm_prompts(config, clock),
        sessions=asyncio.to_thread(chat_restore.load_persisted_sessions, config),
        fleet_breakers=_warm_fleet_breakers(config.tenant_id),
    )
    chat.init_chat(runner, config, restore=False)
    if sessions is not None:
        chat_restore.apply_restored_sessions(sessions)
    await clock.step("gc_freeze", asyncio.to_thread(freeze_startup_gc))
    return scan


async def _claim_lockfile_owner() -> None:
    """Claim this engine's plugin lockfile for its tenant, at boot.

    A child engine started on another tenant's workspace then refuses to change
    the plugins the other engine reads (``robothor.plugins.lockfile_owner``).
    Off the loop, and never fatal: a marker that cannot be written is logged.
    """
    from robothor.plugins import lockfile_owner

    if await asyncio.to_thread(lockfile_owner.foreign_owner):
        logger.error("Plugin lockfile: %s", lockfile_owner.SHARED_REMEDY)


async def _init_channel_bus_and_a2a(config: EngineConfig, scheduler: Any) -> None:
    """Wire the channel-bus wake debouncer and reconcile orphaned A2A tasks."""
    try:
        from robothor.engine.channel_bus import WakeDebouncer, set_debouncer
        from robothor.engine.config import load_agent_config as _load_main_cfg

        _main_cfg = _load_main_cfg("main", config.manifest_dir)
        cb_cfg = _main_cfg.channel_bus if _main_cfg else None
        if cb_cfg is not None:
            _debouncer = WakeDebouncer(
                trigger_fn=scheduler.trigger_channel_event,
                debounce_seconds=cb_cfg.wake_debounce_seconds,
                cooldown_seconds=cb_cfg.main_wake_cooldown_seconds,
                rate_limit_per_hour=cb_cfg.per_agent_rate_limit_per_hour,
                enabled=cb_cfg.wake_on_surface,
            )
            set_debouncer(_debouncer)
            logger.info(
                "Channel-bus wake: enabled=%s debounce=%ds cooldown=%ds limit=%d/hr",
                cb_cfg.wake_on_surface,
                cb_cfg.wake_debounce_seconds,
                cb_cfg.main_wake_cooldown_seconds,
                cb_cfg.per_agent_rate_limit_per_hour,
            )
    except Exception as e:
        logger.warning("Channel-bus debouncer init failed (non-fatal): %s", e)

    try:
        from robothor.a2a.dispatcher import reconcile_orphaned_tasks_for_tenant

        reconciled = await reconcile_orphaned_tasks_for_tenant(config.tenant_id)
        if reconciled:
            logger.info("Reconciled %d orphaned A2A task(s) from prior run", len(reconciled))
    except Exception as e:
        logger.warning("A2A orphan reconciliation skipped (non-fatal): %s", e)


def _announce_config(config: Any) -> None:
    """Log the loaded config's tenant, workspace, health port and Telegram state."""
    logger.info("Tenant: %s", config.tenant_id)
    logger.info("Workspace: %s", config.workspace)
    logger.info("Health port: %d", config.port)
    logger.info("Telegram bot: %s", "configured" if config.bot_token else "disabled")


async def main() -> int:
    """Start all engine subsystems. Returns the process exit code."""
    # Own SIGTERM/SIGINT before anything slow, so a stop during startup also
    # takes the drain path instead of the default disposition's instant death.
    stop_requested = _install_shutdown_signals()
    clock = StartupClock()

    # Reject unsafe production authentication before touching the database,
    # loading agents, or starting any background subsystem. The Engine verifies
    # Bridge-issued tokens but is not an SSO exchange authority, so it must not
    # require the Bridge's IdP credentials.
    validate_engine_auth_configuration()

    _configure_structured_logging()

    logger.info("Starting Genus OS Agent Engine...")
    # State this process's guardrail posture before anything runs. The flags
    # come from systemd Environment= lines on a single unit, so a second
    # daemon running this same code inherits none of them — which is exactly
    # what happened here for four days, silently.
    _harden_and_state_posture()
    install_lane_executor(asyncio.get_running_loop())

    # A tenant env conflict silently discards every default-tenant write in this
    # process (RLS refuses the row, the caller gets None). Say so at boot rather
    # than leaking one WARNING per refused write for months.
    from robothor.constants import tenant_env_conflict

    _tenant_conflict = tenant_env_conflict()
    if _tenant_conflict:
        logger.error("%s", _tenant_conflict)

    # Record daemon boot time before reaping so runs started before this boot
    # can be classified as 'daemon_restart' rather than 'post_llm_crash'.
    _set_daemon_start_ts()

    # Startup dependency graph; an arrow means "must finish before". Steps
    # inside one {...} do not depend on one another and run concurrently.
    #
    #   posture + migrations check -> DB pool
    #   -> {owner links || vault provider secrets}  (secrets precede config)
    #   -> config -> runner
    #   -> {resume -> stale-run reap -> repair recovery
    #       || coding jobs
    #       || manifest scan -> system-prompt warm
    #       || webchat session read}
    #   -> session cache hydrated, on the loop, before any channel task
    #   -> hooks, workflows, scheduler, event hooks (all fed the one scan)
    #   -> federation -> subsystem tasks + channels -> READY=1
    #
    # Resume precedes the reap (the reap marks terminal exactly what resume
    # recovers), and repair recovery follows it so its new runs are never
    # reaped. A step that raises fails startup as it did in sequence.
    await clock.step("db_pool", asyncio.to_thread(warm_db_pool))
    await clock.together(
        owner_links=_bootstrap_owner_links(),
        # Vault-held provider keys into os.environ before any subsystem reads one.
        secrets=load_provider_secrets_at_startup(),
    )

    # Load config
    config = EngineConfig.from_env()
    _announce_config(config)
    await _claim_lockfile_owner()

    runner, sales_runtime_assets = await clock.step("runner", _create_runner_with_assets(config))

    scan = await _recover_scan_and_restore(runner, config, clock)

    _spawn_background_starts(config)

    _init_fleet_capacity(config)

    # HA: scheduler leadership elector (no-op / always-leader when HA off).
    from robothor.engine.leader import LeaderElector, ha_leader_enabled, set_elector

    _elector = LeaderElector()
    set_elector(_elector)
    if ha_leader_enabled():
        logger.info("HA leader election enabled")

    # Initialize lifecycle hook registry
    from robothor.engine.hook_registry import (
        init_hook_registry,
        load_global_hooks,
        load_hooks_from_manifest,
    )

    hook_registry = init_hook_registry()

    # Register channel-bus surface handler so POST_DELIVERY dual-writes fleet
    # outputs into main's session for supervisor visibility. Must be registered
    # before load_global_hooks so the YAML entry can bind to it by name.
    from robothor.engine.channel_bus import on_post_delivery as _channel_bus_surface

    hook_registry.register_python_handler("channel_bus.surface", _channel_bus_surface)

    _register_channel_bus_main_hooks(hook_registry)

    # Plugin-contributed lifecycle handlers, AFTER the engine's own so that an
    # installed package cannot claim a channel_bus.* name. Registering these
    # was the last of #411's four declared entry-point groups to have no
    # consumer at all.
    from robothor.engine.hook_registry import register_plugin_hooks

    register_plugin_hooks(hook_registry)

    global_hooks = load_global_hooks(config.workspace / "docs" / "hooks")
    if global_hooks:
        hook_registry.register_many(global_hooks)
        logger.info("Loaded %d global lifecycle hooks", len(global_hooks))

    # Load per-agent lifecycle hooks from the startup scan
    agent_hook_count = 0
    for manifest in scan.manifests:
        agent_id = manifest.get("id", "")
        agent_hooks = load_hooks_from_manifest(manifest, agent_id)
        if agent_hooks:
            hook_registry.register_many(agent_hooks)
            agent_hook_count += len(agent_hooks)
    if agent_hook_count:
        logger.info("Loaded %d agent lifecycle hooks", agent_hook_count)

    # Register buddy lifecycle hooks
    from robothor.engine.buddy_hooks import register_buddy_hooks

    register_buddy_hooks(hook_registry)

    # Register runner for sub-agent spawning
    from robothor.engine.tools import set_runner

    set_runner(runner, config)

    workflow_engine = WorkflowEngine(config, runner)
    # Agent tools (list_workflows, run_workflow, workflow_runs) reach the engine here.
    set_workflow_engine(workflow_engine)
    wf_count = workflow_engine.load_workflows(config.workflow_dir)
    _workflows_loaded(workflow_engine, wf_count)

    bot = TelegramBot(config, runner) if config.bot_token else None
    if bot is None:
        logger.warning(
            "ROBOTHOR_TELEGRAM_BOT_TOKEN is empty — Telegram delivery disabled. "
            "Engine API, scheduler, and hooks will still run."
        )
    else:
        # Wire human-approval escalations to the operator's Telegram. Without
        # this, get_permission_manager() returns None and every human_approval
        # escalation auto-approves (see runner fail-closed branch).
        from robothor.engine.permission_escalation import init_permission_manager

        init_permission_manager(bot, config.default_chat_id)
        logger.info("Permission escalation manager wired to Telegram")
    scheduler = CronScheduler(config, runner, workflow_engine=workflow_engine)
    _attach_sales_runtime(scheduler, config, sales_runtime_assets)
    global _ACTIVE_SCHEDULER
    _ACTIVE_SCHEDULER = scheduler
    hooks = EventHooks(config, runner, workflow_engine=workflow_engine)
    await _init_channel_bus_and_a2a(config, scheduler)

    # Federation — start NATS if connections exist (no-op otherwise)
    nats_mgr = await clock.step("federation", _start_federation(config, runner=runner))

    # Start all subsystems concurrently
    tasks = [
        *_background_workers(config.tenant_id),
        asyncio.create_task(scheduler.start(scan=scan), name="scheduler"),
        asyncio.create_task(hooks.start(manifests=list(scan.manifests)), name="hooks"),
        asyncio.create_task(
            serve_health(config, runner, workflow_engine, scheduler, restore_sessions=False),
            name="health",
        ),
        asyncio.create_task(_watchdog(config, scheduler, workflow_engine), name="watchdog"),
        asyncio.create_task(_autodream_loop(config.tenant_id), name="autodream"),
        asyncio.create_task(_federation_heartbeat(), name="federation-heartbeat"),
        asyncio.create_task(_curiosity_density_loop(scheduler), name="curiosity-density"),
        asyncio.create_task(_curator_loop(scheduler), name="curator"),
        asyncio.create_task(_extension_watcher_loop(), name="extensions"),
        asyncio.create_task(
            _capacity_governor_loop(config.max_concurrent_agents), name="capacity-governor"
        ),
        asyncio.create_task(_elector.run(), name="leader"),
        asyncio.create_task(stop_requested.wait(), name="stop-signal"),
    ]
    if bot is not None:
        tasks.insert(0, asyncio.create_task(bot.start_polling(), name="telegram"))

    slack_bot = await clock.step("channels", _start_channels(runner, config, tasks))

    logger.info("All subsystems started")
    clock.finish()
    _sd_notify("READY=1")
    _install_plugin_reload_signal()

    await _announce_startup(config, scan)

    await _alert_pending_migrations()
    await _maybe_run_alert_selftest()

    # Tell agents that ask what is in their workspace. Opt-in per manifest —
    # an operator's home directory is not a useful listing — but registered
    # unconditionally so the manifest flag is all that is needed.
    with contextlib.suppress(Exception):
        from robothor.engine.workspace_inventory import register as _register_inventory

        _register_inventory()

    # Wait for any task to complete. A deliberate stop completes the
    # stop-signal task (SIGTERM/SIGINT); a subsystem dying completes its own.
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

    # Log what finished — and remember whether this shutdown is a subsystem
    # crash (non-zero exit → OnFailure pages) or a clean stop (exit 0).
    subsystem_crashed = _log_task_results(done)

    logger.info("Shutting down subsystems...")

    # A stale singleton after shutdown would let a tool call reach a manager
    # whose connection is gone, and report "transport not connected" as though
    # federation were merely unconfigured.
    try:
        from robothor.federation.nats import set_nats_manager
        from robothor.federation.transport import get_transport, set_transport

        set_nats_manager(None)
        live = get_transport()
        set_transport(None)
        if live is not None:
            await live.close()
    except Exception as e:  # noqa: BLE001 - shutdown must not raise
        logger.debug("Error closing live-steering channel during shutdown: %s", e)

    await _announce_shutdown(config)

    # Disconnect federation NATS (if connected)
    if nats_mgr is not None:
        try:
            await nats_mgr.disconnect()
            logger.info("Federation: NATS disconnected")
        except Exception as e:  # noqa: BLE001 - shutdown continues regardless
            logger.debug("Federation NATS disconnect failed: %s", e)

    # Drain tracked background tasks before stopping subsystems
    from robothor.engine.task_registry import get_task_registry

    await get_task_registry().drain(timeout=DRAIN_TIMEOUT_SECONDS)
    # Then every audit and guardrail row those tasks queued (event_writer.py).
    from robothor.engine.event_writer import get_event_writer

    await get_event_writer().shutdown(timeout=EVENT_WRITER_FLUSH_TIMEOUT_SECONDS)

    await asyncio.gather(_stop_coding_jobs(), workflow_engine.stop())  # the next start resumes

    await scheduler.stop()
    await hooks.stop()
    if bot is not None:
        await bot.stop(polling_stop_timeout=POLLING_STOP_TIMEOUT_SECONDS)
    if slack_bot is not None:
        try:
            await slack_bot.stop()
        except Exception as e:  # noqa: BLE001 - shutdown continues regardless
            logger.debug("Slack bot stop failed: %s", e)

    # Release the leadership lease explicitly before cancelling its task —
    # otherwise the lease sits until its TTL expires and the whole fleet is
    # leaderless (no cron/heartbeat) for up to that window.
    try:
        await _elector.stop()
    except Exception as e:  # noqa: BLE001 - shutdown continues regardless
        logger.debug("Leader elector stop failed: %s", e)

    await _shutdown_mcp_pool()  # last: a later tool call would respawn a session

    for task in pending:  # the remaining tasks
        task.cancel()

    await asyncio.gather(*pending, return_exceptions=True)
    workflow_engine.release_owner()  # its runs are left: another engine may take them

    # Last: the pooled HTTP clients (backing services, Ollama) outlive every
    # subsystem that might still be finishing a request.
    try:
        from robothor.http_clients import close_shared_clients

        await close_shared_clients()
    except Exception as e:  # noqa: BLE001 - shutdown must not raise
        logger.debug("Closing shared HTTP clients failed: %s", e)
    logger.info("Engine stopped")
    return 1 if subsystem_crashed else 0


async def _start_coding_jobs() -> None:
    """Startup for the claude_code_* tools. Never fatal.

    Resumes the jobs a previous engine left running, then removes what finished
    ones older than ROBOTHOR_CODING_RETENTION_DAYS left behind (worktrees,
    config dirs, genus/cc-* branches); the manager re-runs that reaper after
    jobs finish, at most hourly.
    """
    resumed_jobs = await _resume_coding_jobs()
    if resumed_jobs:
        logger.info("Startup: resumed %d interrupted coding job(s)", resumed_jobs)
    await _reap_coding_jobs()


async def _resume_coding_jobs() -> int:
    """Continue every Claude Code job left ``queued``/``running``. Never fatal.

    All tenants this process can see: the jobs are engine-owned tasks, and this
    engine is the only thing that will ever pick them up again. Under RLS the
    connection's own tenant binding narrows the read.

    Under HA every replica runs this startup path, so resuming would put N
    engines on one Claude Code session; HA engines skip it and leave the rows.
    """
    from robothor.engine.leader import ha_leader_enabled

    if ha_leader_enabled():
        logger.warning("Startup: HA enabled — interrupted coding jobs are not auto-resumed")
        return 0
    try:
        from robothor.engine.coding import jobs as coding_jobs

        return await coding_jobs.resume_interrupted_jobs(None)
    except Exception as e:  # noqa: BLE001 - a missing table must not stop the engine
        logger.warning("Startup: coding job resume failed: %s", _sanitize(e))
        return 0


async def _reap_coding_jobs() -> int:
    """Remove what old finished coding jobs left behind. Never fatal."""
    try:
        from robothor.engine.coding import jobs as coding_jobs

        return await coding_jobs.get_manager().reap()
    except Exception as e:  # noqa: BLE001 - housekeeping must not stop the engine
        logger.warning("Startup: coding job reaper failed: %s", _sanitize(e))
        return 0


async def _stop_coding_jobs() -> None:
    """Cancel running coding-job tasks, leaving their rows resumable."""
    try:
        from robothor.engine.coding import jobs as coding_jobs

        manager = coding_jobs._manager
        if manager is not None:
            await manager.shutdown()
    except Exception as e:  # noqa: BLE001 - shutdown continues regardless
        logger.debug("Coding job shutdown failed: %s", e)


def _spawn_background_starts(config: EngineConfig) -> None:
    """Background work started once at boot, never awaited."""
    _spawn_mcp_prewarm()
    # Approved workspace emails of this engine's tenant (robothor/engine/room_outbound.py).
    start_room_outbound(config)


def _spawn_mcp_prewarm() -> None:
    """Start the adapter pre-warm in the background, never awaited: a slow MCP
    server must not delay startup."""
    from robothor.engine.task_registry import get_task_registry

    get_task_registry().spawn(_prewarm_mcp_adapters(), name="mcp-adapter-prewarm")


async def _prewarm_mcp_adapters() -> None:
    """Open adapter sessions and cache their tool lists. Never fatal."""
    try:
        from robothor.engine.adapters import load_adapters
        from robothor.engine.mcp_client import prewarm_adapter_sessions

        adapters = await asyncio.to_thread(load_adapters)
        if not adapters:
            return
        warmed = await prewarm_adapter_sessions(adapters)
        logger.info(
            "Startup: pre-warmed %d of %d MCP adapter session(s)", len(warmed), len(adapters)
        )
    except Exception as e:  # noqa: BLE001 - a warm cache is an optimisation
        logger.warning("Startup: MCP adapter pre-warm failed: %s", _sanitize(e))


async def _shutdown_mcp_pool() -> None:
    """Stop MCP sessions and close their clients. Never fatal."""
    try:
        from robothor.engine.mcp_client import get_mcp_client_pool

        await get_mcp_client_pool().shutdown()
    except Exception as e:  # noqa: BLE001 - shutdown continues regardless
        logger.debug("MCP pool shutdown failed: %s", e)


def _record_watchdog_event(event_type: str, detail: str) -> None:
    """Append a watchdog event to the watchdog_log memory block."""
    try:
        from datetime import UTC, datetime

        from robothor.memory.blocks import read_block, write_block

        ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        entry = f"[{ts}] {event_type}: {detail}"
        existing = read_block("watchdog_log")
        content = existing.get("content", "") if "error" not in existing else ""
        lines = [ln for ln in content.strip().splitlines() if ln] if content else []
        lines.append(entry)
        lines = lines[-50:]
        write_block("watchdog_log", "\n".join(lines))
    except Exception:  # noqa: BLE001 - bookkeeping must not stop the watchdog
        logger.debug("Watchdog event recording failed", exc_info=True)


# Daily maintenance (chat-session TTL + data retention) fires on wall-clock,
# not uptime: the old `tick_count % 2880` gate required 24h of *continuous*
# uptime, which a daemon restarting more than once a day never reached, so
# retention silently starved.
_DAILY_MAINTENANCE_INTERVAL_SECONDS = 24 * 3600

# Sustained-outage detectors read 7–14 day windows; running them more often
# than this just re-derives the same verdict.
_OUTAGE_DETECTOR_INTERVAL_SECONDS = 2 * 3600

# Matches the entry format written by _record_watchdog_event, e.g.
# a line of the form ``[<YYYY-MM-DD HH:MM> UTC] <event_type>: <detail>``.
_WATCHDOG_EVENT_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC\] ([a-z_]+):")


def _read_last_watchdog_event_ts(*event_types: str) -> float | None:
    """Newest UNIX timestamp among watchdog_log entries of the given types.

    Reads the same memory block _record_watchdog_event() appends to, so the
    last-run marker survives daemon restarts. Returns None when the block is
    missing, unreadable, or holds no matching entry.
    """
    from datetime import UTC, datetime

    try:
        from robothor.memory.blocks import read_block

        existing = read_block("watchdog_log")
        content = existing.get("content", "") if "error" not in existing else ""
    except Exception:  # noqa: BLE001 - no timestamp means the job is due
        logger.debug("Reading watchdog_log block failed", exc_info=True)
        return None

    latest: float | None = None
    for line in (content or "").splitlines():
        match = _WATCHDOG_EVENT_RE.match(line.strip())
        if not match or match.group(2) not in event_types:
            continue
        try:
            ts = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
        if latest is None or ts > latest:
            latest = ts
    return latest


def _daily_maintenance_due(now: float, last_run: float | None) -> bool:
    """True when daily maintenance should fire: never run, or >=24h ago."""
    return last_run is None or (now - last_run) >= _DAILY_MAINTENANCE_INTERVAL_SECONDS


def _log_reconcile(outcome: ReconcileResult) -> None:
    """Report what a watchdog reconcile did, or refused to do.

    Silence on a no-op pass, deliberately: this runs every five minutes for the
    life of the process, and a line per pass is how a log stops being read. A
    refusal is never silent — reconcile changing nothing because a manifest
    will not parse is the 2026-08-23 shape, and the operator has to be able to
    see it in the journal as well as on their phone.
    """
    if outcome.touched():
        logger.info(
            "Watchdog: reconciled schedules — added: %s replaced: %s refreshed: %s pruned: %s",
            outcome.added,
            outcome.replaced,
            outcome.refreshed,
            outcome.pruned,
        )
    if outcome.blocked:
        logger.warning(
            "Watchdog: reconcile changed nothing — %d agent(s) could not be read",
            len(outcome.blocked),
        )


def _workflows_loaded(workflow_engine: WorkflowEngine, count: int) -> None:
    """Say how many workflows loaded, and resume the runs a stop or crash cut off.

    Hook and cron runs carry on, as the same runs, from the first step that had
    not completed; the watchdog looks again for runs a dead replica left.
    """
    from robothor.engine.task_registry import get_task_registry

    logger.info("Loaded %d workflows", count)
    get_task_registry().spawn(
        workflow_engine.resume_interrupted_runs(), name="workflow-resume-interrupted"
    )


async def _drive_approvals_and_sweep(workflow_engine: WorkflowEngine | None) -> None:
    """One watchdog tick's worth of human-in-the-loop housekeeping.

    Two halves that fail the same way when nothing calls them. A decided
    approval nothing acts on leaves its run suspended forever; an expired
    question nothing stamps stays "open" in the operator's backlog and, in RAM,
    keeps a button alive that resolves a request nobody is waiting on.

    Extracted from ``_watchdog`` rather than added to it: that function is
    pinned by the size ratchet, and "add a second housekeeping block" is exactly
    the growth the pin exists to refuse.
    """
    if workflow_engine is not None:
        try:
            await workflow_engine.drive_approvals()
        except Exception as e:  # noqa: BLE001 — never take the loop down
            logger.warning("Watchdog: approval driver failed: %s", e)
        # Runs another replica left when it died: resumed here once its owner
        # is gone. Started, not awaited; a no-op when nothing was cut off.
        await workflow_engine.resume_interrupted_runs()

    swept = await _sweep_stale_questions()
    if swept["prompts"] or swept["questions"]:
        logger.info(
            "Watchdog: swept %d stale prompt(s), %d overdue question(s)",
            swept["prompts"],
            swept["questions"],
        )


async def _sweep_stale_questions() -> dict[str, int]:
    """Expire questions whose clock ran out, on both halves of the mechanism.

    In RAM: a prompt whose waiting coroutine is gone (a run the watchdog killed,
    a cancelled task) leaves an ``EscalationRequest`` in ``_pending`` forever,
    and the button in the operator's chat keeps resolving it. ``cleanup_expired``
    was written for exactly this and had no caller in the engine until here.

    In the database: a pending ``agent_questions`` row past ``expires_at`` is
    stamped ``expired`` and KEPT. That is a different act from deleting it — the
    row is how a late answer is still usable, and how an operator can later see
    that an agent asked and nobody replied.

    Never raises. The watchdog's job is to notice things are wrong; a sweep that
    took the loop down with it would be the thing going wrong.
    """
    prompts = 0
    questions = 0
    try:
        from robothor.engine.permission_escalation import get_permission_manager

        mgr = get_permission_manager()
        if mgr is not None:
            prompts = mgr.cleanup_expired()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Watchdog: stale prompt sweep failed: %s", exc)

    try:
        from robothor.engine.agent_questions import expire_overdue_questions

        questions = len(await asyncio.to_thread(expire_overdue_questions))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Watchdog: overdue question sweep failed: %s", exc)

    return {"prompts": prompts, "questions": questions}


async def _purge_expired_plugin_state(tenant_id: str) -> int:
    """Delete expired ``plugin_state`` rows for the instance's tenant.

    An expired row is already invisible to ``PluginState`` reads, so this is
    about storage: a plugin caching with a short TTL writes rows nothing else
    would delete. Never raises, like every other watchdog sweep.
    """
    try:
        from robothor.plugins.state import purge_expired

        purged = await asyncio.to_thread(purge_expired, tenant_id)
    except Exception as exc:  # noqa: BLE001 -- housekeeping must not stop the engine
        logger.warning("Watchdog: plugin state purge failed: %s", exc)
        return 0
    if purged:
        logger.info("Watchdog: purged %d expired plugin state row(s)", purged)
    return int(purged)


async def _emit_due_tasks(tenant_id: str) -> int:
    """Resurface CRM tasks whose ``follow_up_at`` has passed, emitting ``task.due``.

    One indexed query per call (the partial follow-up index). Each task emits
    once per ``follow_up_at`` value; the database holds that state, so a task
    that fell due while the engine was down fires on the first tick after
    start. Never raises, like every other watchdog sweep.
    """
    try:
        from robothor.crm.dal import resurface_due_followups

        due = await asyncio.to_thread(resurface_due_followups, tenant_id)
    except Exception as exc:  # noqa: BLE001 -- the next tick retries
        logger.warning("Watchdog: task follow-up sweep failed: %s", exc)
        return 0
    if due:
        logger.info("Watchdog: %d task(s) reached their follow-up time", len(due))
    return len(due)


async def _run_outage_detectors(tenant_id: str) -> None:
    """The slow, multi-day detectors the watchdog runs on its outage tick.

    Each is best-effort: a query failure is logged and the tick moves on.
    """
    try:
        from robothor.engine.detectors import (
            primary_model_unreached_detector,
            tool_outage_detector,
        )
        from robothor.engine.search_health import (
            search_degradation_detector,
            search_quota_detector,
        )

        fired = await tool_outage_detector()
        if fired:
            logger.info("Detectors: %d tool-outage alerts fired", fired)
        fired = await primary_model_unreached_detector(tenant_id=tenant_id)
        if fired:
            logger.info("Detectors: %d primary-model-unreached alerts fired", fired)
        fired = await search_degradation_detector()
        if fired:
            logger.info("Detectors: web search degraded alert fired")
        fired = await search_quota_detector()
        if fired:
            logger.info("Detectors: Brave quota alert fired")
    except Exception as e:  # noqa: BLE001 - the next tick retries
        # WARNING, not DEBUG: a detector that raises means nothing alerts.
        logger.warning("Detectors: outage checks failed: %s", e)


async def _run_tick_detectors(tick_count: int, tenant_id: str) -> None:
    """The fast failure-mode detectors, each on its own tick cadence.

    Disabled via ROBOTHOR_DETECTORS_ENABLED=0. A detector that raises is a
    WARNING: it is the alarm, so its failure must not be quieter than DEBUG.
    """
    # Runaway burn: every 4 ticks = 2 minutes
    if tick_count % 4 == 0:
        try:
            from robothor.engine.detectors import runaway_burn_detector

            fired = await runaway_burn_detector()
            if fired:
                logger.info("Detectors: %d runaway-burn alerts fired", fired)
        except Exception as e:  # noqa: BLE001 - the alarm's own failure is a WARNING; next tick retries
            logger.warning("Detectors: runaway_burn check failed: %s", e)

    # Repeat errors + tool degradation: every 10 ticks = 5 minutes
    if tick_count % 10 == 0:
        try:
            from robothor.engine.detectors import (
                repeat_error_detector,
                tool_degradation_detector,
            )

            fired = await repeat_error_detector(tenant_id=tenant_id)
            if fired:
                logger.info("Detectors: %d repeat-error alerts fired", fired)
            fired = await tool_degradation_detector()
            if fired:
                logger.info("Detectors: %d tool-degradation alerts fired", fired)
        except Exception as e:  # noqa: BLE001 - the alarm's own failure is a WARNING; next tick retries
            logger.warning("Detectors: pattern checks failed: %s", e)

        # Datadog watch for this engine's own tenant (datadog_watch.py says
        # why). It calls a vendor, so it runs in the background, not inline.
        try:
            from robothor.engine.datadog_watch import start_datadog_watch

            start_datadog_watch(tenant_id)
        except Exception as e:  # noqa: BLE001 - the alarm's own failure is a WARNING; next tick retries
            logger.warning("Detectors: datadog watch not started: %s", e)

    # Zombie runner: every 20 ticks = 10 minutes
    if tick_count % 20 == 0:
        try:
            from robothor.engine.detectors import zombie_runner_detector

            fired = await zombie_runner_detector()
            if fired:
                logger.info("Detectors: %d zombie-runner alerts fired", fired)
        except Exception as e:  # noqa: BLE001 - the alarm's own failure is a WARNING; next tick retries
            logger.warning("Detectors: zombie_runner check failed: %s", e)

    # Workflow health (stuck runs + failure streaks): every 20 ticks = 10 min
    if tick_count % 20 == 0:
        try:
            from robothor.engine.detectors import (
                stuck_workflow_detector,
                workflow_failure_streak_detector,
            )

            fired = await stuck_workflow_detector()
            if fired:
                logger.info("Detectors: %d stuck-workflow alerts fired", fired)
            fired = await workflow_failure_streak_detector()
            if fired:
                logger.info("Detectors: %d workflow-failure-streak alerts fired", fired)
        except Exception as e:  # noqa: BLE001 - the alarm's own failure is a WARNING; next tick retries
            logger.warning("Detectors: workflow health checks failed: %s", e)


async def _check_autodream_staleness(config: EngineConfig) -> None:
    """Warn, then page once per episode, when autoDream has stopped running."""
    global _autodream_stale_alerted  # noqa: PLW0603

    try:
        from robothor.engine.autodream import COOLDOWN_SECONDS

        last_run, source = _resolve_last_run()
        staleness = (time.time() - last_run) if last_run is not None else None
        decision = _autodream_staleness_decision(
            staleness,
            _autodream_stale_alerted,
            _AUTODREAM_MAX_DEFER_SECONDS,
            COOLDOWN_SECONDS,
        )
        if decision["reset"]:
            _autodream_stale_alerted = False
        if decision["warn"] and staleness is not None:
            logger.warning(
                "Watchdog: autoDream stale (last run %.0f min ago, source=%s)",
                staleness / 60,
                source,
            )
        if decision["alert"] and staleness is not None:
            from robothor.engine.delivery import get_telegram_sender

            sender = get_telegram_sender()
            if sender and config.default_chat_id:
                hours = int(staleness / 3600)
                await sender(
                    config.default_chat_id,
                    f"*Watchdog Alert*\n\nautoDream has not run for {hours}h "
                    f"(source: {source}). Memory consolidation may be stalled.",
                )
                # Latch only after a delivered page so a transient
                # sender outage doesn't suppress the alert.
                _autodream_stale_alerted = True
    except Exception as e:  # noqa: BLE001 - logged at WARNING; the next check retries
        logger.warning("Watchdog: autoDream staleness check failed: %s", e)


async def _watchdog(
    config: EngineConfig,
    scheduler: CronScheduler,
    workflow_engine: WorkflowEngine | None = None,
) -> None:
    """Subsystem watchdog — pings PostgreSQL and Redis every 30s, notifies systemd, cleans stale sessions daily."""
    pg_failures = 0
    redis_failures = 0
    tick_count = 0
    # 0.0 = "never run this process", so the first eligible tick after boot
    # runs the sustained-outage detectors instead of waiting out the interval.
    outage_detectors_last = 0.0

    # Wall-clock gate for daily maintenance — persisted via the watchdog_log
    # block so restarts don't reset the clock. Legacy retention_* event names
    # are recognized so the first post-upgrade boot doesn't re-fire early.
    loop = asyncio.get_running_loop()
    daily_maintenance_last: float | None = await loop.run_in_executor(
        None,
        lambda: _read_last_watchdog_event_ts(
            "daily_maintenance", "retention_cleanup", "retention_timeout"
        ),
    )

    while True:
        await asyncio.sleep(30)
        tick_count += 1
        _sd_notify("WATCHDOG=1")

        # Ping PostgreSQL (with timeout to prevent event loop blocking)
        try:
            loop = asyncio.get_running_loop()

            def _pg_ping() -> None:
                from robothor.db.connection import get_connection

                with get_connection() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT 1")

            await asyncio.wait_for(loop.run_in_executor(None, _pg_ping), timeout=10.0)
            pg_failures = 0
        except Exception as e:  # noqa: BLE001 - counted; three in a row pages below
            pg_failures += 1
            logger.warning("Watchdog: PostgreSQL ping failed (%d): %s", pg_failures, e)
            if pg_failures in (1, 3, 10) or (pg_failures > 10 and pg_failures % 100 == 0):
                _record_watchdog_event("pg_failure", f"consecutive={pg_failures}: {e}")

        # Ping Redis (with timeout to prevent event loop blocking)
        try:
            loop = asyncio.get_running_loop()

            def _redis_ping() -> None:
                import redis as _redis

                from robothor.config import get_config

                cfg = get_config()
                r = _redis.Redis(
                    host=cfg.redis.host,
                    port=cfg.redis.port,
                    db=cfg.redis.db,
                    password=cfg.redis.password or None,
                )
                r.ping()
                r.close()

            await asyncio.wait_for(loop.run_in_executor(None, _redis_ping), timeout=10.0)
            redis_failures = 0
        except Exception as e:  # noqa: BLE001 - counted; three in a row pages below
            redis_failures += 1
            logger.warning("Watchdog: Redis ping failed (%d): %s", redis_failures, e)
            if redis_failures in (1, 3, 10) or (redis_failures > 10 and redis_failures % 100 == 0):
                _record_watchdog_event("redis_failure", f"consecutive={redis_failures}: {e}")

        # Schedule reconciliation (every 10 ticks = 5 minutes)
        if tick_count % 10 == 0:
            try:
                # reconcile() pages when a manifest cannot be read, and changes
                # nothing at all from an incomplete scan.
                _log_reconcile(await scheduler.reconcile())
            except Exception as e:  # noqa: BLE001 - one tick's job; the next tick retries
                logger.warning("Watchdog: schedule reconciliation failed: %s", e)

        # Approval driver (every 2 ticks = 1 minute). A decided approval that
        # nothing acts on leaves the run suspended forever — the "built,
        # merged, and not running" failure this platform keeps finding. Two
        # indexed scans; on a box with no pending approvals it is a no-op.
        # Tasks whose follow_up_at passed emit task.due on the same minute.
        if tick_count % 2 == 0:
            await _drive_approvals_and_sweep(workflow_engine)
            await _emit_due_tasks(config.tenant_id)

        # Expired plugin_state rows (every 120 ticks = 1 hour).
        if tick_count % 120 == 0:
            await _purge_expired_plugin_state(config.tenant_id)

        # Zombie run reaper (every 40 ticks = 20 minutes)
        if tick_count % 40 == 0:
            try:
                loop = asyncio.get_running_loop()
                reaped = await loop.run_in_executor(None, _cleanup_stale_runs, config.tenant_id)
                if reaped:
                    logger.warning("Watchdog: reaped %d zombie agent runs", reaped)
            except Exception as e:  # noqa: BLE001 - one tick's job; the next tick retries
                logger.warning("Watchdog: zombie reaper failed: %s", e)

        # Failure-mode detectors — read-only, alerts only, never kills runs.
        await _run_tick_detectors(tick_count, config.tenant_id)

        # Sustained outages (dead tool dependency, primary model unreached):
        # every 2h on wall-clock, first pass ~10 min after boot. These read
        # multi-day windows, so a faster cadence would only re-derive the same
        # answer (their alerts dedup for 24h) — but a plain `tick_count % 240`
        # gate would need two hours of *continuous* uptime, so a daemon
        # restarting more often than that would never run them at all. That is
        # the starvation the daily-maintenance gate above was rewritten to fix.
        if (
            tick_count % 20 == 0
            and (time.time() - outage_detectors_last) >= _OUTAGE_DETECTOR_INTERVAL_SECONDS
        ):
            outage_detectors_last = time.time()
            await _run_outage_detectors(config.tenant_id)

        # Daily maintenance: chat-session TTL cleanup + data retention.
        # Wall-clock gated (>=24h since the persisted last run, checked every
        # 10 ticks = 5 min) so daemon restarts can never starve it — the old
        # `% 2880` gate needed 24h of continuous uptime.
        if tick_count % 10 == 0 and _daily_maintenance_due(time.time(), daily_maintenance_last):
            daily_maintenance_last = time.time()
            # Recorded up front (and unconditionally) so a failed or empty
            # sweep still advances the persisted clock instead of re-firing
            # every 5 minutes.
            _record_watchdog_event("daily_maintenance", "chat TTL + retention sweep started")

            try:
                from robothor.engine.chat_store import cleanup_stale_sessions

                loop = asyncio.get_running_loop()
                deleted = await loop.run_in_executor(None, cleanup_stale_sessions)
                if deleted:
                    logger.info("Watchdog: cleaned up %d stale chat sessions", deleted)
            except Exception as e:  # noqa: BLE001 - daily job; logged, the next day retries
                logger.warning("Watchdog: chat session cleanup failed: %s", e)

            try:
                from robothor.engine.retention import run_retention_cleanup

                loop = asyncio.get_running_loop()
                results = await asyncio.wait_for(
                    loop.run_in_executor(None, run_retention_cleanup),
                    timeout=300.0,
                )
                total = sum(v for v in results.values() if v > 0)
                if total > 0:
                    logger.info("Watchdog: retention cleanup deleted %d rows: %s", total, results)
                    _record_watchdog_event("retention_cleanup", f"deleted {total} rows")
            except TimeoutError:
                logger.warning("Watchdog: retention cleanup timed out after 300s")
                _record_watchdog_event("retention_timeout", "cleanup exceeded 300s")
            except Exception as e:  # noqa: BLE001 - daily job; logged, the next day retries
                logger.warning("Watchdog: retention cleanup failed: %s", e)

        # Chat-message embedding backfill (every 60 ticks = 30 min).
        # Sweeps rows the fire-and-forget embed task missed (process restart)
        # and everything the sync scheduler save path never embeds at all.
        if tick_count % 60 == 0:
            try:
                from robothor.engine.chat_store import backfill_chat_embeddings

                embedded = await backfill_chat_embeddings()
                if embedded:
                    logger.info("Watchdog: backfilled embeddings for %d chat messages", embedded)
            except Exception as e:  # noqa: BLE001 - daily job; logged, the next day retries
                logger.warning("Watchdog: chat embedding backfill failed: %s", e)

        # autoDream staleness check (every 20 ticks = 10 min)
        if tick_count % 20 == 0 and tick_count > 20:
            await _check_autodream_staleness(config)

        # Alert after 3 consecutive PG failures
        if pg_failures == 3:
            try:
                from robothor.engine.delivery import get_telegram_sender

                sender = get_telegram_sender()
                if sender and config.default_chat_id:
                    await sender(
                        config.default_chat_id,
                        "*Watchdog Alert*\n\nPostgreSQL unreachable for 3 consecutive checks.",
                    )
            except Exception:  # noqa: BLE001 - logged at ERROR: the page itself failed
                # A page that fails silently is worse than no page: the database
                # outage and the failed alert then look identical from outside —
                # nothing. The journal is monitored, so ERROR here is the last
                # place this can still be seen.
                logger.error(
                    "Watchdog could not deliver the PostgreSQL-unreachable alert; "
                    "the outage is UNREPORTED",
                    exc_info=True,
                )


_CURIOSITY_COOLDOWN_SECONDS = 6 * 3600  # 6h minimum between reactive spawns
_CURIOSITY_CHECK_INTERVAL = 30 * 60  # check density every 30 min
_curiosity_last_spawn_ts: float = 0.0
#: Optional off-cycle agents found unconfigured, noted once per process.
_unconfigured_offcycle_noted: set[str] = set()


async def _offcycle_agent_configured(scheduler: Any, agent_id: str) -> bool:
    """Whether ``agent_id`` has a manifest here; says so once if it has none.

    An off-cycle spawn is optional: an instance that does not run the agent
    is not misconfigured, so the skip is one INFO line per process, not an
    ERROR per attempt.
    """
    from robothor.engine.config import load_agent_config_or_broken

    manifest_dir = getattr(getattr(scheduler, "config", None), "manifest_dir", None)
    if manifest_dir is None:
        return True  # nothing to judge by: spawn as before
    config = await asyncio.to_thread(
        load_agent_config_or_broken, agent_id, manifest_dir, "off-cycle spawn"
    )
    if config is not None:
        return True
    if agent_id not in _unconfigured_offcycle_noted:
        _unconfigured_offcycle_noted.add(agent_id)
        logger.info(
            "Off-cycle agent %s has no config on this instance; its reactive spawns are "
            "skipped until one is added",
            agent_id,
        )
    return False


async def _curiosity_density_loop(scheduler: Any) -> None:
    """Reactive curiosity engine spawner.

    Every 30 minutes, polls gap_analysis metrics. If knowledge density is low
    (orphans / thin clusters / uncertainty signals cross thresholds) AND the
    reactive cooldown has elapsed, spawn the curiosity-engine agent off-cycle
    so it can fill gaps without waiting for the Sunday cron.

    The cron-scheduled Sunday run remains as a floor.
    """
    global _curiosity_last_spawn_ts  # noqa: PLW0603

    from robothor.engine.dedup import running_agents
    from robothor.memory.gap_analysis import get_memory_density_metrics

    # Initial wait so we don't spawn immediately after boot
    await asyncio.sleep(300)

    while True:
        try:
            # Sleep inside the try — a cancel landing here (e.g. from an
            # orphaned stall watchdog monitoring the wrong task) must be
            # caught by except asyncio.CancelledError below, not propagate
            # out of the coroutine and mark this task itself as cancelled.
            await asyncio.sleep(_CURIOSITY_CHECK_INTERVAL)
            now = time.time()
            if now - _curiosity_last_spawn_ts < _CURIOSITY_COOLDOWN_SECONDS:
                continue
            if "curiosity-engine" in running_agents():
                continue
            if not await _offcycle_agent_configured(scheduler, "curiosity-engine"):
                continue

            metrics = await get_memory_density_metrics()
            if not metrics.get("should_spawn"):
                continue

            logger.info(
                "curiosity-density: reactive spawn triggered "
                "(orphans=%d thin=%d uncertainty=%d low_conf=%d)",
                metrics["orphan_count"],
                metrics["thin_cluster_count"],
                metrics["uncertainty_count"],
                metrics["low_confidence_count"],
            )
            _curiosity_last_spawn_ts = now
            await scheduler._run_agent("curiosity-engine")  # noqa: SLF001
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001 - the loop must outlive one bad pass
            logger.warning("curiosity-density loop error: %s", e)


_CURATOR_CHECK_INTERVAL = 6 * 3600  # re-evaluate cadence every 6h


async def _curator_loop(scheduler: Any) -> None:
    """Skill-library maintenance (Phase 3 / Rip 5).

    Tier 1 ALWAYS (no flag, no LLM): apply_skill_lifecycle() reports time-derived
    stale/archived states (pure-derived, never persisted) — anti-bloat telemetry.
    Tier 2 OPT-IN (curator_enabled(), default OFF): destructive LLM consolidation.
    Cadence keyed to should_run_curator (default 7d); only acts when engine idle.
    """
    from datetime import UTC, datetime

    from robothor.engine.curator import (
        load_curator_last_pass,
        should_run_curator,
        spawn_curator,
        store_curator_last_pass,
    )
    from robothor.engine.dedup import running_agents
    from robothor.engine.feature_flags import curator_enabled
    from robothor.engine.skills import apply_skill_lifecycle

    await asyncio.sleep(600)  # stagger past boot

    while True:
        try:
            # Sleep inside the try — a cancel landing here (e.g. from an
            # orphaned stall watchdog monitoring the wrong task) must be
            # caught by except asyncio.CancelledError below, not propagate
            # out of the coroutine and mark this task itself as cancelled.
            await asyncio.sleep(_CURATOR_CHECK_INTERVAL)
            if not should_run_curator(load_curator_last_pass()):
                continue
            if running_agents():
                logger.debug("curator: engine busy, deferring pass")
                continue

            loop = asyncio.get_running_loop()
            lifecycle = await loop.run_in_executor(None, apply_skill_lifecycle)
            if any(lifecycle.values()):
                logger.info("curator: lifecycle report %s", lifecycle)

            if curator_enabled():
                if running_agents():
                    logger.info("curator: busy at LLM gate, deferring consolidation")
                else:
                    await spawn_curator(scheduler)
            else:
                logger.debug("curator: RIP_5 off — lifecycle only, no LLM pass")

            await loop.run_in_executor(None, store_curator_last_pass, datetime.now(UTC))
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001
            logger.warning("curator loop error: %s", e)


def _init_fleet_capacity(config: EngineConfig) -> None:
    """Build the fleet pool and size it to THIS machine before any run is admitted.

    ``max_concurrent_agents`` is a cloud-shaped constant. On a device-bound instance
    it is the wrong number from the first tick -- and the first tick is when cron
    catch-up fires, which is precisely when the box is least able to absorb it.
    """
    from robothor.engine.capacity_governor import CapacityGovernor
    from robothor.engine.pool import init_fleet_pool

    # One slot held back for interactive work. A cap alone still lets nightly
    # sweeps fill every slot: measured 2026-08-27, an operator's Telegram turn
    # took 1.2 min with the box idle and 17.9 min with two background runs in
    # flight, because nothing knew a human was waiting. The reservation makes
    # that inversion structurally impossible rather than merely unlikely.
    try:
        reserved = int(os.environ.get("ROBOTHOR_RESERVED_INTERACTIVE_SLOTS", "1"))
    except ValueError:
        # A malformed knob must not stop a remote-only box from booting.
        logger.warning("Invalid ROBOTHOR_RESERVED_INTERACTIVE_SLOTS — using 1")
        reserved = 1

    init_fleet_pool(
        max_concurrent=config.max_concurrent_agents,
        hourly_cost_cap_usd=config.hourly_cost_cap_usd,
        reserved_slots=max(0, min(reserved, config.max_concurrent_agents - 1)),
    )
    applied = CapacityGovernor(cloud_max_concurrent=config.max_concurrent_agents).apply_once()
    _size_spawn_fan_out(config)
    logger.info(
        "Fleet pool: configured max_concurrent=%d, hourly_cost_cap=$%.2f, applied=%s",
        config.max_concurrent_agents,
        config.hourly_cost_cap_usd,
        applied,
    )


def _size_spawn_fan_out(config: EngineConfig) -> None:
    """Bound sub-agent fan-out by what this device can actually run.

    ``ROBOTHOR_MAX_CONCURRENT_SPAWNS`` defaults to 10 regardless of device, so
    on a one-slot LOCAL box ten sub-agents queue against a single inference
    slot while their parent holds a fleet slot waiting for them. Admission
    cannot fix that from the spawn path -- a child asking for a slot its
    parent already holds is a deadlock -- so the bound is applied here, from
    the same ``ModePolicy`` the pool is sized from.

    Only ever narrows: an operator who configured 4 keeps 4 on an 8-slot box.
    Fails open, like every other governor: an unreadable policy leaves the
    configured value in place rather than stopping the daemon.
    """
    try:
        from robothor.engine.mode_policy import current_policy
        from robothor.engine.tools.handlers.spawn import set_max_concurrent_spawns

        policy = current_policy(cloud_max_concurrent=config.max_concurrent_agents)
        limit = max(1, min(config.max_concurrent_spawns, policy.max_concurrent_runs))
        set_max_concurrent_spawns(limit)
        logger.info(
            "Sub-agent fan-out: %d (configured %d, device policy %d)",
            limit,
            config.max_concurrent_spawns,
            policy.max_concurrent_runs,
        )
    except Exception:  # noqa: BLE001 - a limit is a guard, not a dependency
        logger.warning("Could not size sub-agent fan-out — keeping the configured limit")


async def _capacity_governor_loop(cloud_max_concurrent: int) -> None:
    """Keep the fleet's limits matched to the device and its temperature."""
    from robothor.engine.capacity_governor import run_forever

    await run_forever(cloud_max_concurrent=cloud_max_concurrent)


async def _extension_watcher_loop() -> None:
    """Hot-reload adapter YAML changes without an engine restart (ExtensionWatcher)."""
    try:
        from robothor.engine.extensions import ExtensionWatcher

        await ExtensionWatcher().watch()
    except Exception as e:  # noqa: BLE001 - a dead watcher only stops hot reload
        logger.debug("Extension watcher exited: %s", e)


# Maximum seconds to defer autoDream when agents are continuously busy.
# After this ceiling the loop fires anyway (post_stall mode) to prevent
# memory consolidation from being starved on active deployments.
_AUTODREAM_MAX_DEFER_SECONDS = int(os.environ.get("AUTODREAM_MAX_DEFER_SECONDS", str(4 * 3600)))

# Extra back-off when a forced post_stall run is skipped because a concurrent
# run already holds the lock — avoids a 60s busy-loop while that run finishes.
_AUTODREAM_FORCE_BACKOFF_SECONDS = int(os.environ.get("AUTODREAM_FORCE_BACKOFF_SECONDS", "600"))

# In-process state for the autoDream loop/watchdog. Both run in the same event
# loop (no threads), and neither awaits between reading and writing these, so
# plain module globals are safe.
_autodream_defer_started_at: float | None = None  # start of the current continuous-busy streak
_autodream_stale_alerted: bool = False  # latch so the staleness page fires once per episode


def _resolve_last_run() -> tuple[float | None, str]:
    """Resolve the last-run timestamp and the tier that served it.

    Single source of truth shared by `_watchdog` and `_autodream_loop`: reads
    the validated timestamp from autodream, and when none is usable anchors to
    daemon boot time so a fresh / Redis-down daemon still has a clock. The
    source faithfully reflects the tier ("redis" | "file" | "daemon boot" |
    "unknown"), so the watchdog alert can no longer mislabel a filesystem hit.
    """
    from robothor.engine.autodream import _get_last_run_ts_with_source

    ts, source = _get_last_run_ts_with_source()
    if ts is not None:
        return ts, source
    if _DAEMON_START_TS:
        try:
            from datetime import datetime as _dt

            return _dt.fromisoformat(_DAEMON_START_TS).timestamp(), "daemon boot"
        except Exception:  # noqa: BLE001 - an unparseable boot stamp means no clock
            return None, "unknown"
    return None, "unknown"


def _autodream_staleness_decision(
    staleness: float | None,
    already_alerted: bool,
    max_defer: float,
    cooldown: float,
) -> dict[str, bool]:
    """Decide whether to page/warn about autoDream staleness (pure, testable).

    The Telegram page fires only past ``max_defer + cooldown`` — i.e. after the
    loop's own self-heal force-run window has elapsed — so the operator is
    never paged before the system itself acts. A separate log-WARNING keeps the
    earlier 3×cooldown signal for dashboards. ``reset`` clears the page latch
    once staleness returns to healthy. Returns {"alert", "warn", "reset"}.
    """
    alert_threshold = max_defer + cooldown
    warn_threshold = cooldown * 3
    if staleness is None or staleness <= warn_threshold:
        return {"alert": False, "warn": False, "reset": True}
    if staleness > alert_threshold:
        return {"alert": not already_alerted, "warn": False, "reset": False}
    return {"alert": False, "warn": True, "reset": False}


def _autodream_defer_decision(
    agents_busy: bool,
    now: float,
    defer_started_at: float | None,
    max_defer: float,
) -> dict[str, Any]:
    """Decide whether to force a deferred autoDream run (pure, testable).

    Measures *continuous* busy time: the streak begins when agents first go
    busy and resets the moment they idle, so a long idle gap no longer
    masquerades as deferral. Returns {"force", "defer_started_at",
    "deferred_for"}.
    """
    if not agents_busy:
        return {"force": False, "defer_started_at": None, "deferred_for": 0.0}
    started = defer_started_at if defer_started_at is not None else now
    deferred_for = now - started
    return {
        "force": deferred_for >= max_defer,
        "defer_started_at": started,
        "deferred_for": deferred_for,
    }


async def _autodream_loop(tenant_id: str = "") -> None:
    """Background loop — triggers autoDream memory consolidation when engine is idle.

    Implements exponential backoff on consecutive errors (60s → 120s → ... → 3600s max).
    Resets to normal 60s interval on success.

    Max-defer ceiling: if running_agents() blocks the loop for longer than
    _AUTODREAM_MAX_DEFER_SECONDS (default 4h), autoDream fires anyway in
    post_stall mode so memory consolidation is never permanently starved.
    """
    global _autodream_defer_started_at  # noqa: PLW0603

    from robothor.engine.autodream import is_cooled_down, run_autodream
    from robothor.engine.dedup import running_agents

    consecutive_errors = 0

    while True:
        sleep_seconds = 60 if consecutive_errors == 0 else min(60 * 2**consecutive_errors, 3600)
        await asyncio.sleep(sleep_seconds)
        try:
            agents_busy = bool(running_agents())
            cooled = is_cooled_down()

            if agents_busy or not cooled:
                # Max-defer ceiling: force a run only after agents have been
                # *continuously* busy for _AUTODREAM_MAX_DEFER_SECONDS, tracked
                # in-process (not via the possibly-stale last-run timestamp).
                decision = _autodream_defer_decision(
                    agents_busy,
                    time.time(),
                    _autodream_defer_started_at,
                    _AUTODREAM_MAX_DEFER_SECONDS,
                )
                _autodream_defer_started_at = decision["defer_started_at"]
                if decision["force"]:
                    logger.warning(
                        "autoDream continuously deferred for %.1fh due to busy agents — "
                        "forcing DEEP run",
                        decision["deferred_for"] / 3600,
                    )
                    # Deep, not post_stall: only deep mode runs full lifecycle
                    # maintenance (importance scoring, decay, GC). Under sustained
                    # load a post_stall force would reset the staleness clock while
                    # deep maintenance silently never runs — the exact starvation
                    # this MAX_DEFER ceiling exists to prevent.
                    result = await run_autodream(mode="deep", tenant_id=tenant_id)
                    if result.get("skipped"):
                        # A concurrent run holds the lock. Back off instead of
                        # re-firing every 60s; keep the defer streak so we retry,
                        # and let that run's own _set_last_run_ts() end the streak.
                        logger.debug(
                            "autoDream force-run skipped (%s); backing off %ds",
                            result.get("reason"),
                            _AUTODREAM_FORCE_BACKOFF_SECONDS,
                        )
                        await asyncio.sleep(_AUTODREAM_FORCE_BACKOFF_SECONDS)
                        continue
                    _autodream_defer_started_at = None
                    consecutive_errors = 0
                continue

            await run_autodream(mode="idle", tenant_id=tenant_id)
            _autodream_defer_started_at = None
            consecutive_errors = 0
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001 - counted and backed off below
            consecutive_errors += 1
            logger.warning(
                "autoDream loop error (%d consecutive, next retry in %ds): %s",
                consecutive_errors,
                min(60 * 2**consecutive_errors, 3600),
                e,
            )


def run() -> None:
    """Entry point for python -m robothor.engine.daemon"""
    try:
        exit_code = asyncio.run(main())
    except KeyboardInterrupt:
        # Reachable only before _install_shutdown_signals owns SIGINT, or on a
        # loop that cannot install handlers; afterwards a Ctrl-C is a clean
        # stop and a second one past the echo window is _force_exit(130).
        # Either way: quiet, and zero.
        return
    except Exception as e:  # noqa: BLE001 - top level: log, then exit 1 for systemd
        logger.error("Engine crashed: %s", e, exc_info=True)
        sys.exit(1)
    if exit_code != 0:
        # A subsystem task died and triggered this shutdown. Exit non-zero so
        # systemd's OnFailure pager fires — exit 0 here means Restart=always
        # silently crash-loops the engine with no page, forever.
        sys.exit(exit_code)


if __name__ == "__main__":
    # `python -m` runs this file as `__main__`, and whoever imports it gets another
    # copy. Run that one, so that they find what main() leaves in the module.
    from robothor.engine.daemon import run as run_engine

    run_engine()
