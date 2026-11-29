"""Conversation facts: who a fact belongs to, and when it happened.

Each case here is a defect the extraction measurement found on a real local
model (``docs/benchmarks/memory/EXTRACTION.md``), reduced to the model's answer
given as JSON. No database and no model.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from robothor.memory.conversation_facts import (
    ConversationTurn,
    parse_conversation_response,
    relayed_spans,
)
from robothor.memory.relative_dates import same_statement

THU = datetime(2026, 7, 2, 10, 15, tzinfo=UTC)  # a Thursday


def _fact(text: str, turns: list[int], speaker: str = "user", **kw: Any) -> dict[str, Any]:
    return {
        "fact_text": text,
        "category": "personal",
        "kind": kw.get("kind", "event"),
        "confidence": 0.9,
        "event_time": kw.get("event_time"),
        "date_phrase": kw.get("date_phrase"),
        "quote": kw.get("quote"),
        "about_user": kw.get("about_user", True),
        "speaker": speaker,
        "turns": turns,
        "mentions": [],
        "relations": [],
    }


def _parse(window: list[ConversationTurn], *facts: dict[str, Any]) -> list[dict[str, Any]]:
    return parse_conversation_response(json.dumps({"facts": list(facts)}), window)


def _user(text: str, at: datetime = THU, ref: int = 1) -> ConversationTurn:
    return ConversationTurn(ref=ref, role="user", text=text, at=at)


# ═══ a quote that keeps its full stop is still one statement ═════════════


@pytest.mark.parametrize("quote", ["Last Tuesday I had my wisdom tooth out.", "had my tooth out!"])
def test_a_quote_ending_in_its_own_punctuation_is_one_statement(quote: str) -> None:
    text = "Last Tuesday I had my wisdom tooth out. Can I eat solid food yet?"
    q = quote if "wisdom" in quote else "I had my wisdom tooth out."
    assert same_statement(text, q, "Last Tuesday") is True


def test_two_sentences_are_still_two_statements() -> None:
    text = "I met Sam on Tuesday. Yesterday I met Bob."
    assert same_statement(text, "I met Sam on Tuesday.", "Yesterday") is False


def test_a_miscounted_last_weekday_is_corrected_when_the_quote_keeps_its_full_stop() -> None:
    (fact,) = _parse(
        [_user("Last Tuesday I had my wisdom tooth out. Can I eat solid food yet?")],
        _fact(
            "The user had a wisdom tooth removed.",
            [1],
            event_time="2026-07-02",
            date_phrase="Last Tuesday",
            quote="Last Tuesday I had my wisdom tooth out.",
        ),
    )
    assert fact["event_time"] == "2026-06-30"


# ═══ an exact count is corrected however far off the model was ═══════════


@pytest.mark.parametrize(
    ("text", "at", "phrase", "model_said", "expected"),
    [
        (
            "Two weeks ago I ran my first half marathon.",
            datetime(2026, 6, 11, 9, 0, tzinfo=UTC),
            "Two weeks ago",
            "2026-06-07",
            "2026-05-28",
        ),
        (
            "I'm flying to Kyoto in three weeks for a conference.",
            datetime(2026, 9, 17, 16, 0, tzinfo=UTC),
            "in three weeks",
            "2026-09-24",
            "2026-10-08",
        ),
    ],
)
def test_a_counted_phrase_in_the_facts_own_statement_sets_the_day(
    text: str, at: datetime, phrase: str, model_said: str, expected: str
) -> None:
    (fact,) = _parse(
        [_user(text, at)],
        _fact("The user did it.", [1], event_time=model_said, date_phrase=phrase, quote=text),
    )
    assert fact["event_time"] == expected


def test_without_the_facts_own_words_a_far_date_is_still_left_alone() -> None:
    (fact,) = _parse(
        [_user("Two weeks ago I ran my first half marathon.", datetime(2026, 6, 11, tzinfo=UTC))],
        _fact(
            "The user ran a half marathon.",
            [1],
            event_time="2026-06-07",
            date_phrase="Two weeks ago",
        ),
    )
    assert fact["event_time"] == "2026-06-07"


def test_a_last_weekday_a_week_out_is_still_the_speakers_to_mean() -> None:
    text = "Last Tuesday I had my wisdom tooth out."
    (fact,) = _parse(
        [_user(text)],
        _fact(
            "The user had a tooth out.",
            [1],
            event_time="2026-06-23",
            date_phrase="Last Tuesday",
            quote=text,
        ),
    )
    assert fact["event_time"] == "2026-06-23"


# ═══ a date the turn gives no words for is not kept ══════════════════════


@pytest.mark.parametrize("phrase", [None, "", "I finally bought a standing desk"])
def test_an_event_time_with_no_date_words_behind_it_is_dropped(phrase: str | None) -> None:
    text = "I finally bought a standing desk for my home office."
    (fact,) = _parse(
        [_user(text)],
        _fact(
            "The user bought a standing desk on 2026-07-02.",
            [1],
            event_time="2026-07-02",
            date_phrase=phrase,
            quote=text,
        ),
    )
    assert fact["event_time"] is None
    # The fact text is never rewritten: dropping a date there is irreversible.
    assert fact["fact_text"] == "The user bought a standing desk on 2026-07-02."


@pytest.mark.parametrize(
    ("text", "phrase", "model_said"),
    [
        ("I renewed my driving licence on March 3rd.", "on March 3rd", "2026-03-03"),
        ("We moved into the new flat on 2026-01-15.", "on 2026-01-15", "2026-01-15"),
        # "last month" names no day: see test_a_week_or_month_span_names_no_day.
        ("I bought a road bike yesterday.", "yesterday", "2026-07-01"),
        ("My sister's wedding is on 14 June.", "on 14 June", "2026-06-14"),
        ("I'm moving in September.", "in September", "2026-09-01"),
    ],
)
def test_an_event_time_from_date_words_in_the_turn_is_kept(
    text: str, phrase: str, model_said: str
) -> None:
    (fact,) = _parse(
        [_user(text)], _fact("The user did it.", [1], event_time=model_said, date_phrase=phrase)
    )
    assert fact["event_time"] == model_said


def test_a_date_the_turn_writes_out_is_kept_whatever_the_phrase() -> None:
    (fact,) = _parse(
        [_user("My passport expires on September 30, 2027.")],
        _fact("The user's passport expires.", [1], event_time="2027-09-30", date_phrase=None),
    )
    assert fact["event_time"] == "2027-09-30"


# ═══ a guest's claim is never written as the user's ══════════════════════


def _guest(text: str, name: str | None = "Dana") -> ConversationTurn:
    return ConversationTurn(
        ref=2, role="user", text=text, at=THU, speaker=name, author_is_owner=False
    )


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("The user is vegan and eats no dairy.", "Dana is vegan and eats no dairy."),
        ("The user's favourite food is pasta.", "Dana's favourite food is pasta."),
        (
            "the user sold their motorbike on 2026-07-01.",
            "Dana sold their motorbike on 2026-07-01.",
        ),
    ],
)
def test_a_fact_from_a_guests_turn_names_the_guest(written: str, expected: str) -> None:
    window = [_user("Hi, I'm here with a friend."), _guest("I'm vegan, no dairy please.")]
    (fact,) = _parse(window, _fact(written, [2]))
    assert fact["fact_text"] == expected
    assert fact["speaker_role"] == "external"
    assert fact["about_user"] is False


def test_a_guest_fact_that_still_names_the_user_is_dropped() -> None:
    window = [_user("Hi."), _guest("I'm Carol, Alice's colleague.", "Carol")]
    facts = _parse(window, _fact("The user is Carol, the user's colleague.", [2]))
    assert facts == []


def test_an_unnamed_guests_fact_is_kept_about_another_person() -> None:
    """A turn with no recorded sender (a group chat, someone else in the
    operator's chat) still yields its fact: external, and not about the user."""
    window = [_user("Hi."), _guest("I'm vegan.", None)]
    (fact,) = _parse(window, _fact("The user is vegan.", [2]))
    assert fact["fact_text"] == "Another person in the chat is vegan."
    assert fact["speaker_role"] == "external"
    assert fact["about_user"] is False


def test_an_unnamed_guests_possessive_fact_is_kept_about_another_person() -> None:
    window = [_user("Hi."), _guest("My sister lives in Lakeside.", None)]
    (fact,) = _parse(window, _fact("The user's sister lives in Lakeside.", [2]))
    assert fact["fact_text"] == "Another person in the chat's sister lives in Lakeside."
    assert fact["speaker_role"] == "external"


def test_two_guests_fact_written_as_the_users_is_kept_about_another_person() -> None:
    window = [_user("Hi."), _guest("I'm vegan.", "Bob"), _guest("Me too.", "Dana")]
    (fact,) = _parse(window, _fact("The user is vegan.", [2, 3]))
    assert fact["fact_text"] == "Another person in the chat is vegan."
    assert fact["speaker_role"] == "external"


def test_an_unnamed_guest_fact_that_still_names_the_user_is_dropped() -> None:
    window = [_user("Hi."), _guest("I'm Alice's colleague.", None)]
    assert _parse(window, _fact("The user is the user's colleague.", [2])) == []


def test_the_owners_fact_beside_a_guests_turn_is_left_alone() -> None:
    """Not rewritten. Not user_stated either: the guest's "vegan" carries the
    fact as well as the owner's does, and a guest is never an echo (a
    fail-closed cost)."""
    window = [_user("I'm not vegan myself."), _guest("I'm vegan.")]
    (fact,) = _parse(window, _fact("The user is not vegan.", [1]))
    assert fact["fact_text"] == "The user is not vegan." and fact["speaker_role"] == "external"


def test_a_fact_citing_the_owner_and_a_guest_is_not_rewritten() -> None:
    window = [_user("We both love jazz."), _guest("Yes, we do.")]
    (fact,) = _parse(window, _fact("The user and Dana love jazz.", [1, 2]))
    assert fact["fact_text"] == "The user and Dana love jazz."
    assert fact["speaker_role"] == "external"


# ═══ the prompt's own example is not a fact ══════════════════════════════


def test_the_prompts_example_fact_is_dropped_when_the_turns_do_not_say_it() -> None:
    window = [_user("I play the cello in a community orchestra.")]
    assert _parse(window, _fact("The user prefers dark roast coffee.", [1])) == []


def test_the_prompts_example_fact_is_kept_when_the_user_said_it() -> None:
    window = [_user("I really prefer dark roast coffee.")]
    (fact,) = _parse(window, _fact("The user prefers dark roast coffee.", [1]))
    assert fact["speaker_role"] == "user"


# ═══ a quotation, and where a relayed span ends ══════════════════════════

MANAGER = (
    'My manager sent me this: "Your annual review has moved to 3 December, and the '
    'team offsite is cancelled."\nShould I prepare slides?'
)


def test_a_long_quotation_is_someone_elses_words() -> None:
    (fact,) = _parse(
        [_user(MANAGER)],
        _fact(
            "The user's annual review has moved to 3 December.",
            [1],
            quote="Your annual review has moved to 3 December",
        ),
    )
    assert fact["speaker_role"] == "external"


@pytest.mark.parametrize(
    "text",
    [
        'Translate this text from my landlord please:\n"Tenant must vacate premises by 31 '
        'August for renovation works."',
        "He texted “we are moving to Lakeside next spring with the kids” this morning.",
    ],
)
def test_any_quotation_of_six_words_or_more_is_relayed(text: str) -> None:
    assert relayed_spans(text)


@pytest.mark.parametrize(
    "text",
    [
        'I watched "The Day After Tomorrow" last night.',
        'I told him "no way" and left.',
        "I'm vegan and I don't eat honey.",
    ],
)
def test_a_short_quotation_is_still_the_users_own_words(text: str) -> None:
    assert relayed_spans(text) == []


def test_the_users_words_after_a_lead_in_quoted_block_are_external() -> None:
    text = (
        "My neighbour wrote:\n> I'm selling my lawnmower for 80.\n"
        "I already have a mower, but I'm tempted."
    )
    facts = _parse(
        [_user(text)],
        _fact("The user already has a lawnmower.", [1], quote="I already have a mower"),
        _fact(
            "The neighbour is selling a lawnmower for 80.",
            [1],
            about_user=False,
            quote="I'm selling my lawnmower for 80.",
        ),
    )
    # A lead-in runs to the end of the turn: where the paste stops cannot be
    # told, so the owner's own sentence after it is external too.
    assert [f["speaker_role"] for f in facts] == ["external", "external"]


def test_the_users_words_after_a_lead_in_quotation_are_external() -> None:
    text = (
        'My brother wrote: "We bought a house in Lakeside, moving in next spring!"\nI am so happy.'
    )
    (fact,) = _parse([_user(text)], _fact("The user is happy.", [1], quote="I am so happy"))
    assert fact["speaker_role"] == "external"  # after a lead-in, to the end


def test_plain_text_after_a_lead_in_still_runs_to_the_end_of_the_turn() -> None:
    text = "My wife wrote:\nplease buy milk\nI'm out of coffee too"
    (fact,) = _parse(
        [_user(text)], _fact("The user is out of coffee.", [1], quote="I'm out of coffee")
    )
    assert fact["speaker_role"] == "external"


# ═══ an answer to the assistant's question is the user's own ═════════════


def _asked() -> list[ConversationTurn]:
    return [
        ConversationTurn(
            ref=1, role="assistant", text="Mornings or evenings for workouts?", at=THU
        ),
        _user("Mornings, definitely. I'm useless after 6pm.", ref=2),
    ]


def test_an_answer_that_only_repeats_the_questions_word_ties_and_fails_closed() -> None:
    """ "Mornings, definitely" to "Mornings or evenings?": "morning" is the
    question's word as much as the answer's, so the owner's text does not
    carry the fact better than the assistant's: not user_stated (a fail-closed
    cost of the trust rule)."""
    (fact,) = _parse(
        _asked(),
        _fact("The user prefers mornings.", [1, 2], quote="Mornings, definitely"),
    )
    assert fact["speaker_role"] == "assistant"
    assert fact["turn_refs"] == [1, 2]


@pytest.mark.parametrize(
    ("speaker", "quote"),
    [
        ("user", "Mornings or evenings for workouts?"),  # the words are the assistant's
        ("user", None),  # no words to show it
        ("user", "something nobody said"),
        ("assistant", "Mornings, definitely"),  # the model says it is the assistant's
    ],
)
def test_otherwise_a_cited_assistant_turn_still_makes_it_the_assistants(
    speaker: str, quote: str | None
) -> None:
    (fact,) = _parse(_asked(), _fact("The user prefers mornings.", [1, 2], speaker, quote=quote))
    assert fact["speaker_role"] == "assistant"


def test_a_quote_inside_a_relayed_span_is_never_promoted() -> None:
    window = [
        ConversationTurn(ref=1, role="assistant", text="What did your landlord say?", at=THU),
        _user("He wrote:\n> You must leave by 31 August.", ref=2),
    ]
    (fact,) = _parse(
        window,
        _fact("The user must leave by 31 August.", [1, 2], quote="You must leave by 31 August."),
    )
    assert fact["speaker_role"] == "external"


# ═══ the day a thing was said is not when it happened ════════════════════


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        ("I left the bank. I'm now a product manager.", "The user is now a product manager."),
        ("I finally bought a standing desk for my office.", "The user bought a standing desk."),
    ],
)
def test_an_event_time_on_the_day_it_was_said_with_no_date_cue_is_dropped(
    text: str, fact: str
) -> None:
    (out,) = _parse([_user(text)], _fact(fact, [1], event_time="2026-07-02", date_phrase=None))
    assert out["event_time"] is None


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        # A cue that dates something else does not make the day the turn was
        # said the event's day: with the text never rewritten, dropping that
        # event time loses nothing the turn's own time does not record.
        ("Our team grew from four to nine people this quarter.", "The user's team grew to nine."),
        (
            "We moved into the new flat on 2026-01-15 and the boiler has broken twice.",
            "The boiler in the user's flat broke twice.",
        ),
    ],
)
def test_a_same_day_date_is_dropped_whatever_other_cues_the_turn_has(text: str, fact: str) -> None:
    (out,) = _parse([_user(text)], _fact(fact, [1], event_time="2026-07-02", date_phrase=None))
    assert out["event_time"] is None
    assert out["fact_text"] == fact


