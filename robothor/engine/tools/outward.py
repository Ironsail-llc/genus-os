"""Which tool calls act OUTSIDE the platform.

The question an agent in ``shadow`` mode asks of every call
(``robothor.engine.agent_mode``): would this reach a person or write in an
external system? Four sources, one answer:

* ``OUTWARD_TOOLS`` -- core's own sends and external writes, built from the
  tool families in ``constants.py`` -- and ``PENDING_OUTWARD_TOOLS``, core
  tools classified before they are registered, counted only once they are.
* A plugin's ``outward`` entry in its ``genus.tools`` payload, validated at
  load like ``read_only`` (its own tools only, never a tool it also declared
  read-only).
* An MCP adapter's tool that its bundle did not declare read-only: it runs in
  another system by definition, and an unclassified write is the case shadow
  exists for.
* ``exec`` / ``execute_code``, per call: outward when the command pushes,
  writes through the code host's CLI, opens a remote shell or copy, sends mail
  or makes a Python request with a body (``_OUTWARD_SHELL``), or when the
  act/observe classifier calls it a remote write (an HTTP POST/PUT/PATCH/
  DELETE, a body sent to a host). A local command, or a fetch, runs. This is a
  recognizer, not a sandbox: a script that reaches the network in a way no
  pattern names still runs, so give a shadow agent a shell knowingly.

Anything else is not outward: reads, and the platform's own records (CRM,
memory, knowledge, notes and notifications between agents).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from robothor.engine.tools.constants import OUTWARD_TOOLS, PENDING_OUTWARD_TOOLS

logger = logging.getLogger(__name__)

__all__ = ["is_outward", "plugin_outward_tools"]

#: ``(plugin generation, names)``; read on every call a shadow run makes.
_plugin_cache: tuple[int, frozenset[str]] | None = None

_SHELL_TOOLS = frozenset({"exec", "execute_code"})

#: Shell and Python sends that carry no HTTP verb, so the act/observe
#: classifier (an advisory, biased toward "neither") does not see them: a push,
#: a write through the code host's CLI, a remote shell or copy, mail, and a
#: Python request with a body. Matched on the call's text before the classifier.
_OUTWARD_SHELL = re.compile(
    r"\bgit\b[^\n;|&]*\spush\b"
    r"|\bgh\s+(?:pr|issue|release|repo|gist|label|workflow|run|secret|variable)\s+"
    r"(?:create|comment|edit|merge|close|reopen|review|delete|ready|lock|unlock|transfer"
    r"|upload|fork|rename|archive|set|run|cancel|rerun|enable|disable)\b"
    r"|\bgh\s+api\b[^\n;|&]*\s(?:-X|--method|-f|-F|--field|--raw-field|--input)\b"
    r"|(?:^|[\n;&|(`]|\$\()\s*(?:sudo\s+)?"
    r"(?:ssh|scp|sftp|rsync|sendmail|mailx?|mutt|msmtp|nc|ncat|telnet)(?=\s|$)"
    r"|\b\w+\s+(?:gmail|mail|chat|calendar)\s+(?:send|reply|create|post|update|delete|respond)\b"
    r"|\bsmtplib\b|\bftplib\b|\bparamiko\b"
    r"|\bRequest\s*\([^)]*\bdata\s*="
    r"|\burlopen\s*\([^)]*,\s*(?:data\s*=\s*)?[\w\"'b]",
    re.IGNORECASE,
)


def _shell_text(args: dict[str, Any]) -> str:
    return " ".join(str(v) for v in args.values() if isinstance(v, str | int | float))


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


def _registered(name: str) -> bool:
    """Whether a handler exists for ``name`` (core's or a plugin's)."""
    try:
        from robothor.engine.tools.dispatch import _get_handlers

        return name in _get_handlers()
    except Exception:  # noqa: BLE001 - cannot tell: hold it, the cautious answer
        return True


def is_outward(name: str, args: dict[str, Any] | None) -> bool:
    """True when this call would act outside the platform."""
    if name in OUTWARD_TOOLS or name in plugin_outward_tools():
        return True
    if name in PENDING_OUTWARD_TOOLS:
        return _registered(name)
    if name in _SHELL_TOOLS:
        from robothor.engine.act_observe import CHANGE, classify

        if _OUTWARD_SHELL.search(_shell_text(args or {})):
            return True
        return classify(name, args or {}, frozenset()) == CHANGE
    if _adapter_route(name) is not None:
        from robothor.engine.tools.read_only import adapter_read_only_tools

        return name not in adapter_read_only_tools()
    return False
