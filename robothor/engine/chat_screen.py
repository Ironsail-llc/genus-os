"""The ``ui_context`` of a chat send: what the person had on screen.

``{place, roomId?, viewId?, selection: [{type, id}]}``. The ids are read again
as the sender (``robothor.views.context``); the resulting note goes to the
model with this one turn and is stored nowhere. Other keys belong to whoever
sends them (a review list has its own) and are ignored here.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping


async def screen_note(auth: Any, body: Mapping[str, Any]) -> str:
    """The note to add to the model's copy of the message, or ""."""
    raw = body.get("ui_context")
    if not isinstance(raw, dict) or getattr(auth, "is_service", False):
        return ""
    from robothor.rooms.access import Actor
    from robothor.views.context import turn_note

    return await asyncio.to_thread(turn_note, Actor.from_auth(auth), raw)
