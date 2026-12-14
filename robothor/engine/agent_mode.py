"""An agent's mode: whether it acts, only rehearses, or does not run.

An agent can be rehearsed beside today's work before it acts. One optional
mechanism, in the core:

``live``
    Today's behaviour, and the default when nothing is set.
``shadow``
    The agent runs as normal: it reasons, reads, and makes the platform's own
    records. A tool call that would act OUTSIDE the platform -- a message to a
    person, a write in an external system (``tools/outward.py``) -- is not
    executed. The call and its full arguments land on the run step like any
    other, with :func:`shadow_result` as its output, which is also what the
    model is told. Nothing in it can be read as success: run verification
    treats a shadow step as not done.
``off``
    The agent does not run. The run ends ``skipped`` with a reason that says
    so, and a workflow step that targets it reports that reason, never
    "completed".

Where the mode comes from, last word first:

1. ``.robothor/config.yaml`` in the workspace, under the agent's id, then
   under ``_all`` -- the operator's runtime override layer, read through the
   config layer's project loader. This is how a mode changes without a
   release. A file that cannot be read or parsed is ignored with a warning.
2. The manifest's ``mode`` (after fleet defaults, environment overrides and
   ``when:`` clauses).

and a run started inside another run is never less cautious than its parent
(``live`` < ``shadow`` < ``off``): a sub-agent of a shadow agent is in shadow
whatever its own manifest says, the same one-way rule as spawn permissions.

The run's mode lives in a context variable, so it reaches every tool call the
run makes -- direct, wrapped by ``tool_call``, or proxied from
``execute_code`` -- through the one dispatch gate (:func:`shadowed`), and it
is absent outside a run: a workflow ``tool`` step belongs to no agent and is
never held.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from robothor.engine.sanitize import sanitize_log

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from robothor.engine.models import AgentConfig, AgentRun

logger = logging.getLogger(__name__)

OFF = "off"
SHADOW = "shadow"
LIVE = "live"
#: Least to most cautious. A child run takes the later of its own and its parent's.
MODES: tuple[str, ...] = (LIVE, SHADOW, OFF)

#: What the model is told about a call it made in shadow. Stable text: agents
#: and reviewers read it, and it must never be mistaken for a success.
SHADOW_NOTE = (
    "Not executed: this agent is in shadow mode. The call and its arguments were "
    "recorded for review; nothing was sent or changed outside the platform. "
    "Do not say it was done."
)

#: The delivery status an ``off`` run carries from the start. Delivery and the
#: heartbeat ping read it and send nothing: switching an agent off makes it
#: quiet, it does not turn every trigger into a "Task incomplete" message.
OFF_DELIVERY_STATUS = "suppressed_off"

#: The delivery status a shadow run carries from the start when its reply is
#: held: the would-be text stays on the run (``output_text``) and nothing is
#: sent -- not by announce delivery, not as a channel reply.
SHADOW_DELIVERY_STATUS = "shadow"

#: :func:`reply_hold` answers. ``HOLD_REPLY``: the final reply is held.
#: ``HOLD_ALL``: the run is a conversation on a surface outside the platform,
#: so its streamed text and progress are held too.
HOLD_REPLY = "reply"
HOLD_ALL = "all"

#: Messaging platforms: a reply there goes to whoever wrote in.
_MESSAGING_TRIGGERS = frozenset({"telegram", "slack", "channel"})

_CURRENT: ContextVar[str | None] = ContextVar("genus_agent_mode", default=None)

_P = ParamSpec("_P")
_R = TypeVar("_R")


def normalize_mode(value: Any) -> str:
    """A manifest or override value as one of :data:`MODES`.

    Nothing set is ``live``. YAML reads a bare ``off`` as ``False``, which is
    ``off``. A value that names no mode runs in ``shadow``: whoever wrote it
    meant something other than the default, and the cautious mode that still
    runs is the one that cannot surprise anybody.
    """
    if value is None:
        return LIVE
    if value is False:
        return OFF
    text = str(value).strip().lower()
    if text in MODES:
        return text
    logger.warning("Unknown agent mode %r; running in shadow", sanitize_log(text[:40]))
    return SHADOW


def current_mode() -> str | None:
    """The mode of the run this task is executing, or None outside any run."""
    return _CURRENT.get()


def effective_mode(own: str, parent: str | None) -> str:
    """The more cautious of a run's own mode and the mode of the run around it."""
    if parent not in MODES:
        return own
    return max(own, parent, key=MODES.index)