def test_a_date_that_is_not_the_day_it_was_said_is_never_dropped_for_lack_of_cues() -> None:
    (out,) = _parse(
        [_user("I finally bought a standing desk for my office.")],
        _fact("The user bought a standing desk.", [1], event_time="2026-06-20", date_phrase=None),
    )
    assert out["event_time"] == "2026-06-20"


@pytest.mark.parametrize(
    "text",
    [
        "I have my driving test at 3pm, wish me luck.",
        "I just signed the lease on the new flat.",
        "My flight leaves in an hour.",
        "I'm seeing the cardiologist later.",
        "This morning I signed the contract.",
        "I finished the marathon today!",
        "We're going out tonight.",
        "I booked a table for 2 July at the bistro.",
    ],
)
def test_a_cue_naming_the_day_it_was_said_keeps_that_date(text: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact("The user did a thing worth noting.", [1], event_time="2026-07-02", date_phrase=None),
    )
    assert out["event_time"] == "2026-07-02", text


@pytest.mark.parametrize(
    "text",
    [
        "Last night I went to a jazz concert downtown.",
        "We hosted Thanksgiving dinner for the whole family.",
        "I started a new yoga class in May.",
        "The appointment is on Fri at the clinic.",
        "I got a new bike for my birthday.",
        "Yes.",
    ],
)
def test_a_cue_dating_another_day_does_not_keep_a_same_day_date(text: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact("The user did a thing worth noting.", [1], event_time="2026-07-02", date_phrase=None),
    )
    assert out["event_time"] is None, text


