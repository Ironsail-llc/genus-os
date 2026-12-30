"""A published team answer reaches a normal recall, with its real audience."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from robothor.engine import services
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import memory
from robothor.knowledge import team
from robothor.memory import recall

ITEM = {
    "id": "3228a642-7145-4930-9d1d-6dd2faaa4f2c",
    "title": "Project review",
    "body": "Team reviews happen on Friday. A holiday moves the review to Monday.",
    "version": 3,
}
FACT = {"id": 213, "fact_text": "Reviews happen on Wednesday.", "source": "fact"}


@pytest.fixture
def teaching(monkeypatch):
    monkeypatch.setattr(services, "get_service", lambda name: team.team_knowledge)
    search = Mock(return_value=[ITEM])
    monkeypatch.setattr(team, "search_team_knowledge", search)
    for name in ("_recall_fallback", "_recall_routed"):
        monkeypatch.setattr(memory, name, AsyncMock(return_value=([FACT], "temporal")))

    async def plugins(_query, rows, *, limit):
        return rows

    monkeypatch.setattr(memory, "merge_plugin_memory", plugins)
    return search


async def ask(**kw):
    return await memory._search_memory(
        {"query": "Project review", **kw}, ToolContext(agent_id="test", tenant_id="test-team")
    )


@pytest.mark.parametrize("routed", [True, False])
async def test_taught_content_precedes_inference_in_both_paths(teaching, monkeypatch, routed):
    from robothor.engine import feature_flags

    monkeypatch.setattr(feature_flags, "is_rip_enabled", lambda _n: routed)
    record = Mock()
    monkeypatch.setattr(memory, "_schedule_access_recording", record)
    result = await ask(limit=2)
    assert result["query_class"] == "temporal"
    assert [r["source"] for r in result["results"]] == ["team_knowledge", "fact"]
    first = result["results"][0]
    assert first["id"] is None
    assert first["knowledge_id"] == ITEM["id"] and first["version"] == 3
    assert ITEM["body"] in first["fact"] and ITEM["title"] in first["fact"]
    assert "staff" in first["fact"].lower()
    teaching.assert_called_once_with(
        tenant_id="test-team", query="Project review", limit=1, purpose="guidance"
    )
    assert [r["id"] for r in record.call_args.args[0] if r.get("id")] == [213]
    assert [r["source"] for r in (await ask(limit=1))["results"]] == ["team_knowledge"]
    assert all(r.get("id") != 213 for r in record.call_args.args[0])


async def test_never_truncate_the_exception_to_a_rule(teaching, monkeypatch):
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 48)
    monkeypatch.setattr(memory, "_schedule_access_recording", Mock())
    result = await ask()
    assert [r["source"] for r in result["results"]] == ["fact"]
    assert "truncated" not in result["results"][0]["fact"]


async def test_unavailable_or_installed_plugin_does_not_search_core(teaching, monkeypatch):
    monkeypatch.setattr(memory, "_schedule_access_recording", Mock())
    for provider in (None, object(), lambda **kw: {"status": 403}):
        monkeypatch.setattr(services, "get_service", lambda _name, value=provider: value)
        assert [r["source"] for r in (await ask())["results"]] == ["fact"]
    teaching.assert_not_called()


async def test_unavailable_search_never_logs_document_text(teaching, monkeypatch, caplog):
    monkeypatch.setattr(memory, "_schedule_access_recording", Mock())
    teaching.side_effect = RuntimeError("private document contents")
    result = await ask()
    assert [r["source"] for r in result["results"]] == ["fact"]
    assert "private document contents" not in caplog.text
    assert "knowledge" in caplog.text.lower()
