"""A rapid follow-up must see the preceding save after a withdrawal."""

import asyncio
from threading import Event
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from robothor.engine import chat
from robothor.engine.chat_history import ChatHistory, HistoryRead, StoredHistory, model_history
from robothor.engine.models import AgentRun, RunStatus


@pytest.mark.asyncio
@pytest.mark.parametrize("first_save", [False, True], ids=["after-withdrawal", "first-exchange"])
async def test_rapid_followup_waits_for_valid_prior_exchange(
    engine_config, monkeypatch, first_save
):
    chat._sessions.clear()
    runner = AsyncMock()
    runner.config = engine_config
    seen = []

    async def execute(**kwargs):
        seen.append(kwargs.get("conversation_history"))
        return AgentRun(status=RunStatus.COMPLETED, output_text=f"reply {len(seen)}")

    runner.execute.side_effect = execute
    app = FastAPI()
    with patch("robothor.engine.chat.load_all_sessions", return_value={}):
        chat.init_chat(runner, engine_config)
    app.include_router(chat.router)

    release_save = asyncio.Event()
    persisted = False
    read_started = Event()

    async def delayed_save(*_args, **_kwargs):
        nonlocal persisted
        await release_save.wait()
        persisted = True
        return [1, 2]

    def eligible_rows(session_key, *, limit, tenant_id, refresh=False):
        read_started.set()
        if first_save and not refresh:
            # The first exchange creates the session in the same transaction.
            return (HistoryRead(tenant_id, session_key, 7, 0), None) if persisted else None
        rows = (
            [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "reply 1"},
            ]
            if persisted
            else []
        )
        return HistoryRead(tenant_id, session_key, 7, 0 if first_save else 1), rows

    monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", eligible_rows)
    monkeypatch.setattr("robothor.engine.chat_store.open_chat_session", lambda *a, **kw: 7)
    with (
        patch("robothor.engine.chat.save_exchange_async", side_effect=delayed_save),
        patch("robothor.engine.chat.remember_exchange"),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(
                "/chat/send", json={"session_key": "agent:main:primary", "message": "first"}
            )
            assert first.status_code == 200
            assert len(chat._sessions["agent:main:primary"].history) == 2
            read_started.clear()  # Only a read on the second turn may release the save.
            second_call = asyncio.create_task(
                client.post(
                    "/chat/send", json={"session_key": "agent:main:primary", "message": "second"}
                )
            )
            try:
                assert await asyncio.to_thread(read_started.wait, 3)
            finally:
                release_save.set()
            second = await second_call
            assert second.status_code == 200
    assert seen[1] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply 1"},
    ]


@pytest.mark.asyncio
async def test_failed_first_save_cannot_restore_missing_history(monkeypatch):
    cached = ChatHistory([{"role": "assistant", "content": "unsaved reply"}])
    cached.track_save(asyncio.create_task(asyncio.sleep(0, result=None)))
    monkeypatch.setattr(
        "robothor.engine.chat_store.load_model_history_if_withdrawn", lambda *a, **kw: None
    )
    assert await model_history("key", cached, tenant_id="test-tenant") == []


@pytest.mark.asyncio
async def test_unwithdrawn_cache_does_not_wait_for_save(monkeypatch):
    release = asyncio.Event()
    pending = asyncio.create_task(release.wait())
    cached = ChatHistory(StoredHistory(7, []))
    cached.append({"role": "user", "content": "valid unsaved turn"})
    cached.track_save(pending)
    monkeypatch.setattr(
        "robothor.engine.chat_store.load_model_history_if_withdrawn",
        lambda key, *, limit, tenant_id: (HistoryRead(tenant_id, key, 7, 0), None),
    )
    try:
        assert (
            await asyncio.wait_for(model_history("key", cached, tenant_id="test-tenant"), 1)
            == cached
        )
        assert not pending.done()
    finally:
        release.set()
        await pending


@pytest.mark.asyncio
async def test_failed_save_refreshes_only_durable_eligible_rows(monkeypatch):
    async def broken_save():
        raise RuntimeError("synthetic store failure")

    cached = ChatHistory([{"role": "assistant", "content": "withdrawn cached turn"}])
    cached.track_save(asyncio.create_task(broken_save()))
    reads = []

    def safe_rows(key, *, limit, tenant_id):
        reads.append(1)
        return HistoryRead(tenant_id, key, 7, 1), [{"role": "user", "content": "valid row"}]

    monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", safe_rows)
    assert await model_history("key", cached, tenant_id="test-tenant") == [
        {"role": "user", "content": "valid row"}
    ]
    assert len(reads) == 2


