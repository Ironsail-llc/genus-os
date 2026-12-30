"""A request for supporting documents must be deliberate and preserve other recall."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock

import pytest

from robothor.api.mcp import get_tool_definitions
from robothor.engine import rlm_tool, services
from robothor.engine.tools.dispatch import ToolContext
from robothor.engine.tools.handlers import memory
from robothor.knowledge import team
from robothor.memory import recall

DOCUMENT = {"id": "guide", "title": "Project review", "body": "Meet on Friday.", "version": 7}
CONTEXT = ToolContext(agent_id="test", tenant_id="example")


@pytest.fixture
def search(monkeypatch):
    stub = Mock(return_value=[DOCUMENT])
    monkeypatch.setattr(team, "search_team_knowledge", stub)
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    return stub


def test_search_memory_describes_an_optional_document_source():
    tool = next(t for t in get_tool_definitions() if t["name"] == "search_memory")
    schema = tool["inputSchema"]
    assert schema["properties"]["source"]["enum"] == ["team_knowledge"]
    assert "source" not in schema["required"]
    # The agent chooses which source to search before it sees any result.
    assert "team_knowledge" in tool["description"]
    assert "omit source" in tool["description"].lower()


@pytest.mark.parametrize("available", [True, False])
async def test_explicit_source_search_does_not_mix_in_facts_or_plugins(
    search, monkeypatch, available
):
    if not available:
        monkeypatch.setattr(services, "get_service", lambda _name: None)
    fail = AsyncMock(side_effect=AssertionError("unexpected fallback to ordinary memory"))
    for target in ("_recall_routed", "_recall_fallback", "merge_plugin_memory"):
        monkeypatch.setattr(memory, target, fail)

    result = await memory._search_memory(
        {"source": "team_knowledge", "query": "How often do we meet?"}, CONTEXT
    )
    fail.assert_not_awaited()
    if not available:
        assert result["results"] == []
        search.assert_not_called()
        return
    (row,) = result["results"]
    assert row["knowledge_id"] == DOCUMENT["id"] and row["version"] == 7
    assert DOCUMENT["body"] in row["fact"]
    assert "reference" in row["fact"].lower()
    assert "current staff guidance" not in row["fact"].lower()
    assert search.call_args.kwargs["tenant_id"] == CONTEXT.tenant_id


def test_reference_results_are_whole_and_inside_the_budget(search, monkeypatch):
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 240)
    search.return_value = [
        {**DOCUMENT, "id": "long", "body": "important " * 120},
        DOCUMENT,
        {**DOCUMENT, "id": "later", "body": "x" * 210},
    ]
    result = memory._with_team_guidance(
        "example", {"source": "team_knowledge", "query": "When do we meet?"}, []
    )
    assert [row["knowledge_id"] for row in result] == ["guide"]
    assert DOCUMENT["body"] in result[0]["fact_text"]
    assert sum(len(row["fact_text"]) for row in result) <= 240


@pytest.mark.parametrize("surface", ["repl", "preload"])
def test_deep_search_does_not_shrink_fact_text_when_guidance_matches(surface, search, monkeypatch):
    long_fact = "s" * 4200 + " keep the exception"
    fact = {"fact_text": long_fact, "category": "note", "confidence": 0.8}
    stub = AsyncMock(return_value=[fact])
    monkeypatch.setattr("robothor.memory.facts.search_facts", stub)
    monkeypatch.setattr(recall, "recall_context_chars", lambda: 300)

    def read(**args):
        if surface == "repl":
            return rlm_tool._make_search_memory_fn(tenant_id="example")("Project review", **args)
        return rlm_tool._load_context_source(
            {"type": "memory", "query": "Project review", **args}, "", tenant_id="example"
        )

    direct = read()
    assert long_fact in direct and DOCUMENT["body"] in direct
    references = read(source="team_knowledge")
    assert long_fact not in references and DOCUMENT["body"] in references
    assert "reference" in references.lower()
    assert stub.await_count == 1
    if surface == "repl":
        assert json.loads(references)[0]["knowledge_id"] == DOCUMENT["id"]


@pytest.mark.parametrize("reason", ["external", "unavailable", "failed"])
async def test_document_search_distinguishes_unavailable_from_no_matches(
    search, monkeypatch, reason
):
    if reason == "failed":
        search.side_effect = RuntimeError("details of the editor's connection")
    else:
        provider = object() if reason == "external" else None
        monkeypatch.setattr(services, "get_service", lambda name: provider)
    args = {"query": "Filing rules", "source": "team_knowledge"}
    result = await memory._search_memory(args, CONTEXT)
    assert result["results"] == []
    assert "team knowledge" in result["error"].lower()
    hint = "plugin" if reason == "external" else "unavailable"
    assert hint in result["error"].lower()
    assert "editor's connection" not in str(result)
    # A missing document source must not block ordinary facts.
    fact = {"id": 5, "fact_text": "Keep a separate note."}
    assert memory._with_team_guidance("example", {"query": "Separate note"}, [fact]) == [fact]


async def test_empty_reference_search_is_not_a_service_error(search):
    search.return_value = []
    result = await memory._search_memory(
        {"query": "Unmatched topic", "source": "team_knowledge"}, CONTEXT
    )
    assert result["results"] == [] and "error" not in result


def test_deep_document_search_reports_an_unavailable_collection(monkeypatch):
    monkeypatch.setattr(services, "get_service", lambda _name: None)
    read = rlm_tool._make_search_memory_fn(tenant_id="example")
    result = json.loads(read("Filing rules", source="team_knowledge"))
    assert result["results"] == [] and "unavailable" in result["error"].lower()
    preload = rlm_tool._load_context_source(
        {"type": "memory", "query": "Filing rules", "source": "team_knowledge"},
        "",
        tenant_id="example",
    )
    assert preload and "unavailable" in preload.lower()


@pytest.mark.parametrize("source", ["other", False, [], 0])
async def test_unknown_document_source_is_not_a_successful_empty_search(
    search, monkeypatch, source
):
    facts = AsyncMock(side_effect=AssertionError("unexpected recall on invalid input"))
    monkeypatch.setattr("robothor.memory.facts.search_facts", facts)
    result = await memory._search_memory({"source": source, "query": "Filing rules"}, CONTEXT)
    assert result["results"] == [] and "source" in result["error"].lower()
    assert "team_knowledge" in result["error"]
    deep = rlm_tool._make_search_memory_fn(tenant_id="example")
    assert json.loads(deep("Filing rules", source=source)) == result
    search.assert_not_called()
    facts.assert_not_awaited()


@pytest.mark.parametrize("source", ["", "  "])
def test_blank_source_means_ordinary_recall(search, monkeypatch, source):
    facts = AsyncMock(return_value=[{"id": 4, "fact_text": "Read the appendix."}])
    monkeypatch.setattr("robothor.memory.facts.search_facts", facts)
    search.return_value = []
    read = rlm_tool._make_search_memory_fn(tenant_id="example")
    result = json.loads(read("Filing rules", source=source))
    assert result[0]["fact"] == "Read the appendix."
    facts.assert_awaited_once()
    assert search.call_args.kwargs["purpose"] == "guidance"
