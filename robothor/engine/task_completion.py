"""Whether a completed run closes its CRM task.

A completed turn is not always completed task work. The task stays open when:

- the worker's checklist still has pending items (the next one becomes the
  task's next action);
- the task row is already DONE or CANCELLED: the agent closed it itself, and
  its own resolution stands;
- the task row has a follow-up time in the future: the agent is waiting and
  the follow-up brings the task back;
- the last status the agent wrote to this task with ``update_task`` during the
  run hands it back (``TODO`` or ``REVIEW``). ``IN_PROGRESS`` alone is not a
  hold: the task protocol sets it before working a task, and it is the status
  a task must have to be resolved. An agent that is waiting sets a follow-up.

The follow-up time is read from the task row at finalize time, so it counts
however it was written. The status is read from the run's own tool calls: the
row's status cannot tell the agent's choice from the runtime's (an auto-task
starts IN_PROGRESS), and a write of the status the task already had leaves no
history row.

A completed run also takes off the failure tags an earlier failed run left on
the task. Every other tag stays.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun
    from robothor.engine.session import AgentSession

logger = logging.getLogger(__name__)

#: Tags that say a run failed. ``failed`` / ``timeout`` are written by the
#: finalizer for a failed or timed-out run, ``agent-failed`` when an
#: assignment's runs all failed. The run's agent id, written beside them, goes
#: only when one of these is there.
FAILURE_TAGS: frozenset[str] = frozenset({"failed", "timeout", "agent-failed"})

_CLOSED_STATUSES = frozenset({"DONE", "CANCELLED"})

#: Status writes that do not hold the task open: closing it, or the protocol's
#: "working on it" before the work.
_NOT_A_HOLD = frozenset({"DONE", "IN_PROGRESS"})


def capture_pending_items(run: AgentRun, session: AgentSession | None) -> None:
    if session is None:
        return
    todos = getattr(session, "todo_list", None)
    run.pending_task_items = [
        item.content.strip()
        for item in (getattr(todos, "items", None) or [])
        if item.status in {"pending", "in_progress"}
    ]


def keep_pending_task_open(run: AgentRun) -> bool:
    """Persist the next step; a completed turn is not completed task work."""
    if not run.pending_task_items or not run.task_id:
        return False
    from robothor.constants import DEFAULT_TENANT
    from robothor.crm import dal

    dal.set_next_action(
        task_id=run.task_id,
        next_action=("Continue: " + run.pending_task_items[0])[:500],
        agent=run.agent_id,
        by="runtime",
        tenant_id=run.tenant_id or DEFAULT_TENANT,
    )
    return True


def keep_completed_task_open(run: AgentRun) -> bool:
    """True when the completed run must not close its task (see the module doc).

    Clears the failure tags first. When the task cannot be read, the task is
    closed as before and its tags are left alone.
    """
    task = _read_task(run)
    if task is not None:
        _clear_failure_tags(run, task)
    if keep_pending_task_open(run):
        return True
    if task is None:
        return False
    if str(task.get("status") or "").upper() in _CLOSED_STATUSES:
        return True
    return _follow_up_pending(task.get("followUpAt")) or _agent_left_open(run)


def _read_task(run: AgentRun) -> dict[str, Any] | None:
    if not run.task_id:
        return None
    from robothor.constants import DEFAULT_TENANT
    from robothor.crm import dal

    try:
        return dal.get_task(run.task_id, tenant_id=run.tenant_id or DEFAULT_TENANT)
    except Exception as e:  # noqa: BLE001 - task bookkeeping must not fail a finished run
        logger.warning("Could not read task for run completion: %s", sanitize_log(e))
        return None


def _clear_failure_tags(run: AgentRun, task: dict[str, Any]) -> None:
    tags = list(task.get("tags") or [])
    if not run.task_id or not FAILURE_TAGS & set(tags):
        return
    drop = FAILURE_TAGS | {run.agent_id}
    kept = [t for t in tags if t not in drop]
    from robothor.constants import DEFAULT_TENANT
    from robothor.crm import dal

    try:
        dal.update_task(
            run.task_id,
            changed_by="engine",
            tenant_id=run.tenant_id or DEFAULT_TENANT,
            tags=kept,
        )
    except Exception as e:  # noqa: BLE001 - task bookkeeping must not fail a finished run
        logger.warning("Could not clear failure tags: %s", sanitize_log(e))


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


def _agent_left_open(run: AgentRun) -> bool:
    """True when the last status the agent wrote to this task hands it back."""
    from robothor.engine.wrapped_call import inner_call

    last: str | None = None
    for step in run.steps:
        if not step.tool_name:
            continue
        name, args = inner_call(step.tool_name, step.tool_input)
        if name != "update_task" or str(args.get("id") or "") != run.task_id:
            continue
        if "status" not in args or not _succeeded(step.tool_output):
            continue
        last = str(args.get("status") or "").upper()
    return last is not None and last not in _NOT_A_HOLD


def _succeeded(output: Any) -> bool:
    if not isinstance(output, dict) or "error" in output:
        return False
    ok = output.get("success")
    return bool(ok) and not (isinstance(ok, dict) and "error" in ok)
