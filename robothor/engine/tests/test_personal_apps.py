"""The Assistant using a person's own connected app, from message to approval.

Real: the engine's routes and tokens, the runner, the shipped agent, the tools,
Postgres as the application role with row security on, and an app on this machine
that people sign in to. Only the model is a stand-in.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from robothor.assistant import actions, store
from robothor.assistant.agent import ensure_assistant_agent
from robothor.assistant.errors import AssistantNotFound
from robothor.assistant.keys import assistant_session_key
from robothor.assistant.privacy import private_chat
from robothor.auth import tokens
from robothor.connections import catalog, service
from robothor.connections.tests.fake_tools_app import _tool, connect, tools_app  # noqa: F401
from robothor.connections.tests.support import connections_dsn, world  # noqa: F401
from robothor.db.connection import tenant_scope
from robothor.engine import assistant_chat, chat, personal_apps
from robothor.engine.models import AgentConfig, TriggerType
from robothor.engine.runner import AgentRunner
from robothor.engine.tools import get_registry
from robothor.engine.tools.constants import PERSONAL_APP_TOOLS
from robothor.identity import resolve_identity
from robothor.rooms.access import Actor

pytestmark = pytest.mark.integration

LOOK = ("use_my_app", {"app": "notes", "tool": "list_notes", "arguments": {}})


def new(title: str, tool: str = "create_note", **given: Any) -> tuple[str, dict[str, Any]]:
    return "use_my_app", {"app": "notes", "tool": tool, "arguments": {"title": title, **given}}


def _reply(text: str, calls: list[tuple[str, dict[str, Any]]]) -> MagicMock:
    reply = MagicMock(model="openrouter/test/model")
    message = MagicMock(content=text, reasoning_content=None)
    message.tool_calls = [
        SimpleNamespace(
            id=f"call-{i}",
            type="function",
            function=SimpleNamespace(name=name, arguments=json.dumps(args)),
        )
        for i, (name, args) in enumerate(calls)
    ] or None
    reply.choices = [MagicMock(finish_reason="tool_calls" if calls else "stop", message=message)]
    reply.usage = MagicMock(prompt_tokens=10, completion_tokens=5)
    return reply


class Live:
    """Both people's chats, and a model that does what the test wrote down."""

    def __init__(self, world: Any, app: Any, http: Any) -> None:  # noqa: F811
        self.world, self.app, self._http = world, app, http
        #: A word in the message -> the tool calls to make, one list a step.
        self.script: dict[str, list[list[tuple[str, dict[str, Any]]]]] = {}
        #: The same word -> everything the model was sent.
        self.seen: dict[str, list[dict[str, Any]]] = {}
        #: What the page was sent in the last turn.
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.chats = {
            who: str(store.create_chat(self.actor(who))["id"]) for who in ("alice", "bob")
        }

    def actor(self, who: str) -> Actor:
        return Actor(getattr(self.world, who), "member", self.world.ours)

    async def completion(self, **request: Any) -> Any:
        said = request["messages"]
        last = max(i for i, m in enumerate(said) if m.get("role") == "user")
        word = next(w for w in self.script if w in str(said[last]["content"]))
        self.seen.setdefault(word, []).append(request)
        step = sum(1 for m in said[last:] if m.get("role") == "assistant" and m.get("tool_calls"))
        calls = self.script[word][step] if step < len(self.script[word]) else []
        return _reply("" if calls else f"Answer to {word}", calls)

    async def post(self, who: str, path: str, role: str = "member", **body: Any) -> httpx.Response:
        token = tokens.issue_access_token(getattr(self.world, who), self.world.ours, role)
        return await self._http.post(
            f"/chat/assistant/{path}", json=body, headers={"Authorization": f"Bearer {token}"}
        )

    async def say(self, who: str, word: str, *steps: Any) -> dict[str, Any]:
        """One turn. The ``done`` event."""
        self.script[word] = [list(s) if isinstance(s, list) else [s] for s in steps]
        answer = await self.post(who, f"{self.chats[who]}/messages", content=f"{word} please")
        assert answer.status_code == 200, answer.text
        said = [e for e in answer.text.strip().split("\n\n") if e.startswith("event: ")]
        self.events = [
            (e.split("\n")[0].removeprefix("event: "), json.loads(e.partition("data: ")[2]))
            for e in said
        ]
        last, done = self.events[-1]
        assert last == "done"
        assert done["status"] == "completed", done
        return done

    def told(self, word: str) -> str:
        """What the tools answered the model in this turn. A run nobody waits for is
        checked at its end, in a call that has no answers in it."""
        answers = [
            [str(m["content"]) for m in call["messages"] if m.get("role") == "tool"]
            for call in self.seen[word]
        ]
        return "\n".join(next((a for a in reversed(answers) if a), []))

    async def decide(self, who: str, set_id: str, **body: Any) -> httpx.Response:
        return await self.post(who, f"{self.chats[who]}/changes/{set_id}", **body)

    def approve(self, who: str, made: dict[str, Any], *items: int) -> Any:
        ids = [made["items"][i]["id"] for i in items or range(len(made["items"]))]
        return self.decide(who, made["id"], decision="approve", itemIds=ids)

    def items(self, who: str) -> list[dict[str, Any]]:
        page = store.list_messages(self.actor(who), self.chats[who])
        return [item for m in page["messages"] for item in m.get("items", [])]


