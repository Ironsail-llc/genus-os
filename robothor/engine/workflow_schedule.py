"""Give a workflow another schedule, in force at once, and take it back again.

The schedule an admin set (``robothor.engine.workflow_edits``) takes the place of
the cron trigger in the workflow's text, the shipped one or an edit of it
(``robothor.engine.workflow_texts``). The scheduler holds one job per workflow,
``workflow:<id>``; a change moves that job, so the workflow fires at the new time
and no longer at the old one.

Under HA the change may be made on a replica that is not the leader. Every
replica reads the files again each few seconds (:func:`follow`), and once more
when a job's time has come (:func:`due`).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from robothor.engine.admin_scheduler import resolve_scheduler
from robothor.engine.crontab import cron_trigger
from robothor.engine.manifest_store import ManifestError
from robothor.engine.sanitize import sanitize_log
from robothor.engine.workflow_backlog import HA_RECHECK_SECONDS, _ha, _is_leader
from robothor.engine.workflow_edits import check_schedule, safe_id

if TYPE_CHECKING:
    from datetime import datetime

    from apscheduler.triggers.cron import CronTrigger

    from robothor.engine.models import WorkflowDef, WorkflowTriggerDef
    from robothor.engine.scheduler import CronScheduler
    from robothor.engine.workflow import WorkflowEngine
    from robothor.engine.workflow_edits import Schedule, WorkflowEdits

logger = logging.getLogger(__name__)


def add_job(owner: CronScheduler, wf: WorkflowDef, trigger: WorkflowTriggerDef) -> CronTrigger:
    """Schedule the workflow. Raises when the scheduler refuses the trigger."""
    cron = cron_trigger(trigger.cron, timezone=trigger.timezone)
    owner.scheduler.add_job(
        owner._run_workflow,
        trigger=cron,
        args=[wf.id],
        id=f"workflow:{wf.id}",
        name=f"workflow:{wf.name}",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    return cron


def _job(owner: Any, workflow_id: str) -> Any:
    return owner.scheduler.get_job(f"workflow:{workflow_id}")


def _job_time(owner: Any, workflow_id: str) -> str | None:
    """The schedule the workflow's job is on, or None without a job."""
    job = _job(owner, workflow_id)
    return None if job is None else repr(job.trigger)


def managed(owner: Any, workflow_id: str) -> bool:
    """Whether the deployment holds the workflow's schedule (``fleet_schedules``),
    and stops it when it finds another one."""
    job = _job(owner, workflow_id)
    return job is not None and job.func != owner._run_workflow


def next_run(owner: Any, workflow_id: str) -> datetime | None:
    """When the workflow's schedule comes round next."""
    job = _job(owner, workflow_id)
    at: datetime | None = getattr(job, "next_run_time", None)
    return at


def _cron(triggers: list[WorkflowTriggerDef]) -> WorkflowTriggerDef | None:
    return next((t for t in triggers if t.type == "cron" and t.cron), None)


def shipped(wf: WorkflowDef) -> WorkflowTriggerDef | None:
    """The schedule in the workflow's text."""
    return _cron(wf.triggers)


def stamp(schedule: Schedule | WorkflowTriggerDef) -> str:
    """What a page gives back to say which schedule its change was made from."""
    return f"{schedule.cron} {schedule.timezone}"


async def _check_unchanged(
    edits: WorkflowEdits, workflow_id: str, own: WorkflowTriggerDef, written_from: str | None
) -> None:
    now = (await edits.refresh(workflow_id)).schedule or own
    if written_from is not None and written_from != stamp(now):
        raise ManifestError(
            409,
            f"the schedule was changed meanwhile and is now {now.cron} ({now.timezone}); "
            "open it again to change that one",
        )


def _live(owner: Any) -> CronScheduler:
    live: CronScheduler | None = resolve_scheduler(owner)
    if live is None or live.workflow_engine is None:
        raise ManifestError(503, "the engine's scheduler is not running")
    return live


def _own(live: CronScheduler, workflow_id: str) -> WorkflowTriggerDef:
    """The schedule in the workflow's text, if another can take its place. Asked with
    ``edits.changing`` held: a new text may have another one, or none."""
    wf = live.workflow_engine.get_workflow(safe_id(workflow_id))
    if wf is None:
        raise ManifestError(404, "no such workflow")
    own = shipped(wf)
    if own is None:
        raise ManifestError(
            409, "this workflow has no schedule to change: its text gives it another trigger"
        )
    if managed(live, workflow_id):
        raise ManifestError(409, "the deployment manages this workflow's schedule")
    return own


