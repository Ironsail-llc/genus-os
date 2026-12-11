"""An agent's mode: whether it acts, only rehearses, or does not run.

Every new agent should run beside today's work before it is trusted to act.
One mechanism, in the core, for all of them:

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
   under ``_all`` -- the operator's runtime override layer, re-read when the
   file changes. This is how a mode changes without a release.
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


#: What :func:`_read_operator_file` returns for a file that exists but cannot
#: be used: unreadable, not YAML, or not a mapping of agent ids to entries.
_UNREADABLE = object()


def _read_operator_file(workspace: Path | str) -> Any:
    """The operator's ``.robothor/config.yaml``, read from disk now.

    Deliberately NOT the config layer's cached loader: that one is keyed on
    the file's mtime, and on a host bind mount new content is visible while
    ``st_mtime`` lags by over a minute (two edits in one tick look like none).
    The mode is the only stop between an agent and the outside world, so a
    switch must take effect on the next run. The file is tiny; it is read once
    per run (:func:`enter_run_mode`).

    Returns the mapping, ``None`` when there is no file, or :data:`_UNREADABLE`.
    """
    path = Path(workspace) / ".robothor" / "config.yaml"
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.error("Operator config unreadable (%s); agents run in shadow", type(exc).__name__)
        return _UNREADABLE
    try:
        import yaml

        data = yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001 - any parse failure is the same answer
        logger.error("Operator config is not YAML (%s); agents run in shadow", type(exc).__name__)
        return _UNREADABLE
    if data is None:
        return {}
    if not isinstance(data, dict):
        logger.error("Operator config is not a mapping; agents run in shadow")
        return _UNREADABLE
    return data


def _operator_override(agent_id: str, workspace: Path | str | None) -> tuple[str | None, bool]:
    """``(mode the operator file names or None, whether the file is unusable)``."""
    if not workspace:
        return None, False
    project = _read_operator_file(workspace)
    if project is None:
        return None, False
    if project is _UNREADABLE:
        return None, True
    for key in (agent_id, "_all"):
        entry = project.get(key)
        if entry is None:
            continue
        if not isinstance(entry, dict):
            logger.error("Operator config entry is not a mapping; this agent runs in shadow")
            return None, True
        if "mode" in entry:
            return normalize_mode(entry["mode"]), False
    return None, False


def operator_mode(agent_id: str, workspace: Path | str | None) -> str | None:
    """The mode the operator's ``.robothor/config.yaml`` names, or None.

    The agent's own entry wins over ``_all``. Read fresh from disk (see
    :func:`_read_operator_file`); an unusable file answers ``shadow``.
    """
    mode, unusable = _operator_override(agent_id, workspace)
    return SHADOW if unusable else mode


def resolve_mode(config: AgentConfig, workspace: Path | str | None) -> str:
    """This agent's own mode: the operator's override, else the manifest's.

    An operator file that exists but cannot be used fails cautious, the rule
    an unknown mode value already follows: the agent runs in ``shadow``, or
    stays ``off`` if its manifest says so. It is never loosened to live.
    """
    manifest = normalize_mode(getattr(config, "mode", None))
    mode, unusable = _operator_override(config.id, workspace)
    if unusable:
        return effective_mode(manifest, SHADOW)
    return mode or manifest


async def enter_run_mode(config: AgentConfig, workspace: Path | str | None) -> str:
    """Resolve and bind the mode of the run that is starting; return it.

    Reads the override file off the event loop, then binds the result in THIS
    task (a binding made inside ``to_thread`` would not come back).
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
    """True for a run whose reply must not be sent (see :func:`reply_hold`)."""
    return getattr(run, "delivery_status", None) == SHADOW_DELIVERY_STATUS
