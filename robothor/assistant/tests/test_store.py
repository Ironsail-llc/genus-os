"""Private chats on a real Postgres: one person's rows, and nobody else's.

Everything runs as the application role with row-level security on.
"""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from robothor.assistant import store
from robothor.assistant.errors import AssistantInvalid, AssistantNotFound
from robothor.assistant.keys import assistant_session_key
from robothor.db.connection import get_connection, tenant_scope
from robothor.engine import chat_store

pytestmark = pytest.mark.integration


def say(actor, chat, *texts) -> None:
    key = assistant_session_key(chat["id"])
    for n, text in enumerate(texts):
        role = "assistant" if n % 2 else "user"
        chat_store.save_message(key, role, text, channel="webchat", tenant_id=actor.tenant_id)


def ids(found) -> list[str]:
    return [c["id"] for c in found["chats"]]


OTHERS = ("owner", "admin", "user", "viewer")


@pytest.mark.parametrize("other", OTHERS)
def test_nobody_else_reaches_a_chat(ours, other) -> None:
    alice, them = ours.actor("member"), ours.actor(other)
    project = store.create_project(alice, name="Budget", instructions="Use tables.")
    chat = store.create_chat(alice, title="Rent", project_id=project["id"])
    prompt = store.create_prompt(alice, title="Weekly", body="Sum up my week.")
    store.update_preferences(alice, instructions="Call me Al.")
    say(alice, chat, "how much is the rent", "a lot")

    for act in (
        lambda: store.get_chat(them, chat["id"]),
        lambda: store.update_chat(them, chat["id"], {"title": "mine"}),
        lambda: store.delete_chat(them, chat["id"]),
        lambda: store.list_messages(them, chat["id"]),
        lambda: store.turn_context(them, chat["id"]),
        lambda: store.update_project(them, project["id"], {"name": "mine"}),
        lambda: store.delete_project(them, project["id"]),
        lambda: store.create_chat(them, project_id=project["id"]),
        lambda: store.update_prompt(them, prompt["id"], {"title": "mine"}),
        lambda: store.delete_prompt(them, prompt["id"]),
    ):
        with pytest.raises(AssistantNotFound) as refused:
            act()
        with pytest.raises(AssistantNotFound) as missing:
            store.get_chat(them, str(uuid.uuid4()))
        assert str(refused.value) == str(missing.value)
    assert ids(store.list_chats(them)) == []
    assert store.list_projects(them) == store.list_prompts(them) == []
    assert store.search(them, "rent") == []
    assert store.get_preferences(them)["instructions"] == ""
    assert store.get_chat(alice, chat["id"])["title"] == "Rent"


def test_the_other_company_reaches_nothing_even_with_the_same_user_id(ours, firms) -> None:
    alice = ours.actor("member")
    chat = store.create_chat(alice, title="Rent")
    say(alice, chat, "how much is the rent")
    for role in ("member", "owner"):
        actor = firms.theirs.actor(role)
        for them in (actor, replace(actor, user_id=alice.user_id)):
            with tenant_scope(them.tenant_id):
                with pytest.raises(AssistantNotFound):
                    store.get_chat(them, chat["id"])
                with pytest.raises(AssistantNotFound):
                    store.list_messages(them, chat["id"])
                assert ids(store.list_chats(them)) == []
                assert store.search(them, "rent") == []


def test_row_security_alone_hides_the_other_company(ours, firms) -> None:
    store.create_chat(ours.actor("member"), title="Rent")

    def count() -> int:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM assistant_chats WHERE title = 'Rent'")
            return cur.fetchone()[0]

    assert count() == 1
    with tenant_scope(firms.theirs.tenant):
        assert count() == 0


def test_a_service_has_no_chats(ours) -> None:
    robot = ours.actor("owner", is_service=True)
    for act in (
        lambda: store.list_chats(robot),
        lambda: store.create_chat(robot),
        lambda: store.get_preferences(robot),
        lambda: store.search(robot, "x"),
    ):
        with pytest.raises(AssistantNotFound):
            act()


def test_a_chats_life(ours) -> None:
    alice = ours.actor("member")
    chat = store.create_chat(alice)
    assert chat["title"] == "" and chat["lastMessageAt"] is None and chat["archived"] is False

    say(alice, chat, "  Plan the\n move to Oslo ", "Sure.")
    named = store.get_chat(alice, chat["id"])
    assert named["title"] == "Plan the move to Oslo", "the first message names it"
    assert named["lastMessageAt"]
    say(alice, chat, "And the boxes?")
    assert store.get_chat(alice, chat["id"])["title"] == "Plan the move to Oslo"

    page = store.list_messages(alice, chat["id"], limit=2)
    assert [(m["role"], m["content"]) for m in page["messages"]] == [
        ("assistant", "Sure."),
        ("user", "And the boxes?"),
    ]
    assert page["hasMore"] is True
    older = store.list_messages(alice, chat["id"], limit=2, before=page["messages"][0]["id"])
    assert [m["content"].strip()[:4] for m in older["messages"]] == ["Plan"]
    assert older["hasMore"] is False

    assert store.update_chat(alice, chat["id"], {"title": "Move", "archived": True})["archived"]
    assert ids(store.list_chats(alice)) == []
    assert ids(store.list_chats(alice, archived=True)) == [chat["id"]]
    say(alice, chat, "one more")
    assert ids(store.list_chats(alice)) == [chat["id"]], "a new message brings it back"


