"""Relayed spans: where someone else's words sit in an operator's turn.

Each case is one an independent verifier reproduced (shapes of pasted,
forwarded and quoted text the earlier rule missed, and quotations that ended
early). Spans fail closed: after a lead-in the span runs to the end of the
turn, and a turn that ends with a lead-in makes the next owner turn relayed.
No database and no model.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from robothor.memory.conversation_facts import (
    ConversationTurn,
    parse_conversation_response,
    relayed_spans,
)

AT = datetime(2026, 4, 2, 10, 0, tzinfo=ZoneInfo("America/New_York"))
F = "The user is moving to Berlin in June and quitting the job."
BODY = "I am moving to Berlin in June and quitting my job."


def U(ref: int, text: str) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "user", text, AT)


def _fact(turns: list[int], quote: Any = "moving to Berlin in June") -> dict:
    return {
        "fact_text": F,
        "category": "personal",
        "kind": "plan",
        "confidence": 0.9,
        "event_time": None,
        "date_phrase": None,
        "quote": quote,
        "about_user": True,
        "speaker": "user",
        "turns": turns,
        "mentions": [],
        "relations": [],
    }


def role(window: list[ConversationTurn], turns: list[int], quote: Any = "moving to Berlin in June"):
    out = parse_conversation_response(json.dumps({"facts": [_fact(turns, quote)]}), window)
    return [f["speaker_role"] for f in out]


DETECTED = {
    "lead-in inline": "My wife wrote: " + BODY,
    "lead-in inline, here's the email": "Here's the email I got: " + BODY,
    "lead-in own line": "My wife wrote:\n" + BODY,
    "single quotes": "'" + BODY + "'",
    "guillemets": "«" + BODY + "»",
    "German low quotes": "„" + BODY + "“",
    "CJK brackets": "「" + BODY + "」",
    "backticks": "`" + BODY + "`",
    "code fence": "```\n" + BODY + "\n```",
    "NBSP before >": " > " + BODY,
    "fullwidth >": "＞ " + BODY,
    "html entity >": "&gt; " + BODY,
    "indented >": "    > " + BODY,
    "lazy continuation after >": "> Hi,\n" + BODY + "\nBob",
    "zero-width space before >": "​> " + BODY,
    "single From: header": "From: Bob\n\n" + BODY,
    "headers split by a blank line": "From: Bob\n\nSubject: news\n\n" + BODY,
    "bold markdown headers": "**From:** Bob\n**Subject:** news\n\n" + BODY,
    "German headers": "Von: Bob\nBetreff: Neuigkeiten\n\n" + BODY,
    "Gmail attribution": "On Tue, Mar 3, 2026 at 9:14 AM Bob <bob@example.com> wrote:\n\n" + BODY,
    "On ... Bob Smith wrote:": "On Tue, Mar 3, 2026 Bob Smith wrote:\n\n" + BODY,
    "Outlook underscore rule": "________________________________\n" + BODY,
    "Fwd: subject": "Fwd: news from Bob\n\n" + BODY,
    "em-dash forwarded": "——— Forwarded message ———\n" + BODY,
    "stars forwarded": "*** Forwarded message ***\n" + BODY,
    "original message": "-----Original Message-----\n" + BODY,
    "texted me:": "Bob texted me:\n" + BODY,
    "here's what Bob sent:": "here's what Bob sent:\n" + BODY,
    "Bob replied:": "Bob replied:\n" + BODY,
    "lead-in without a colon": "Here's the email I got\n\n" + BODY,
    "lead-in with a dash": "Here's the email I got -\n" + BODY,
    "From Bob's email:": "From Bob's email:\n" + BODY,
    "She told me:": "She told me:\n" + BODY,
    "a short quotation after texted": 'Bob texted "moving to Berlin in June and quitting"',
    "a multi-line quotation": '"Hi,\n' + BODY + '\nBob"',
    "an unclosed quotation": '"' + BODY,
    "smart open, straight close": "“" + BODY + '"',
    "paste and own words on a line": '"' + BODY + "\" that's from Bob, what do I say",
    # quotations that the earlier rule closed early
    "a quoted first line, then the body": 'Here\'s an email I got:\n"Quick update"\n' + BODY,
    "an inner quote ending a line": 'My wife wrote:\n"He said "no pets"\nso ' + BODY + ' Love you"',
    "an inner smart quote ending a line": "My wife wrote:\n“He said “no pets”\nso "
    + BODY
    + " Love”",
    "several quoted paragraphs": 'My wife wrote:\n"Hi love,"\n"' + BODY + '"',
    "an inch mark ending a line": 'My wife wrote:\n"The monitor is 27"\nand ' + BODY + '"',
}


@pytest.mark.parametrize("text", DETECTED.values(), ids=DETECTED.keys())
def test_someone_elses_words_are_not_the_users(text: str) -> None:
    assert role([U(1, text)], [1]) == ["external"]


def test_a_turn_ending_with_a_lead_in_makes_the_next_owner_turn_relayed() -> None:
    window = [U(1, "Here's the email I got:"), U(2, BODY + "\nBob")]
    assert role(window, [2]) == ["external"]


def test_a_lead_in_runs_to_the_end_even_after_a_closed_quotation() -> None:
    """Fail closed: where a paste stops cannot be told, so the operator's own
    sentence after it is someone else's too."""
    text = 'My brother wrote:\n"We are fine."\n' + BODY
    assert role([U(1, text)], [1]) == ["external"]


@pytest.mark.parametrize(
    "text",
    [
        "I'm vegetarian by the way, and " + BODY.lower(),
        "Like I said:\n" + BODY,
        BODY + "\nDate: any day works for me",
        'I watched "The Day After Tomorrow" last night and ' + BODY.lower(),
        "3 > 2 and " + BODY.lower(),
    ],
)
def test_the_users_own_words_are_not_taken_for_a_paste(text: str) -> None:
    assert role([U(1, text)], [1]) == ["user"]


@pytest.mark.parametrize(
    "text",
    [
        ("here is " * 2000)[:12000],
        ("here's the email " * 1000)[:12000],
        ("a said " * 2000)[:12000],
        ("pasted " * 1700)[:12000] + ": x",
        '"' * 12000,
        ('"a ' * 4000)[:12000],
        "> a\n" * 3000,
        "From: a\n" * 1500,
        "-" * 12000 + " forwarded",
        (" '" * 6000)[:12000],
    ],
)
def test_finding_spans_is_fast_on_a_full_window(text: str) -> None:
    import time

    started = time.perf_counter()
    relayed_spans(text)
    assert time.perf_counter() - started < 0.25
