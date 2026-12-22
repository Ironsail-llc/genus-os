"""``pause_workflow``, ``resume_workflow`` and ``reschedule_workflow``.

The buttons of the Automations page, for an owner or admin who asks the main
agent for it in the chat. Who may is ``operator_access.refusal``, asked before
anything else. The change, its checks and its audit event are the page's
(``workflow_control``, ``workflow_schedule``).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from robothor.engine import operator_access, workflow_control, workflow_schedule
from robothor.engine.manifest_store import ManifestError
from robothor.engine.workflow_registry import get_workflow_engine

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from robothor.engine.tools.dispatch import ToolContext
    from robothor.engine.workflow import WorkflowEngine

    #: Makes the change; answers the audit event and what it adds to the row.
    Change = Callable[
        [WorkflowEngine, str, str, dict[str, Any]], Awaitable[tuple[str, dict[str, Any]]]
    ]

HANDLERS: dict[str, Any] = {}

_UNLOCK = (
    "an owner or admin asks for it in their own chat, or does it under Automations in the dashboard"
)


def _tool(name: str) -> Callable[[Change], Change]:
    """Register *change* as a tool for an owner or admin in the chat."""

    def register(change: Change) -> Change:
        async def run(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
            from robothor.engine.refusal import refusal

            denied = await asyncio.to_thread(operator_access.refusal, ctx)
            if denied:
                return refusal(denied, gate="role", name="operator_access", unlock=_UNLOCK)
            actor = await asyncio.to_thread(operator_access.actor, ctx)
            engine, workflow_id = get_workflow_engine(), str(args.get("workflow_id") or "").strip()
            try:
                workflow_control.known(engine, workflow_id)
                event, details = await change(engine, workflow_id, actor, args)
                _audit(ctx, actor, event, {"workflow_id": workflow_id, **details})
                return _told(await workflow_control.view(engine, workflow_id))
            except ManifestError as error:
                return {"error": str(error.detail)}

        HANDLERS[name] = run
        return change

    return register


@_tool("pause_workflow")
async def _pause(
    engine: WorkflowEngine, workflow_id: str, actor: str, _args: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    await workflow_control.pause(engine, workflow_id, actor)
    return "workflow.pause", {}


@_tool("resume_workflow")
async def _resume(
    engine: WorkflowEngine, workflow_id: str, actor: str, _args: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    if await workflow_control.resume(engine, workflow_id, actor) is None:
        raise ManifestError(409, "This workflow was not paused, so nothing changed.")
    return "workflow.resume", {}


@_tool("reschedule_workflow")
async def _reschedule(
    _engine: WorkflowEngine, workflow_id: str, actor: str, args: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    cron, timezone = args.get("cron"), args.get("timezone")
    if not isinstance(cron, str):
        raise ManifestError(
            422, "`cron` is the new schedule as a cron expression, or empty for the shipped one."
        )
    if not cron.strip():
        await workflow_schedule.use_shipped(None, workflow_id)
        return "workflow.use_shipped_schedule", {}
    saved = await workflow_schedule.reschedule(None, workflow_id, cron, timezone or "", actor)
    return "workflow.reschedule", {"cron": saved.cron, "timezone": saved.timezone}


def _told(row: dict[str, Any]) -> dict[str, Any]:
    """The page's row, with people's names in place of their account ids."""

    def who(mark: dict[str, Any] | None) -> dict[str, Any] | None:
        if mark and mark.get("reason"):  # nobody did it: the engine holds the workflow
            return {"reason": mark["reason"]}
        return mark and {"by": mark["by_name"] or "an administrator", "at": mark["at"]}

    schedule = row["schedule"]
    return {
        **row,
        "paused": who(row["paused"]),
        "resumed": who(row["resumed"]),
        "schedule": schedule and {**schedule, "set": who(schedule["set"])},
    }


def _audit(ctx: ToolContext, actor: str, event: str, details: dict[str, Any]) -> None:
    from robothor.audit.logger import log_event
    from robothor.engine.event_writer import get_event_writer

    get_event_writer().submit(
        log_event,
        event,
        action=details["workflow_id"],
        category="agent",
        actor=actor,
        user_id=ctx.user_id,
        details={**details, "run_id": ctx.run_id},
        tenant_id=ctx.tenant_id,
    )