@pytest.mark.asyncio
async def test_cancelled_save_does_not_cancel_new_reader(monkeypatch):
    async def not_saved():
        await asyncio.Event().wait()

    old_save = asyncio.create_task(not_saved())
    old_save.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old_save
    cached = ChatHistory([{"role": "assistant", "content": "withdrawn cached turn"}])
    cached.track_save(old_save)
    monkeypatch.setattr(
        "robothor.engine.chat_store.load_model_history_if_withdrawn",
        lambda key, *, limit, tenant_id: (
            HistoryRead(tenant_id, key, 7, 1),
            [{"role": "user", "content": "valid row"}],
        ),
    )
    assert await model_history("key", cached, tenant_id="test-tenant") == [
        {"role": "user", "content": "valid row"}
    ]


@pytest.mark.asyncio
async def test_cancelling_reader_does_not_cancel_earlier_save(monkeypatch):
    release = asyncio.Event()
    pending = asyncio.create_task(release.wait())
    cached = ChatHistory([{"role": "user", "content": "valid unsaved turn"}])
    cached.track_save(pending)
    read_started = Event()

    def safe_rows(key, *, limit, tenant_id):
        read_started.set()
        return HistoryRead(tenant_id, key, 7, 1), []

    monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", safe_rows)
    reading = asyncio.create_task(model_history("key", cached, tenant_id="test-tenant"))
    try:
        assert await asyncio.to_thread(read_started.wait, 3)
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert not pending.cancelled()
    finally:
        release.set()
        await pending


@pytest.mark.asyncio
async def test_old_then_current_withdrawal_preserves_only_remaining_rows(monkeypatch):
    cached = ChatHistory(
        [
            {"role": "user", "content": "old"},
            {"role": "assistant", "content": "current"},
        ]
    )
    remaining = [{"role": "assistant", "content": "current"}]

    def safe_rows(key, *, limit, tenant_id):
        return HistoryRead(tenant_id, key, 7, 1), list(remaining)

    monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", safe_rows)
    assert await model_history("key", cached, tenant_id="test-tenant") == remaining
    remaining.clear()
    assert await model_history("key", cached, tenant_id="test-tenant") == []


@pytest.mark.asyncio
async def test_interrupted_reply_is_available_to_the_next_turn(monkeypatch):
    from types import SimpleNamespace

    from robothor.auth.deps import AuthContext
    from robothor.engine.chat_delivery import deliver_interruption
    from robothor.engine.runtime.current import active_context

    session = chat.ChatSession()
    key = "agent:main:user:example"
    auth = AuthContext(user_id="example", tenant_id="test-tenant", role="owner", typ="user")
    context = SimpleNamespace(
        tenant_id=auth.tenant_id, principal_id=auth.user_id, request_id="test"
    )
    permitted = []
    release_save = asyncio.Event()
    saved = asyncio.Event()
    read_started = Event()

    async def delayed_save(_key, question, reply, **kwargs):
        await release_save.wait()
        permitted.extend(
            [{"role": "user", "content": question}, {"role": "assistant", "content": reply}]
        )
        saved.set()
        return [3, 4]

    def load_rows(key, *, tenant_id, limit):
        snapshot = list(permitted)
        read_started.set()
        return HistoryRead(tenant_id, key, 7, 1), snapshot

    monkeypatch.setattr("robothor.engine.chat_store.save_exchange_async", delayed_save)
    monkeypatch.setattr("robothor.engine.chat_store.load_model_history_if_withdrawn", load_rows)
    marker = active_context.set(context)
    try:
        result = {"text": "The first step finished", "run_id": "example"}
        with patch("robothor.engine.chat_delivery._saved_request", return_value=result):
            assert await deliver_interruption(asyncio.Queue(), session, auth, key, "Start the task")
        followup = asyncio.create_task(
            model_history(key, session.history, tenant_id=auth.tenant_id)
        )
        assert await asyncio.to_thread(read_started.wait, 3)
    finally:
        active_context.reset(marker)
        release_save.set()
    await asyncio.wait_for(saved.wait(), 3)
    assert await asyncio.wait_for(followup, 3) == [
        {"role": "user", "content": "Start the task"},
        {"role": "assistant", "content": "The first step finished"},
    ]