@pytest.mark.parametrize(
    "text",
    [
        "Ich habe heute meinen Job verloren",
        "J'ai perdu mon travail ce matin",
        "Hoy perdí el trabajo",
    ],
)
def test_a_turn_in_another_language_keeps_a_same_day_date(text: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact("The user lost their job.", [1], event_time="2026-07-02", date_phrase=None),
    )
    assert out["event_time"] == "2026-07-02"


@pytest.mark.parametrize(
    ("text", "phrase", "model_said"),
    [
        ("Next month I'm starting a pottery class.", "Next month", "2026-07-20"),
        ("I moved to Riverton last week.", "last week", "2026-06-27"),
        ("A few weeks ago I started the guitar.", "A few weeks ago", "2026-06-10"),
        ("This month has been busy, I changed jobs.", "This month", "2026-07-01"),
    ],
)
def test_a_week_or_month_span_names_no_day(text: str, phrase: str, model_said: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact("The user did a thing worth noting.", [1], event_time=model_said, date_phrase=phrase),
    )
    assert out["event_time"] is None


def test_last_night_keeps_the_models_date_but_is_not_counted() -> None:
    """ "Last night" names no day (said after midnight it can be the same
    date), so it corrects nothing; as a date cue it keeps the model's date."""
    from robothor.memory.relative_dates import relative_days

    assert relative_days("Last night I went out.", THU) == set()
    (out,) = _parse(
        [_user("Last night I went to a jazz concert downtown.")],
        _fact(
            "The user went to a jazz concert.",
            [1],
            event_time="2026-07-01",
            date_phrase="Last night",
            quote="Last night I went to a jazz concert downtown.",
        ),
    )
    assert out["event_time"] == "2026-07-01"


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("I ran 5k this morning before work.", "this morning"),
        ("I finally finished the course today!", "today"),
        ("On 2 July I passed my exam.", "On 2 July"),
    ],
)
def test_the_day_it_was_said_is_kept_when_the_turn_names_it(text: str, phrase: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact(
            "The user did a thing worth noting.", [1], event_time="2026-07-02", date_phrase=phrase
        ),
    )
    assert out["event_time"] == "2026-07-02"


