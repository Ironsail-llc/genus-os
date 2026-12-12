"""A task's tags: how an edit applies to them, and which ones the engine owns.

Some tags are read back by the engine itself: ``escalation`` marks a task one
agent handed to another, and ``case:<key>`` is how a repeat escalation finds the
open task for the same case. An agent rewriting a task's tag list must not
silently drop those, so :func:`apply_tag_edit` keeps any engine-owned tag the
task already carries unless the caller explicitly allows dropping it.

This is the one place the engine-owned set is defined. Code that writes or
matches those tags imports it from here.

The edit rule, applied to the task's current tags:

1. ``tags`` (when given) replaces the base list;
2. ``remove`` removes the named tags from it;
3. ``add`` appends the named tags not already there.

Order is kept and no tag is listed twice. Tags compare exactly (case-sensitive).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Tags the engine reads back, matched exactly.
ENGINE_OWNED_TAGS: frozenset[str] = frozenset({"escalation"})

#: Tag prefixes the engine reads back (``case:<key>``).
ENGINE_OWNED_TAG_PREFIXES: tuple[str, ...] = ("case:",)


def is_engine_owned(tag: str) -> bool:
    """True when the engine relies on ``tag`` and an edit must not drop it by accident."""
    return tag in ENGINE_OWNED_TAGS or tag.startswith(ENGINE_OWNED_TAG_PREFIXES)


@dataclass(frozen=True)
class TagEditResult:
    """The tags after an edit, and the engine-owned tags it kept that it would have dropped."""

    tags: list[str]
    kept_engine_tags: list[str] = field(default_factory=list)


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def apply_tag_edit(
    current: Iterable[str] | None,
    *,
    tags: Iterable[str] | None = None,
    add: Iterable[str] | None = None,
    remove: Iterable[str] | None = None,
    allow_dropping_engine_tags: bool = False,
) -> TagEditResult:
    """Apply ``tags`` (base), then ``remove``, then ``add`` to ``current``."""
    current_list = _unique(current or [])
    base = current_list if tags is None else _unique(tags)
    removing = set(remove or [])
    adding = _unique(add or [])
    protected = (
        set() if allow_dropping_engine_tags else {t for t in current_list if is_engine_owned(t)}
    )
    # A protected tag stays where it is when ``remove`` names it, and is
    # appended after the new base when a full ``tags`` list left it out.
    result = [t for t in base if t not in removing or t in protected]
    result += [t for t in current_list if t in protected and t not in result]
    result += [t for t in adding if t not in result]
    kept = [t for t in current_list if t in protected and (t in removing or t not in base)]
    kept = [t for t in kept if t not in adding]
    return TagEditResult(tags=result, kept_engine_tags=kept)


# ── The update_task tool surface (engine tool and MCP server) ──

_TAG_LIST_ARGS = ("tags", "addTags", "removeTags")


def task_tag_args_error(args: dict[str, Any]) -> dict[str, Any] | None:
    """An error when a tool's tag lists are not lists of strings, or its override not a boolean.

    ``null`` counts as not given. The engine tool and the MCP server share it.
    """
    for name in _TAG_LIST_ARGS:
        value = args.get(name)
        if value is None:
            continue
        if not (isinstance(value, list) and all(isinstance(t, str) for t in value)):
            return {"error": f"{name} must be a list of strings", "retryable": False}
    # The one guard on engine-owned tags: only a real boolean may turn it off.
    override = args.get("allowDroppingEngineTags")
    if override is not None and not isinstance(override, bool):
        return {"error": "allowDroppingEngineTags must be true or false", "retryable": False}
    return None


def task_update_result(tid: str, ok: Any) -> dict[str, Any]:
    """The tool result for ``update_task``: ``success`` and ``id``, plus the
    task's tags and ``kept_engine_tags`` when the call edited tags."""
    if isinstance(ok, dict) and ok.get("success") is True:
        return {**ok, "id": tid}
    return {"success": ok, "id": tid}
