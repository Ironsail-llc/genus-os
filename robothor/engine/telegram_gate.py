"""Who may use the Telegram bot at all, decided before any handler sees them.

One gate in front of the dispatcher, because there are two dozen ways in: a
message, a command, a button, a file, a reaction. Each handler decides for
itself what a stranger gets, and several give one a run. Somebody whose account
was disabled, or whose pairing was revoked, is not a stranger, and gets nothing.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from aiogram import BaseMiddleware

from robothor.engine.channels import access
from robothor.engine.users import remembered_user

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiogram.types import TelegramObject


class TelegramGate(BaseMiddleware):
    """Outer middleware on the dispatcher's updates, whatever their kind."""

    def __init__(self, tenant_id: str) -> None:
        self._tenant_id = tenant_id
        self._turns: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        sender = data.get("event_from_user")
        if sender is None:
            return await handler(event, data)
        message = getattr(event, "message", None)
        direct = message is not None and message.chat.type == "private"
        # Polling handles updates at once. A person's checks take turns, so the
        # parts of a long message reach their handler in the order they came.
        async with self._turns.setdefault(sender.id, asyncio.Lock()):
            refused = await access.ended(
                "telegram",
                str(sender.id),
                tenant_id=self._tenant_id,
                display_name=sender.first_name or "",
                surface=access.DIRECT_SURFACE if direct else access.GROUP_SURFACE,
            )
        # An account that cannot be read is let through in a private chat: a
        # stranger gets nothing there, and the operator must not lose the bot to a
        # database fault. In a group a stranger gets a role, so there it takes
        # somebody the handlers will still know.
        private = getattr(data.get("event_chat"), "type", "") == "private"
        if refused is None or (
            refused.unread and (private or remembered_user(str(sender.id), self._tenant_id))
        ):
            return await handler(event, data)
        button = getattr(event, "callback_query", None)
        if button is not None:  # only the person who pressed it sees this
            text = None if refused.unread else access.ACCESS_ENDED_REPLY
            await button.answer(text, show_alert=text is not None)
        elif message is not None and refused.refusal:
            await message.answer(refused.refusal, parse_mode=None)
        return None


async def known_sender(
    bot: Any, chat_id: str, message: Any, resolved: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Who sent ``message``: ``resolved`` when the caller knows. None when nobody the
    bot knows, who has then been answered as for a plain message."""
    user = resolved if resolved is not None else bot._resolve_user(chat_id, message)
    if user is None:
        sender = str(message.from_user.id)
        await message.answer(await bot._handle_unregistered_sender(message, sender))
    return user