@contextmanager
def mode_scope(mode: str | None) -> Iterator[None]:
    """Bind ``mode`` for the block and restore what was there on the way out."""
    token = _CURRENT.set(mode)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def mode_scoped(run: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
    """Give the caller back its own mode when ``run`` returns.

    A spawned sub-agent and a workflow's agent steps are awaited in the
    caller's task, so the mode a run sets for itself would otherwise outlive
    it: a live parent would carry on in its child's shadow, and the next
    workflow step would inherit the last one's.
    """

    @wraps(run)
    async def scoped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with mode_scope(_CURRENT.get()):
            return await run(*args, **kwargs)

    return scoped


def operator_mode(agent_id: str, workspace: Path | str | None) -> str | None:
    """The mode the operator's ``.robothor/config.yaml`` names for this agent, or None.

    Read through the config layer's project loader, the one every other
    project override comes from (cached on the file's mtime). A file it
    cannot read or parse counts as empty, with a warning, so a typo leaves
    every agent on its manifest's mode. The agent's own entry wins over
    ``_all``; an entry without a ``mode``, or with a blank one, names nothing.
    """
    if not workspace:
        return None
    from robothor.engine.config import _load_project_config

    project = _load_project_config(Path(workspace))
    if not isinstance(project, dict):
        logger.warning("Operator config is not a mapping; it sets no agent mode")
        return None
    for key in (agent_id, "_all"):
        entry = project.get(key)
        if entry is not None and not isinstance(entry, dict):
            logger.warning("Operator config entry %s is not a mapping; ignored", sanitize_log(key))
        elif entry is not None and entry.get("mode") is not None:
            return normalize_mode(entry["mode"])
    return None


def resolve_mode(config: AgentConfig, workspace: Path | str | None) -> str:
    """This agent's own mode: the operator's override, else the manifest's."""
    return operator_mode(config.id, workspace) or normalize_mode(getattr(config, "mode", None))


async def enter_run_mode(config: AgentConfig, workspace: Path | str | None) -> str:
    """Resolve and bind the mode of the run that is starting; return it.

    Resolves off the event loop (the config layer stats the override file),
    then binds the result in THIS task (a binding made inside ``to_thread``
    would not come back).
    """
    own = await asyncio.to_thread(resolve_mode, config, workspace)
    mode = effective_mode(own, _CURRENT.get())
    _CURRENT.set(mode)
    if mode != LIVE:
        logger.info("Agent %s runs in %s mode", sanitize_log(config.id), mode)
    return mode


def not_run(
    agent_id: str,
    message: str,
    trigger_type: Any,
    trigger_detail: str | None,
    tenant_id: str,
) -> AgentRun:
    """The run an ``off`` agent returns: skipped, and saying why."""
    from robothor.engine.models import RunStatus
    from robothor.engine.session import AgentSession

    session = AgentSession(agent_id, trigger_type, trigger_detail, tenant_id)
    session.start("", message, [])
    run = session.run
    run.status = RunStatus.SKIPPED
    run.error_message = f"Not run: agent '{agent_id}' is switched off (mode: off)"
    run.completed_at = datetime.now(UTC)
    run.delivery_status = OFF_DELIVERY_STATUS
    run.agent_mode = OFF
    logger.info("Agent %s not run: mode is off", sanitize_log(agent_id))
    return run


def shadow_result(name: str) -> dict[str, Any]:
    """What a shadowed call returns, to the model and onto the step."""
    return {"shadow": True, "recorded": True, "executed": False, "tool": name, "note": SHADOW_NOTE}


def shadowed(name: str, args: dict[str, Any], *, agent_id: str = "") -> dict[str, Any] | None:
    """The shadow result when this call must not run, else None.

    Called once per dispatched call, after the gates that can refuse it and
    before anything is reserved or run, so a shadow call is one that would
    otherwise have happened.
    """
    if _CURRENT.get() != SHADOW:
        return None
    from robothor.engine.tools.outward import is_outward

    if not is_outward(name, args):
        return None
    logger.info(
        "Shadow: %s by %s recorded, not executed",
        sanitize_log(name),
        sanitize_log(agent_id or "<unknown>"),
    )
    return shadow_result(name)


def reply_hold(mode: str, trigger_type: Any, user_role: str, user_id: str) -> str | None:
    """Whether a run's own reply is held, and how much of it.

    THE LINE. In shadow, nothing the agent says reaches a person outside the
    platform. The one exception is a signed-in person talking to the agent in
    the platform's own chat (a ``webchat`` turn that is not a service caller):
    they are inside the platform and are the one rehearsing it, so they see
    the reply. Everything else is held:

    * a messaging platform (Telegram, Slack, any plugin channel) and a service
      caller on the chat API -- reply, streamed text and progress
      (:data:`HOLD_ALL`);
    * every other run (scheduled, hook, workflow, manual, webhook, ...) -- its
      delivery (:data:`HOLD_REPLY`). Such a run streams only to an
      authenticated caller inside the platform, when it has one: the IDE
      integration or the CLI that started it.
    """
    if mode != SHADOW:
        return None
    trigger = str(getattr(trigger_type, "value", trigger_type))
    if trigger == "webchat":
        from robothor.engine.run_identity import _is_service_caller

        return HOLD_ALL if _is_service_caller(user_role, user_id) else None
    return HOLD_ALL if trigger in _MESSAGING_TRIGGERS else HOLD_REPLY


def reply_held(run: Any) -> bool:
    """True for a run whose reply must not be sent: a held shadow run (see
    :func:`reply_hold`), or an ``off`` run, which has nothing to say."""
    return getattr(run, "delivery_status", None) in (
        SHADOW_DELIVERY_STATUS,
        OFF_DELIVERY_STATUS,
    )


def apply_run_hold(
    session: Any,
    mode: str,
    trigger_type: Any,
    actor: tuple[str, str],
    callbacks: tuple[Any, ...],
) -> tuple[Any, ...]:
    """Stamp mode/delivery status on ``session.run`` and silence streams if held."""
    user_id, user_role = actor
    hold = reply_hold(mode, trigger_type, user_role, user_id)
    session.run.delivery_status = SHADOW_DELIVERY_STATUS if hold else None
    session.run.agent_mode = mode
    return (None,) * len(callbacks) if hold == HOLD_ALL else callbacks
