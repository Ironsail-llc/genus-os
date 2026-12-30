"""Exercise real chat delivery while persistence is held behind a barrier."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from robothor.engine import conversation_memory, task_registry
from robothor.memory import conversation_ingest


@asynccontextmanager
async def pending_exchange(monkeypatch, channel):
    registry = task_registry.TaskRegistry()
    monkeypatch.setattr(task_registry, "_instance", registry)
    monkeypatch.setattr(channel, "remember_exchange", conversation_memory.remember_exchange)
    started = asyncio.Event()
    finish = asyncio.Event()
    events = []

    async def save(session_key, *args, **kw):
        started.set()
        await finish.wait()
        events.append(("saved", session_key, kw["tenant_id"], kw["channel"]))
        return [23, 24]

    async def read(**kw):
        events.append(("read", kw["session_key"], kw["tenant_id"], kw["trigger_type"]))

    monkeypatch.setattr(channel, "save_exchange_async", save)
    monkeypatch.setattr(conversation_ingest, "ingest_conversation_session", read)
    # Nothing in a channel test should write to the external message map.
    monkeypatch.setattr("robothor.engine.channel_bus.record_outbound", lambda **kw: None)
    try:
        async with asyncio.timeout(5):
            yield
            await started.wait()
            # Give both queued tasks an execution slot before allowing the save.
            await asyncio.sleep(0)
    finally:
        finish.set()
        await registry.drain()
    assert [event[0] for event in events] == ["saved", "read"], events
    assert events[0][1:] == events[1][1:]
