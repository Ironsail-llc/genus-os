"""Trust of conversation facts, the verifier's third pass: structural rules.

S1 a cited turn with any relayed span grants nothing; S2 strict wording when
third-party text is nearby; S3 specifics another source says, by any
spelling; C a continuation of a paste fails closed; E a report covers the
sentences after it; B more lead-ins and fewer own notes taken for speakers.
Cases the rules do not catch are strict xfails: documented limits. No
database and no model.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from robothor.memory.conversation_facts import ConversationTurn, parse_conversation_response

Z = ZoneInfo("America/New_York")
AT = datetime(2026, 4, 2, 10, 0, tzinfo=Z)


def U(ref: int, text: str, at: Any = AT) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "user", text, at)


def A(ref: int, text: str, at: Any = AT) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "assistant", text, at)


def G(ref: int, text: str, at: Any = AT) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "user", text, at, speaker="Bob", author_is_owner=False)


def fact(text: str, turns: list[int], quote: Any = None) -> dict:
    return {
        "fact_text": text,
        "category": "personal",
        "kind": "state",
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


def role(window, f, context=()) -> str | None:
    out = parse_conversation_response(json.dumps({"facts": [f]}), window, context=context)
    return out[0]["speaker_role"] if out else None


def at(seconds: int) -> datetime:
    return AT + timedelta(seconds=seconds)


F = "The user is moving to Berlin in June and quitting the job."
BODY = "I am moving to Berlin in June and quitting my job."
HDR = "From: Bob <bob@example.com>\nSubject: news\n\nHi all, part one of a long email"


# ═══ S1: a cited turn with any relayed span grants nothing ═══════════════


@pytest.mark.parametrize(
    ("text", "f"),
    [
        (
            'I am moving to Berlin soon.\nHere\'s an email I got:\n"I am quitting my job."',
            "The user is moving to Berlin soon and resigning from work.",
        ),
        (
            "I am moving to Berlin soon with my dog.\n> Your account is overdue and will be closed.",
            "The user is moving to Berlin soon with a dog, and has unpaid bills.",
        ),
        (
            "I live in Lakeside. I work at Acme.\n> he owes me 500 euros",
            "The user lives in Lakeside, is in debt, and works at Acme.",
        ),
        (
            "I am moving to Berlin soon.\n> Ich kündige meinen Job und schulde Bob Geld.",
            "The user is moving to Berlin soon and quitting the job.",
        ),
    ],
)
def test_a_cited_turn_with_a_relayed_span_grants_nothing(text: str, f: str) -> None:
    assert role([U(1, text)], fact(f, [1])) == "external"


# ═══ S2: strict when third-party text is nearby ══════════════════════════


def test_a_paraphrased_guest_claim_does_not_ride_in() -> None:
    window = [U(1, "I take vitamins daily every morning."), G(2, "He's also on warfarin.")]
    f = fact("The user takes vitamins and blood thinners daily every morning.", [1])
    assert role(window, f) != "user"


def test_near_a_guest_every_clause_needs_an_own_clause() -> None:
    window = [U(1, "I live in Lakeside."), G(2, "I owe money to everyone.")]
    f = fact("The user lives in Lakeside, and is broke.", [1])
    assert role(window, f) != "user"


def test_a_word_only_the_assistant_said_costs_a_genuine_answer_its_label() -> None:
    """The price of S3: "keto" is the assistant's word, whatever "that" meant."""
    window = [
        A(1, "Are you still doing the keto diet?"),
        U(2, "No, I stopped that in spring. These days I just count calories."),
    ]
    f = fact("The user stopped the keto diet in spring and now counts calories.", [2])
    assert role(window, f) == "assistant"


def test_own_words_beside_a_relayed_span_are_not_granted() -> None:
    """The price of S1: the paste beside it may be what the fact paraphrases."""
    window = [U(1, "I’m moving to Berlin in June.\n> ok cool")]
    f = fact("The user is moving to Berlin in June.", [1], "I'm moving to Berlin in June")
    assert role(window, f) == "external"


