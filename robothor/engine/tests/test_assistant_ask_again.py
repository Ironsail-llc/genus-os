"""An answer that did not come: what the person is told, and asking again.

Real: the engine's routes and tokens, the rows and their row-level security, and in
the last tests the runner. Only the model is a stand-in.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from litellm.main import acompletion as _acompletion

from robothor.assistant import files, store
from robothor.assistant.keys import assistant_session_key
from robothor.connections.tests.fake_tools_app import tools_app  # noqa: F401
from robothor.connections.tests.support import connections_dsn, world  # noqa: F401
from robothor.engine import assistant_chat, chat, chat_store, model_waiting
from robothor.engine.models import RunStatus
from robothor.engine.tests.test_assistant_chat import (  # noqa: F401 - pytest fixtures
    as_role,
    chat_id,
    events,
    kept,
    model,
    send,
)
from robothor.engine.tests.test_model_waiting import RefusedError
from robothor.engine.tests.test_personal_apps import live  # noqa: F401
from robothor.views.tests.conftest import firms, ours  # noqa: F401 - pytest fixtures
from tests.rls_app_role import app_role  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.integration

DOWN = (
    "The AI model is not answering right now. Your question is saved. Try again in a few minutes."
)


def messages(ours, chat_id: str) -> list[dict[str, Any]]:  # noqa: F811
    return list(store.list_messages(ours.actor("member"), chat_id)["messages"])


async def again(client: Any, chat_id: str, message_id: Any) -> Any:  # noqa: F811
    return await client.post(f"/chat/assistant/{chat_id}/messages/{message_id}/retry")


@pytest.fixture
def fails(model, monkeypatch):  # noqa: F811
    """The next answer fails, because the model is down or for another reason."""
    execute = model.execute

    def set_to(*, down: bool) -> None:
        async def failing(**asked: Any) -> Any:
            if down:
                await asked["on_status"]({"event": "model_waiting", "seconds": 1})
                await asked["on_status"]({"event": "model_unavailable"})
            model.outcome = {"status": RunStatus.FAILED}
            try:
                return await execute(**asked)
            finally:
                model.outcome = {}
                monkeypatch.setattr(model, "execute", execute)

        monkeypatch.setattr(model, "execute", failing)

    return set_to


@pytest.mark.parametrize(
    ("down", "why", "text"),
    [(True, "model_unavailable", DOWN), (False, "error", assistant_chat.NOT_FINISHED)],
)
async def test_the_person_reads_the_same_now_and_later(
    as_role,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
    down,
    why,
    text,
) -> None:
    fails(down=down)
    said = events(await send(as_role(), chat_id, "Plan my week"))
    assert [data for name, data in said if name == "model_waiting"] == (
        [{"event": "model_waiting", "seconds": 1}] if down else []
    )
    assert "model_unavailable" not in [name for name, _ in said], "done says it"
    done = said[-1][1]
    assert (done["status"], done["failed"], done["text"]) == ("failed", why, text)
    line = messages(ours, chat_id)[-1]
    assert (line["id"], line["failed"], line["content"]) == (done["messageId"], why, text)


async def test_a_finished_answer_is_not_marked(as_role, model, ours, chat_id) -> None:  # noqa: F811
    done = events(await send(as_role(), chat_id))[-1][1]
    assert "failed" not in done and "failed" not in messages(ours, chat_id)[-1]


async def test_asking_again_answers_the_same_question_in_the_same_place(
    as_role,  # noqa: F811
    model,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
) -> None:
    me, alice = as_role(), ours.actor("member")
    await send(me, chat_id, "Hello")
    note = files.add_file(alice, name="late.txt", data=b"words")
    fails(down=True)
    path = f"/chat/assistant/{chat_id}/messages"
    await me.post(path, json={"content": "Sum this up", "fileIds": [note["id"]]})
    question, failed = messages(ours, chat_id)[-2:]
    said = events(await again(me, chat_id, failed["id"]))

    name, turn = said[0]
    assert (name, turn["chatId"], turn["replaces"]) == ("turn", chat_id, failed["id"])
    assert turn["message"] == question
    done = said[-1][1]
    assert (done["status"], done["messageId"]) == ("completed", failed["id"])
    now = messages(ours, chat_id)
    assert [(m["role"], m["content"]) for m in now] == [
        ("user", "Hello"),
        ("assistant", "Answer 1"),
        ("user", "Sum this up"),
        ("assistant", done["text"]),
    ]
    assert now[-1]["id"] == failed["id"] and "failed" not in now[-1]

    first, second = model.calls[-2:]
    assert second["typed_message"] == "Sum this up"
    assert second["message"] == first["message"] and "late.txt" in second["message"]
    assert second["conversation_history"] == first["conversation_history"]
    assert [m["content"] for m in second["conversation_history"]] == ["Hello", "Answer 1"]


async def test_it_can_fail_again_and_be_asked_again(
    as_role,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
) -> None:
    fails(down=False)
    first = events(await send(as_role(), chat_id))[-1][1]
    fails(down=True)
    second = events(await again(as_role(), chat_id, first["messageId"]))[-1][1]
    assert (second["messageId"], second["failed"]) == (first["messageId"], "model_unavailable")
    assert [m["content"] for m in messages(ours, chat_id)] == ["Hello", DOWN]
    assert events(await again(as_role(), chat_id, first["messageId"]))[-1][1]["text"] == "Answer 3"


async def test_what_the_failed_answer_made_stays_under_it(
    as_role,  # noqa: F811
    model,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
) -> None:
    alice = ours.actor("member")
    fails(down=True)
    failing = model.execute

    async def after_a_file(**asked: Any) -> Any:
        await asyncio.to_thread(
            files.add_made_file, alice, chat_id, name="a.txt", mime="text/plain", data=b"a"
        )
        return await failing(**asked)

    model.execute = after_a_file
    failed = events(await send(as_role(), chat_id))[-1][1]
    done = events(await again(as_role(), chat_id, failed["messageId"]))[-1][1]
    assert [i["title"] for i in done["items"]] == ["a.txt"]
    assert messages(ours, chat_id)[-1]["items"] == done["items"]


async def test_only_the_last_question_when_it_failed(
    as_role,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
) -> None:
    fails(down=True)
    failed = events(await send(as_role(), chat_id))[-1][1]["messageId"]
    question = messages(ours, chat_id)[0]["id"]
    answered = events(await send(as_role(), chat_id, "Never mind"))[-1][1]["messageId"]
    before = messages(ours, chat_id)
    for wrong in (failed, question, answered, 2**62, "x"):
        refused = await again(as_role(), chat_id, wrong)
        assert refused.status_code == 422, wrong
        assert set(refused.json()["detail"]) == {"error", "message", "field"}
    assert messages(ours, chat_id) == before
    assert not assistant_chat._turns


async def test_nobody_else_can_ask_again(as_role, fails, ours, chat_id) -> None:  # noqa: F811
    fails(down=True)
    failed = events(await send(as_role(), chat_id))[-1][1]["messageId"]
    for other in (as_role("admin"), as_role("owner")):
        assert (await again(other, chat_id, failed)).status_code == 404
    other_chat = str(store.create_chat(ours.actor("member"))["id"])
    assert (await again(as_role(), other_chat, failed)).status_code == 422


async def test_one_at_a_time_and_stop(as_role, model, fails, ours, chat_id) -> None:  # noqa: F811
    fails(down=True)
    me = as_role()
    failed = events(await send(me, chat_id))[-1][1]["messageId"]
    model.gate = asyncio.Event()
    model.started.clear()
    asked = asyncio.create_task(again(me, chat_id, failed))
    await asyncio.wait_for(model.started.wait(), 10)
    assert (await again(me, chat_id, failed)).status_code == 409
    assert (await me.post(f"/chat/assistant/{chat_id}/stop")).json() == {"stopped": True}
    done = events(await asked)[-1][1]
    assert (done["status"], done["messageId"]) == ("stopped", failed)
    assert kept(ours, chat_id) == [("user", "Hello"), ("assistant", "Let me")]


async def test_a_chat_deleted_meanwhile_stays_deleted(
    as_role,  # noqa: F811
    model,  # noqa: F811
    fails,
    ours,  # noqa: F811
    chat_id,  # noqa: F811
) -> None:
    fails(down=True)
    failed = events(await send(as_role(), chat_id))[-1][1]["messageId"]
    model.gate = asyncio.Event()
    model.started.clear()
    asked = asyncio.create_task(again(as_role(), chat_id, failed))
    await asyncio.wait_for(model.started.wait(), 10)
    await asyncio.to_thread(store.delete_chat, ours.actor("member"), chat_id)
    model.gate.set()
    assert events(await asked)[-1][1]["messageId"] is None
    left = chat_store.load_session(assistant_session_key(chat_id), tenant_id=ours.tenant)
    assert not left.get("history")


# ─── with the runner and a model server that is down ─────────────────────


class Server:
    """A model server that refuses ``refusals`` times and then answers."""

    def __init__(self, real: Any) -> None:
        self.real, self.refusals, self.asked = real, 0, 0

    async def __call__(self, **request: Any) -> Any:
        self.asked += 1
        if self.refusals:
            self.refusals -= 1
            raise RefusedError(503, "cannot answer: a-word-from-the-chat")
        return await self.real(**request, mock_response="Here it is")


@pytest.fixture
def server(live, monkeypatch):  # noqa: F811
    monkeypatch.delattr(chat._runner, "execute")  # streamed, as people have it
    monkeypatch.setattr("robothor.engine.model_breaker._BREAKER._models", {})
    made = Server(_acompletion)
    with patch("litellm.acompletion", made):
        yield made


async def _say(live: Any, path: str, **body: Any) -> list[tuple[str, dict[str, Any]]]:  # noqa: F811
    return events(await live.post("alice", f"{live.chats['alice']}/{path}", **body))


async def test_a_short_outage_only_takes_a_moment(live, server, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(model_waiting, "PAUSES", (0.01,) * 5)
    server.refusals = 4
    said = await _say(live, "messages", content="a-word-from-the-chat")
    assert [name for name, _ in said if name == "model_waiting"] == ["model_waiting"] * 4
    assert (said[-1][1]["status"], said[-1][1]["text"]) == ("completed", "Here it is")


async def test_a_long_outage_is_said_and_asked_again_afterwards(
    live,  # noqa: F811
    server,
    monkeypatch,
    caplog,
) -> None:
    monkeypatch.setattr(model_waiting, "PAUSES", (0.01,) * 5)
    with caplog.at_level("DEBUG"):
        for _ in range(4):  # more than it takes to stop asking a model that fails
            server.refusals = 6
            done = (await _say(live, "messages", content="a-word-from-the-chat"))[-1][1]
            assert (done["text"], done["failed"]) == (DOWN, "model_unavailable")
            assert server.refusals == 0
        said = await _say(live, f"messages/{done['messageId']}/retry")
    assert (said[-1][1]["status"], said[-1][1]["text"]) == ("completed", "Here it is")
    log = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("robothor"))
    assert "a-word-from-the-chat" not in log


async def test_stop_ends_the_wait(live, server) -> None:  # noqa: F811
    """With the real pauses."""
    server.refusals = 99
    chat_id = live.chats["alice"]  # noqa: F811
    asked = asyncio.create_task(_say(live, "messages", content="Hello"))
    async with asyncio.timeout(30):
        while server.asked < 2:
            await asyncio.sleep(0.02)
    async with asyncio.timeout(5):
        assert (await live.post("alice", f"{chat_id}/stop")).json() == {"stopped": True}
        assert (await asked)[-1][1]["status"] == "stopped"
