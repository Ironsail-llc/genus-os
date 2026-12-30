"""The ``view`` event of a chat stream: which view the browser should draw."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_DRAWING_TOOLS = frozenset({"view_show", "view_update", "view_save"})


async def emit_view(
    tool: str,
    result: Any,
    error: str | None,
    on_tool: Callable[[dict[str, Any]], Awaitable[None]] | None,
) -> None:
    """Tell the person's own chat stream which view to draw. The id only:
    their browser reads the view, and its records, as them."""
    if tool not in _DRAWING_TOOLS or error or not on_tool:
        return
    if not isinstance(result, dict) or not result.get("shown"):
        return
    with contextlib.suppress(Exception):
        await on_tool(
            {
                "event": "view",
                "view_id": result["view_id"],
                "rev": result["rev"],
                "title": result["title"],
            }
        )
