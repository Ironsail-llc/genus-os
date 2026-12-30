"""Ordering of asynchronous writes to the same stored conversation."""

from __future__ import annotations

import asyncio
import threading

import pytest

from robothor.constants import DEFAULT_TENANT
from robothor.engine import chat_store, task_registry, telegram_delivery

KEY = "fictional-history"


@pytest.fixture
def registry(monkeypatch):
    async def noop(*_args, **_kwargs):
        pass

    tasks = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "_instance", tasks)
    monkeypatch.setattr(chat_store, "_embed_turns", noop)
    monkeypatch.setattr(chat_store, "_index_segments", noop)
    return tasks


@pytest.fixture
async def pending(monkeypatch):
    """Pause database work at submission, without depending on thread timing."""
    loop = asyncio.get_running_loop()
    jobs = []

    def submit(_executor, action):
        future = loop.create_future()
        jobs.append((future, action))
        return future

    monkeypatch.setattr(loop, "run_in_executor", submit)
    return jobs


def exchange(text, key=KEY):
    return chat_store.save_exchange_async(key, text, "reply")


async def settle(pending, result=None):
    future, _ = pending.pop(0)
    future.set_result(result)
    await asyncio.sleep(0)
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_only_waiting_writes_are_cancellable(pending, registry):
    first = registry.spawn(exchange("first"))
    cancelled = registry.spawn(exchange("queued"))
    await asyncio.sleep(0)
    cancelled.cancel()
    later = registry.spawn(exchange("later"))
    await asyncio.sleep(0)
    assert len(pending) == 1
    await settle(pending, [1, 2])
    assert len(pending) == 1
    await settle(pending, [3, 4])
    await registry.drain(timeout=2)
    assert first.result() == [1, 2] and cancelled.cancelled()
    assert later.result() == [3, 4]


@pytest.mark.asyncio
async def test_other_conversations_start_even_if_a_writer_is_blocked(pending, registry):
    first = registry.spawn(exchange("first"))
    later = registry.spawn(exchange("later"))
    independent = registry.spawn(exchange("independent", "different-key"))
    await asyncio.sleep(0)
    assert len(pending) == 2
    pending[1][0].set_result([2, 3])
    assert await asyncio.wait_for(independent, 1) == [2, 3]
    assert not first.done() and not later.done()
    pending.pop()
    await settle(pending, [1, 4])
    await settle(pending, [5, 6])
    await registry.drain(timeout=2)
    assert later.result() == [5, 6]


@pytest.mark.asyncio
async def test_executor_failure_leaves_the_next_writer_runnable(pending, registry):
    first = registry.spawn(exchange("first"))
    later = registry.spawn(exchange("next"))
    await asyncio.sleep(0)
    assert len(pending) == 1
    failed, _ = pending.pop()
    failed.set_exception(RuntimeError("synthetic write error"))
    assert await first is None
    await settle(pending, [3, 4])
    assert await later == [3, 4]


@pytest.mark.asyncio
async def test_submission_failure_and_idle_queue_keep_no_conversation_key(registry, monkeypatch):
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:

        def reject(*_args):
            raise RuntimeError("synthetic pool unavailable")

        patch.setattr(loop, "run_in_executor", reject)
        assert await exchange("not saved") is None
    monkeypatch.setattr(chat_store, "save_exchange", lambda *_args, **_kw: [1, 2])
    assert await asyncio.wait_for(exchange("save"), 2) == [1, 2]
    await registry.drain()
    assert (loop, DEFAULT_TENANT, KEY) not in chat_store._ordered_writes


@pytest.mark.asyncio
async def test_drain_deadline_cancels_the_waiter_but_keeps_the_live_writer(monkeypatch, registry):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    seen = []

    def write(_key, text, _reply, **_kw):
        if text == "first":
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise TimeoutError("test writer was never released")
        seen.append(text)
        return [1, 2]

    monkeypatch.setattr(chat_store, "save_exchange", write)
    saving = registry.spawn(exchange("first"))
    await asyncio.wait_for(started.wait(), 2)
    drain = asyncio.create_task(registry.drain(timeout=0))
    later = asyncio.create_task(exchange("later"))
    try:
        done, _ = await asyncio.wait({drain}, timeout=1)
        assert done == {drain} and saving.cancelled()
        assert not later.done() and not seen
    finally:
        release.set()
        await asyncio.gather(drain, later)
        await registry.drain()
    assert seen == ["first", "later"]


@pytest.mark.asyncio
async def test_clear_between_a_direct_write_and_a_telegram_reply(pending, registry, monkeypatch):
    seen = []

    def save(_key, text, _reply, **_kw):
        seen.append(text)
        return [1, 2]

    def clear(_key, **_kw):
        seen.append("clear")

    monkeypatch.setattr(chat_store, "save_exchange", save)
    monkeypatch.setattr(chat_store, "clear_session", clear)
    first = registry.spawn(exchange("plan"))
    clear_task = registry.spawn(chat_store.clear_session_async(KEY))
    final = registry.spawn(
        telegram_delivery.persist_and_map(
            chat_store.save_exchange_async,
            session_key=KEY,
            user_text="next",
            output_text="reply",
            model=None,
            tenant_id=DEFAULT_TENANT,
            user_extras=None,
            user_message_id=None,
            chat_id="fictional",
            assistant_platform_ids=[],
            author_run_id=None,
        )
    )
    await asyncio.sleep(0)
    for _ in range(3):
        assert len(pending) == 1
        await settle(pending, pending[0][1]())
    await asyncio.gather(first, clear_task, final)
    await registry.drain()
    assert seen == ["plan", "clear", "next"]


@pytest.mark.asyncio
async def test_single_messages_and_surface_writes_wait_after_clear(pending, registry):
    registry.spawn(chat_store.clear_session_async(KEY))
    registry.spawn(chat_store.save_message_async(KEY, "user", "new turn"))
    surface = registry.spawn(chat_store.save_channel_surface_async(KEY, "note", "agent"))
    await asyncio.sleep(0)
    for result in [None, None, 9]:
        assert len(pending) == 1
        await settle(pending, result)
    await registry.drain()
    assert surface.result() == 9
