"""Pure ordering checks for ordinary background capture after a saved turn."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from robothor.engine import conversation_memory, early_done, task_registry
from robothor.memory import conversation_ingest


def _remember(history, after):
    conversation_memory.remember_exchange(
        session_key="fictional-key",
        history=history,
        agent_id="main",
        channel="webchat",
        run_id="fictional-run",
        tenant_id="synthetic-scope",
        name="capture",
        after=after,
    )


@pytest.mark.asyncio
async def test_capture_waits_for_save_and_keeps_one_snapshot(monkeypatch):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "get_task_registry", lambda: registry)
    started = asyncio.Event()
    allow_save = asyncio.Event()
    observed = []

    async def save():
        started.set()
        await allow_save.wait()
        observed.append("saved")
        return [1, 2]

    async def capture(*, history, **_kwargs):
        observed.append(("captured", list(history)))

    monkeypatch.setattr(conversation_ingest, "ingest_conversation_session", capture)
    saving = asyncio.create_task(save())
    history = [{"role": "user", "content": "fictional reminder"}]
    _remember(history, saving)
    history.append({"role": "assistant", "content": "later"})
    await started.wait()
    await asyncio.sleep(0)
    assert observed == []
    allow_save.set()
    await registry.drain()
    assert observed == ["saved", ("captured", [{"role": "user", "content": "fictional reminder"}])]


@pytest.mark.asyncio
async def test_failed_save_and_cancelled_reader_do_not_start_capture(monkeypatch):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "get_task_registry", lambda: registry)
    capture = AsyncMock()
    monkeypatch.setattr(conversation_ingest, "ingest_conversation_session", capture)

    failed = asyncio.get_running_loop().create_future()
    _remember([], failed)
    failed.set_exception(RuntimeError("fictional save failed"))
    await registry.drain()
    capture.assert_not_awaited()

    saving = asyncio.get_running_loop().create_future()
    _remember([], saving)
    await asyncio.sleep(0)
    assert registry.cancel_all() == 1
    await registry.drain()
    assert not saving.cancelled()
    saving.set_result([1, 2])
    capture.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_pending_save_still_captures_once(monkeypatch):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "get_task_registry", lambda: registry)
    capture = AsyncMock()
    monkeypatch.setattr(conversation_ingest, "ingest_conversation_session", capture)
    _remember([], None)
    await registry.drain()
    capture.assert_awaited_once()


@pytest.mark.parametrize("released", [False, True])
@pytest.mark.asyncio
async def test_early_delivery_returns_save_task_without_waiting(monkeypatch, released):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(early_done, "get_task_registry", lambda: registry)
    delivered = []
    blocked = asyncio.Event()

    async def deliver(_run):
        delivered.append("answer")
        return "answer"

    async def save():
        await blocked.wait()
        return [1, 2]

    early = early_done.EarlyRelease(deliver)
    run = SimpleNamespace()
    if released:
        await early.callback()(run)
    saving = early.spawn(save(), name="fictional-save")
    assert isinstance(saving, asyncio.Task)
    assert await early.result_or(run) == "answer"
    assert delivered == ["answer"]
    assert not saving.done()
    blocked.set()
    assert await saving == [1, 2]
    await registry.drain()
