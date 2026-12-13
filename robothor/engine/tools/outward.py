"""Which tool calls act OUTSIDE the platform.

The question an agent in ``shadow`` mode asks of every call
(``robothor.engine.agent_mode``): would this reach a person or write in an
external system? Four sources, one answer:

* ``OUTWARD_TOOLS`` -- core's own sends and external writes, built from the
  tool families in ``constants.py`` -- and ``PENDING_OUTWARD_NAMES``, core
  tools classified before they are registered, counted only once they are.
* A plugin's ``outward`` entry in its ``genus.tools`` payload, validated at
  load like ``read_only`` (its own tools only, never a tool it also declared
  read-only).
* An MCP adapter's tool that its bundle did not declare read-only: it runs in
  another system by definition, and an unclassified write is the case shadow
  exists for.
* ``exec`` / ``execute_code``, per call: outward when the command pushes,
  writes through the code host's CLI, opens a remote shell or copy, sends mail
  or makes a Python request with a body (``_shell_sends``), or when the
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

from robothor.engine.tools.constants import OUTWARD_TOOLS, PENDING_OUTWARD_NAMES

logger = logging.getLogger(__name__)

__all__ = ["is_outward", "plugin_outward_tools"]

#: ``(plugin generation, names)``; read on every call a shadow run makes.
_plugin_cache: tuple[int, frozenset[str]] | None = None

_SHELL_TOOLS = frozenset({"exec", "execute_code"})

#: Task writes that start an agent when they name one as the assignee: the
#: CRM publishes ``task.assigned`` and the assignee's hook runs it in its own
#: mode. Outward only with an agent assignee; otherwise an internal record.
_ASSIGNING_TOOLS = frozenset({"create_task", "update_task"})

#: Shell and Python sends that carry no HTTP verb, so the act/observe
#: classifier (an advisory, biased toward "neither") does not see them: a push,
#: a write through the code host's CLI, a remote shell or copy, mail, and a
#: Python request with a body. Read as TOKENS rather than one regular
#: expression, for two reasons: the list spelling a snippet uses
#: (``subprocess.run(["git", "push"])``) separates the words with quotes and
#: commas, and every pattern here runs on model-written text, so each one is
#: linear in its input.
_SEGMENTS = re.compile(r"[;&|\n]+")
_TOKENS = re.compile(r"[^\s\"',\[\]()`]+")
_LIST_HEAD = re.compile(r"\[\s*[\"']([^\"'\s]+)[\"']")
_PY_REQUEST = re.compile(r"\b(?:Request|urlopen)\s*\(")
_WRAPPERS = frozenset({"sudo", "env", "timeout", "nohup", "xargs", "exec", "command", "time"})
_REMOTE_PROGRAMS = frozenset(
    {
        "ssh",
        "scp",
        "sftp",
        "rsync",
        "sendmail",
        "mail",
        "mailx",
        "mutt",
        "msmtp",
        "nc",
        "ncat",
        "telnet",
    }
)
_GH_GROUPS = frozenset(
    {"pr", "issue", "release", "repo", "gist", "label", "workflow", "run", "secret", "variable"}
)
_GH_VERBS = frozenset(
    {
        "create", "comment", "edit", "merge", "close", "reopen", "review", "delete", "ready",
        "lock", "unlock", "transfer", "upload", "fork", "rename", "archive", "set", "run",
        "cancel", "rerun", "enable", "disable",
    }
)  # fmt: skip
_GH_API_WRITE_FLAGS = frozenset({"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"})
_MAIL_SURFACES = frozenset({"gmail", "mail", "chat", "calendar"})
_MAIL_VERBS = frozenset({"send", "reply", "create", "post", "update", "delete", "respond"})
_PY_SENDERS = ("smtplib", "ftplib", "paramiko")


def _program(token: str) -> str:
    return token.rsplit("/", 1)[-1].lower()


def _segment_sends(segment: str) -> bool:
    """One command (or one line of a snippet): does it send?"""
    tokens = _TOKENS.findall(segment)
    names = [_program(t) for t in tokens]
    first = 0
    while first < len(names) and (names[first] in _WRAPPERS or "=" in tokens[first]):
        first += 1
    heads = {names[first]} if first < len(names) else set()
    heads |= {_program(head) for head in _LIST_HEAD.findall(segment)}
    if heads & _REMOTE_PROGRAMS:
        return True
    if "git" in names and "push" in names[names.index("git") + 1 :]:
        return True
    for i, name in enumerate(names):
        after = names[i + 1 : i + 3]
        if name == "gh" and len(after) == 2 and after[0] in _GH_GROUPS and after[1] in _GH_VERBS:
            return True
        if name == "gh" and after[:1] == ["api"] and _GH_API_WRITE_FLAGS & set(tokens[i + 2 :]):
            return True
        if i and name in _MAIL_SURFACES and after[:1] and after[0] in _MAIL_VERBS:
            return True
    return False


def _shell_sends(text: str) -> bool:
    if any(sender in text for sender in _PY_SENDERS):
        return True
    if _PY_REQUEST.search(text) and "data" in text:
        return True
    return any(_segment_sends(segment) for segment in _SEGMENTS.split(text))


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
    if name in PENDING_OUTWARD_NAMES:
        return _registered(name)
    if name in _ASSIGNING_TOOLS:
        return bool(str((args or {}).get("assignedToAgent") or "").strip())
    if name in _SHELL_TOOLS:
        from robothor.engine.act_observe import CHANGE, classify

        if _shell_sends(_shell_text(args or {})):
            return True
        return classify(name, args or {}, frozenset()) == CHANGE
    if _adapter_route(name) is not None:
        from robothor.engine.tools.read_only import adapter_read_only_tools

        return name not in adapter_read_only_tools()
    return False