@pytest.fixture
async def live(world, tools_app, engine_config, monkeypatch):  # noqa: F811
    from robothor.db import connection

    for name, module in list(sys.modules.items()):
        if name.startswith("robothor.") and hasattr(module, "get_connection"):
            monkeypatch.setattr(module, "get_connection", connection.get_connection)
    monkeypatch.setenv("GENUS_AUTH_SIGNING_KEY", "test-signing-key-at-least-32-bytes-long-xyz")
    monkeypatch.setenv("GENUS_AUTH_ENFORCE", "1")
    tokens.reset_signing_key_cache()
    config = replace(engine_config, tenant_id=world.ours, max_concurrent_agents=4)
    (config.manifest_dir / "_defaults.yaml").write_text(
        "model:\n  primary: openrouter/test/model\n"
    )
    assert ensure_assistant_agent(config.workspace, config.manifest_dir)
    runner = AgentRunner(config)
    execute = runner.execute

    async def unstreamed(**asked: Any) -> Any:
        return await execute(**{**asked, "on_content": None})  # the model here answers whole

    monkeypatch.setattr(runner, "execute", unstreamed)
    monkeypatch.setattr(chat, "_runner", runner)
    monkeypatch.setattr(chat, "_config", config)
    catalog.put(world.ours, catalog.Connector.model_validate(tools_app.declaration()))
    connect(tools_app, world.ours, world.alice, "alice", "Alice's plan")
    connect(tools_app, world.ours, world.bob, "bob", "Bob's plan")
    api = FastAPI()
    api.include_router(assistant_chat.router)
    with tenant_scope(world.ours):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test", timeout=60
        ) as http:
            made = Live(world, tools_app, http)
            with patch("litellm.acompletion", side_effect=made.completion):
                yield made
    tokens.reset_signing_key_cache()


# ─── Each person, their own ──────────────────────────────────────────


async def test_two_people_at_the_same_moment_each_see_only_their_own(live):
    live.app.together = threading.Barrier(2)  # neither is answered until both are asking
    live.app.extra_tools["bob"] = [_tool("share_note", title="string")]
    tools = ("list_my_apps", {"app": "notes"})
    await asyncio.gather(
        live.say("alice", "ALPHA", tools, LOOK), live.say("bob", "BRAVO", tools, LOOK)
    )
    hers, his = live.told("ALPHA"), live.told("BRAVO")
    assert "Alice's plan" in hers and "Bob" not in hers and "share_note" not in hers
    assert "Bob's plan" in his and "Alice" not in his and "share_note" in his
    assert sorted(who for who, *_ in live.app.calls) == ["alice", "bob"]


async def test_looking_runs_at_once_and_waits_for_nobody(live):
    done = await live.say("alice", "ALPHA", LOOK)
    assert "Alice's plan" in live.told("ALPHA")
    assert "items" not in done and live.items("alice") == []