def test_a_deleted_chat_takes_its_words_and_a_late_answer_cannot_bring_it_back(
    ours, db_conn
) -> None:
    alice = ours.actor("member")
    chat = store.create_chat(alice)
    say(alice, chat, "secret")
    store.delete_chat(alice, chat["id"])
    key = assistant_session_key(chat["id"])
    late = chat_store.save_message(key, "assistant", "late", tenant_id=alice.tenant_id)
    assert late is None
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM chat_sessions WHERE session_key = %s", (key,))
        assert cur.fetchone()[0] == 0
    with pytest.raises(AssistantNotFound):
        store.get_chat(alice, chat["id"])


def test_projects_hold_chats_and_leave_them_when_deleted(ours) -> None:
    alice = ours.actor("member")
    project = store.create_project(alice, name="Move")
    inside, outside = store.create_chat(alice, project_id=project["id"]), store.create_chat(alice)
    assert ids(store.list_chats(alice, project_id=project["id"])) == [inside["id"]]
    store.update_project(alice, project["id"], {"name": "Oslo", "instructions": "Be brief."})
    store.update_preferences(alice, instructions="Call me Al.", confirm_changes=False)
    assert store.turn_context(alice, inside["id"]) == {
        "personal": "Call me Al.",
        "project": "Be brief.",
        "projectName": "Oslo",
    }
    assert store.turn_context(alice, outside["id"])["project"] == ""
    assert store.list_projects(alice)[0]["name"] == "Oslo"

    store.delete_project(alice, project["id"])
    assert store.get_chat(alice, inside["id"])["projectId"] is None
    assert store.update_chat(alice, inside["id"], {"projectId": None})["projectId"] is None


def test_preferences_start_safe_and_change_one_at_a_time(ours) -> None:
    alice = ours.actor("member")
    assert store.get_preferences(alice) == {"instructions": "", "confirmChanges": True}
    store.update_preferences(alice, confirm_changes=False)
    assert store.update_preferences(alice, instructions="Short.") == {
        "instructions": "Short.",
        "confirmChanges": False,
    }


def test_search_reads_titles_and_words_and_takes_wildcards_literally(ours) -> None:
    alice = ours.actor("member")
    by_title = store.create_chat(alice, title="Rent 100%")
    by_word = store.create_chat(alice, title="Other")
    say(alice, by_word, "x" * 300 + " the RENT is due " + "y" * 300)
    found = {r["chat"]["id"]: r["snippet"] for r in store.search(alice, "rent")}
    assert set(found) == {by_title["id"], by_word["id"]}
    assert "RENT is due" in found[by_word["id"]] and len(found[by_word["id"]]) < 200
    assert [r["chat"]["id"] for r in store.search(alice, "0%")] == [by_title["id"]]
    assert store.search(alice, "_") == []


def test_search_finds_only_what_was_said_by_the_two_of_them(ours) -> None:
    alice = ours.actor("member")
    chat = store.create_chat(alice, title="Other")
    key = assistant_session_key(chat["id"])
    for role in ("tool", "system"):
        chat_store.save_message(key, role, "internal plumbing", tenant_id=ours.tenant)
    assert store.search(alice, "plumbing") == []
    say(alice, chat, "the plumbing leaks")
    assert [r["chat"]["id"] for r in store.search(alice, "plumbing")] == [chat["id"]]


@pytest.mark.parametrize(
    "act",
    [
        lambda a: store.create_project(a, name=" "),
        lambda a: store.create_chat(a, title="x" * 201),
        lambda a: store.create_prompt(a, title="t", body=""),
        lambda a: store.update_preferences(a, instructions="x" * 20001),
        lambda a: store.update_preferences(a, confirm_changes="no"),
        lambda a: store.search(a, "  "),
        lambda a: store.create_chat(a, title=7),
    ],
)
def test_bad_input_is_refused_in_words(ours, act) -> None:
    with pytest.raises(AssistantInvalid) as refused:
        act(ours.actor("member"))
    assert refused.value.message


def test_only_the_turn_writes_to_a_private_session(ours) -> None:
    """Every other writer of chat rows refuses the key, whoever calls it."""
    alice = ours.actor("member")
    chat = store.create_chat(alice)
    key = assistant_session_key(chat["id"])
    for write in (
        lambda: chat_store.upsert_session(key, tenant_id=alice.tenant_id),
        lambda: chat_store.save_exchange(key, "a", "b", tenant_id=alice.tenant_id),
        lambda: chat_store.save_channel_surface(key, "a", "helper", tenant_id=alice.tenant_id),
        lambda: chat_store.save_plan_state(key, {}, tenant_id=alice.tenant_id),
    ):
        with pytest.raises(ValueError, match="private"):
            write()
    assert store.list_messages(alice, chat["id"]) == {"messages": [], "hasMore": False}
