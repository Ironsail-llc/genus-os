"""Whether a completed run closes its CRM task.

The finalizer reads the task row once (:func:`read_run_task`) and passes it on.
A completed turn is not always completed task work. The task stays open when:

- the task row is already DONE or CANCELLED: the agent closed it itself, and
  its own resolution stands; nothing more is written onto it;
- the run is a sub-agent's: the task it carries is its parent's;
- the engine stopped the run early, even if it returned a closing summary;
- the worker's checklist still has pending items (the next one becomes the
  task's next action);
- a worker reported unfinished work for this exact task and parent run;
- the task row has a follow-up time in the future at finalize time: the agent
  is waiting and the follow-up brings the task back.

Nothing else holds the task open. A status the agent wrote (``TODO``,
``REVIEW``, ``IN_PROGRESS``) is not a hold: without a future follow-up nothing
would ever start the agent on that task again. The follow-up time is read from
the task row, so it counts however it was written, and one that was cleared or
has passed by finalize time does not count.

Closing goes through :func:`close_run_task`, which moves a ``TODO`` task to
``IN_PROGRESS`` first: the DAL resolves only ``IN_PROGRESS`` / ``REVIEW``
tasks, so an assigned or re-opened task the run never touched used to stay
``TODO`` with its resolve refused. A task that requires a human is not moved.

An uninterrupted run takes off the failure tags an earlier failed run left on
the task. Every other tag stays.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun, SpawnContext, TaskDelegation
    from robothor.engine.session import AgentSession

logger = logging.getLogger(__name__)

#: Tags that say a run failed. ``failed`` / ``timeout`` are written by the
#: finalizer for a failed or timed-out run, ``cancelled`` for a cancelled one,
#: ``agent-failed`` when an assignment's runs all failed. The run's agent id,
#: written beside them, goes only when one of these is there.
FAILURE_TAGS: frozenset[str] = frozenset({"failed", "timeout", "cancelled", "agent-failed"})

_CLOSED_STATUSES = frozenset({"DONE", "CANCELLED"})


def _stopped(run: AgentRun) -> bool:
    """A worker can fail outright or reach a limit and return a closing summary."""
    from robothor.engine.models import RunStatus

    if run.status == RunStatus.COMPLETED:
        return bool(run.budget_exhausted or run.error_message)
    return run.status in {RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED}


def capture_pending_items(
    run: AgentRun, session: AgentSession | None, spawn_context: SpawnContext | None = None
) -> None:
    if session is not None:
        todos = getattr(session, "todo_list", None)
        run.pending_task_items = [
            item.content.strip()
            for item in (getattr(todos, "items", None) or [])
            if item.status in {"pending", "in_progress"}
        ]
    # Publish before returning to the parent. Writing the task's next action
    # happens asynchronously and may race the parent's own finalization.
    if spawn_context is not None and (run.pending_task_items or _stopped(run)):
        owner = worker_delegation(run, spawn_context)
        if owner is not None:
            owner.pending = True


def worker_delegation(run: AgentRun, context: SpawnContext) -> TaskDelegation | None:
    """Only a direct worker on this assignment may set or report its hold."""
    owner = context.delegation
    if (
        owner is not None
        and run.parent_run_id == context.parent_run_id == owner.run_id
        and run.tenant_id == owner.tenant_id
        and run.task_id == context.parent_task_id == owner.task_id
    ):
        return owner
    return None


def with_delegation(
    session: AgentSession, scratchpad: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Save only the host's pending assignment. No worker prose or new authority."""
    run = getattr(session, "run", None)
    if run is None or not has_pending_delegation(run):
        return scratchpad
    return {
        **(scratchpad or {}),
        "_pending_delegation": [run.id, run.tenant_id, run.agent_id, run.task_id],
    }


def current_assignment(
    cursor: Any, previous_id: str, tenant_id: str, saved: object
) -> tuple[str, str, int] | None:
    """A pending marker can identify a binding but only current records authorize it."""
    cursor.execute(
        """
        SELECT r.agent_id, r.task_id::text AS task_id,
               (extract(epoch FROM t.updated_at) * 1000000)::bigint AS revision
          FROM agent_runs r JOIN crm_tasks t ON t.id = r.task_id AND t.tenant_id = r.tenant_id
         WHERE r.id = %s AND r.tenant_id = %s AND r.parent_run_id IS NULL
           AND t.assigned_to_agent = r.agent_id AND t.deleted_at IS NULL
           AND t.status IN ('TODO', 'IN_PROGRESS', 'REVIEW') AND NOT t.requires_human
           AND NOT EXISTS (
               SELECT 1 FROM crm_task_history h
                WHERE h.task_id = t.id AND h.tenant_id = t.tenant_id
                  AND h.created_at >= r.created_at
                  AND (h.from_status = 'DONE' OR h.to_status = 'DONE')
                  AND h.from_status IS DISTINCT FROM h.to_status
           )
        """,
        (previous_id, tenant_id),
    )
    row = cursor.fetchone()
    if not row or saved != [previous_id, tenant_id, row["agent_id"], row["task_id"]]:
        return None
    return row["agent_id"], row["task_id"], row["revision"]


