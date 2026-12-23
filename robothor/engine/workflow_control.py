"""What an owner or admin does to a workflow: pause, resume, run, reschedule.

The dashboard (``admin_workflows``) and the main agent's tools
(``tools/handlers/workflow_control``) end here, each after its own check of who
is asking. ``workflow_edits`` keeps what was set, ``workflow_schedule`` moves
the schedule.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from robothor.engine import redis_lease, workflow_schedule, workflow_waiting
from robothor.engine.admin_scheduler import resolve_scheduler
from robothor.engine.manifest_store import ManifestError
from robothor.engine.models import RunStatus
from robothor.engine.operator_access import named
from robothor.engine.task_registry import get_task_registry
from robothor.engine.workflow_backlog import waiting_events

if TYPE_CHECKING:
    from robothor.engine.models import WorkflowDef
    from robothor.engine.workflow import WorkflowEngine
    from robothor.engine.workflow_edits import Mark

logger = logging.getLogger(__name__)

#: How long to wait on a run that was just started, so that an instant refusal
#: (it is running already, or paused) is reported instead of a misleading "started".
START_GRACE_SECONDS = 2.0
#: How long the list waits for what is read from Redis and the database.
_READ_SECONDS = 5.0


def known(engine: WorkflowEngine | None, workflow_id: str) -> WorkflowDef:
    if engine is None:
        raise ManifestError(503, "this engine runs no workflows")
    wf = engine.get_workflow(workflow_id)
    if wf is None:
        raise ManifestError(404, "no such workflow")
    return wf


async def pause(engine: WorkflowEngine | None, workflow_id: str, by: str) -> Mark:
    """Start no run of the workflow until it is resumed."""
    known(engine, workflow_id)
    assert engine is not None
    try:
        # The events that arrive meanwhile are kept there.
        await asyncio.to_thread(workflow_waiting.counts, engine.config.tenant_id)
    except Exception as error:
        logger.exception("The events of a paused workflow could not be kept; not paused")
        raise ManifestError(
            503, "the events that arrive while it is paused could not be kept, so it is not paused"
        ) from error
    return await engine.edits.pause(workflow_id, by)


async def resume(engine: WorkflowEngine | None, workflow_id: str, by: str) -> Mark | None:
    """Let the workflow run again, the events that waited first."""
    known(engine, workflow_id)
    assert engine is not None
    return await engine.edits.resume(workflow_id, by)


async def start(
    engine: WorkflowEngine,
    workflow_id: str,
    *,
    wait: float,
    trigger_type: str,
    trigger_detail: str,
    initial_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Start a run in the background and say what became of it after ``wait`` seconds.

    The run is the workflow's, as one on its schedule is: it has the workflow's
    own service identity, the only one some of its tools accept. Who started it
    is in ``trigger_detail``.

    It goes on when the request or the agent's turn ends. It gets a fresh context
    for the same reason; in an agent's it would inherit that run's admission of
    effects while its steps carry no agent run id, and every write step would be
    refused.
    """
    run_id = str(uuid.uuid4())
    execution = engine.execute(
        workflow_id=workflow_id,
        run_id=run_id,
        trigger_type=trigger_type,
        trigger_detail=trigger_detail,
        initial_context=initial_context,
        user_id=f"service:workflow:{workflow_id}",
        user_role="service",
    )
    task = contextvars.Context().run(
        get_task_registry().spawn, execution, name=f"workflow:{workflow_id}:{run_id}"
    )
    # asyncio.wait never cancels what it waits on: running out of patience
    # here leaves the run going in the background.
    done, _ = await asyncio.wait({task}, timeout=wait)
    if not done:
        return {"status": "started", "run_id": run_id}
    if task.cancelled():
        return {"status": "cancelled", "run_id": run_id}
    exc = task.exception()
    if exc is not None:
        return {"status": "failed", "run_id": run_id, "error_message": str(exc)}
    run = task.result()
    if run.status == RunStatus.SKIPPED:
        if run.paused:
            return {"status": "paused", "reason": run.error_message}
        return {"status": "already_running"}
    return {"status": str(run.status), "run_id": run.id, "error_message": run.error_message}


