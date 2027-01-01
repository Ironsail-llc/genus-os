"""The session key of a private chat: one writer, one reader, nobody else's."""

from __future__ import annotations

import uuid

import pytest

from robothor.assistant.keys import (
    assistant_session_key,
    is_private_key,
    names_private_chat,
    parse_assistant_key,
)

CHAT = str(uuid.uuid4())


def test_the_key_goes_both_ways() -> None:
    key = assistant_session_key(CHAT)
    assert key == f"agent:assistant:chat:{CHAT}"
    assert parse_assistant_key(key) == CHAT
    assert is_private_key(key)


@pytest.mark.parametrize("bad", ["", "x", "../etc", None, 7])
def test_only_a_uuid_makes_a_key(bad) -> None:
    with pytest.raises(ValueError):
        assistant_session_key(bad)


@pytest.mark.parametrize(
    "key",
    [
        "agent:main:primary",
        f"agent:main:chat:{CHAT}",
        f"agent:assistant:user:{CHAT}",
        f"agent:assistant:room:{CHAT}",
        "",
        None,
    ],
)
def test_other_keys_are_not_private_chats(key) -> None:
    assert parse_assistant_key(key) is None
    assert not is_private_key(key)


def test_a_damaged_key_of_the_shape_still_counts_as_private() -> None:
    """Refused and left out of memory like a good one, never served as an ordinary session."""
    for key in (
        "agent:assistant:chat:",
        "agent:assistant:chat:nope",
        f"{'agent:assistant:chat:'}{CHAT}:x",
    ):
        assert parse_assistant_key(key) is None
        assert is_private_key(key)


def test_a_run_says_which_private_chat_it_answers() -> None:
    assert names_private_chat(f"webchat:{assistant_session_key(CHAT)}")
    assert not names_private_chat("webchat:agent:main:primary")
    assert not names_private_chat(None)