def delegation_revision(run: AgentRun) -> int | None:
    """Pin the still-open assignment at finalization, after any model or tool calls."""
    from psycopg2.extras import RealDictCursor

    from robothor.db.connection import get_connection

    prior = run.resume_from_run_id
    if not prior:
        return None
    binding = [prior, run.tenant_id, run.agent_id, run.task_id]
    with get_connection(read_only=True) as conn:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        assignment = current_assignment(cur, prior, run.tenant_id, binding)
    return assignment[2] if assignment else None


def restore_delegation(run: AgentRun, previous_id: str, scratchpad: dict[str, Any]) -> None:
    """A checkpoint may hold an assigned task open. It cannot assign a task."""
    from robothor.engine.models import TaskDelegation

    if "_pending_delegation" not in scratchpad:
        return
    saved = scratchpad.pop("_pending_delegation")
    if not run.task_id or saved != [previous_id, run.tenant_id, run.agent_id, run.task_id]:
        raise ValueError("pending assignment does not match the resumed run")
    run.delegation = TaskDelegation(run.id, run.tenant_id, run.task_id, pending=True)


def has_pending_delegation(run: AgentRun) -> bool:
    owner = getattr(run, "delegation", None)
    return (
        owner is not None
        and owner.pending is True
        and (run.id, run.tenant_id, run.task_id) == (owner.run_id, owner.tenant_id, owner.task_id)
    )


def handed_off(run: AgentRun) -> bool:
    """Do not finalize an assignment after another agent or a person took it.

    The run was started for the task, and may hand it on (assign another
    agent, or ask for a person); its end then neither closes nor reopens it.
    """
    # Restart changes the trigger detail. Ownership can change again after
    # the checkpoint was admitted, even during the final model call.
    resumed = bool(run.resume_from_run_id)
    if not run.task_id or (not resumed and run.trigger_detail != "crm:task.assigned"):
        return False
    from robothor.constants import DEFAULT_TENANT
    from robothor.crm import dal

    task = dal.get_task(run.task_id, tenant_id=run.tenant_id or DEFAULT_TENANT)
    if task is None:
        return resumed
    if resumed and str(task.get("status") or "").upper() in _CLOSED_STATUSES:
        return True
    return task.get("assignedToAgent") != run.agent_id or bool(task.get("requiresHuman"))


def finalization_revision(run: AgentRun) -> tuple[bool, int | None]:
    """Check handoff first, then pin an open resumed delegation."""
    # A worker reports its outcome to the owner. Its background finalizer
    # must never race the owner by reopening or retagging the shared task.
    if run.parent_run_id or handed_off(run):
        return False, None
    if run.resume_from_run_id and has_pending_delegation(run):
        revision = delegation_revision(run)
        return revision is not None, revision
    return True, None


def keep_pending_task_open(run: AgentRun) -> bool:
    """Persist the next step; a completed turn is not completed task work."""
    if not run.pending_task_items or not run.task_id:
        return False
    from robothor.crm import dal

    dal.set_next_action(
        task_id=run.task_id,
        next_action=("Continue: " + run.pending_task_items[0])[:500],
        agent=run.agent_id,
        by="runtime",
        tenant_id=_tenant(run),
    )
    return True


def read_run_task(run: AgentRun) -> dict[str, Any] | None:
    """The run's task row, or None when there is none or it cannot be read."""
    if not run.task_id:
        return None
    from robothor.crm import dal

    try:
        return dal.get_task(run.task_id, tenant_id=_tenant(run))
    except Exception as e:  # noqa: BLE001 - task bookkeeping must not fail a finished run
        logger.warning("Could not read task for run completion: %s", sanitize_log(e))
        return None