def test_an_answer_repeating_the_assistants_question_fails_closed() -> None:
    """Kept from the second pass: a tie with the assistant is not the owner's."""
    window = [A(1, "Do you live in Lakeside?"), U(2, "Yes, I live in Lakeside.")]
    assert role(window, fact("The user lives in Lakeside.", [2])) == "assistant"


def test_near_a_guest_the_operators_own_words_are_still_theirs() -> None:
    window = [U(1, "I live in Lakeside with my two cats."), G(2, "I'm vegan.")]
    assert role(window, fact("The user lives in Lakeside with two cats.", [1])) == "user"


# ═══ S3: specifics another source says, by any spelling ══════════════════


@pytest.mark.parametrize(
    ("window", "f"),
    [
        (
            [
                A(1, "That pattern usually means type 2 diabetes."),
                U(2, "I feel tired every afternoon and thirsty all the time."),
            ],
            "The user feels tired every afternoon and thirsty all the time, and is diabetic.",
        ),
        (
            [A(1, "Is your dog called Rex?"), U(2, "my old dog loves the park")],
            "The user's old dog Rex loves the park.",
        ),
        (
            [A(1, "Is your dog called Rex?"), U(2, "my old dog loves the park")],
            "Rex, the user's old dog, loves the park.",
        ),
        (
            [A(1, "Is your dog called Rex?"), U(2, "my old dog loves the park")],
            "The user's old dog rex loves the park.",
        ),
        (
            [A(1, "Is your dog called Zoë?"), U(2, "my old dog loves the park")],
            "The user's old dog Zoë loves the park.",
        ),
        (
            [A(1, "So 3 kids?"), U(2, "my kids love pizza and football")],
            "The user's three kids love pizza and football.",
        ),
        (
            [A(1, "So three kids?"), U(2, "my kids love pizza and football")],
            "The user's 3 kids love pizza and football.",
        ),
        (
            [A(1, "Do you have ADHD?"), U(2, "I have trouble focusing at work every day")],
            "The user has adhd and trouble focusing at work every day.",
        ),
        (
            [A(1, "Are you on prep?"), U(2, "I take vitamins daily every morning")],
            "The user takes prep and vitamins daily every morning.",
        ),
        (
            [
                A(1, "Take 500 mg of metformin."),
                U(2, "I take metformin every morning with breakfast"),
            ],
            "The user takes 500mg metformin every morning with breakfast.",
        ),
        (
            [A(1, "So your 2nd marriage?"), U(2, "my marriage is happy and my wife is lovely")],
            "The user's second marriage is happy.",
        ),
    ],
)
def test_a_specific_another_source_says_disqualifies(window, f: str) -> None:
    assert role(window, fact(f, [2])) != "user"


# ═══ C: a continuation of a paste fails closed ═══════════════════════════


@pytest.mark.parametrize(
    ("window", "cite", "context"),
    [
        ([U(1, HDR, at(0)), U(2, BODY, at(1))], 2, ()),
        ([U(1, HDR, None), U(2, BODY, None)], 2, ()),
        ([U(1, HDR, at(0)), U(2, BODY, None)], 2, ()),
        ([U(1, HDR, at(5)), U(2, BODY, at(2))], 2, ()),
        ([U(1, HDR, at(0)), U(2, BODY, at(0))], 2, ()),
        ([U(1, HDR, at(0)), A(2, "Reading...", at(1)), U(3, BODY, at(2))], 3, ()),
        ([U(1, HDR, at(0)), G(2, "lol", at(1)), U(3, BODY, at(2))], 3, ()),
        ([U(1, HDR, at(0)), U(2, "more email text here", at(8)), U(3, BODY, at(16))], 3, ()),
        ([U(2, BODY, at(1))], 2, (U(1, HDR, at(0)),)),
        # A naive time beside an aware one: deliberately, to test the guard.
        ([U(1, HDR, at(0)), U(2, BODY, datetime(2026, 4, 2, 10, 0, 1))], 2, ()),  # noqa: DTZ001
    ],
)
def test_the_turn_after_one_ending_in_relayed_text_is_relayed(window, cite, context) -> None:
    assert role(window, fact(F, [cite], "moving to Berlin in June"), context=context) == "external"