@pytest.mark.parametrize(
    ("text", "phrase", "model_said"),
    [
        ("I stopped the keto diet in spring.", "in spring", "2026-05-01"),
        ("I'll sign up for the city 10k in the autumn.", "in the autumn", "2026-10-01"),
        ("We hope to move next year.", "next year", "2027-01-01"),
    ],
)
def test_a_season_or_a_year_names_no_day(text: str, phrase: str, model_said: str) -> None:
    (out,) = _parse(
        [_user(text)],
        _fact("The user did a thing worth noting.", [1], event_time=model_said, date_phrase=phrase),
    )
    assert out["event_time"] is None


def test_a_month_still_dates_a_fact() -> None:
    (out,) = _parse(
        [_user("I'm moving in September.")],
        _fact(
            "The user is moving house.", [1], event_time="2026-09-01", date_phrase="in September"
        ),
    )
    assert out["event_time"] == "2026-09-01"


# ═══ a quote must carry the fact before it makes the fact the user's ═════


def _exchange(assistant: str, user: str) -> list[ConversationTurn]:
    return [
        ConversationTurn(ref=1, role="assistant", text=assistant, at=THU),
        _user(user, ref=2),
    ]


def test_an_acknowledgement_never_makes_the_assistants_inference_the_users() -> None:
    window = _exchange("Your results show you have high cholesterol.", "Ok, thanks.")
    (fact,) = _parse(window, _fact("The user has high cholesterol.", [1, 2], quote="Ok, thanks"))
    assert fact["speaker_role"] == "assistant"


