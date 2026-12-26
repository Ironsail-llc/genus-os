"""Tests for relative month/season year resolution and first-person 'and' clause scoping."""

from __future__ import annotations

from datetime import UTC, datetime

from robothor.memory.conversation_facts import (
    ConversationTurn,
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


def test_month_or_season_does_not_exempt_invented_numbers_or_off_years() -> None:
    cases = [
        (
            "My budget for the trip in May is tight.",
            "The user's budget for the trip in May is 2000 euros.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "My budget for the trip in May is tight.",
            "The user's budget for the trip in May is 2026 euros.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "We moved in September.",
            "The user moved in September 2019.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "I got married in the summer.",
            "The user got married in summer 2009.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "My birthday is in March.",
            "The user was born in March 1987.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "I quit smoking last spring.",
            "The user quit smoking in spring 2003.",
            datetime(2026, 6, 1, tzinfo=UTC),
        ),
        (
            "We moved in September.",
            "The user moved in September 2026.",
            None,
        ),
    ]
    for user_text, fact_text, turn_at in cases:
        window = [
            ConversationTurn(ref=1, role="user", text=user_text, at=turn_at),
            ConversationTurn(ref=2, role="assistant", text="Got it.", at=turn_at),
        ]
        parsed = parse_conversation_response(_user_fact(fact_text), window)
        assert len(parsed) == 1
        assert parsed[0]["speaker_role"] != "user", f"unexpectedly accepted: {fact_text}"


def test_first_person_and_preserves_reported_speech_and_irrealis_scope() -> None:
    cases = [
        (
            "My doctor thinks I have diabetes and I need insulin.",
            "The user needs insulin.",
        ),
        (
            "If I get the offer and I move to Berlin, I'll sell the car.",
            "The user is moving to Berlin.",
        ),
        (
            "I wish I owned a house and I lived in Lakeside.",
            "The user lives in Lakeside.",
        ),
        (
            "I'm vegetarian and I wish I lived in Lakeside.",
            "The user lives in Lakeside.",
        ),
    ]
    for user_text, fact_text in cases:
        window = [
            ConversationTurn(
                ref=1, role="user", text=user_text, at=datetime(2026, 6, 1, tzinfo=UTC)
            ),
            ConversationTurn(
                ref=2, role="assistant", text="Understood.", at=datetime(2026, 6, 1, tzinfo=UTC)
            ),
        ]
        parsed = parse_conversation_response(_user_fact(fact_text), window)
        assert len(parsed) == 1
        assert parsed[0]["speaker_role"] != "user", f"unexpectedly accepted: {fact_text}"


def test_first_person_and_preserves_compound_fact_negation() -> None:
    window = [
        ConversationTurn(
            ref=1,
            role="user",
            text="I don't drink coffee and I love green tea in the morning.",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
        ConversationTurn(
            ref=2,
            role="assistant",
            text="Green tea is great.",
            at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
    ]
    kept = parse_conversation_response(
        _user_fact("The user doesn't drink coffee and loves green tea in the morning."),
        window,
    )
    assert len(kept) == 1
    assert kept[0]["speaker_role"] == "user"

    flipped = parse_conversation_response(
        _user_fact("The user drinks coffee and loves green tea in the morning."),
        window,
    )
    assert len(flipped) == 1
    assert flipped[0]["speaker_role"] != "user"


def _stated(text: str, fact: str, at: datetime) -> bool:
    window = [ConversationTurn(ref=1, role="user", text=text, at=at)]
    parsed = parse_conversation_response(_user_fact(fact), window)
    assert len(parsed) == 1
    return parsed[0]["speaker_role"] == "user"


def test_month_offset_must_resolve_to_the_actual_calendar_month() -> None:
    text = "I switched from an old diesel hatchback to an electric car last month."
    fact = "The user switched from an old diesel hatchback to an electric car in {}."
    june = datetime(2026, 6, 1, tzinfo=UTC)
    january = datetime(2026, 1, 2, tzinfo=UTC)
    assert _stated(text, fact.format("May 2026"), june)
    assert not _stated(text, fact.format("May 2027"), june)
    assert not _stated(text, fact.format("June 2026"), june)
    assert _stated(text, fact.format("December 2025"), january)
    assert not _stated(text, fact.format("December 2026"), january)


def test_unspecified_past_season_cannot_supply_a_year() -> None:
    june = datetime(2026, 6, 1, tzinfo=UTC)
    for year in (2025, 2026, 2027):
        assert not _stated(
            "I got married in the summer.", f"The user got married in summer {year}.", june
        )
    assert _stated("I got married last year.", "The user got married in 2025.", june)
    assert not _stated("I got married last year.", "The user got married in 1987.", june)


def test_negation_cannot_move_between_two_preferences() -> None:
    at = datetime(2026, 6, 1, tzinfo=UTC)
    text = "I don't drink coffee and I love green tea in the morning."
    assert not _stated(
        text, "The user drinks coffee and doesn't love green tea in the morning.", at
    )
    assert _stated(text, "The user loves green tea in the morning and doesn't drink coffee.", at)


def test_shared_verb_cannot_carry_negation_between_preferences() -> None:
    at = datetime(2026, 6, 1, tzinfo=UTC)
    text = "I don't drink coffee and I drink green tea."
    assert not _stated(text, "The user drinks coffee and doesn't drink green tea.", at)
    assert _stated(text, "The user drinks green tea and doesn't drink coffee.", at)


def test_a_separate_plan_cannot_date_a_recollection() -> None:
    at = datetime(2026, 6, 1, tzinfo=UTC)
    assert not _stated(
        "I got married in summer and I will be in France in December.",
        "The user got married in summer 2026.",
        at,
    )


def test_extracting_just_one_preference_when_the_verb_is_shared() -> None:
    at = datetime(2026, 6, 1, tzinfo=UTC)
    text = "I don't drink coffee and I drink green tea."
    assert _stated(text, "The user doesn't drink coffee.", at)
    assert _stated(text, "The user drinks green tea.", at)
    assert not _stated(text, "The user drinks coffee.", at)
    assert not _stated(text, "The user doesn't drink green tea.", at)
    assert not _stated(text, "The user drinks.", at)


def test_forward_seasons_roll_over_after_their_end() -> None:
    at = datetime(2026, 10, 1, tzinfo=UTC)
    for season, year in (("spring", 2027), ("summer", 2027), ("autumn", 2026), ("fall", 2026)):
        text = f"I'm going to sign up for the city 10k in the {season}."
        fact = f"The user plans to sign up for the city 10k in {season}"
        assert _stated(text, f"{fact} {year}.", at)
        assert not _stated(text, f"{fact} {2027 if year == 2026 else 2026}.", at)
    text = "I'm going to sign up for the city 10k in the winter."
    for year in (2026, 2027):
        assert not _stated(
            text, f"The user plans to sign up for the city 10k in winter {year}.", at
        )