@pytest.mark.parametrize("state", ["never connected", "disconnected", "ended", "not for them"])
async def test_without_a_working_sign_in_it_says_what_to_do(live, state):
    world = live.world  # noqa: F811
    if state == "ended":
        world.sql(
            "UPDATE user_connections SET state = 'needs_sign_in', sealed_tokens = NULL "
            "WHERE user_id = %s",
            (world.alice,),
        )
    elif state == "not for them":
        offer = live.app.declaration(roles=["admin"])
        catalog.put(world.ours, catalog.Connector.model_validate(offer))
    else:
        await service.disconnect(world.ours, world.alice, "notes")
    live.app.asked.clear()
    await live.say("alice", "ALPHA", LOOK, new("x"), ("list_my_apps", {"app": "notes"}))
    told = live.told("ALPHA")
    want = "administrator" if state == "not for them" else "Your accounts"
    assert told.count(want) >= 3, told
    assert live.app.asked == [] and live.items("alice") == []


async def test_a_call_an_admin_declared_as_reading_waits_for_nobody(live):
    rule = {"tool": "run_action", "argument": "action", "values": ["get_*"]}
    offer = live.app.declaration(read_tools=[rule])
    catalog.put(live.world.ours, catalog.Connector.model_validate(offer))

    def act(action: str) -> tuple[str, dict[str, Any]]:
        given = {"app": "notes", "tool": "run_action", "arguments": {"action": action}}
        return "use_my_app", given

    done = await live.say(
        "alice", "ALPHA", ("list_my_apps", {"app": "notes"}), [act("get_page"), act("close_page")]
    )
    assert live.app.calls == [("alice", "run_action", {"action": "get_page"})]
    assert [len(made["items"]) for made in done["items"]] == [1]
    assert "get_*" in live.told("ALPHA"), "and the model is told which"
    assert [d["text"] for d in actions.activity(live.actor("alice"))] == [
        "Looked something up in Notes"
    ]


async def test_the_person_sees_what_it_is_doing(live):
    live.app.notes["alice"] = ["zanzibarite"]
    await live.say(
        "alice", "ALPHA", ("search_records", {"query": "zanzibarite"}), LOOK, new("zanzibarite"),
        new("x", tool="no_such_tool"), ("use_my_app", {"app": "zanzibarite", "tool": "x"}),
    )  # fmt: skip
    steps = [data for name, data in live.events if name == "step"]
    assert all(set(step) == {"id", "label", "state"} for step in steps)
    assert "zanzibarite" not in str(steps), "where, never what"
    latest = {step["id"]: step["label"] for step in steps}
    assert len(steps) == 2 * len(latest), "each says it began and how it ended"
    assert steps[0]["label"] == "Looking at records" and steps[2]["label"] == "Using Notes"
    assert list(latest.values())[1:] == [
        "Used Notes",
        "Prepared a change in Notes",
        "Could not use Notes",
        "Could not use your app",
    ]
    ended = {step["id"]: step for step in steps}
    assert [step["state"] for step in ended.values()] == ["done"] * 3 + ["failed"] * 2
    assert [s["state"] for s in steps].count("running") == len(ended)
    answer = store.list_messages(live.actor("alice"), live.chats["alice"])["messages"][-1]
    assert answer["steps"] == list(ended.values()), "and they are there when it is opened again"
    await live.say("alice", "BRAVO")
    assert not [m for m in live.seen["BRAVO"][0]["messages"] if "steps" in m]
    plain = store.list_messages(live.actor("alice"), live.chats["alice"])["messages"][-1]
    assert "steps" not in plain
    store.delete_chat(live.actor("alice"), live.chats["alice"])
    assert live.world.sql("SELECT 1 FROM chat_messages WHERE id = %s", (answer["id"],)) == []


# ─── A change waits, and is made once ────────────────────────────────


async def test_a_change_is_shown_and_made_only_when_approved_exactly_as_shown(live):
    given = {"due": "Friday", "n": 10, "body": {"Z": [1, 2.5, None], "a": "é"}}
    done = await live.say("alice", "ALPHA", [new("First", **given), new("Second")])
    assert live.app.calls == [], "nothing is done yet"
    assert "not done yet" in live.told("ALPHA").lower()
    (made,) = done["items"]
    assert (made["status"], made["app"], made["verb"]) == ("waiting", "Notes", "Create")
    assert [i["title"] for i in made["items"]] == ["First", "Second"]
    assert live.items("alice") == [made], "and it is there when the chat is opened again"

    answer = await live.approve("alice", made)
    assert answer.status_code == 200, answer.text
    assert [i["result"] for i in answer.json()["items"]] == ["done", "done"]
    assert live.app.calls == [
        ("alice", "create_note", {"title": "First", **given}),
        ("alice", "create_note", {"title": "Second"}),
    ]
    assert live.items("alice") == [answer.json()]