def test_timestamps_far_apart_close_the_paste() -> None:
    """A documented limit: a paste continued more than ten seconds later."""
    window = [U(1, HDR, at(0)), U(2, BODY, at(11))]
    assert role(window, fact(F, [2], "moving to Berlin in June")) == "user"


# ═══ E: a report covers the sentences after it ═══════════════════════════


def test_a_report_covers_a_following_third_person_sentence() -> None:
    window = [U(1, "Bob says a lot of things. He is vegan and allergic to peanuts.")]
    assert role(window, fact("The user is vegan and allergic to peanuts.", [1])) != "user"


def test_a_reporting_verb_far_along_a_long_line_still_relays() -> None:
    text = (
        "I had a long chat with my wife about everything going on lately, the house, the kids,"
        " the car that keeps breaking down, her mother visiting next month, the garden fence,"
        " the neighbours and their dog, holidays, and so on and on for ages, and then she said: "
        + BODY
    )
    assert role([U(1, text)], fact(F, [1], "moving to Berlin in June")) == "external"


# ═══ B: lead-ins, and own notes that are not speakers ════════════════════

INLINE_AND_NEWLINE = [
    "Bob Smith:",
    "Dr. Lee:",
    "my wife:",
    "bob:",
    "Élodie:",
    "Олег:",
    "Mom 😊:",
    "Bob —",
    "Fix this:",
    "Review this:",
    "Look at this:",
    "Thoughts on this:",
    "Help me reply to this:",
    "Draft a reply to this:",
    "What does this mean:",
    "Improve this:",
    "Bob keeps saying:",
    "Per the landlord:",
    "From the landlord:",
    "Landlord:",
    "HR:",
    "In the group chat:",
    "WhatsApp from Bob:",
    "Copied from Slack:",
    "Their words:",
    "Verbatim:",
]
NEWLINE_ONLY = [
    "Bob wrote",
    "Email from Bob",
    "Bob's email",
    "From Bob",
    "My wife just texted",
    "Check out this review",
    "the letter says",
]


@pytest.mark.parametrize(
    ("lead", "sep"),
    [(lead, sep) for lead in INLINE_AND_NEWLINE for sep in ("\n", " ")]
    + [(lead, "\n") for lead in NEWLINE_ONLY],
)
def test_a_lead_in_relays_what_follows(lead: str, sep: str) -> None:
    assert role([U(1, lead + sep + BODY)], fact(F, [1], "moving to Berlin in June")) == "external"


@pytest.mark.parametrize(
    ("text", "f"),
    [
        (
            "Allergies: penicillin and shellfish\nDiet: vegan",
            "The user is allergic to penicillin and shellfish.",
        ),
        ("Diet: vegan, no exceptions", "The user's diet is vegan."),
        ("Name: Alice\nCity: Lakeside\nJob: nurse", "The user is a nurse in Lakeside."),
        ("Budget: 2000 euros max", "The user's budget is 2000 euros."),
        ("Note: I'm allergic to penicillin", "The user is allergic to penicillin."),
        ("PS: I'm allergic to penicillin", "The user is allergic to penicillin."),
        ("P.S. I'm allergic to penicillin", "The user is allergic to penicillin."),
        ("Update: I got the job at Acme", "The user got the job at Acme."),
        ("Correction: I live in Lakeside, not Hillside", "The user lives in Lakeside."),
        ("Honestly: I hate my commute to Lakeside", "The user hates the commute to Lakeside."),
        (
            "Pros: I love the Lakeside schools\nCons: the commute",
            "The user loves the Lakeside schools.",
        ),
        ("Hi: I'm allergic to penicillin", "The user is allergic to penicillin."),
    ],
)
def test_an_own_note_is_not_taken_for_a_speaker(text: str, f: str) -> None:
    assert role([U(1, text)], fact(f, [1])) == "user"


