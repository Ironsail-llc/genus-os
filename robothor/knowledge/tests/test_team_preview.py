"""Saved shared-search preview follows the built-in reader's two purposes."""

from __future__ import annotations

from robothor.knowledge import team
from robothor.memory import recall


def test_direct_preview_uses_current_guidance_and_exact_reader_budget(monkeypatch):
    row = {"id": "hidden", "title": "Handoff schedule", "version": 3, "body": "Open on Friday."}
    calls = []

    def search(**kwargs):
        calls.append(kwargs)
        return [row]

    monkeypatch.setattr(team, "search_team_knowledge", search)
    limit = len(team.format_search_result(row, related=False))
    monkeypatch.setattr(recall, "recall_context_chars", lambda: limit)
    result = team.preview_search(tenant_id="synthetic", params={"query": " Handoff schedule "})
    assert result == {
        "status": 200,
        "body": {
            "match": {"title": "Handoff schedule", "version": 3, "fits": True},
            "suggestions": [],
            "related_only": False,
        },
    }
    assert calls == [
        {"tenant_id": "synthetic", "query": "Handoff schedule", "limit": 1, "purpose": "guidance"}
    ]
    assert "hidden" not in str(result) and "Open on Friday" not in str(result)
    monkeypatch.setattr(recall, "recall_context_chars", lambda: limit - 1)
    assert (
        team.preview_search(tenant_id="synthetic", params={"query": "Handoff schedule"})["body"][
            "match"
        ]["fits"]
        is False
    )


def test_related_only_preview_is_labeled_and_uses_sequential_budget(monkeypatch):
    rows = [
        {"id": "one", "title": "First guide", "version": 2, "body": "A"},
        {"id": "two", "title": "Second guide", "version": 5, "body": "B" * 200},
        {"id": "three", "title": "Third guide", "version": 1, "body": "C"},
    ]
    calls = []

    def search(**kwargs):
        calls.append(kwargs)
        return [] if kwargs["purpose"] == "guidance" else rows

    monkeypatch.setattr(team, "search_team_knowledge", search)
    budget = len(team.format_search_result(rows[0], related=True)) + len(
        team.format_search_result(rows[2], related=True)
    )
    monkeypatch.setattr(recall, "recall_context_chars", lambda: budget)
    result = team.preview_search(tenant_id="synthetic", params={"query": "guide"})
    assert result["status"] == 200
    assert result["body"] == {
        "match": None,
        "suggestions": [
            {"title": "First guide", "version": 2, "fits": True},
            {"title": "Second guide", "version": 5, "fits": False},
            {"title": "Third guide", "version": 1, "fits": True},
        ],
        "related_only": True,
    }
    assert calls == [
        {"tenant_id": "synthetic", "query": "guide", "limit": 1, "purpose": "guidance"},
        {"tenant_id": "synthetic", "query": "guide", "limit": 3, "purpose": "references"},
    ]
    assert rows[1]["body"] not in str(result)


def test_preview_budget_agrees_with_actual_result_inclusion(monkeypatch):
    from robothor.engine import services
    from robothor.engine.tools.handlers import memory

    row = {"id": "hidden", "title": "Current guide", "version": 7, "body": "Instruction."}
    monkeypatch.setattr(team, "search_team_knowledge", lambda **_kw: [row])
    monkeypatch.setattr(services, "get_service", lambda _name: team.team_knowledge)
    size = len(team.format_search_result(row, related=False))
    for limit, expected in ((size, True), (size - 1, False)):
        monkeypatch.setattr(recall, "recall_context_chars", lambda limit=limit: limit)
        preview = team.preview_search(tenant_id="synthetic", params={"query": "Current guide"})
        actual = memory._with_team_guidance("synthetic", {"query": "Current guide", "limit": 1}, [])
        assert preview["body"]["match"]["fits"] is expected
        assert bool(actual) is expected


def test_preview_rejects_invalid_query_without_search(monkeypatch):
    monkeypatch.setattr(team, "search_team_knowledge", lambda **_kwargs: 1 / 0)
    for params in ({"query": ""}, {"query": "x", "extra": True}, {"query": "x" * 201}):
        assert team.preview_search(tenant_id="synthetic", params=params)["status"] == 422