async def test_only_the_ticked_ones_are_made(live):
    done = await live.say("alice", "ALPHA", [new("One"), new("Two"), new("Three")])
    (made,) = done["items"]
    after = (await live.approve("alice", made, 0, 2)).json()
    assert [i["result"] for i in after["items"]] == ["done", "skipped", "done"]
    assert live.app.notes["alice"][1:] == ["One", "Three"]


async def test_two_clicks_and_a_restart_make_it_once(live):
    (made,) = (await live.say("alice", "ALPHA", new("Once")))["items"]
    first, second = await asyncio.gather(live.approve("alice", made), live.approve("alice", made))
    assert first.json() == second.json() and first.json()["status"] == "done"
    personal_apps._working.clear()  # all that a restart forgets
    assert (await live.approve("alice", made)).json() == first.json()
    cancelled = await live.decide("alice", made["id"], decision="cancel")
    assert cancelled.json() == first.json(), "too late to cancel"
    assert len(live.app.calls) == 1


async def test_an_engine_that_stopped_half_way_never_does_it_again(live):
    (made,) = (await live.say("alice", "ALPHA", [new("Sent"), new("Not sent")]))["items"]
    sent, unsent = (i["id"] for i in made["items"])
    for state, item in (("approved", unsent), ("running", sent)):
        live.world.sql(
            "UPDATE assistant_actions SET state = %s, touched_at = now() - interval '1 hour' "
            "WHERE id = %s",
            (state, item),
        )
    after = (await live.approve("alice", made)).json()
    assert after["status"] == "done" and live.app.calls == []
    assert "Look in Notes" in after["items"][0]["error"]
    assert "was not done" in after["items"][1]["error"]


async def test_a_change_goes_on_when_the_page_is_closed(live):
    (made,) = (await live.say("alice", "ALPHA", [new("One"), new("Two")]))["items"]
    asked = asyncio.create_task(live.approve("alice", made))
    while not live.app.calls:
        await asyncio.sleep(0.01)
    asked.cancel()
    while personal_apps._working:
        await asyncio.sleep(0.01)
    assert live.app.notes["alice"][1:] == ["One", "Two"]


async def test_a_change_that_takes_long_is_running_until_it_is_made(live, monkeypatch):
    monkeypatch.setattr(personal_apps, "WAIT_SECONDS", 0.5)
    (made,) = (await live.say("alice", "ALPHA", [new("One"), new("Two"), new("No")]))["items"]
    live.app.trouble = "hold"
    live.app.may_answer.clear()
    answer = (await live.approve("alice", made, 0, 1)).json()
    assert answer["status"] == "running"
    assert [i.get("result") for i in answer["items"]] == [None, None, "skipped"]
    assert (await live.approve("alice", made)).json()["status"] == "running", "a second click"
    assert live.items("alice")[0]["status"] == "running"
    live.app.may_answer.set()
    while personal_apps._working:
        await asyncio.sleep(0.01)
    (after,) = live.items("alice")
    assert after["status"] == "done"
    assert [i["result"] for i in after["items"]] == ["done", "done", "skipped"]
    assert len(live.app.calls) == 2


async def test_it_can_be_turned_down(live):
    (made,) = (await live.say("alice", "ALPHA", new("No")))["items"]
    answer = await live.decide("alice", made["id"], decision="cancel")
    assert answer.json()["status"] == "cancelled"
    assert (await live.approve("alice", made)).json()["status"] == "cancelled"
    assert live.app.calls == []


