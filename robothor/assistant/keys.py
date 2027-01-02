"""The session key of a private chat: ``agent:assistant:chat:{chat_id}``.

Built by the server from a chat its caller owns. Anything a caller sends that
has this shape is refused, damaged or not, so the tests below are by prefix.
"""

from __future__ import annotations

from typing import Any

from robothor.rooms.keys import canonical_uuid

ASSISTANT_AGENT = "assistant"
_PREFIX = f"agent:{ASSISTANT_AGENT}:chat:"


def assistant_session_key(chat_id: Any) -> str:
    """The session key of one chat. The only writer of the shape."""
    chat = canonical_uuid(chat_id)
    if chat is None:
        raise ValueError("cannot build a session key without a chat id")
    return f"{_PREFIX}{chat}"


def is_private_key(key: Any) -> bool:
    """Whether a session key belongs to a private chat, a damaged one included."""
    return isinstance(key, str) and key.startswith(_PREFIX)


def parse_assistant_key(key: Any) -> str | None:
    """The chat id of a private chat's session key, else None."""
    return canonical_uuid(key[len(_PREFIX) :]) if is_private_key(key) else None


def names_private_chat(trigger_detail: Any) -> bool:
    """Whether a run's ``trigger_detail`` (``webchat:{key}``) is a private chat's."""
    return isinstance(trigger_detail, str) and (
        trigger_detail.startswith(_PREFIX) or f":{_PREFIX}" in trigger_detail
    )


def not_private_sql(column: str) -> str:
    """SQL that leaves private chats out. ``column`` is a constant of the caller's,
    never input. No ``%`` in it, so it is safe beside psycopg2 parameters."""
    return f"left({column}, {len(_PREFIX)}) <> '{_PREFIX}'"
