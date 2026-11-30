"""May the run loop take another iteration?

Extracted from `_run_loop`, which is 1,059 lines inside a 2,938-line file. The
competitive analysis calls that god-object "the disease, not a symptom" and
puts decomposing it first, because it hides correctness bugs. These guards are
a fair example: until they moved out here they could only be exercised by
driving the whole loop, so their ORDER — which is load-bearing — was asserted
nowhere.

The order, and why each step sits where it does:

    wallclock -> steer -> interrupt -> watchdog -> runaway

The wallclock branch does NOT end the run itself when a watchdog exists. It
TRIPS the watchdog and falls through, so the watchdog branch below is what
ends it, and `execute()` maps the result to TIMEOUT exactly as if the watchdog
had fired on its own. Making wallclock return directly would silently change a
timed-out run's terminal state to ERROR.

A steer is consumed before the interrupt check so that a steer arriving in the
same pass as a halt is not left pending — it would otherwise survive into a
resumed run and be applied at a moment the operator never chose.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from robothor.engine import budget_stops
from robothor.engine.live_inbox import absorb_followups, absorb_operator_steer
from robothor.goals.runtime import stop_pursuit

if TYPE_CHECKING:
    from pathlib import Path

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
    #: High-water cumulative ``cost_usd`` seen per external ``job_id`` so polling
    #: tools (e.g. ``claude_code_wait`` / ``claude_code_status``) add only deltas.
    job_cost_high_water: dict[str, float] = field(default_factory=dict)


#: Polling tools whose repeated identical responses while a background job is
#: actively queued/running are expected waiting, not a stuck loop.
_ACTIVE_POLL_TOOLS: frozenset[str] = frozenset({"claude_code_wait", "claude_code_status"})
_ACTIVE_POLL_STATUSES: frozenset[str] = frozenset({"queued", "running"})


def tool_cost_delta(state: GuardState | None, tool_name: str, result: Any) -> float:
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
        prev = state.job_cost_high_water.get(job_id, 0.0)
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
    state: GuardState | None,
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
        return state.consecutive_identical_calls
    signature = (tool_name, _stable_hash(tool_args), _stable_hash(result))
    if signature == state.last_tool_signature:
        state.consecutive_identical_calls += 1
    else:
        state.last_tool_signature = signature
        state.consecutive_identical_calls = 1
    return state.consecutive_identical_calls


def check_iteration_guards(
    session: Any,
    agent_config: Any,
    *,
    watchdog: Any,
    wallclock_deadline: float | None,
    wallclock_ceiling: int,
    state: GuardState,
) -> bool:
    """True when the loop must stop. Side effects happen here, as they did inline."""
    if _wallclock_expired(session, watchdog, wallclock_deadline, wallclock_ceiling):
        return True
    absorb_operator_steer(session)
    if _interrupted(session) or _watchdog_aborted(session, watchdog):
        return True
    if (
        stop_pursuit(session)
        or _stuck_loop(session, agent_config, state)
        or _runaway_cost(session, agent_config, state)
        or _runaway(session, agent_config, state)
    ):
        return True
    # Last: a chat follow-up is taken only by a run that goes on to answer it.
    # Taken and then stopped, it would be answered by nobody and never requeued.
    absorb_followups(session)
    return False


def _wallclock_expired(session: Any, watchdog: Any, deadline: float | None, ceiling: int) -> bool:
    """The loop reading its own clock.

    On 2026-08-25 a run blew through its 1200s ceiling to 3110s with THREE
    layers silent at once: the outer asyncio.timeout, the watchdog's
    task.cancel(), and the deadline warning. All three live BESIDE the loop —
    an outer context manager, a sibling task, a message injection — and can go
    silent together while the loop keeps iterating. This check cannot be
    cancelled, starved or unhooked without also ending the loop it is part of.
    """
    if deadline is None or time.monotonic() < deadline:
        return False

    last = getattr(watchdog, "last_activity_desc", None) if watchdog else None
    reason = (
        f"Circuit-breaker hard timeout ({ceiling}s) — loop self-check; "
        f"last activity: {last or 'unknown'}"
    )
    logger.warning("Run loop self-check: %s", reason)
    if watchdog is not None:
        # Trip the flag so the watchdog branch below ends the run, and
        # execute() maps it to TIMEOUT rather than ERROR.
        watchdog.trip(reason)
        return False
    session.record_error(reason)
    return True


def _interrupted(session: Any) -> bool:
    """A halt is CANCELLED, not FAILED — deliberately not `record_error`.

    The message may be "" when the operator halted without text, or None when
    no interrupt is pending; only the latter means "keep going".
    """
    message = session.consume_interrupt()
    if message is None:
        return False
    note = f"Run interrupted by operator: {message}" if message else "Run interrupted by operator"
    session.messages.append({"role": "user", "content": f"[operator interrupt] {note}"})
    session.run.outcome_notes = (
        f"{session.run.outcome_notes}; {note}" if session.run.outcome_notes else note
    )
    session.mark_interrupted(note)
    logger.info("Run %s interrupted by operator", session.run_id)
    return True


def _watchdog_aborted(session: Any, watchdog: Any) -> bool:
    if not (watchdog and watchdog.should_abort):
        return False
    logger.warning("Run loop aborting: watchdog flagged abort — %s", watchdog.abort_reason)
    session.record_error(watchdog.abort_reason)
    return True


def _stuck_loop(session: Any, agent_config: Any, state: GuardState) -> bool:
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


def _runaway_cost(session: Any, agent_config: Any, state: GuardState) -> bool:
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


def _runaway(session: Any, agent_config: Any, state: GuardState) -> bool:
    """Token guard: alert at 500K; the 5M cap stops the run (budget_stops.stop_at_runaway_cap)."""
    from robothor.engine.runner import (
        RUNAWAY_TOKEN_ALERT,
        RUNAWAY_TOKEN_HARD_CAP,
        _send_soft_runaway_alert,
    )

    used = (session.run.input_tokens or 0) + (session.run.output_tokens or 0)
    if used >= RUNAWAY_TOKEN_HARD_CAP and not state.runaway_cap_observed:
        reason = f"runaway_token_cap_hit ({used}/{RUNAWAY_TOKEN_HARD_CAP})"
        logger.error(
            "Runaway-token hard cap hit, run stopped: agent=%s run=%s tokens=%d",
            agent_config.id,
            session.run_id,
            used,
        )
        _spawn_hard_cap_alert(session, agent_config, used)
        state.runaway_cap_observed = True
        budget_stops.stop_at_runaway_cap(session, RUNAWAY_TOKEN_HARD_CAP, used, reason)
        return True

    if not state.runaway_alerted and used >= RUNAWAY_TOKEN_ALERT:
        state.runaway_alerted = True
        logger.warning(
            "Runaway-token alert: agent=%s run=%s tokens=%d",
            agent_config.id,
            session.run_id,
            used,
        )
        try:
            _send_soft_runaway_alert(
                agent_config.id,
                str(session.run_id),
                used,
                session.run.model_used,
                session.run.total_cost_usd or 0.0,
            )
        except Exception:
            logger.debug("Runaway-token alert dispatch failed", exc_info=True)
    return False


def _spawn_hard_cap_alert(session: Any, agent_config: Any, used: int) -> None:
    """Fire-and-forget, through the task registry.

    NOT a bare `create_task`: the loop only weakly references those and can GC
    one before it runs, losing exactly the alert we can least afford to lose
    (audit 2026-05-29).
    """
    try:
        from robothor.engine import alerts
        from robothor.engine.task_registry import get_task_registry

        get_task_registry().spawn(
            alerts.alert(
                "critical",
                f"Runaway-token hard cap: {agent_config.id}",
                f"run_id={session.run_id} tokens={used:,} model={session.run.model_used}. "
                f"{budget_stops.runaway_cap_note()}.",
                **alerts.run_scope(session),
            ),
            name=f"runaway-hardcap-alert:{agent_config.id}",
        )
    except Exception:
        logger.debug("Runaway-token alert dispatch failed", exc_info=True)


def append_engine_note(session: Any, note: str | None, workspace: str | Path | None = None) -> None:
    """Put an engine-context note in front of the model, or nothing if there is none.

    Given a ``workspace``, a check-in becomes a COMPARISON where the task
    stated a shape: "are you making progress" is a question an agent answers
    yes to, and "your header is X and the task requires Y" is not — it is
    checkable, and it is what the graders and the operator actually read.
    Silent, and cheap, on every task that stated no shape, which is most of
    them.
    """
    from robothor.engine.session import ENGINE_CONTEXT_ROLE

    if not note:
        return
    with contextlib.suppress(Exception):
        from robothor.engine.deliverable_contract import contract_checkin_note, task_text_for_run
        from robothor.engine.feature_flags import deliverable_contract_mode

        if deliverable_contract_mode() != "off":
            # `task_text_for_run`, not `session.originating_message`. On a
            # RESUMED run the session carries no originating message, so the
            # comparison stayed silent while the re-ask still fired — the agent
            # was failed for a contract it was never shown mid-run (hostile
            # review 2026-09-16, I5). Both halves read the same source or the
            # run is judged on something it did not see.
            text = task_text_for_run(getattr(session, "run", None), session)
            comparison = contract_checkin_note(text, workspace)
            if comparison:
                note = f"{note}\n{comparison}"
    session.messages.append({"role": ENGINE_CONTEXT_ROLE, "content": note})
    with contextlib.suppress(Exception):
        # What the run has not finished reading, and what it changed without
        # looking again. Delivered at the same MOMENT as the note above, and
        # each as its own message: folded into the pacing text, the measured
        # run read "decide NOW what to deliver … read it again before you
        # write" as one instruction, and it was the first. Each entry is still
        # quoted at most once, so this cannot turn into nagging.
        from robothor.engine.observation_notes import observation_note_parts

        for observation in observation_note_parts(session):
            session.messages.append({"role": ENGINE_CONTEXT_ROLE, "content": observation})


def nudge_for_missing_deliverable(session: Any, workspace: str | Path | None = None) -> bool:
    """The agent stopped; does it still owe a correct deliverable?

    Two questions, asked in order: is the artifact the task named there at all,
    and — if it is — is it the shape the task described. True means "do not end
    this iteration": a message has been appended and the loop should continue.
    This is a guard in the same sense as the others here.

    It has to live on this path rather than in `run_finalizer`, where the same
    verdicts land: the finalizer runs AFTER the loop and can record a missing or
    misshapen artifact but never prevent one. WildClawBench task_4 spent 333
    requests and 704 seconds, reported "completed", and wrote nothing; three
    Productivity tasks a year's engineering later reported "completed" with the
    file present and every grader criterion at 0.

    Both budgets are kept on the SESSION so the loop needs no counter of its own.
    """
    from robothor.engine.deliverable_contract import deliverable_nudge
    from robothor.engine.session import ENGINE_CONTEXT_ROLE

    used = int(getattr(session, "_deliverable_nudges", 0) or 0)
    nudge = deliverable_nudge(session, used)
    if nudge:
        session._deliverable_nudges = used + 1
        session.messages.append({"role": ENGINE_CONTEXT_ROLE, "content": nudge})
        logger.info("Deliverable nudge: the artifact the task named is absent")
        return True
    if reask_for_wrong_deliverable_shape(session, workspace):
        return True
    # Third question, after "is it there" and "is it the right shape": was it
    # written over everything the run was actually shown. A run that never read
    # the tail of its own listing can satisfy both of the first two and still be
    # answering about a smaller world than the one the task put in front of it.
    # Suppressed the way `append_engine_note` above suppresses its own extras:
    # these run inside the runner's main loop, and a pacing aid that can raise
    # there takes the run with it (hostile review M6). A control that cannot
    # fire is a worse outcome than a run that ends unaided, but a control that
    # ends the run is worse than both.
    with contextlib.suppress(Exception):
        from robothor.engine.observation_notes import unread_observation_hold

        if unread_observation_hold(session):
            return True
    # And the other half of the same question: did it change something at the
    # other end and never look again. Delivered HERE rather than only at a
    # check-in, because the check-in cadence is every 25 iterations and the run
    # this exists for made 21 requests — the moment it tried to stop is the one
    # moment it was certain to reach.
    with contextlib.suppress(Exception):
        from robothor.engine.observation_notes import unobserved_change_nudge

        if unobserved_change_nudge(session):
            return True
    # Fourth and last: where the task asked for a decision per item, does the
    # artefact contain one. Its own flag, because it is the only question here
    # that is about judgement rather than about information.
    with contextlib.suppress(Exception):
        from robothor.engine.verdict_commitment import hold_for_hedged_verdicts

        return bool(hold_for_hedged_verdicts(session, workspace))
    return False


def reask_for_wrong_deliverable_shape(session: Any, workspace: str | Path | None = None) -> bool:
    """The artifact exists; is it the SHAPE the task described?

    The guard above asks whether the file is there. Measured 2026-09-16, three
    benchmark tasks scored 0 with the file there: the right path with the
    agent's own TSV columns, the right directory left empty while the answer
    went to a name of its own, the right document with the headings renamed.
    An existence check cannot see any of that.

    True means "do not end this iteration". Ladder-gated, unlike the guard
    above, because this one CHANGES the run: at `enforce` it re-asks once with
    the report; at `observe` it records the verdict in the log and lets the run
    end; at `off` it is never computed. The budget is one for the reason the
    nudge budget is one — an unbounded "you are not done" is a loop.
    """
    from robothor.engine.deliverable_contract import contract_reask_note, contract_report_for_run
    from robothor.engine.feature_flags import deliverable_contract_mode
    from robothor.engine.session import ENGINE_CONTEXT_ROLE

    mode = deliverable_contract_mode()
    if mode == "off":
        return False
    run = getattr(session, "run", None)
    # Record the root actually judged against, so the finalizer judges the same
    # one rather than falling back to the engine-wide workspace (I4).
    from robothor.engine.deliverable_verdict import WORKSPACE_ATTR

    if workspace:
        setattr(session, WORKSPACE_ATTR, str(workspace))
    report = contract_report_for_run(run, session, workspace)
    # Written on EVERY outcome, cleared included. A satisfied re-check used to
    # return without touching the stash, leaving the previous stop's failing
    # verdict behind for anything that read it later — which is how a run that
    # did exactly what the re-ask asked was still recorded `failed` (hostile
    # review 2026-09-16, C1). A stale verdict is worse than none: it is a
    # confident answer to a question the workspace has since re-answered.
    session._deliverable_contract_report = None if (report is None or report.satisfied) else report
    if report is None or report.satisfied:
        return False
    if mode != "enforce":
        logger.warning(
            "deliverable contract %s: run %s would be held for %s",
            mode,
            getattr(run, "id", "?"),
            report.message.replace("\n", " | "),
        )
        return False
    if int(getattr(session, "_deliverable_contract_reasks", 0) or 0) >= 1:
        return False
    note = contract_reask_note(report)
    if not note:
        return False
    session._deliverable_contract_reasks = 1
    session.messages.append({"role": ENGINE_CONTEXT_ROLE, "content": note})
    logger.warning(
        "deliverable contract enforce: run %s re-asked once for %s",
        getattr(run, "id", "?"),
        report.message.replace("\n", " | "),
    )
    return True