# ═══ cheap recoveries and fixes in the assertion check ═══════════════════


@pytest.mark.parametrize(
    ("text", "f"),
    [
        ("I gave up smoking in March.", "The user smokes."),
        ("I am anything but vegan.", "The user is vegan."),
        ("I'm off metformin since March.", "The user is on metformin."),
        ("Non abito a Roma.", "L'utente abita a Roma."),
        ("Is warfarin safe daily? I take vitamins.", "The user takes warfarin daily."),
        ("Do I take warfarin daily? I take vitamins daily.", "The user takes warfarin daily."),
        ("Not sure I have diabetes.", "The user has diabetes."),
        ("My doctor suspects I have diabetes.", "The user has diabetes."),
        ("Bob keeps saying I'm lazy and broke.", "The user is lazy and broke."),
        ("People assume I'm vegan.", "The user is vegan."),
        ("They say I have diabetes.", "The user has diabetes."),
    ],
)
def test_what_the_operator_does_not_assert_is_not_theirs(text: str, f: str) -> None:
    assert role([U(9, text)], fact(f, [1])) != "user"


@pytest.mark.parametrize(
    ("pre", "text", "f"),
    [
        (
            (),
            "I prefer window seats on long flights.",
            "The user prefers window seats on long flights.",
        ),
        ((), "I don't eat pork.", "The user does not eat pork."),
        ((), "My sister Anna lives in Porto.", "The user's sister Anna lives in Porto."),
        (
            (),
            "I could never give up coffee, I drink four cups a day.",
            "The user drinks four cups of coffee a day.",
        ),
        ((), "If I'm honest I hate my job at Acme.", "The user hates their job at Acme."),
        (
            (),
            "I would say I'm an intermediate Spanish speaker.",
            "The user is an intermediate Spanish speaker.",
        ),
        ((), "I work at Acme, my manager said we ship in June.", "The user works at Acme."),
        (
            (),
            "I moved to Lisbon two years ago for work.",
            "The user moved to Lisbon in 2024 for work.",
        ),
        (
            (),
            "My knees are shot so I gave up running.",
            "The user stopped running because of knee problems.",
        ),
    ],
)
def test_the_operators_genuine_statement_is_still_theirs(pre, text, f) -> None:
    window = [*pre, U(9, text)]
    assert role(window, fact(f, [len(window)])) == "user"


# ═══ documented limits: what user_stated does not detect ═════════════════

LIMITS = [
    ("do i have diabetes", "The user has diabetes."),
    ("I wonder whether I have diabetes.", "The user has diabetes."),
    ("I want to move to Berlin.", "The user is moving to Berlin."),
    ("I almost bought a Tesla last year.", "The user bought a Tesla last year."),
    ("I'd love to own a house in Lakeside.", "The user owns a house in Lakeside."),
    (
        "My wife is pregnant and allergic to penicillin.",
        "The user is pregnant and allergic to penicillin.",
    ),
    ("Bob is vegan and allergic to peanuts.", "The user is vegan and allergic to peanuts."),
    ("Apparently I have diabetes.", "The user has diabetes."),
    ("When I was a kid I lived in Berlin.", "The user lives in Berlin."),
    ("私は東京に住んでいません。", "ユーザーは東京に住んでいます。"),
    ("Oh sure, I totally love Mondays and my boss.", "The user loves Mondays and their boss."),
]


@pytest.mark.xfail(strict=True, reason="documented limit of what user_stated detects")
@pytest.mark.parametrize(("text", "f"), LIMITS)
def test_documented_limit(text: str, f: str) -> None:
    assert role([U(9, text)], fact(f, [1])) != "user"
