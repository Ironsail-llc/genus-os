"""An account that moves to another tenant leaves its private chats behind, and is told."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from robothor.assistant import files, handoff, store
from robothor.assistant.errors import AssistantNotFound
from robothor.auth import accounts
from robothor.auth.tests.test_move_account_integration import world  # noqa: F401 - fixture
from robothor.cli import tenant as cli
from robothor.rooms.access import Actor

pytestmark = pytest.mark.integration

TITLE = "only-alice-knows"
TABLES = (
    "assistant_files",
    "assistant_chats",
    "assistant_projects",
    "assistant_prompts",
    "assistant_preferences",
)


def _file(world) -> str:  # noqa: F811
    world["cur"].execute("SELECT id::text FROM assistant_files WHERE name = %s", (f"{TITLE}.txt",))
    return str(world["cur"].fetchone()[0])


@pytest.fixture
def alice(world):  # noqa: F811
    person = Actor(user_id=world["user_id"], role="member", tenant_id=world["parent"])
    store.create_chat(person, title=TITLE)
    store.create_chat(person, title=TITLE)
    store.create_prompt(person, title=TITLE, body="x")
    files.add_file(person, name=f"{TITLE}.txt", data=b"x")
    try:
        yield person
    finally:
        for table in TABLES:
            world["cur"].execute(
                f"DELETE FROM {table} WHERE tenant_id IN %s",  # noqa: S608
                ((world["parent"], world["child"]),),
            )


def test_what_stays_is_counted_and_comes_back_with_the_person(world, alice) -> None:  # noqa: F811
    stays = {"assistant_chats": 2, "assistant_prompts": 1, "assistant_files": 1}
    dry = accounts.move_account(alice.user_id, world["child"], actor="cli:test", dry_run=True)
    moved = accounts.move_account(alice.user_id, world["child"], actor="cli:test")
    assert dry.left_behind == moved.left_behind == stays
    assert TITLE not in str(moved.to_dict())

    there = Actor(user_id=alice.user_id, role="member", tenant_id=world["child"])
    assert store.list_chats(there)["chats"] == []
    with pytest.raises(AssistantNotFound):
        files.get_file(there, _file(world))
    accounts.move_account(alice.user_id, world["parent"], actor="cli:test")
    assert len(store.list_chats(alice)["chats"]) == 2


def test_a_job_handed_over_stays_and_is_counted(world, alice, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("robothor.events.bus.publish", lambda *_, **__: "1-0")
    cur, chat = world["cur"], store.list_chats(alice)["chats"][0]["id"]
    sent = handoff.hand_off(alice, chat, agent_id="a", agent_name="A", text="Chase it")
    try:
        moved = accounts.move_account(alice.user_id, world["child"], actor="cli:test")
        assert moved.left_behind["assistant_handoffs"] == 1
    finally:
        cur.execute("DELETE FROM assistant_handoffs WHERE id = %s", (sent["id"],))
        cur.execute("DELETE FROM crm_task_history WHERE task_id = %s", (sent["taskId"],))
        cur.execute("DELETE FROM crm_tasks WHERE id = %s", (sent["taskId"],))


def test_connected_apps_are_deleted_and_what_was_done_in_them_stays(world, alice) -> None:  # noqa: F811
    cur, mine = world["cur"], (alice.tenant_id, alice.user_id)
    cur.execute(
        "INSERT INTO user_connections (tenant_id, user_id, connector, state) "
        "VALUES (%s, %s, 'notes', 'needs_sign_in')",
        mine,
    )
    cur.execute(
        "INSERT INTO assistant_actions "
        "(tenant_id, user_id, set_id, connector, app, tool, reads, state) "
        "VALUES (%s, %s, gen_random_uuid(), 'notes', 'Notes', 'list_notes', TRUE, 'done')",
        mine,
    )

    def left(table: str) -> int:
        cur.execute(f"SELECT 1 FROM {table} WHERE user_id = %s", mine[1:])  # noqa: S608
        return len(cur.fetchall())

    try:
        moved = accounts.move_account(alice.user_id, world["child"], actor="cli:test")
        assert moved.left_behind["assistant_actions"] == 1
        assert "user_connections" not in moved.left_behind
        assert (left("assistant_actions"), left("user_connections")) == (1, 0)
        cur.execute("SELECT 1 FROM assistant_actions WHERE tenant_id = %s", (world["child"],))
        assert cur.fetchall() == []
    finally:
        cur.execute("DELETE FROM assistant_actions WHERE user_id = %s", mine[1:])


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
