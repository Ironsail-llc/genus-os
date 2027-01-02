"""Is a person waiting on this model call? What a gateway is told.

An inference endpoint may declare the request header its gateway reads for a
service class (``service_class`` in ``endpoints.py``). This module answers the
question that header carries, for whatever the current task is doing.

The execution lane (``lanes.py``) answers most of it: a person's turn and the
sub-agents and plan steps inside it run in the interactive lane, a workflow or
a detached task takes the background one, and work still running after its turn
ended is background. The lane is about slots, though, and a nested run rides on
its parent's whatever started it. :func:`enter_run` marks the runs where that
differs from someone waiting:

* a benchmark run, whatever its trigger, and every run inside it;
* a run with a system trigger started from a person's turn, such as a room's
  scheduled update;
* a channel wake, which holds an interactive slot but reads what the fleet
  posted: nobody asked for it.

A task continued after a repair marks itself: it carries the owner's trigger,
and the owner is not waiting.

Work that never said which lane it is in counts as background, as it does for
the lanes. Nearly all of it is maintenance (memory extraction, consolidation,
the curator), and calling that interactive would silently keep it level with
people. The few places a person waits outside a run say so themselves with
``in_lane(Lane.INTERACTIVE)``.
"""

from __future__ import annotations

from contextvars import ContextVar
from enum import StrEnum
from typing import Any

from robothor.engine.agent_priority import _INTERACTIVE_TRIGGERS
from robothor.engine.lanes import is_interactive
from robothor.engine.models import TriggerType


class ServiceClass(StrEnum):
    INTERACTIVE = "interactive"
    BACKGROUND = "background"


#: Triggers that say nothing against someone waiting: a person's own, and a
#: sub-agent, which is waited on exactly when its parent is.
_MAY_BE_WAITED_ON = (_INTERACTIVE_TRIGGERS - {TriggerType.CHANNEL_EVENT}) | {TriggerType.SUB_AGENT}

#: Set for a run nobody waits for, and inherited by everything it starts.
#: ``model_registry.run_scoped`` gives a parent its own value back.
unattended_run: ContextVar[bool] = ContextVar("unattended_run", default=False)


def enter_run(trigger_type: Any, agent_config: Any) -> None:
    """Mark the current task when the run it starts has nobody waiting on it."""
    from robothor.engine.run_context import in_benchmark_run

    if (
        trigger_type not in _MAY_BE_WAITED_ON
        or in_benchmark_run()
        or getattr(agent_config, "is_benchmark", False) is True
    ):
        unattended_run.set(True)


def current_service_class() -> ServiceClass:
    """The service class of the work the current task is doing."""
    if is_interactive() and not unattended_run.get():
        return ServiceClass.INTERACTIVE
    return ServiceClass.BACKGROUND