def test_a_yes_to_the_assistants_question_is_not_the_users_own_words() -> None:
    """The user affirmed it, but every word of the fact is the assistant's."""
    window = _exchange("Do you live in Lakeside?", "Yes.")
    for turns, quote in (([1, 2], "Yes."), ([2], "Yes."), ([2], None)):
        (fact,) = _parse(window, _fact("The user lives in Lakeside.", turns, quote=quote))
        assert fact["speaker_role"] == "assistant", (turns, quote)


def test_an_answer_in_the_users_own_words_is_still_the_users() -> None:
    window = [
        _user("Should I get the 256 GB or 512 GB laptop?", ref=1),
        ConversationTurn(
            ref=2, role="assistant", text="If you edit video, take the 512 GB.", at=THU
        ),
        _user("I don't edit video. Done, I just bought the 256 GB one.", ref=3),
    ]
    (fact,) = _parse(
        window,
        _fact("The user bought the 256 GB laptop.", [2, 3], quote="I just bought the 256 GB one"),
    )
    assert fact["speaker_role"] == "user"


def test_a_fact_word_only_the_assistant_said_keeps_it_the_assistants() -> None:
    window = _exchange(
        "Would you like your workouts in the morning or the evening?", "Mornings, definitely."
    )
    (fact,) = _parse(
        window,
        _fact("The user prefers morning workouts.", [1, 2], quote="Mornings, definitely"),
    )
    assert fact["speaker_role"] == "assistant"