@pytest.mark.parametrize("who", ["another person", "an owner", "another chat"])
async def test_nobody_else_can_see_or_decide_it(live, who):
    (made,) = (await live.say("alice", "ALPHA", new("Mine")))["items"]
    body = {"decision": "approve", "itemIds": [made["items"][0]["id"]]}
    chat_id = live.chats["alice"]
    if who == "another chat":
        chat_id, asks, role = str(store.create_chat(live.actor("alice"))["id"]), "alice", "member"
    else:
        asks, role = "bob", "owner" if who == "an owner" else "member"
    refused = await live.post(asks, f"{chat_id}/changes/{made['id']}", role, **body)
    assert refused.status_code == 404 and live.app.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"decision": "maybe"},
        {"decision": "approve"},
        {"decision": "approve", "itemIds": []},
        {"decision": "approve", "itemIds": ["somebody-elses"]},
    ],
)
async def test_a_decision_outside_the_contract_is_422(live, body):
    (made,) = (await live.say("alice", "ALPHA", new("Mine")))["items"]
    assert (await live.decide("alice", made["id"], **body)).status_code == 422
    assert live.items("alice")[0]["status"] == "waiting" and live.app.calls == []


async def test_what_changed_since_it_was_shown_counts(live):
    """Blocked, disconnected or no longer theirs by the time they say yes."""
    (made,) = (await live.say("alice", "ALPHA", new("Late")))["items"]
    offer = live.app.declaration(blocked_tools=["create_note"])
    catalog.put(live.world.ours, catalog.Connector.model_validate(offer))
    (item,) = (await live.approve("alice", made)).json()["items"]
    assert item["result"] == "failed" and "administrator" in item["error"]
    assert live.app.calls == []


async def test_signed_out_meanwhile_it_still_waits_and_says_where_to_sign_in(live):
    (made,) = (await live.say("alice", "ALPHA", new("Later")))["items"]
    world = live.world  # noqa: F811
    await service.disconnect(world.ours, world.alice, "notes")
    refused = await live.approve("alice", made)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (409, "not_connected")
    assert "Your accounts" in refused.json()["detail"]["message"]
    connect(live.app, world.ours, world.alice, "alice")
    assert (await live.approve("alice", made)).json()["items"][0]["result"] == "done"


async def test_a_sign_in_that_ended_meanwhile_leaves_it_waiting(live):
    (made,) = (await live.say("alice", "ALPHA", [new("One"), new("Two")]))["items"]
    live.app.dead_tokens.update(live.app.people)  # the app ended them, and Genus
    live.app.refreshes.clear()  # does not know it yet
    refused = await live.approve("alice", made, 0)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (409, "not_connected")
    assert "sign in" in refused.json()["detail"]["message"]
    assert live.items("alice") == [made] and live.app.calls == []
    connect(live.app, live.world.ours, live.world.alice, "alice")
    after = (await live.approve("alice", made, 0)).json()
    assert [i["result"] for i in after["items"]] == ["done", "skipped"]


async def test_signed_in_as_someone_else_meanwhile_it_is_not_made(live):
    made, later = [
        (await live.say("alice", word, new(word)))["items"][0] for word in ("ALPHA", "BRAVO")
    ]
    assert made["account"] == "alice@example.com"
    world = live.world  # noqa: F811
    connect(live.app, world.ours, world.alice, "alice-home")
    (item,) = (await live.approve("alice", made)).json()["items"]
    assert item["result"] == "failed" and "different account" in item["error"]
    assert live.app.calls == []
    connect(live.app, world.ours, world.alice, "alice")
    (item,) = (await live.approve("alice", later)).json()["items"]
    assert item["result"] == "done" and live.app.calls[0][0] == "alice"


async def test_a_change_that_may_have_been_made_is_not_sent_again_in_the_same_answer(
    live, monkeypatch
):
    from robothor.connections import tools

    monkeypatch.setattr(tools, "CALL_SECONDS", 2.0)
    store.update_preferences(live.actor("alice"), confirm_changes=False)
    live.app.trouble = "hold"
    live.app.may_answer.clear()
    await live.say("alice", "ALPHA", new("Once", n=1), new("Once", n=1), new("Other"))
    assert [given["title"] for *_, given in live.app.calls] == ["Once", "Other"]
    assert live.told("ALPHA").count("not known") == 3
    await live.say("alice", "BRAVO", new("Once", n=1))
    assert len(live.app.calls) == 3, "asked for again, it is"


