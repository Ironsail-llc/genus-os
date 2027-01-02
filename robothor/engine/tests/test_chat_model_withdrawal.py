"""Withdrawn chat rows stay in the record but never reach model context."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import pytest

from robothor.engine import chat_history, chat_store


class _Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append((sql, params))

    def fetchall(self):
        sql, params = self.queries[-1]
        rows = list(reversed(self.rows))
        if "memory_withdrawn_at IS NULL" in sql:
            rows = [row for row in rows if row["memory_withdrawn_at"] is None]
        if "s.id AS session_id" not in sql:
            return rows

        stamp = {
            "session_id": 7,
            "memory_revision": int(any(row["memory_withdrawn_at"] for row in self.rows)),
        }
        refresh, limit, _, _ = params
        if not (stamp["memory_revision"] or refresh):
            rows = []
        # The lateral join retains the stamp even when the page is empty.
        return [{**stamp, "id": index, **row} for index, row in enumerate(rows[:limit], 1)] or [
            {**stamp, "id": None, "message": None}
        ]


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self, **_kwargs):
        return self._cursor

    def commit(self):
        pass


@pytest.mark.asyncio
async def test_live_history_uses_durable_rows_after_withdrawal(monkeypatch):
    rows = [
        {"message": {"role": "user", "content": "same"}, "memory_withdrawn_at": True},
        {"message": {"role": "assistant", "content": "old answer"}, "memory_withdrawn_at": True},
        {"message": {"role": "user", "content": "same"}, "memory_withdrawn_at": None},
        {"message": {"role": "assistant", "content": "new answer"}, "memory_withdrawn_at": None},
    ]
    cursor = _Cursor(rows)

    @contextmanager
    def connection():
        yield _Connection(cursor)

    monkeypatch.setattr(chat_store, "get_connection", connection)
    cached = [row["message"] for row in rows]
    result = await chat_history.model_history("agent:main:primary", cached, tenant_id="test-tenant")

    assert [row["content"] for row in result] == ["same", "new answer"]
    assert [row["content"] for row in cached] == ["same", "old answer", "same", "new answer"]
    assert all("test-tenant" in params for _, params in cursor.queries)


@pytest.mark.asyncio
async def test_unwithdrawn_session_keeps_unsaved_local_turn(monkeypatch):
    cursor = _Cursor([])

    @contextmanager
    def connection():
        yield _Connection(cursor)

    monkeypatch.setattr(chat_store, "get_connection", connection)
    local = [{"role": "user", "content": "not yet saved"}]
    assert (
        await chat_history.model_history("agent:main:primary", local, tenant_id="test-tenant")
        == local
    )
    assert len(cursor.queries) == 1


@pytest.mark.asyncio
async def test_failed_withdrawal_check_never_replays_cached_history(monkeypatch):
    @contextmanager
    def broken_connection():
        raise RuntimeError("store unavailable")
        yield

    monkeypatch.setattr(chat_store, "get_connection", broken_connection)
    with pytest.raises(RuntimeError, match="store unavailable"):
        await chat_history.model_history(
            "agent:main:primary",
            [{"role": "user", "content": "cached"}],
            tenant_id="test-tenant",
        )


def test_vector_search_excludes_withdrawn_rows():
    cursor = _Cursor([])
    with patch("robothor.engine.chat_store.get_connection") as connection:
        connection.return_value.__enter__.return_value.cursor.return_value = cursor
        with patch("robothor.engine.chat_store.apply_hnsw_session"):
            chat_store.search_chat_turns([0.0] * 1024, tenant_id="test-tenant")
    assert "m.memory_withdrawn_at IS NULL" in cursor.queries[0][0]


def test_warmup_excludes_withdrawn_fleet_surfaces(monkeypatch):
    from robothor.engine import warmup

    class SurfaceCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, sql, params=None):
            self.sql = sql

        def fetchall(self):
            return []

    cursor = SurfaceCursor()
    monkeypatch.setattr("robothor.db.get_connection", lambda: _Context(_Connection(cursor)))
    warmup._recent_fleet_surfaces("test-tenant")
    assert "cm.memory_withdrawn_at IS NULL" in cursor.sql


class _Context:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, *_args):
        pass


@pytest.mark.asyncio
async def test_queued_embed_skips_a_turn_withdrawn_before_embedding(monkeypatch):
    from robothor.llm import ollama as llm_client

    seen = []

    async def embed(texts):
        seen.extend(texts)
        return [[0.1] * 1024 for _ in texts]

    class Cursor:
        def execute(self, sql, params=None):
            self.sql = sql

        def fetchall(self):
            return [{"id": 2}]

    @contextmanager
    def connection():
        yield _Connection(Cursor())

    monkeypatch.setattr(chat_store, "get_connection", connection)
    monkeypatch.setattr(llm_client, "get_embeddings_batch_async", embed)

    await chat_store._embed_turns([1, 2], ["withdrawn text", "safe text"])

    assert seen == ["safe text"]


async def test_empty_session_cannot_regain_history_from_the_store(monkeypatch):
    """A new or just-cleared session has nothing in RAM to filter."""
    from unittest.mock import Mock

    load = Mock(return_value=[{"role": "user", "content": "earlier session"}])
    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", load)
    assert await chat_history.model_history("agent:main:primary", [], tenant_id="test-tenant") == []
    load.assert_not_called()


@pytest.mark.asyncio
async def test_removed_session_cannot_replay_an_old_process_cache(monkeypatch):
    """A clear in another worker cannot revive a cached withdrawn turn."""
    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", lambda *_a, **_kw: None)
    stale = [{"role": "assistant", "content": "withdrawn cached answer"}]
    assert (
        await chat_history.model_history("agent:main:primary", stale, tenant_id="test-tenant") == []
    )


def test_deleted_between_session_load_and_filter_never_returns_raw_history(monkeypatch):
    """A concurrent clear between the two DB reads must not expose old rows."""
    monkeypatch.setattr(
        chat_store,
        "load_session",
        lambda *_a, **_kw: {"history": [{"role": "assistant", "content": "old answer"}]},
    )
    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", lambda *_a, **_kw: None)
    assert (
        chat_store.load_model_session("agent:main:primary", tenant_id="test-tenant")["history"]
        == []
    )


@pytest.mark.asyncio
async def test_deep_plan_exploration_uses_only_current_assistant_turn(monkeypatch):
    """Approved deep execution must not copy an obsolete assistant reply."""
    cached = [
        {"role": "assistant", "content": "current exploration"},
        {"role": "assistant", "content": "withdrawn exploration"},
    ]
    monkeypatch.setattr(
        chat_store,
        "load_model_history_if_withdrawn",
        lambda *_a, **_kw: (
            chat_history.HistoryRead("test-tenant", "agent:main:primary", 7, 1),
            cached[:1],
        ),
    )
    assert (
        await chat_history.model_exploration_output(
            "agent:main:primary", cached, tenant_id="test-tenant"
        )
        == "current exploration"
    )


@pytest.mark.asyncio
async def test_idle_compression_sees_only_current_turns(monkeypatch):
    """Telegram compaction must receive filtered input before its model call."""
    from robothor.engine import context, telegram

    cached = [{"role": "user", "content": f"current {i}"} for i in range(6)]
    cached.append({"role": "assistant", "content": "withdrawn answer"})
    monkeypatch.setattr(
        chat_store,
        "load_model_history_if_withdrawn",
        lambda *_a, **_kw: (
            chat_history.HistoryRead("test-tenant", "agent:main:primary", 7, 1),
            cached[:6],
        ),
    )
    seen = []

    async def compress(rows, *, threshold):
        seen.extend(rows)
        assert threshold == 20_000
        return rows[:2]

    monkeypatch.setattr(context, "maybe_compress", compress)
    result, cache_safe = await telegram._compress_idle_history(
        "agent:main:primary", cached, tenant_id="test-tenant"
    )
    assert [row["content"] for row in seen] == [f"current {i}" for i in range(6)]
    assert [row["content"] for row in result] == ["current 0", "current 1"]
    assert cache_safe is False


@pytest.mark.asyncio
async def test_idle_compression_keeps_ordinary_cache_behavior(monkeypatch):
    from robothor.engine import context, telegram

    cached = [{"role": "user", "content": f"ordinary {i}"} for i in range(6)]
    monkeypatch.setattr(
        chat_store,
        "load_model_history_if_withdrawn",
        lambda *_a, **_kw: (
            chat_history.HistoryRead("test-tenant", "agent:main:primary", 7, 0),
            None,
        ),
    )

    async def compress(rows, *, threshold):
        return rows[:2]

    monkeypatch.setattr(context, "maybe_compress", compress)
    result, cache_safe = await telegram._compress_idle_history(
        "agent:main:primary", cached, tenant_id="test-tenant"
    )
    assert result == cached[:2]
    assert cache_safe is True


@pytest.mark.asyncio
@pytest.mark.parametrize("driver_error", [False, True])
async def test_chat_history_read_failure_hides_connection_details(monkeypatch, driver_error):
    from psycopg2 import OperationalError

    def unreachable(*args, **kwargs):
        exc = OperationalError if driver_error else ConnectionError
        raise exc("connection to private-store failed")

    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", unreachable)
    with pytest.raises(RuntimeError, match="Cannot verify chat history") as exc:
        await chat_history.model_history(
            "agent:main:primary", [{"role": "user", "content": "cached"}], tenant_id="test-tenant"
        )
    assert "private-store" not in str(exc.value)
