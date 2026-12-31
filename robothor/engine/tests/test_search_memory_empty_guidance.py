"""Empty search_memory receipts guide follow-up without inflating populated results."""

from __future__ import annotations

from robothor.engine.tools.handlers.memory import _format_results


def test_empty_fact_search_suggests_team_knowledge_once_and_avoids_loops() -> None:
    formatted = _format_results([], "general")
    assert formatted["results"] == []
    note = formatted.get("note", "").lower()
    assert "team_knowledge" in note
    assert "avoid repeating" in note


def test_empty_team_knowledge_search_stops_redundant_retries() -> None:
    formatted = _format_results([], "team_knowledge")
    assert formatted["results"] == []
    note = formatted.get("note", "").lower()
    assert "no matching shared team guidance" in note
    assert "avoid repeating" in note


def test_non_empty_search_omits_empty_guidance_note() -> None:
    formatted = _format_results(
        [{"id": 1, "fact_text": "Alice prefers morning meetings.", "category": "preference"}],
        "general",
    )
    assert "note" not in formatted
    assert len(formatted["results"]) == 1