async def test_a_change_whose_end_could_not_be_written_is_not_sent_again(live, monkeypatch):
    store.update_preferences(live.actor("alice"), confirm_changes=False)
    finish, failed = actions.finish, []

    def down_once(*args: Any) -> None:
        if not failed:
            failed.append(args)
            raise ConnectionError("the database went away")
        finish(*args)

    monkeypatch.setattr(actions, "finish", down_once)
    await live.say("alice", "ALPHA", new("Once"), new("Once"))
    assert failed and len(live.app.calls) == 1
    assert live.told("ALPHA").count("not known") == 2
    assert "Do not repeat" in str(live.seen["ALPHA"][-1]["messages"])


async def test_one_end_that_could_not_be_written_does_not_stop_the_rest(live, monkeypatch):
    (made,) = (await live.say("alice", "ALPHA", [new("One"), new("Two")]))["items"]
    finish, failed = actions.finish, []

    def down_once(*args: Any) -> None:
        if not failed:
            failed.append(args)
            raise ConnectionError("the database went away")
        finish(*args)

    monkeypatch.setattr(actions, "finish", down_once)
    monkeypatch.setattr(personal_apps, "WAIT_SECONDS", 1.0)
    after = (await live.approve("alice", made)).json()
    assert [i.get("result") for i in after["items"]] == [None, "done"]
    assert live.app.notes["alice"][1:] == ["One", "Two"]


async def test_running_out_of_time_never_says_try_again():
    from robothor.engine.tools.registry import timeout_guidance

    said = timeout_guidance("use_my_app")
    assert "not known" in said and "Do not" in said and "Retry" not in said


@pytest.mark.parametrize("bad", ['{"title": "\\ud800"}', '{"title": NaN}'])
async def test_what_cannot_be_sent_is_refused_before_anyone_is_asked(live, bad):
    call = ("use_my_app", {"app": "notes", "tool": "create_note", "arguments": json.loads(bad)})
    done = await live.say("alice", "ALPHA", call)
    assert "cannot be sent" in live.told("ALPHA") and "items" not in done


async def test_a_person_can_turn_the_question_off(live):
    store.update_preferences(live.actor("alice"), confirm_changes=False)
    done = await live.say("alice", "ALPHA", new("Now"))
    assert live.app.calls == [("alice", "create_note", {"title": "Now"})]
    assert [i["result"] for i in done["items"][0]["items"]] == ["done"]
    await live.say("bob", "BRAVO", new("Wait"))
    assert len(live.app.calls) == 1, "only for themselves"


async def test_stopping_an_answer_half_way_through_a_change_says_so_at_once(live):
    store.update_preferences(live.actor("alice"), confirm_changes=False)
    live.app.trouble = "hold"
    live.app.may_answer.clear()
    live.script["ALPHA"] = [[new("Half")]]
    chat_id = live.chats["alice"]
    saying = asyncio.create_task(live.post("alice", f"{chat_id}/messages", content="ALPHA"))
    while not live.app.calls:
        await asyncio.sleep(0.01)
    assert (await live.post("alice", f"{chat_id}/stop")).json() == {"stopped": True}
    await saying
    live.app.may_answer.set()
    (made,) = live.items("alice")
    assert made["status"] == "done" and "not known" in made["items"][0]["error"]


async def test_a_blocked_tool_is_refused_before_anyone_is_asked(live):
    offer = live.app.declaration(blocked_tools=["delete_*"])
    catalog.put(live.world.ours, catalog.Connector.model_validate(offer))
    done = await live.say("alice", "ALPHA", new("x", tool="delete_note"))
    assert "blocked" in live.told("ALPHA") and "items" not in done


async def test_the_next_answer_knows_how_it_went(live):
    (made,) = (await live.say("alice", "ALPHA", [new("Kept"), new("Left out")]))["items"]
    await live.approve("alice", made, 0)
    await live.say("alice", "BRAVO")
    asked = str(live.seen["BRAVO"][0]["messages"][-1]["content"])
    assert "Kept" in asked and "done" in asked and "skipped" in asked
    assert "<untrusted_content" in asked
    page = store.list_messages(live.actor("alice"), live.chats["alice"])
    assert "BRAVO please" in [m["content"] for m in page["messages"]], "stored as typed"


