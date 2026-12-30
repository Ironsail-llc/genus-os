"""Plugin memory must fit after current staff teaching, never displace it."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from robothor.engine import feature_flags, services
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import memory
from robothor.knowledge import team
from robothor.memory import recall


@pytest.fixture
def guided(monkeypatch):
    monkeypatch.setattr(feature_flags, "is_rip_enabled", lambda _flag: False)
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    monkeypatch.setattr(
        team,
        "search_team_knowledge",
        lambda **_kw: [
            {
                "id": "synthetic",
                "version": 2,
                "title": "Project review",
                "body": "Review is Monday.",
            }
        ],
    )
    monkeypatch.setattr(
        memory,
        "_recall_fallback",
        AsyncMock(
            return_value=([{"id": 1, "fact_text": "Keep the project checklist."}], "temporal")
        ),
    )
    monkeypatch.setattr(memory, "_schedule_access_recording", lambda *_args: None)

    async def ask(limit):
        return await memory._search_memory(
            {"query": "Project review", "limit": limit},
            ToolContext(agent_id="test", tenant_id="synthetic"),
        )

    return ask


async def test_provider_cannot_exceed_named_limit_after_guidance(guided, monkeypatch):
    async def plugins(_query, rows, *, limit):
        return [*rows, "[external] " + "x" * 4500]

    monkeypatch.setattr(memory, "merge_plugin_memory", plugins)
    result = await guided(1)
    assert [r["source"] for r in result["results"]] == ["team_knowledge"]
    assert "Review is Monday." in result["results"][0]["fact"]


async def test_provider_fits_remaining_chars_in_order_without_clipping(guided, monkeypatch):
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 150)

    async def plugins(_query, rows, *, limit):
        return [*rows, "[first] short", "[second] " + "x" * 100]

    monkeypatch.setattr(memory, "merge_plugin_memory", plugins)
    result = await guided(4)
    rows = result["results"]
    assert [r["source"] for r in rows] == ["team_knowledge", "fact", "plugin"]
    assert rows[-1]["fact"] == "[first] short"
    assert sum(len(r["fact"]) for r in rows) <= 150
    assert "Review is Monday." in rows[0]["fact"]


async def test_provider_not_silenced_when_builtin_recall_is_full_and_no_article_matches(
    monkeypatch,
):
    """When no team article matched, installed memory providers keep main's augment contract."""
    monkeypatch.setattr(feature_flags, "is_rip_enabled", lambda _flag: False)
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    monkeypatch.setattr(team, "search_team_knowledge", lambda **_kw: [])
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 100)
    monkeypatch.setattr(
        memory,
        "_recall_fallback",
        AsyncMock(return_value=([{"id": 1, "fact_text": "x" * 100}], "default")),
    )
    monkeypatch.setattr(memory, "_schedule_access_recording", lambda *_args: None)

    async def plugins(_query, rows, *, limit):
        return [*rows, "[external] provider memory"]

    monkeypatch.setattr(memory, "merge_plugin_memory", plugins)
    result = await memory._search_memory(
        {"query": "unrelated question", "limit": 1},
        ToolContext(agent_id="test", tenant_id="synthetic"),
    )
    assert [r["source"] for r in result["results"]] == ["fact", "plugin"]
    assert result["results"][-1]["fact"] == "[external] provider memory"