# ─── What is set ─────────────────────────────────────────────────────


async def overview(engine: WorkflowEngine, scheduler: Any = None) -> list[dict[str, Any]]:
    """Every workflow: whether it is paused, what waits, and when it runs next."""
    await engine.edits.reload()
    workflows = sorted(engine.list_workflows(), key=lambda wf: wf.id)
    live = resolve_scheduler(scheduler)
    waiting = await _waiting(engine, [wf.id for wf in workflows])
    names = await _names(engine, [wf.id for wf in workflows])
    return [_view(engine, live, wf, waiting, names) for wf in workflows]


async def view(
    engine: WorkflowEngine | None, workflow_id: str, scheduler: Any = None
) -> dict[str, Any]:
    """:func:`overview` for one workflow."""
    wf = known(engine, workflow_id)
    assert engine is not None
    waiting = await _waiting(engine, [wf.id])
    names = await _names(engine, [wf.id])
    return _view(engine, resolve_scheduler(scheduler), wf, waiting, names)


async def _waiting(engine: WorkflowEngine, ids: list[str]) -> dict[str, tuple[int, float]] | None:
    """What waits for each workflow, or ``None`` when it cannot be read now."""
    tenant_id = engine.config.tenant_id
    try:
        async with asyncio.timeout(_READ_SECONDS):
            return await asyncio.to_thread(
                lambda: waiting_events(redis_lease._client(), tenant_id, ids)
            )
    except Exception as error:  # noqa: BLE001 - the page says that it is not known
        logger.warning("The events that wait for a workflow were not read: %s", error)
        return None


async def _names(engine: WorkflowEngine, ids: list[str]) -> dict[str, str]:
    """The names of whoever set something, by their id; none when they cannot be read now."""
    states = [engine.edits.state(i) for i in ids]
    marks = [mark for s in states for mark in (s.paused, s.resumed, s.schedule) if mark]
    rows = [{"actor": by} for by in sorted({mark.by for mark in marks if mark.by})]
    try:
        async with asyncio.timeout(_READ_SECONDS):
            found = await asyncio.to_thread(named, rows)
    except TimeoutError:
        logger.warning("The names of who set something for a workflow were not read in time")
        return {}
    pairs = zip(rows, found, strict=True)
    return {row["actor"]: name["actor"] for row, name in pairs if name["actor"] != row["actor"]}


def _view(
    engine: WorkflowEngine,
    scheduler: Any,
    wf: WorkflowDef,
    waiting: dict[str, tuple[int, float]] | None,
    names: dict[str, str],
) -> dict[str, Any]:
    def mark(value: Any) -> dict[str, Any] | None:
        return None if value is None else {**asdict(value), "by_name": names.get(value.by, "")}

    state = engine.edits.state(wf.id)
    count, since = (waiting or {}).get(wf.id, (0, None))
    oldest = None if since is None else datetime.fromtimestamp(since, UTC).isoformat()
    return {
        "workflow_id": wf.id,
        "name": wf.name,
        "paused": mark(state.paused),
        "resumed": mark(state.resumed),
        "waiting": None if waiting is None else {"count": count, "since": oldest},
        "schedule": _schedule(engine, scheduler, wf, mark),
    }


def _schedule(engine: WorkflowEngine, scheduler: Any, wf: WorkflowDef, mark: Any) -> Any:
    shipped = workflow_schedule.shipped(wf)
    if shipped is None:
        return None
    own = engine.edits.schedule(wf.id)
    in_force = own or shipped
    at = workflow_schedule.next_run(scheduler, wf.id) if scheduler is not None else None
    said = mark(own)
    return {
        "cron": in_force.cron,
        "timezone": in_force.timezone,
        "stamp": workflow_schedule.stamp(in_force),
        "next_run": at.isoformat() if at else None,
        "managed": scheduler is not None and workflow_schedule.managed(scheduler, wf.id),
        "set": said and {key: said[key] for key in ("by", "by_name", "at")},
        "shipped": {"cron": shipped.cron, "timezone": shipped.timezone},
    }
