"""What the Assistant is doing, in a few words, while its answer is written.

One ``step`` (``{id, label, state}``) when a tool call begins and one with the same id
when it ends. Those that ended are kept with the answer. A label says where it looks or which app it uses, never what for:
none of it is the model's words or a tool's answer.
"""

from __future__ import annotations

import json
from typing import Any

_PLACES = {
    "search_memory": "shared knowledge",
    "get_entity": "shared knowledge",
    "search_records": "records",
    "list_people": "people",
    "get_person": "people",
    "get_contact_360": "people",
    "list_companies": "companies",
    "get_company": "companies",
    "list_affiliations": "companies",
    "list_notes": "notes",
    "get_note": "notes",
    "list_tasks": "tasks",
    "get_task": "tasks",
    "list_conversations": "messages",
    "get_conversation": "messages",
    "list_messages": "messages",
    "list_contact_messages": "messages",
    "list_my_apps": "your apps",
}


def step(step_id: str, tool: str, app: str, end: dict[str, Any] | None = None) -> dict[str, str]:
    """``state`` is ``running``, ``done`` or ``failed``."""
    state = "running" if end is None else "failed" if end.get("error") else "done"
    return {"id": step_id, "label": _label(tool, app, end), "state": state}


def _label(tool: str, app: str, end: dict[str, Any] | None) -> str:
    """The step's words. ``app`` is the app's own name, for a call that uses one;
    ``end`` is the engine's ``tool_end`` event, once there is one."""
    uses_app = tool == "use_my_app"
    place = app if uses_app else _PLACES.get(tool, "what is there")
    if end is None:
        return f"{'Using' if uses_app else 'Looking at'} {place}"
    if end.get("error"):
        return f"Could not {'use' if uses_app else 'look at'} {place}"
    if uses_app and _waits(end):
        return f"Prepared a change in {place}"
    return f"{'Used' if uses_app else 'Looked at'} {place}"


def _waits(end: dict[str, Any]) -> bool:
    try:
        result = json.loads(end.get("result_preview") or "")
    except ValueError:  # cut short, so an app's long answer
        return False
    return isinstance(result, dict) and result.get("status") == "waiting for approval"
