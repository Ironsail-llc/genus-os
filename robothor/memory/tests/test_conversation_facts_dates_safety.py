"""Dates of conversation facts change only with high confidence, and parsing
stays fast and off the event loop.

Each case is one an independent verifier reproduced: corrections from a
pasted or reported clause, a self-correction, a turn with its own anchor
date; correct same-day dates lost; exact days taken for seasons; a corrected
date-time losing its time; quadratic scans on a full window. No database and
no model.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from robothor.memory.conversation_facts import ConversationTurn, parse_conversation_response

Z = ZoneInfo("America/New_York")
AT = datetime(2026, 4, 2, 10, 0, tzinfo=Z)  # a Thursday


def _parse(text: str, fact_text: str, et: Any, dp: Any, quote: Any = None, at=AT) -> dict:
    item = {
        "fact_text": fact_text,
        "category": "personal",
        "kind": "event",
        "confidence": 0.9,
        "event_time": et,
        "date_phrase": dp,
        "quote": quote if quote is not None else text[:20],
        "about_user": True,
        "speaker": "user",
        "turns": [1],
        "mentions": [],
        "relations": [],
    }
    (out,) = parse_conversation_response(
        json.dumps({"facts": [item]}), [ConversationTurn(1, "user", text, at)]
    )
    return out


# ═══ D2: a correct same-day date is kept, and the text is never rewritten ═


@pytest.mark.parametrize(
    ("text", "fact", "et", "dp"),
    [
        (
            "I have my driving test at 3pm, wish me luck",
            "The user has a driving test on 2026-04-02 at 15:00.",
            "2026-04-02T15:00:00",
            "at 3pm",
        ),
        (
            "I just signed the lease on the new flat",
            "The user signed the lease on the new flat on 2026-04-02.",
            "2026-04-02",
            "just",
        ),
        (
            "My flight leaves in an hour",
            "The user's flight leaves on 2026-04-02.",
            "2026-04-02",
            "in an hour",
        ),
        (
            "Ich habe heute meinen Job gekündigt",
            "The user quit their job on 2026-04-02.",
            "2026-04-02",
            "heute",
        ),
        (
            "I'm seeing the cardiologist later",
            "The user is seeing the cardiologist on 2026-04-02.",
            "2026-04-02",
            "later",
        ),
    ],
)
def test_a_same_day_date_with_a_cue_is_kept(text: str, fact: str, et: str, dp: str) -> None:
    out = _parse(text, fact, et, dp)
    assert out["event_time"] is not None and out["event_time"][:10] == "2026-04-02"
    assert out["fact_text"] == fact


def test_a_dropped_date_never_rewrites_the_fact_text() -> None:
    fact = "The user picked up a desk on 2026-04-02 and a chair arrives on 2026-04-09."
    out = _parse("I picked up the desk and the chair comes after", fact, "2026-04-02", None)
    assert out["fact_text"] == fact


# ═══ D3: an exact day is never taken for a season ════════════════════════


@pytest.mark.parametrize(
    ("text", "fact", "et", "dp"),
    [
        (
            "We're getting married on New Year's Eve",
            "The user is getting married.",
            "2026-12-31",
            "New Year's Eve",
        ),
        (
            "My contract ends at the end of the quarter",
            "The user's contract ends.",
            "2026-06-30",
            "end of the quarter",
        ),
        (
            "We fly out on the winter solstice",
            "The user flies out.",
            "2026-12-21",
            "winter solstice",
        ),
        (
            "I broke my wrist in a bad fall on the 3rd of March",
            "The user broke their wrist.",
            "2026-03-03",
            "a bad fall",
        ),
        (
            "We close on the house June 14, so this year is big",
            "The user closes on the house.",
            "2026-06-14",
            "this year",
        ),
    ],
)
def test_an_exact_day_is_never_dropped_as_a_season(text, fact, et, dp) -> None:
    assert _parse(text, fact, et, dp)["event_time"] == et


def test_a_bare_season_is_still_dropped() -> None:
    out = _parse(
        "I stopped the keto diet in spring.", "The user stopped keto.", "2026-05-01", "in spring"
    )
    assert out["event_time"] is None


# ═══ D1: a counted phrase overrides the model only with high confidence ══


@pytest.mark.parametrize(
    ("text", "fact", "et", "dp", "quote"),
    [
        (
            "From: Bob\nDate: 3 March 2026\n\nI arrived in Rome yesterday.",
            "Bob arrived in Rome.",
            "2026-03-02",
            "yesterday",
            "arrived in Rome yesterday",
        ),
        (
            "What does he mean?\n> Sent 3 March 2026\n> I arrived in Rome two days ago.",
            "Bob arrived in Rome.",
            "2026-03-01",
            "two days ago",
            "arrived in Rome two days ago",
        ),
        (
            "The trial will end in 2 weeks from June 1",
            "The user's trial ends.",
            "2026-06-15",
            "in 2 weeks",
            "trial will end in 2 weeks",
        ),
        (
            "On March 3 my landlord told me he sold the building yesterday",
            "The user's landlord sold the building.",
            "2026-03-02",
            "yesterday",
            "he sold the building yesterday",
        ),
        (
            "I saw the doctor yesterday, sorry, I mean Monday",
            "The user saw the doctor.",
            "2026-03-30",
            "yesterday",
            "I saw the doctor yesterday",
        ),
    ],
)
def test_the_models_date_is_kept_when_the_count_is_not_the_speakers(
    text, fact, et, dp, quote
) -> None:
    assert _parse(text, fact, et, dp, quote)["event_time"] == et


def test_a_plain_counted_phrase_still_corrects_the_model() -> None:
    text = "Two weeks ago I ran my first half marathon."
    at = datetime(2026, 6, 11, 9, 0, tzinfo=Z)
    out = _parse(text, "The user ran a half marathon.", "2026-06-07", "Two weeks ago", text, at)
    assert out["event_time"] == "2026-05-28"


# ═══ D4: a corrected date-time keeps its time ════════════════════════════


def test_a_corrected_date_time_keeps_its_time() -> None:
    out = _parse(
        "Dentist tomorrow at 3pm",
        "The user has a dentist appointment.",
        "2026-04-04T15:00:00",
        "tomorrow",
        "Dentist tomorrow",
    )
    assert out["event_time"] == "2026-04-03T15:00:00"


# ═══ G: linear on a full window, and off the event loop ══════════════════


@pytest.mark.parametrize(
    "unit", ["in 2 days ", "in 2 days. ", "due in 2 days; ", "3 days ago. ", "yesterday, and then "]
)
def test_parsing_many_facts_on_a_full_window_is_fast(unit: str) -> None:
    text = (unit * 2000)[:12000]
    item = {
        "fact_text": "The user will go on a trip on 2026-04-05.",
        "category": "personal",
        "kind": "plan",
        "confidence": 0.9,
        "event_time": "2026-04-05",
        "date_phrase": unit.strip(" .;,"),
        "quote": unit.strip(),
        "about_user": True,
        "speaker": "user",
        "turns": [1],
        "mentions": [],
        "relations": [],
    }
    started = time.perf_counter()
    parse_conversation_response(
        json.dumps({"facts": [item] * 40}), [ConversationTurn(1, "user", text, AT)]
    )
    assert time.perf_counter() - started < 1.0


@pytest.mark.asyncio
async def test_the_answer_is_parsed_off_the_event_loop(monkeypatch) -> None:
    import threading
    from unittest.mock import AsyncMock, patch

    from robothor.memory import conversation_facts as cf

    seen: list[bool] = []
    real = cf.parse_conversation_response

    def spy(*a, **k):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*a, **k)

    monkeypatch.setattr(cf, "parse_conversation_response", spy)
    gen = AsyncMock(return_value=json.dumps({"facts": []}))
    with patch("robothor.memory.generation.generate", new=gen):
        await cf.extract_conversation_facts([ConversationTurn(1, "user", "hello there", AT)])
    assert seen == [False]


def test_a_day_word_said_in_the_small_hours_is_not_recounted() -> None:
    """At 00:40 "tonight" may be the night that began the day before."""
    at = datetime(2026, 4, 2, 0, 40, tzinfo=Z)
    out = _parse(
        "I'm going out tonight",
        "The user is going out.",
        "2026-04-01",
        "tonight",
        "going out tonight",
        at,
    )
    assert out["event_time"] == "2026-04-01"