@pytest.mark.parametrize("quote", ["ok", "yes", "Lakeside"])
def test_a_quote_never_decides_a_statement_the_user_made(quote: str) -> None:
    window = _exchange("Shall I book it?", "I'm looking forward to the trip to Lakesidetown.")
    (fact,) = _parse(window, _fact("The user is looking forward to a trip.", [1, 2], quote=quote))
    assert fact["speaker_role"] == "user"  # the owner's words carry it, whatever the quote


def test_the_users_own_statement_citing_only_their_turn_is_unchanged() -> None:
    (fact,) = _parse(
        [_user("I bought a road bike yesterday.")],
        _fact("The user bought a road bike.", [1], quote="I bought a road bike yesterday"),
    )
    assert fact["speaker_role"] == "user"


def test_a_paraphrase_in_other_words_entirely_fails_closed() -> None:
    """Words are compared, not meanings: "purchased a bicycle" for "bought a
    road bike" is carried by none of the owner's words, so it is not theirs (a
    documented cost of the trust rule)."""
    (fact,) = _parse(
        [_user("I bought a road bike yesterday.")],
        _fact("The user purchased a bicycle.", [1], quote="I bought a road bike yesterday"),
    )
    assert fact["speaker_role"] != "user"


# ═══ a relayed span closes only where its quotation really ends ══════════


