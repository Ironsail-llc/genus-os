"""Empty search_memory receipts guide follow-up without firing on plugin-populated results."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import memory as mem_handler


def _ctx() -> ToolContext:
    return ToolContext(agent_id="main", tenant_id="test-tenant")


@pytest.fixture(autouse=True)
def _force_fallback_recall(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ROBOTHOR_RIP_15_ENABLED", raising=False)


@pytest.mark.asyncio
async def test_empty_fact_search_suggests_team_knowledge_once_and_avoids_loops() -> None:
    with (
        patch.object(mem_handler, "_recall_fallback", AsyncMock(return_value=([], "general"))),
        patch.object(mem_handler, "_with_team_guidance", return_value=[]),
        patch.object(mem_handler, "merge_plugin_memory", AsyncMock(return_value=[])),
    ):
        formatted = await mem_handler._search_memory({"query": "seedlings"}, _ctx())
    assert formatted["results"] == []
    note = formatted.get("note", "").lower()
    assert "team_knowledge" in note
    assert "avoid repeating" in note


@pytest.mark.asyncio
async def test_empty_team_knowledge_search_stops_redundant_retries() -> None:
    with patch.object(mem_handler, "_with_team_guidance", return_value=[]):
        formatted = await mem_handler._search_memory(
            {"query": "missing procedure", "source": "team_knowledge"}, _ctx()
        )
    assert formatted["results"] == []
    note = formatted.get("note", "").lower()
    assert "no matching shared team guidance" in note
    assert "avoid repeating" in note


@pytest.mark.asyncio
async def test_plugin_populated_search_omits_empty_note() -> None:
    """When built-in recall is empty but a plugin provider returns rows, never attach the empty note."""
    with (
        patch.object(mem_handler, "_recall_fallback", AsyncMock(return_value=([], "general"))),
        patch.object(mem_handler, "_with_team_guidance", return_value=[]),
        patch.object(
            mem_handler,
            "merge_plugin_memory",
            AsyncMock(return_value=["Plugin guidance: check shelf B."]),
        ),
    ):
        formatted = await mem_handler._search_memory({"query": "shelf"}, _ctx())
    assert "note" not in formatted
    assert len(formatted["results"]) == 1
    assert formatted["results"][0]["source"] == "plugin"


@pytest.mark.asyncio
async def test_non_empty_builtin_search_omits_empty_note() -> None:
    row = {"id": 1, "fact_text": "Alice prefers morning meetings.", "category": "preference"}
    with (
        patch.object(mem_handler, "_recall_fallback", AsyncMock(return_value=([row], "general"))),
        patch.object(mem_handler, "_with_team_guidance", return_value=[row]),
        patch.object(
            mem_handler,
            "merge_plugin_memory",
            AsyncMock(return_value=["Alice prefers morning meetings."]),
        ),
    ):
        formatted = await mem_handler._search_memory({"query": "meetings"}, _ctx())
    assert "note" not in formatted
    assert len(formatted["results"]) == 1
