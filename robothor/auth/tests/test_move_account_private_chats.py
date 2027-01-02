"""An account that moves to another tenant leaves its private chats behind, and is told."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from robothor.assistant import store
from robothor.auth import accounts
from robothor.auth.tests.test_move_account_integration import world  # noqa: F401 - fixture
from robothor.cli import tenant as cli
from robothor.rooms.access import Actor

pytestmark = pytest.mark.integration

TITLE = "only-alice-knows"
TABLES = ("assistant_chats", "assistant_projects", "assistant_prompts", "assistant_preferences")


@pytest.fixture
def alice(world):  # noqa: F811
    person = Actor(user_id=world["user_id"], role="member", tenant_id=world["parent"])
    store.create_chat(person, title=TITLE)
    store.create_chat(person, title=TITLE)
    store.create_prompt(person, title=TITLE, body="x")
    try:
        yield person
    finally:
        for table in TABLES:
            world["cur"].execute(
                f"DELETE FROM {table} WHERE tenant_id IN %s",  # noqa: S608
                ((world["parent"], world["child"]),),
            )


def test_what_stays_is_counted_and_comes_back_with_the_person(world, alice) -> None:  # noqa: F811
    stays = {"assistant_chats": 2, "assistant_prompts": 1}
    dry = accounts.move_account(alice.user_id, world["child"], actor="cli:test", dry_run=True)
    moved = accounts.move_account(alice.user_id, world["child"], actor="cli:test")
    assert dry.left_behind == moved.left_behind == stays
    assert TITLE not in str(moved.to_dict())

    there = Actor(user_id=alice.user_id, role="member", tenant_id=world["child"])
    assert store.list_chats(there)["chats"] == []
    accounts.move_account(alice.user_id, world["parent"], actor="cli:test")
    assert len(store.list_chats(alice)["chats"]) == 2


def test_the_command_says_it(world, alice, capsys) -> None:  # noqa: F811
    args = SimpleNamespace(
        email="alice@example.com",
        from_tenant=world["parent"],
        to=world["child"],
        role=None,
        dry_run=True,
        json=False,
    )
    assert cli._cmd_move_account(args) == 0
    said = capsys.readouterr().out
    assert "Private chats and what goes with them stay" in said
    assert "assistant_chats 2" in " ".join(said.split()) and TITLE not in said
