"""Whose chat a session key is: read now, and only ever for a chat that is there."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from robothor.assistant import store
from robothor.assistant.keys import assistant_session_key


@pytest.mark.integration
def test_it_names_the_owner_of_a_live_chat_and_of_nothing_else(ours, firms) -> None:
    alice = ours.actor("member")
    chat = store.create_chat(alice)
    key = assistant_session_key(chat["id"])
    whose = store.owner_of_session_key

    assert whose(key, ours.tenant) == alice.user_id
    assert whose(key, firms.theirs.tenant) is None
    for other in (
        assistant_session_key(str(uuid.uuid4())),
        f"agent:assistant:user:{alice.user_id}",
        "agent:main:primary",
        "agent:assistant:chat:",
        key.upper(),
        f"{key}:x",
        "",
        None,
    ):
        assert whose(other, ours.tenant) is None, other

    store.update_chat(alice, chat["id"], {"archived": True})
    assert whose(key, ours.tenant) == alice.user_id
    store.delete_chat(alice, chat["id"])
    assert whose(key, ours.tenant) is None, "read again, not remembered"


def test_an_unreadable_database_is_not_an_answer(monkeypatch) -> None:
    @contextmanager
    def down(**_):
        raise ConnectionError("database is down")
        yield

    monkeypatch.setattr(store, "get_connection", down)
    with pytest.raises(ConnectionError):
        store.owner_of_session_key(assistant_session_key(str(uuid.uuid4())), "test-tenant")
