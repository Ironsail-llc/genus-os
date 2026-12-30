"""Only a complete model response can replace a group of facts."""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest

from robothor.llm import ollama
from robothor.memory import generation, lifecycle


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["length", "stop", None])
async def test_summary_requires_a_complete_local_reply(monkeypatch, reason):
    """Even a plausible sentence at the token limit can omit the last source."""
    group = [
        {"id": 1, "fact_text": "The review is on Friday."},
        {"id": 2, "fact_text": "The review is at noon."},
        {"id": 3, "fact_text": "The review is in the library."},
    ]
    text = "The review is in the library at noon on Friday."
    data = {"message": {"content": text}, "eval_count": 256}
    if reason is not None:
        data["done_reason"] = reason
    client = AsyncMock()
    client.post.return_value = httpx.Response(
        200, json=data, request=httpx.Request("POST", "/api/chat")
    )

    @asynccontextmanager
    async def local_client(*_args, **_kwargs):
        yield client

    alert = AsyncMock()
    monkeypatch.setattr(generation, "_select_remote_chat", lambda: None)
    monkeypatch.setattr(generation, "_fire_alert", alert)
    monkeypatch.setattr(ollama, "_client", local_client)

    result = await lifecycle.consolidate_facts(group)

    client.post.assert_awaited_once()
    assert client.post.await_args.kwargs["json"]["options"]["num_predict"] == 256
    alert.assert_not_awaited()
    assert result["source_ids"] == [1, 2, 3]
    assert result["consolidated_text"] == ("" if reason == "length" else text)
    # Callers that only need an excerpt still get the partial text.
    assert await generation.generate("Describe the review.", max_tokens=256, think=False) == text
