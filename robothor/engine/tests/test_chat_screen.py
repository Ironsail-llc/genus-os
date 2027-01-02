"""``ui_context`` on a chat send: re-read as the sender, told to the model for
one turn, and kept out of the conversation."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from robothor.engine.chat import _get_session, _sessions, init_chat, router
from robothor.engine.models import AgentRun, RunStatus

KEY = "screen:main:e2e"
SCREEN = {"place": "chat", "selection": [{"type": "person", "id": "x"}]}


@pytest.fixture
async def client(engine_config, current_chat_cache):
    from fastapi import FastAPI

    _sessions.clear()
    runner = MagicMock()
    runner.config = engine_config
    runner.execute = AsyncMock(
        return_value=AgentRun(id="r1", status=RunStatus.COMPLETED, output_text="Done.")
    )
    app = FastAPI()
    with patch("robothor.engine.chat.load_all_sessions", return_value={}):
        init_chat(runner, engine_config)
    app.include_router(router)
    with (
        patch("robothor.engine.chat.save_exchange_async", new=AsyncMock()) as saved,
        patch("robothor.memory.conversation_ingest.ingest_conversation_session", new=AsyncMock()),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield SimpleNamespace(http=c, runner=runner, saved=saved)
    _sessions.clear()


async def _send(client, **body):
    res = await client.http.post(
        "/chat/send", json={"session_key": KEY, "message": "Who are these?", **body}
    )
    assert res.status_code == 200
    return client.runner.execute.call_args.kwargs


@pytest.mark.asyncio
async def test_the_model_is_told_and_the_conversation_is_not(client):
    with patch(
        "robothor.engine.chat.screen_note", new=AsyncMock(return_value="\n\n(On screen: 1)")
    ):
        given = await _send(client, ui_context=SCREEN)
    assert given["message"] == "Who are these?\n\n(On screen: 1)"
    assert given["typed_message"] == "Who are these?"
    assert "On screen" not in str(_get_session(KEY).history)
    assert "On screen" not in str(client.saved.call_args)


@pytest.mark.asyncio
async def test_the_ids_are_read_as_the_sender():
    from robothor.engine.chat_screen import screen_note

    auth = SimpleNamespace(user_id="u1", role="member", tenant_id="acme", is_service=False)
    with patch("robothor.views.context.turn_note", return_value="note") as turn_note:
        assert await screen_note(auth, {"ui_context": SCREEN}) == "note"
    actor, raw = turn_note.call_args.args
    assert (actor.user_id, actor.role, actor.tenant_id, raw) == ("u1", "member", "acme", SCREEN)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [None, "x", [], 7])
async def test_nothing_readable_adds_nothing(client, raw):
    given = await _send(client, ui_context=raw)
    assert given["message"] == "Who are these?"


@pytest.mark.asyncio
async def test_a_service_token_has_no_screen():
    from robothor.engine.chat_screen import screen_note

    auth = SimpleNamespace(user_id="svc", role="service", tenant_id="acme", is_service=True)
    assert await screen_note(auth, {"ui_context": SCREEN}) == ""
