"""A scheduler must not publish a successful run before its result is durable."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace

from robothor.engine import tracking
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.task_registry import get_task_registry

logger = logging.getLogger(__name__)


async def confirm_scheduled_run(run: AgentRun, tenant_id: str) -> AgentRun:
    """Wait only for the native cron write. The writer can log and absorb DB errors."""
    if run.trigger_type != TriggerType.CRON:
        return run
    if run.tenant_id != tenant_id:
        raise ValueError("Scheduled run belongs to a different tenant")
    try:
        await get_task_registry().wait_for(f"persist-run:{run.id}")
        if run.status != RunStatus.COMPLETED:
            return run
        row = await asyncio.to_thread(tracking.get_run, run.id, tenant_id=tenant_id)
        if (
            row is not None
            and row["agent_id"] == run.agent_id
            and row["status"] == RunStatus.COMPLETED.value
            and row["output_text"] == run.output_text
        ):
            return run
    except Exception as exc:  # noqa: BLE001 - preserve the failure without exposing the result
        logger.warning("Scheduled run confirmation failed (%s)", type(exc).__name__)
        if run.status != RunStatus.COMPLETED:
            return run

    # The write may have committed. Do not mutate the original run, publish its
    # answer or attachments, retry its actions, or trigger a dependent agent.
    logger.warning("Scheduled result was not confirmed. Reconcile the run before retrying.")
    return replace(
        run,
        status=RunStatus.FAILED,
        output_text=None,
        attachments=[],
        error_message="Could not confirm the saved result. Reconcile prior actions before retrying.",
    )
