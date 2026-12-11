"""Which tool calls act OUTSIDE the platform.

The question an agent in ``shadow`` mode asks of every call
(``robothor.engine.agent_mode``): would this reach a person or write in an
external system? Four sources, one answer:

* ``OUTWARD_TOOLS`` -- core's own sends and external writes, built from the
  tool families in ``constants.py``.
* A plugin's ``outward`` entry in its ``genus.tools`` payload, validated at
  load like ``read_only`` (its own tools only, never a tool it also declared
  read-only).
* An MCP adapter's tool that its bundle did not declare read-only: it runs in
  another system by definition, and an unclassified write is the case shadow
  exists for.
* ``exec`` / ``execute_code``, per call: outward when the act/observe
  classifier calls the command a remote write (an HTTP POST/PUT/PATCH/DELETE,
  a body sent to a host). A local command, or a fetch, runs.

Anything else is not outward: reads, and the platform's own records (CRM,
memory, knowledge, notes and notifications between agents).
"""

from __future__ import annotations

import logging
from typing import Any

from robothor.engine.tools.constants import OUTWARD_TOOLS

logger = logging.getLogger(__name__)

__all__ = ["is_outward", "plugin_outward_tools"]

#: ``(plugin generation, names)``; read on every call a shadow run makes.
_plugin_cache: tuple[int, frozenset[str]] | None = None

_SHELL_TOOLS = frozenset({"exec", "execute_code"})


def plugin_outward_tools() -> frozenset[str]:
    """Plugin tools their own package declared outward. Never raises.

    A loader that cannot answer contributes nothing; the failure is not cached,
    so the next read tries again.
    """
    global _plugin_cache
    try:
        from robothor.plugins import load_plugins
        from robothor.plugins.loader import generation

        current = generation()
        if _plugin_cache is not None and _plugin_cache[0] == current:
            return _plugin_cache[1]
        names = frozenset(load_plugins(reserved_names=set()).outward)
        _plugin_cache = (current, names)
        return names
    except Exception as exc:  # noqa: BLE001 - one broken package is not an outage
        logger.warning("plugin outward classification unavailable: %s", exc)
        return frozenset()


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
    if name in _SHELL_TOOLS:
        from robothor.engine.act_observe import CHANGE, classify

        return classify(name, args or {}, frozenset()) == CHANGE
    if _adapter_route(name) is not None:
        from robothor.engine.tools.read_only import adapter_read_only_tools

        return name not in adapter_read_only_tools()
    return False