def keep_completed_task_open(
    run: AgentRun, task: dict[str, Any] | None, *, expected_rev: int | None = None
) -> bool:
    """True when the completed run must not close ``task`` (see the module doc).

    A stopped turn neither resolves work nor clears failure tags. Without a
    current row, it can only leave the task alone.
    """
    if run.parent_run_id:
        return True
    if _stopped(run):
        _note_interrupted_work(run, task, expected_rev)
        return True
    if task is not None:
        if str(task.get("status") or "").upper() in _CLOSED_STATUSES:
            return True
        _record_progress(run, task, expected_rev)
    if expected_rev is not None:
        # A recovered delegation remains open, including when a concurrent edit won.
        return True
    if keep_pending_task_open(run):
        return True
    if has_pending_delegation(run):
        # A worker can fail before it has a checklist to pass back. Never
        # replace a recorded next step or follow-up with this fallback.
        _note_interrupted_work(run, task, expected_rev)
        return True
    return task is not None and _follow_up_pending(task.get("followUpAt"))


def close_run_task(run: AgentRun, task: dict[str, Any] | None, *, resolution: str) -> Any:
    """Resolve the run's task, moving it from ``TODO`` to ``IN_PROGRESS`` first.

    A task that requires a human is not moved: the DAL refuses the resolve for
    it, and the task stays ``TODO`` instead of stranded ``IN_PROGRESS``.
    """
    from robothor.crm import dal

    task_id = run.task_id
    if not task_id:
        return None
    tenant_id = _tenant(run)
    if (
        task is not None
        and str(task.get("status") or "").upper() == "TODO"
        and not task.get("requiresHuman")
    ):
        dal.update_task(task_id, status="IN_PROGRESS", changed_by="engine", tenant_id=tenant_id)
    result = dal.resolve_task(
        task_id, resolution=resolution, agent_id=run.agent_id, tenant_id=tenant_id
    )
    if isinstance(result, dict) and result.get("error"):
        logger.warning(
            "Run task %s was not closed: %s",
            sanitize_log(task_id),
            sanitize_log(result["error"]),
        )
    return result


def _tenant(run: AgentRun) -> str:
    from robothor.constants import DEFAULT_TENANT

    return run.tenant_id or DEFAULT_TENANT


def _note_interrupted_work(
    run: AgentRun, task: dict[str, Any] | None, expected_rev: int | None
) -> None:
    """Leave the owner a verification step, without overwriting a plan or retrying an action."""
    if (
        not run.task_id
        or not task
        or task.get("status") not in {"TODO", "IN_PROGRESS", "REVIEW"}
        or task.get("assignedToAgent") != run.agent_id
        or task.get("requiresHuman")
        or task.get("nextAction")
        or task.get("nextActionAgent")
        or _follow_up_pending(task.get("followUpAt"))
    ):
        return
    if expected_rev is None:
        # Match the DAL's exact microsecond revision. A concurrent edit wins.
        stamp = task.get("updatedAt")
        if not stamp:
            return
        written = datetime.fromisoformat(stamp)
        if written.tzinfo is None:
            return
        expected_rev = (written - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
    from robothor.crm import dal

    step = "Verify the interrupted run's actions before continuing this task."
    if run.pending_task_items:
        step += " Next step is " + run.pending_task_items[0]
    dal.update_task(
        run.task_id,
        changed_by="engine",
        tenant_id=_tenant(run),
        expected_rev=expected_rev,
        next_action=step[:500],
        next_action_agent=run.agent_id,
    )


def _record_progress(run: AgentRun, task: dict[str, Any], expected_rev: int | None) -> None:
    """Keep tag cleanup and a resumed parent's next step on the same revision."""
    if not run.task_id:
        return
    fields: dict[str, Any] = {}
    tags = list(task.get("tags") or [])
    if FAILURE_TAGS.intersection(tags):
        drop = FAILURE_TAGS | {run.agent_id}
        fields["tags"] = [t for t in tags if t not in drop]
    if expected_rev is not None and run.pending_task_items:
        fields["next_action"] = ("Continue: " + run.pending_task_items[0])[:500]
        fields["next_action_agent"] = run.agent_id
    if not fields:
        return
    from robothor.crm import dal

    try:
        if expected_rev is not None:
            fields["expected_rev"] = expected_rev
        dal.update_task(run.task_id, changed_by="engine", tenant_id=_tenant(run), **fields)
    except Exception as e:  # noqa: BLE001 - task bookkeeping must not fail a finished run
        logger.warning("Could not record task progress: %s", sanitize_log(e))


def _follow_up_pending(value: Any) -> bool:
    """True when ``value`` is a follow-up time still in the future."""
    if not value:
        return False
    try:
        when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when > datetime.now(UTC)
