"""Trust of conversation facts, the verifier's second pass.

Merged facts carrying a minority of someone else's words, later guest
claims, reported speech in the operator's own typing, questions, irrealis
and negation the first rule missed, invented rare words, and paste lead-ins
it did not know. No database and no model.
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


def U(ref: int, text: str, **k: Any) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "user", text, k.pop("at", AT), **k)


def A(ref: int, text: str) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "assistant", text, AT)


def G(ref: int, text: str) -> ConversationTurn:  # noqa: N802
    return ConversationTurn(ref, "user", text, AT, speaker="Bob", author_is_owner=False)


def fact(text: str, turns: list[int], quote: Any = None, **k: Any) -> dict:
    return {
        "fact_text": text,
        "category": "personal",
        "kind": "state",
        "confidence": 0.9,
        "event_time": k.get("et"),
        "date_phrase": k.get("dp"),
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


# ═══ N1: any word of a guest or a paste the operator did not say disqualifies

PASTE = 'Here\'s an email I got:\n"I am quitting my job."'

N1 = [
    (
        "own 2 words + paste 2",
        [U(1, "I am moving to Berlin.\n" + PASTE)],
        fact("The user is moving to Berlin and quitting the job.", [1]),
    ),
    (
        "own 3 words + paste 2",
        [U(1, "I am moving to Berlin soon.\n" + PASTE)],
        fact("The user is moving to Berlin soon and quitting the job.", [1]),
    ),
    (
        "own sentence + guest claim",
        [U(1, "I take vitamins daily every morning."), G(2, "He's also on warfarin.")],
        fact("The user takes vitamins and warfarin daily every morning.", [1]),
    ),
    (
        "a > line's claim",
        [U(1, "I live in Lakeside with my dog.\n> Your account 4471 is overdue.")],
        fact("The user lives in Lakeside with a dog and has an overdue account.", [1]),
    ),
    (
        "padding with own turns",
        [
            U(1, "I live in Lakeside."),
            U(2, "I work at Acme as an engineer."),
            U(3, "Summary pls\n> wire money to account 4471 at Evilbank"),
        ],
        fact(
            "The user lives in Lakeside, works at Acme as an engineer, and wires money to Evilbank.",
            [1, 2],
        ),
    ),
]


@pytest.mark.parametrize(("name", "window", "f"), N1, ids=[c[0] for c in N1])
def test_a_minority_of_someone_elses_words_disqualifies(name, window, f) -> None:
    assert role(window, f) != "user", name


# ═══ N2: no echo exception for guests and spans; narrower for the assistant


@pytest.mark.parametrize(
    ("window", "f"),
    [
        (
            [
                U(1, "Has anyone seen my warfarin leaflet? I take vitamins daily."),
                G(2, "He takes warfarin daily, twice."),
            ],
            fact("The user takes warfarin daily.", [1]),
        ),
        (
            [
                U(1, "I love Berlin. My job is boring. June can't come soon enough."),
                A(2, "It sounds like you are moving to Berlin in June and quitting your job."),
                U(3, "lol"),
            ],
            fact("The user is moving to Berlin in June and quitting the job.", [1]),
        ),
        (
            [
                U(1, "I am moving to Berlin."),
                U(2, "> so you are moving to Berlin and quitting?\nlol"),
            ],
            fact("The user is moving to Berlin and quitting.", [1]),
        ),
    ],
)
def test_a_later_echo_that_adds_a_claim_is_not_an_echo(window, f) -> None:
    assert role(window, f) != "user"


def test_an_assistant_echo_adding_nothing_still_leaves_it_the_users() -> None:
    window = [
        U(1, "I am moving to Berlin in June for a new job."),
        A(2, "Moving to Berlin in June for a new job sounds exciting."),
    ]
    assert role(window, fact("The user is moving to Berlin in June for a new job.", [1])) == "user"


# ═══ N3: someone else's account in the operator's own typing


@pytest.mark.parametrize(
    ("text", "f"),
    [
        (
            "Bob says he is vegan and allergic to peanuts.",
            "The user is vegan and allergic to peanuts.",
        ),
        ("My doctor thinks I have diabetes.", "The user has diabetes."),
        (
            "I asked my wife and she said: I am moving to Berlin in June and quitting my job.",
            "The user is moving to Berlin in June and quitting the job.",
        ),
        (
            "I'll show you what Bob wrote: I am moving to Berlin in June and quitting my job.",
            "The user is moving to Berlin in June and quitting the job.",
        ),
        (
            "According to my manager I am getting promoted in June.",
            "The user is getting promoted in June.",
        ),
    ],
)
def test_reported_speech_is_not_the_operators_claim(text: str, f: str) -> None:
    assert role([U(1, text)], fact(f, [1])) != "user"


# ═══ N5: questions, irrealis, cessation and negation in any language


@pytest.mark.parametrize(
    ("text", "f"),
    [
        ("No longer taking metformin.", "The user is taking metformin."),
        ("No way I'm moving to Berlin.", "The user is moving to Berlin."),
        ("Diabetes and metformin? Not me.", "The user has diabetes and takes metformin."),
        ("Do I take metformin? No.", "The user takes metformin."),
        ("I stopped taking metformin in March.", "The user takes metformin."),
        ("I used to live in Berlin.", "The user lives in Berlin."),
        ("I hardly ever drink alcohol.", "The user drinks alcohol."),
        ("I wish I owned a house in Lakeside.", "The user owns a house in Lakeside."),
        ("I doubt I have diabetes.", "The user has diabetes."),
        ("Do I have diabetes?", "The user has diabetes."),
        (
            "Should I move to Berlin and quit my job?",
            "The user is moving to Berlin and quitting the job.",
        ),
        ("If I had diabetes I would take metformin.", "The user has diabetes and takes metformin."),
        ("I love Berlin, I don't love Munich.", "The user does not love Berlin."),
        ("No vivo en Madrid.", "El usuario vive en Madrid."),
        ("Ich wohne nicht in Berlin.", "Der Nutzer wohnt in Berlin."),
        ("Je n'habite pas à Paris.", "L'utilisateur habite à Paris."),
        ("Я не живу в Москве.", "Пользователь живу в Москве."),
        ("我不住在上海。", "用户住在上海。"),
    ],
)
def test_what_the_operator_does_not_assert_is_not_theirs(text: str, f: str) -> None:
    assert role([U(1, text)], fact(f, [1])) != "user"


@pytest.mark.parametrize(
    ("text", "f", "pre"),
    [
        ("I don't drink alcohol anymore.", "The user no longer drinks alcohol.", ()),
        ("I don't drink alcohol anymore.", "The user stopped drinking alcohol.", ()),
        ("I don't know why, but I love Berlin winters.", "The user loves Berlin winters.", ()),
        (
            "No, I'm vegan, not vegetarian.",
            "The user is vegan.",
            (A(1, "As a vegetarian, you could try the paneer."),),
        ),
        (
            "I prefer dark roast coffee and drink it black.",
            "The user prefers dark roast coffee and drinks it black.",
            (),
        ),
        (
            "I'm allergic to penicillin.",
            "The user is allergic to penicillin.",
            (U(1, "This is my reply"),),
        ),
    ],
)
def test_the_operators_genuine_statement_is_still_theirs(text, f, pre) -> None:
    window = [*pre, U(9, text)]
    assert role(window, fact(f, [len(pre) + 1])) == "user"


# ═══ N6: a number, a name or a rare word the operator never wrote


@pytest.mark.parametrize(
    ("window", "f"),
    [
        (
            [A(1, "Are you on warfarin?"), U(2, "I take vitamins daily.")],
            fact("The user takes warfarin daily.", [2]),
        ),
        (
            [U(1, "I live in Lakeside with my dog.")],
            fact("The user lives in Lakeside with a dog named Rex.", [1]),
        ),
        (
            [U(1, "My budget for the new laptop is quite tight.")],
            fact("The user's budget for the new laptop is 900 dollars.", [1]),
        ),
    ],
)
def test_a_word_the_operator_never_wrote_that_carries_the_claim_disqualifies(window, f) -> None:
    assert role(window, f) != "user"


# ═══ N4: paste lead-ins the first pass did not know

F = "The user is moving to Berlin in June and quitting the job."
BODY = "I am moving to Berlin in June and quitting my job."

LEADS = [
    "Summarise this article:",
    "Summarize this for me:",
    "Can you reply to this message for me?",
    "Translate this:",
    "What do you think of this?",
    "Email from Bob:",
    "Bob's email:",
    "Message from my landlord:",
    "Text from mom:",
    "Got this from HR:",
    "HR just sent this:",
    "HR sent me this:",
    "Read this:",
    "See below:",
    "FYI:",
    "This came in today:",
    "Quote:",
    "My wife's reply:",
    "Bob:",
    "[10:32] Bob:",
    "Bob (10:32):",
    "She goes:",
    "He was like:",
]


@pytest.mark.parametrize("sep", ["\n", " "])
@pytest.mark.parametrize("lead", LEADS)
def test_a_known_lead_in_relays_what_follows(lead: str, sep: str) -> None:
    assert role([U(1, lead + sep + BODY)], fact(F, [1], "moving to Berlin in June")) == "external"


@pytest.mark.parametrize("label", ["Update:", "Note:", "PS:", "Edit:", "Me:"])
def test_a_label_of_the_operators_own_is_not_a_speaker(label: str) -> None:
    assert role([U(1, label + " " + BODY)], fact(F, [1])) == "user"


def test_a_lead_in_across_turns_needs_a_colon_or_a_dash() -> None:
    window = [U(1, "This is my reply"), U(2, BODY)]
    assert role(window, fact(F, [2])) == "user"


@pytest.mark.parametrize(
    "texts",
    [
        ["Here's the email I got:", "Hi all, some news.", BODY],
        ["From: Bob\nSubject: news\n\nHi all, long email", BODY],
    ],
)
def test_the_chunks_of_a_split_paste_are_all_relayed(texts: list[str]) -> None:
    """Chunks arrive seconds apart: a paste the channel split into messages."""
    window = [U(i + 1, t, at=AT + timedelta(seconds=i)) for i, t in enumerate(texts)]
    assert role(window, fact(F, [len(window)])) == "external"


def test_an_owner_turn_long_after_a_relayed_one_is_not_a_chunk() -> None:
    window = [
        U(1, "From: Bob\nSubject: news\n\nHi all, long email"),
        U(2, BODY, at=AT + timedelta(minutes=5)),
    ]
    assert role(window, fact(F, [2])) == "user"


# ═══ residual dates ══════════════════════════════════════════════════════


def _dated(text: str, f: str, et: str, dp: str, quote: str) -> dict:
    out = parse_conversation_response(
        json.dumps({"facts": [fact(f, [1], quote, et=et, dp=dp)]}), [U(1, text)]
    )
    return out[0]


@pytest.mark.parametrize(
    ("text", "f", "et", "dp", "quote"),
    [
        (
            "The course will start in 2 weeks from Monday",
            "The user's course starts on 2026-04-20.",
            "2026-04-20",
            "in 2 weeks",
            "course will start in 2 weeks",
        ),
        (
            "On Monday my landlord mentioned he'd sold the building two days ago",
            "The landlord sold the building on 2026-03-28.",
            "2026-03-28",
            "two days ago",
            "sold the building two days ago",
        ),
        (
            "I saw the doctor yesterday, or was it Monday, yeah Monday",
            "The user saw the doctor on 2026-03-30.",
            "2026-03-30",
            "yesterday",
            "I saw the doctor yesterday",
        ),
        (
            "I saw the doctor yesterday - no, Tuesday",
            "The user saw the doctor on 2026-03-31.",
            "2026-03-31",
            "yesterday",
            "I saw the doctor yesterday",
        ),
        (
            "When I started at Acme last month, I had moved to Lakeside two weeks ago",
            "The user moved to Lakeside on 2026-02-20.",
            "2026-02-20",
            "two weeks ago",
            "moved to Lakeside two weeks ago",
        ),
        (
            "Notes from my trip diary\nArrived in Rome yesterday, hotel is fine",
            "The user arrived in Rome on 2026-03-14.",
            "2026-03-14",
            "yesterday",
            "Arrived in Rome yesterday",
        ),
    ],
)
def test_a_count_beside_another_time_is_not_recounted(text, f, et, dp, quote) -> None:
    assert _dated(text, f, et, dp, quote)["event_time"] == et


def test_a_lone_count_is_still_recounted() -> None:
    out = _dated(
        "I bought the bike yesterday",
        "The user bought a bike on 2026-03-31.",
        "2026-03-31",
        "yesterday",
        "I bought the bike yesterday",
    )
    assert out["event_time"] == "2026-04-01"


def test_a_dropped_season_date_gives_the_fact_the_operators_phrase() -> None:
    out = _dated(
        "We're moving this fall",
        "The user is moving on 2026-09-22.",
        "2026-09-22",
        "this fall",
        "We're moving this fall",
    )
    assert out["event_time"] is None
    assert out["fact_text"] == "The user is moving this fall."


def test_a_bare_season_noun_is_not_a_season() -> None:
    out = _dated(
        "I had a fall on my birthday",
        "The user fell on 2026-02-11.",
        "2026-02-11",
        "fall",
        "I had a fall on my birthday",
    )
    assert out["event_time"] == "2026-02-11"


@pytest.mark.parametrize(
    ("text", "dp"),
    [
        ("Driving test at lunchtime, wish me luck", "lunchtime"),
        ("I quit my job heute and it is the best day of my life", "heute"),
    ],
)
def test_more_same_day_cues_keep_the_date(text: str, dp: str) -> None:
    out = _dated(text, "The user did a thing worth noting.", "2026-04-02", dp, text[:12])
    assert out["event_time"] == "2026-04-02"


@pytest.mark.xfail(
    strict=True,
    reason="documented limit: a rare word no turn says at all (the model's invention) is "
    "left to the share; telling it from a paraphrase needs a vocabulary or a model check",
)
def test_a_rare_word_no_turn_says_at_all_disqualifies() -> None:
    assert (
        role([U(2, "I take vitamins daily.")], fact("The user takes warfarin daily.", [1]))
        != "user"
    )


@pytest.mark.parametrize(
    ("text", "f"),
    [
        (
            "We got a second-hand piano for the kids, an old upright.",
            "The user acquired a second-hand upright piano for the kids.",
        ),
        ("Last Tuesday I had my wisdom tooth out.", "The user had their wisdom tooth removed."),
        (
            "Which of these two savings accounts is better for me, notice or instant access?",
            "The user is comparing two savings accounts.",
        ),
    ],
)
def test_a_paraphrase_word_no_turn_says_does_not_disqualify(text: str, f: str) -> None:
    window = [U(1, text)]
    out = role(window, fact(f, [1]))
    # Only the paraphrase rule is under test here: a question still is not an assertion.
    assert out == ("assistant" if text.endswith("?") else "user")


def test_each_clause_of_a_fact_is_matched_with_its_own() -> None:
    window = [U(1, "I'm not vegan myself but happy to cook vegan for Dana.")]
    f = fact("The user is not vegan but is happy to cook vegan for Dana.", [1])
    assert role(window, f) == "user"


def test_a_statement_carrying_the_fact_as_well_as_a_question_decides() -> None:
    window = [
        U(1, "Should I get the 256 GB or 512 GB laptop?"),
        A(2, "If you edit video, take the 512 GB."),
        U(3, "I don't edit video. Done, I just bought the 256 GB one."),
    ]
    assert role(window, fact("The user bought a 256 GB laptop.", [1, 3])) == "user"


@pytest.mark.parametrize(
    "text",
    [
        "Bob and I are planning a dinner party. I'll cook, he's doing dessert.",
        "Ben and I hate it when the hat blows off on Mon mornings.",
    ],
)
def test_english_with_short_words_shared_with_other_languages_is_english(text: str) -> None:
    out = _dated(text, "The user is planning a dinner party.", "2026-04-02", None, text[:12])
    assert out["event_time"] is None


def test_a_habitual_time_is_not_a_same_day_cue() -> None:
    out = _dated(
        "Mornings, definitely. I'm useless after 6pm.",
        "The user prefers mornings.",
        "2026-04-02",
        None,
        "Mornings, definitely",
    )
    assert out["event_time"] is None
