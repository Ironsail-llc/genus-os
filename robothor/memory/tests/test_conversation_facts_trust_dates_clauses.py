"""Tests for relative month/season year normalization, first-person 'and' clause splitting,
and same-language extraction prompt guidance."""

from __future__ import annotations

from datetime import UTC, datetime

from robothor.memory.conversation_facts import (
    ConversationTurn,
    build_conversation_prompt,
    parse_conversation_response,
)


def _user_fact(fact_text: str, *, turns: list[int] | None = None) -> str:
    import json

    return json.dumps(
        {
            "facts": [
                {
                    "fact_text": fact_text,
                    "category": "personal",
                    "kind": "plan",
                    "confidence": 0.9,
                    "event_time": None,
                    "date_phrase": None,
                    "quote": None,
                    "about_user": True,
                    "speaker": "user",
                    "turns": turns or [1],
                    "mentions": [],
                    "relations": [],
                }
            ]
        }
    )


def test_relative_month_and_season_resolved_year_stays_user_stated() -> None:
    cases = [
        (
            "We're planning to move to a bigger flat in September, probably near the river.",
            "The user plans to move to a bigger flat near the river in September 2026.",
        ),
        (
            "I'm going to sign up for the city 10k in the autumn.",
            "The user plans to sign up for the city 10k in autumn 2026.",
        ),
        (
            "Update: I switched from my old diesel hatchback to an electric car last month.",
            "The user switched from an old diesel hatchback to an electric car in May 2026.",
        ),
    ]
    for user_text, fact_text in cases:
        window = [
            ConversationTurn(
                ref=1, role="user", text=user_text, at=datetime(2026, 6, 1, tzinfo=UTC)
            ),
            ConversationTurn(
                ref=2, role="assistant", text="Good luck!", at=datetime(2026, 6, 1, tzinfo=UTC)
            ),
        ]
        parsed = parse_conversation_response(_user_fact(fact_text), window)
        assert len(parsed) == 1
        assert parsed[0]["speaker_role"] == "user", f"failed for: {fact_text}"


def test_year_introduced_by_other_source_is_still_rejected() -> None:
    window = [
        ConversationTurn(
            ref=1,
            role="assistant",
            text="Did you move in September 2024?",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
        ConversationTurn(
            ref=2, role="user", text="We moved in September.", at=datetime(2026, 6, 1, tzinfo=UTC)
        ),
    ]
    parsed = parse_conversation_response(
        _user_fact("The user moved in September 2024.", turns=[2]), window
    )
    assert len(parsed) == 1
    assert parsed[0]["speaker_role"] != "user"


def test_first_person_and_clause_does_not_bleed_negation() -> None:
    window = [
        ConversationTurn(
            ref=1,
            role="user",
            text="Can you suggest dinner ideas? I'm vegetarian and I can't stand mushrooms.",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
        ConversationTurn(
            ref=2,
            role="assistant",
            text="Sure: chickpea curry or black bean chilli.",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
    ]
    parsed = parse_conversation_response(_user_fact("The user is vegetarian."), window)
    assert len(parsed) == 1
    assert parsed[0]["speaker_role"] == "user"


def test_prompt_preserves_speaker_language_and_wording() -> None:
    window = [
        ConversationTurn(
            ref=1,
            role="user",
            text="Bonjour, je préfère le thé vert.",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
    ]
    prompt = build_conversation_prompt(window)
    assert "same language" in prompt.lower()