async def reschedule(
    owner: CronScheduler | None,
    workflow_id: str,
    cron: str,
    timezone: str,
    by: str,
    *,
    written_from: str | None = None,
) -> Schedule:
    """Set the workflow's schedule. Refused when nothing would ever run on it, and
    when the schedule it was ``written_from`` (:func:`stamp`) is not in force any
    more."""
    live = _live(owner)

    async def change() -> Schedule:
        edits: WorkflowEdits = live.workflow_engine.edits
        async with edits.changing:
            await _check_unchanged(edits, workflow_id, _own(live, workflow_id), written_from)
            saved = await edits.set_schedule(workflow_id, cron, timezone, by)
            apply(live, workflow_id)
        return saved

    # Shielded: a request that ends early must not leave the file and the
    # scheduler saying different things.
    return await asyncio.shield(change())


async def use_shipped(
    owner: CronScheduler | None, workflow_id: str, *, written_from: str | None = None
) -> Schedule | None:
    """Go back to the schedule in the workflow's text. None: it was in force."""
    live = _live(owner)

    async def change() -> Schedule | None:
        edits: WorkflowEdits = live.workflow_engine.edits
        async with edits.changing:
            own = _own(live, workflow_id)
            await asyncio.to_thread(check_schedule, own.cron, own.timezone)
            await _check_unchanged(edits, workflow_id, own, written_from)
            dropped = await edits.drop_schedule(workflow_id)
            apply(live, workflow_id)
        return dropped

    return await asyncio.shield(change())


def _in_force(engine: WorkflowEngine, workflow_id: str) -> WorkflowTriggerDef | None:
    wf = engine.get_workflow(workflow_id)
    return _cron(engine.triggers(wf)) if wf else None


def apply(owner: CronScheduler, workflow_id: str) -> None:
    """Move the workflow's job to the schedule now in force, or end it when there is
    none any more."""
    if managed(owner, workflow_id):
        return
    trigger, job = _in_force(owner.workflow_engine, workflow_id), _job(owner, workflow_id)
    cron = None
    if trigger is not None:
        try:
            cron = cron_trigger(trigger.cron, timezone=trigger.timezone)
        except Exception:  # noqa: BLE001 - the file's own, reported when the engine started
            logger.debug("Workflow %s: its schedule cannot run", sanitize_log(workflow_id))
    if trigger is None or cron is None:
        if job is not None:
            job.remove()
            logger.info("Workflow %s: has no schedule any more", sanitize_log(workflow_id))
        return
    if job is None:
        add_job(owner, owner.workflow_engine.get_workflow(workflow_id), trigger)
    elif repr(job.trigger) != repr(cron):
        owner.scheduler.reschedule_job(job.id, trigger=cron)
    else:
        return
    logger.info(
        "Workflow %s: schedule is now %s (%s)",
        sanitize_log(workflow_id),
        sanitize_log(trigger.cron),
        sanitize_log(trigger.timezone),
    )


# ─── More than one replica ───────────────────────────────────────────


def start_following(owner: CronScheduler) -> asyncio.Task[None] | None:
    return asyncio.create_task(follow(owner)) if _ha() and owner.workflow_engine else None


async def follow(owner: CronScheduler) -> None:
    """Keep putting in force what was set through another replica."""
    engine = owner.workflow_engine
    while True:
        await asyncio.sleep(HA_RECHECK_SECONDS)
        try:
            await engine.edits.reload()
            for wf in engine.list_workflows():
                await engine.texts.refresh(wf.id)
                apply(owner, wf.id)
        except Exception as error:  # noqa: BLE001 - it looks again in a few seconds
            logger.warning("Workflow schedules set elsewhere not read: %s", error)


async def due(owner: CronScheduler, workflow_id: str) -> bool:
    """Whether the job whose time has come starts a run on this replica."""
    if not _ha():
        return True
    if not _is_leader():
        return False
    engine, came_round = owner.workflow_engine, _job_time(owner, workflow_id)
    await engine.texts.refresh(workflow_id)
    await engine.edits.refresh(workflow_id)
    apply(owner, workflow_id)  # or `follow` did, meanwhile
    return came_round is not None and came_round == _job_time(owner, workflow_id)
