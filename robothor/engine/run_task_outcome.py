"""Record an unsuccessful run's outcome on the CRM task it was started for.

The task's tags belong to whoever created or triaged it (an area, a case key,
an escalation marker), so the run's outcome tags are merged into them, in
order and once each, never written over them.

- failed / timed out: the task is re-opened to ``TODO`` so the work is retried.
- cancelled: only the tags change. A cancel is a graceful restart (which may
  resume the run), an operator's stop, or a workflow deciding the run could
  not be afforded; none of those asks for the task to be queued again.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from robothor.engine.models import RunStatus
from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from robothor.engine.models import AgentRun

logger = logging.getLogger(__name__)


def _outcome_tags(run: AgentRun) -> list[str]:
    if run.status == RunStatus.CANCELLED:
        return [run.agent_id, "cancelled"]
    return [run.agent_id, "failed", run.status.value]


def _current_tags(run: AgentRun) -> list[str] | None:
    """The task's tags, or None when the task cannot be read."""
    from robothor.crm.dal import get_task

    try:
        task = get_task(run.task_id, tenant_id=run.tenant_id) if run.task_id else None
    except Exception as e:  # noqa: BLE001 - recording the outcome must not fail the run
        logger.warning("Could not read task tags for run outcome: %s", sanitize_log(e))
        return None
    return None if task is None else list(task.get("tags") or [])


def record_unsuccessful_run(run: AgentRun, update_task: Any) -> None:
    """Merge the outcome tags into the task; re-open it unless the run was cancelled.

    When the task cannot be read its tags are left untouched: a failed or
    timed-out run still re-opens it, a cancelled run writes nothing.
    """
    current = _current_tags(run)
    fields: dict[str, Any] = {}
    if run.status != RunStatus.CANCELLED:
        fields["status"] = "TODO"
    if current is not None:
        merged = list(dict.fromkeys([*current, *_outcome_tags(run)]))
        if merged != current:
            fields["tags"] = merged
    if fields:
        update_task(run.task_id, tenant_id=run.tenant_id, **fields)