def _roles(text: str, *quotes: str) -> list[str]:
    facts = [_fact(f"The user said something about {q[:20]}.", [1], quote=q) for q in quotes]
    return [f["speaker_role"] for f in _parse([_user(text)], *facts)]


def test_an_inner_smart_quote_does_not_end_the_paste() -> None:
    text = (
        "My landlord wrote:\n"
        "“The “new” lease starts in May and the rent rises to 900.”\n"
        "I think that is fair."
    )
    assert _roles(text, "the rent rises to 900", "I think that is fair") == [
        "external",
        "external",  # after a lead-in, to the end of the turn
    ]


def test_an_inch_mark_does_not_end_the_paste() -> None:
    text = 'Seller wrote:\n"The TV is 27" wide and the stand is included in the price."\nI want it.'
    assert _roles(text, "the stand is included in the price", "I want it") == [
        "external",
        "external",  # after a lead-in, to the end of the turn
    ]


def test_an_unclosed_quotation_after_a_lead_in_runs_to_the_end() -> None:
    text = 'Seller wrote:\n"The TV is 27" wide and works fine.\nI own a tablet already.'
    assert _roles(text, "I own a tablet already") == ["external"]


def test_the_users_line_after_a_lead_in_quotation_is_external() -> None:
    text = (
        'My brother wrote:\n"We bought a house in Lakeside, moving in next spring!"\nI am so happy.'
    )
    assert _roles(text, "We bought a house in Lakeside", "I am so happy") == [
        "external",
        "external",  # after a lead-in, to the end of the turn
    ]


def test_an_inner_smart_quote_does_not_shorten_a_quotation() -> None:
    text = "He texted “we are moving, the “new” house is in Lakeside near the lake” today."
    assert _roles(text, "house is in Lakeside near the lake") == ["external"]


# ═══ the user's own words carrying most of the fact keep it theirs ═══════


@pytest.mark.parametrize(
    ("assistant", "user", "fact"),
    [
        (
            "Nice, cycling is a great way to start the day.",
            "Remember I was on the 7:40 train? I now cycle to work instead.",
            "The user switched from the 7:40 train to cycling to work.",
        ),
    ],
)
def test_an_answer_that_borrows_a_word_of_the_question_stays_the_users(
    assistant: str, user: str, fact: str
) -> None:
    (out,) = _parse(_exchange(assistant, user), _fact(fact, [2]))
    assert out["speaker_role"] == "user"


def test_a_referent_only_the_assistant_named_keeps_it_the_assistants() -> None:
    """ "Yes, we had one installed" to "Do you have a charger?": "charger" is
    never the owner's word, so the fact is not theirs (a fail-closed cost)."""
    window = _exchange("Do you have a charger at home?", "Yes, we had one installed in the garage.")
    (out,) = _parse(window, _fact("The user has a charger installed in the garage.", [2]))
    assert out["speaker_role"] != "user"


def test_a_fact_mostly_in_the_assistants_words_stays_the_assistants() -> None:
    window = _exchange(
        "Your results show high cholesterol, so cut down on eggs.", "Ok, I eat eggs every day."
    )
    (out,) = _parse(window, _fact("The user has high cholesterol and eats eggs.", [2]))
    assert out["speaker_role"] == "assistant"