def proposed(live: Any, state: str = "waiting") -> str:
    """A change of an answer that was never finished. Its set."""
    alice = live.actor("alice")
    asked = actions.Asked(alice.tenant_id, alice.user_id, live.chats["alice"], "run-1")
    account = service.listing(alice.tenant_id, alice.user_id)[0].account
    made = actions.begin(
        asked, "notes", "Notes", account, "create_note", "", {"title": "Lost"},
        reads=False, state=state,
    )  # fmt: skip
    ((set_id,),) = live.world.sql(
        "SELECT set_id::text FROM assistant_actions WHERE id = %s", (made,)
    )
    return set_id


async def test_a_change_that_was_never_shown_cannot_be_decided(live):
    set_id = proposed(live)
    ((item,),) = live.world.sql(
        "SELECT id::text FROM assistant_actions WHERE set_id = %s", (set_id,)
    )
    refused = await live.decide("alice", set_id, decision="approve", itemIds=[item])
    assert refused.status_code == 404
    with pytest.raises(AssistantNotFound):
        actions.decide(live.actor("alice"), live.chats["alice"], set_id, [item])
    assert live.app.calls == []


async def test_what_a_broken_off_answer_proposed_is_gone(live):
    set_id = proposed(live)
    assert "items" not in await live.say("alice", "BRAVO")
    left = live.world.sql("SELECT 1 FROM assistant_actions WHERE set_id = %s", (set_id,))
    assert left == [] and live.items("alice") == []


@pytest.mark.parametrize(("seconds", "taken"), [(290, True), (310, False)])
async def test_an_approved_change_is_given_up_after_five_minutes(live, seconds, taken):
    set_id = proposed(live, "approved")
    live.world.sql(
        "UPDATE assistant_actions SET touched_at = clock_timestamp() - %s * interval '1 second' "
        "WHERE set_id = %s",
        (seconds, set_id),
    )
    assert bool(actions.next_approved(live.actor("alice"), set_id)) is taken


# ─── What was done under their name ──────────────────────────────────


async def test_the_list_of_what_was_done_is_theirs_alone(live):
    (made,) = (await live.say("alice", "ALPHA", LOOK, [new("One"), new("Two")]))["items"]
    assert [d["text"] for d in actions.activity(live.actor("alice"))] == [
        "Looked something up in Notes"
    ], "a change that waits is not done"
    await live.approve("alice", made)
    assert [d["text"] for d in actions.activity(live.actor("alice"))] == [
        "Created 2 notes in Notes",
        "Looked something up in Notes",
    ]
    assert actions.activity(live.actor("bob")) == []
    for nobody in (
        replace(live.actor("alice"), is_service=True),
        replace(live.actor("bob"), role="owner"),
    ):
        with contextlib.suppress(AssistantNotFound):
            assert actions.activity(nobody) == []


async def test_deleting_the_chat_deletes_the_words_and_keeps_the_record(live):
    (made,) = (await live.say("alice", "ALPHA", [new("Secret one"), new("Secret two")]))["items"]
    await live.approve("alice", made, 0)
    store.delete_chat(live.actor("alice"), live.chats["alice"])
    rows = live.world.sql(
        "SELECT to_jsonb(a)::text FROM assistant_actions a WHERE user_id = %s",
        (live.world.alice,),
    )
    assert len(rows) == 1 and "Secret" not in str(rows)
    assert [d["text"] for d in actions.activity(live.actor("alice"))] == ["Created 1 note in Notes"]


async def test_what_the_app_said_goes_with_the_chat(live):
    (made, late) = (await live.say("alice", "ALPHA", new("One"), new("x", "delete_note")))["items"]
    await live.approve("alice", made)
    live.app.trouble = "hold"
    live.app.may_answer.clear()
    asked = asyncio.create_task(live.approve("alice", late))
    while len(live.app.calls) < 2:
        await asyncio.sleep(0.01)
    assert "ok: create_note" in str(live.world.sql("SELECT answer FROM assistant_actions"))
    store.delete_chat(live.actor("alice"), live.chats["alice"])
    live.app.may_answer.set()
    await asked
    while personal_apps._working:
        await asyncio.sleep(0.01)
    rows = live.world.sql(
        "SELECT state, answer, arguments::text FROM assistant_actions WHERE user_id = %s",
        (live.world.alice,),
    )
    assert rows == [("done", None, "{}")] * 2


