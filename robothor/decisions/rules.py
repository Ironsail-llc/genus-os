"""What the Inbox calls things, and what it allows for each kind."""

from __future__ import annotations

import re
from typing import Any

from robothor.operations.practice import is_envelope

__all__ = [
    "IN_REVIEW_LIST",
    "NEVER_GROUPABLE",
    "RENEWABLE_KINDS",
    "action_title",
    "done_reason",
    "expired_reason",
    "group_label",
    "inner_payload",
]

#: Actions that send something to a person outside. Each is read on its own,
#: whatever the proposer declares.
NEVER_GROUPABLE = frozenset({"sales.email", "room.email"})

#: Core kinds that are safe to propose again unchanged after they expired. A
#: workspace email has its mailbox and do-not-contact list checked again when it
#: is sent (``robothor.rooms.outbound``). Other kinds declare it per proposal.
RENEWABLE_KINDS = frozenset({"room.email"})

_LABELS = {
    "action:sales.email": "Sales emails",
    "action:room.email": "Emails from workspaces",
    "task": "Tasks that need a person",
    "review_summary": "Review lists",
}


def inner_payload(payload: Any) -> Any:
    """The proposal itself, out of the envelope a plugin may wrap it in."""
    if is_envelope(payload) and isinstance(payload["payload"], dict):
        return payload["payload"]
    return payload


def _words(name: str) -> str:
    words = re.sub(r"[._:\-/]+", " ", name).strip()
    return words[:1].upper() + words[1:]


def group_label(key: str) -> str:
    """The heading over a group, from its key."""
    if key in _LABELS:
        return _LABELS[key]
    kind, _, name = key.partition(":")
    if kind == "question":
        return f"Questions from {name}" if name else "Questions from agents"
    if kind == "workflow":
        return f"Approvals for {_words(name)}" if name else "Workflow approvals"
    return _words(name or kind)


def action_title(kind: str, payload: Any) -> str:
    """One line saying what a proposed action would do."""
    inner = inner_payload(payload)
    if isinstance(inner, dict):
        for key in ("summary", "title", "subject"):
            value = inner.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if is_envelope(payload) and isinstance(payload.get("kind"), str) and payload["kind"].strip():
        kind = payload["kind"]
    return _words(kind)


_DONE = {
    "approved": "This was approved.",
    "executing": "This was approved and is being carried out.",
    "completed": "This was approved and carried out.",
    "failed": "This was approved, but carrying it out failed.",
    "unknown": "This was approved. Whether it was carried out is not known yet.",
    "rejected": "This was rejected.",
    "cancelled": "This was cancelled.",
    "answered": "This was answered.",
    "DONE": "This task is done.",
    "CANCELED": "This task was canceled.",
}


#: Said of a proposal that a review list shows, where it is decided.
IN_REVIEW_LIST = "This is decided in its review list, not here."


def done_reason(status: str | None) -> str:
    """What became of an item that no longer waits on anybody."""
    return _DONE.get(status or "", "This is no longer waiting on anyone.")


def expired_reason(kind: str) -> str:
    """Why an expired item is not waiting any more, and what that means."""
    if kind == "workflow":
        return (
            "Nobody answered in time. The workflow does what it was set to do without an answer. "
            "Runs shows what happened."
        )
    if kind == "question":
        return "The agent stopped waiting for an answer. You can still answer for its next run."
    return "Nobody decided in time. Nothing was done, and it can no longer be approved."
