"""A failed embedding job must not suppress the other source or stop the watchdog."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from robothor.engine import chat_store, daemon
from robothor.knowledge import team_index


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["chat", "documents", "neither"])
async def test_embedding_repairs_are_independent(monkeypatch, caplog, failed):
    chat = AsyncMock(return_value=1)
    documents = AsyncMock(return_value=2)
    if failed != "neither":
        job = chat if failed == "chat" else documents
        job.side_effect = RuntimeError("sensitive document text")
    monkeypatch.setattr(chat_store, "backfill_chat_embeddings", chat)
    monkeypatch.setattr(team_index, "repair_missing_team_vectors", documents)

    await daemon._backfill_embeddings("example")

    chat.assert_awaited_once_with()
    documents.assert_awaited_once_with("example")
    assert "sensitive document text" not in caplog.text
    assert ("RuntimeError" in caplog.text) == (failed != "neither")


@pytest.mark.asyncio
async def test_embedding_repair_preserves_shutdown(monkeypatch):
    chat = AsyncMock(side_effect=asyncio.CancelledError)
    documents = AsyncMock()
    monkeypatch.setattr(chat_store, "backfill_chat_embeddings", chat)
    monkeypatch.setattr(team_index, "repair_missing_team_vectors", documents)

    with pytest.raises(asyncio.CancelledError):
        await daemon._backfill_embeddings("example")
    documents.assert_not_awaited()
