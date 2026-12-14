"""Which tool calls act OUTSIDE the platform.

The question an agent in ``shadow`` mode asks of every call
(``robothor.engine.agent_mode``): would this reach a person or write in an
external system? Four sources, one answer:

* ``OUTWARD_TOOLS``: core's own sends and external writes, built from the tool
  families in ``constants.py``. A core tool is classified in the change that
  registers it.
* A plugin's ``outward`` entry in its ``genus.tools`` payload, validated at
  load like ``read_only`` (its own tools only, never a tool it also declared
  read-only), and taken from the same load that registers its handlers.
* An MCP adapter's tool that its bundle did not declare read-only: it runs in
  another system by definition.
* ``create_task`` / ``update_task``, per call: naming an agent
  (``assignedToAgent``) starts that agent's run on the task, so it is
  outward; a task naming no agent is a platform record.
* ``exec`` / ``execute_code``, per call, by the act/observe classifier: a
  remote write (an HTTP POST/PUT/PATCH/DELETE, a body sent to a host) is
  outward; a local command or a fetch runs. The classifier is not a sandbox:
  a command that reaches the network in a way it does not recognize still
  runs, so give a shadow agent a shell knowingly.

Anything else is not outward: reads, and the platform's own records (CRM,
memory, knowledge, notes and notifications between agents).
"""

from __future__ import annotations

from typing import Any

from robothor.engine.tools.constants import OUTWARD_TOOLS

__all__ = ["is_outward", "plugin_outward_tools"]

_SHELL_TOOLS = frozenset({"exec", "execute_code"})
_TASK_TOOLS = frozenset({"create_task", "update_task"})


def plugin_outward_tools() -> frozenset[str]:
    """Plugin tools their own package declared outward (see ``dispatch``)."""
    from robothor.engine.tools.dispatch import plugin_outward_tools as loaded

    return loaded()


def _adapter_route(name: str) -> str | None:
    """The MCP adapter serving ``name``, or None for a native tool."""
    try:
        from robothor.engine.tools import get_registry

        route = get_registry().get_adapter_route(name)
    except Exception:  # noqa: BLE001 - no registry means no adapters
        return None
    return route if isinstance(route, str) and route else None


def is_outward(name: str, args: dict[str, Any] | None) -> bool:
    """True when this call would act outside the platform."""
    if name in OUTWARD_TOOLS or name in plugin_outward_tools():
        return True
    if name in _TASK_TOOLS:
        return bool(str((args or {}).get("assignedToAgent") or "").strip())
    if name in _SHELL_TOOLS:
        from robothor.engine.act_observe import CHANGE, classify

        return classify(name, args or {}, frozenset()) == CHANGE
    if _adapter_route(name) is not None:
        from robothor.engine.tools.read_only import adapter_read_only_tools

        return name not in adapter_read_only_tools()
    return False
