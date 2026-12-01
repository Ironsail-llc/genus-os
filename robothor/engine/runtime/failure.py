"""Preserve an operator stop as cancellation, distinct from execution failure."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun
    from robothor.engine.session import AgentSession

import logging

from robothor.engine.runtime.provider_budget import DurableStopError, GoalCeilingRefusalError
from robothor.engine.sanitize import sanitize_log


def failed_or_stopped(
    session: AgentSession, error: BaseException, traceback: str | None
) -> AgentRun:
    logger = logging.getLogger("robothor.engine.runner")
    if isinstance(error, DurableStopError):
        logger.warning("Agent %s cancelled by durable stop", sanitize_log(session.run.agent_id))
        session.record_error(str(error))
        # A control, not a budget: it always stops. Recorded like one so the
        # Runs view shows WHY the run ended, beside every budget stop.
        from robothor.engine import budget_stops

        budget_stops.record_durable_stop(session, str(error))
        return session.cancelled("Stopped as requested.")
    if isinstance(error, GoalCeilingRefusalError):
        # Only the refusal that ENDS the goal's own coordinator run stops the
        # goal. A refused auxiliary call that was caught, or a spawned sibling
        # refused while another settles, leaves the coordinator free to carry on.
        from robothor.goals.runtime import binding

        current = binding.get()
        if current and current.run_id and current.run_id == session.run.id:
            current.admission_refused = True
    logger.error(
        "Agent %s failed: %s",
        sanitize_log(session.run.agent_id),
        sanitize_log(error),
        exc_info=True,
    )
    session.record_error(str(error), traceback)
    return session.fail(str(error), traceback)