async def test_what_was_looked_for_is_not_recorded(live):
    given = {"app": "notes", "tool": "list_notes", "arguments": {"about": "zanzibarite"}}
    await live.say("alice", "ALPHA", ("use_my_app", given))
    assert live.app.calls[0][2] == {"about": "zanzibarite"}
    rows = live.world.sql(
        "SELECT arguments::text, answer FROM assistant_actions WHERE user_id = %s",
        (live.world.alice,),
    )
    assert rows == [("{}", None)]


async def test_nothing_of_it_is_in_any_other_table_or_in_the_log(live, caplog):
    """Every table and every log line, for what was sent and what came back."""
    caplog.set_level(logging.DEBUG)
    live.app.notes["alice"] = ["zanzibarite"]
    (made,) = (await live.say("alice", "ALPHA", LOOK, new("zanzibarite")))["items"]
    await live.approve("alice", made)
    live.app.trouble = "hang up"
    (made,) = (await live.say("alice", "BRAVO", new("zanzibarite")))["items"]
    await live.approve("alice", made)
    live.app.trouble = None
    live.app.asks_first = {"jsonrpc": "2.0", "id": "p1", "method": "zanzibarite"}
    (made,) = (await live.say("alice", "CHARLIE", new("zanzibarite")))["items"]
    assert (await live.approve("alice", made)).json()["items"][0]["result"] == "done"
    assert live.app.replied.is_set()
    assert "zanzibarite" not in caplog.text
    tables = live.world.sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    found = {
        table
        for (table,) in tables
        if live.world.sql(f"SELECT 1 FROM {table} t WHERE t::text LIKE '%%zanzibarite%%' LIMIT 1")
    }
    assert found == {"assistant_actions"}


# ─── Nobody else has these tools ─────────────────────────────────────


def test_only_the_assistant_in_a_private_chat_is_offered_them():
    registry = get_registry()
    wants = sorted(PERSONAL_APP_TOOLS)

    def offered(agent: str, **config: Any) -> set[str]:
        made = AgentConfig(id=agent, name=agent, **config)
        return set(registry.get_tool_names(made)) & PERSONAL_APP_TOOLS

    with private_chat():
        assert offered("assistant", tools_allowed=["get_task"]) == PERSONAL_APP_TOOLS
        assert offered("assistant", tools_denied=wants) == set()
        for agent in ("main", "helper"):
            assert offered(agent) == offered(agent, tools_allowed=wants) == set()
            assert offered(agent, tools_opt_in=wants) == set()
    assert offered("assistant") == offered("assistant", tools_allowed=wants) == set()


@pytest.mark.parametrize("how", ["another agent", "no run", "her main chat", "scheduled"])
async def test_a_call_from_anywhere_else_is_refused(live, how):
    world = live.world  # noqa: F811
    given = {"tenant_id": world.ours, "user_id": world.alice, "user_role": "member"}
    if how in ("another agent", "no run"):
        agent = "main" if how == "another agent" else "assistant"
        for tool, args in (LOOK, new("x"), ("list_my_apps", {"app": "notes"})):
            answer = await get_registry().execute(tool, args, agent_id=agent, **given)
            assert "private Assistant chat" in answer["error"]
    else:
        live.script["ALPHA"] = [[LOOK], [new("x")]]
        key = assistant_session_key(live.chats["alice"])
        scheduled = how == "scheduled"
        with private_chat():
            await chat._runner.execute(
                agent_id="assistant",
                message="ALPHA",
                trigger_type=TriggerType.CRON if scheduled else TriggerType.WEBCHAT,
                trigger_detail=f"webchat:{key}" if scheduled else "webchat:agent:main:primary",
                identity=resolve_identity("webchat", world.alice, world.ours),
                **given,
            )
        assert live.told("ALPHA").count("private Assistant chat") == 2
    assert live.app.asked == []
    assert (
        live.world.sql("SELECT 1 FROM assistant_actions WHERE user_id = %s", (world.alice,)) == []
    )
