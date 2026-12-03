"""When a fact and a conversation row are near-duplicates, the fact survives.

The near-duplicate rule keeps one row of a pair. It used to keep whichever
ranked first, so a one-line window that restates a fact and scores a little
higher removed the fact: the curated, trust-labelled form. Now the fact
survives, in the better of the two places, unless the conversation row is
the newer one and names a value the fact does not, a number or a name (the
update shape: the old value restated beside a new one); a lead-in and an
acknowledgement are not saying more. Then the conversation row survives and
the fact, the older value, goes: keeping both would bring back the pair the
rule removes. With a date missing on either side, the fact survives. The
test of being near-duplicates is unchanged. Pure: no database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from robothor.memory.facts import _dedupe

OLD = datetime(2024, 3, 1, tzinfo=UTC)
NEW = datetime(2025, 6, 1, tzinfo=UTC)


def _fact(i: int, text: str, at: datetime | None = OLD) -> dict[str, Any]:
    return {"id": i, "kind": "fact", "fact_text": text, "created_at": at}


def _conv(i: int, text: str, at: datetime | None = OLD) -> dict[str, Any]:
    return {
        "id": 1000 + i,
        "kind": "segment",
        "fact_text": text,
        "started_at": at,
        "ended_at": at,
    }


EMAIL = "Wendy Larkmore's work email is wendy.larkmore@example.com."


def test_a_restating_window_ranked_first_gives_way_to_the_fact() -> None:
    window = _conv(1, f"User: Heads up: {EMAIL}\nAssistant: Noted.", at=OLD)
    fact = _fact(1, EMAIL, at=NEW)
    other = _fact(2, "Wendy Larkmore prefers short weekly one-to-ones.")

    out = _dedupe([window, other, fact])

    assert [r["id"] for r in out] == [fact["id"], other["id"]]  # the fact, in the window's place


def test_a_fact_ranked_first_still_survives_a_later_restating_window() -> None:
    fact = _fact(1, EMAIL, at=NEW)
    window = _conv(1, f"User: Heads up: {EMAIL}\nAssistant: Noted.", at=OLD)

    assert [r["id"] for r in _dedupe([fact, window])] == [fact["id"]]


def test_a_newer_window_that_adds_a_value_survives_the_older_fact() -> None:
    fact = _fact(1, "Deliveries for Example Tiling go to dock door 41.", at=OLD)
    update = _conv(
        1,
        "User: Change of plan: deliveries for Example Tiling go to dock door 41 no more, "
        "they go to dock door 67 from this week.\nAssistant: Noted.",
        at=NEW,
    )

    for order in ([fact, update], [update, fact]):
        assert [r["id"] for r in _dedupe(order)] == [update["id"]]


def test_an_older_window_that_adds_words_gives_way_to_a_newer_fact() -> None:
    fact = _fact(1, "Deliveries for Example Tiling go to dock door 41.", at=NEW)
    window = _conv(
        1,
        "User: For now, deliveries for Example Tiling go to dock door 41, until the "
        "yard is resurfaced.\nAssistant: Noted.",
        at=OLD,
    )

    assert [r["id"] for r in _dedupe([window, fact])] == [fact["id"]]


def test_without_a_date_on_either_side_the_fact_survives() -> None:
    update = (
        "User: Change of plan: deliveries for Example Tiling go to dock door 41 no more, "
        "they go to dock door 67 from this week.\nAssistant: Noted."
    )
    door = "Deliveries for Example Tiling go to dock door 41."
    for fact, conv in (
        (_fact(1, door, at=None), _conv(1, update, at=NEW)),
        (_fact(1, door, at=OLD), _conv(1, update, at=None)),
    ):
        assert [r["id"] for r in _dedupe([conv, fact])] == [fact["id"]]


def test_two_facts_and_two_conversation_rows_keep_the_first_ranked() -> None:
    a, b = _fact(1, EMAIL), _fact(2, EMAIL + " ")
    c = _conv(1, f"User: {EMAIL}\nAssistant: Noted.")
    d = _conv(2, f"User: {EMAIL}\nAssistant: Noted, thanks.")

    assert [r["id"] for r in _dedupe([a, b])] == [a["id"]]
    assert [r["id"] for r in _dedupe([c, d])] == [c["id"]]


LIVED = "Since March 2019, Alice Varley has lived in Orsby."


def test_a_newer_window_that_only_frames_the_fact_gives_way_to_it() -> None:
    """Saying more means a value the fact lacks, not a lead-in and an acknowledgement:
    a restatement told again later must not replace the fact with a dated copy."""
    fact = _fact(1, LIVED, at=OLD)
    for framed in (
        f"User: For the record: {LIVED}\nAssistant: Thanks, got it.",
        f"User: Confirmed, please remember this: {LIVED}\nAssistant: Saved as confirmed.",
        f"User: FYI: {LIVED}\nAssistant: Understood, I have noted it.",
    ):
        window = _conv(1, framed, at=NEW)
        for order in ([fact, window], [window, fact]):
            assert [r["id"] for r in _dedupe(order)] == [fact["id"]], framed


def test_a_newer_window_that_adds_a_name_survives_the_older_fact() -> None:
    fact = _fact(1, "Alice Varley's manager is Bob Penmere.", at=OLD)
    update = _conv(
        1,
        "User: Heads up: Alice Varley's manager is Bob Penmere no longer, "
        "she reports to Carol Yarrow now.\nAssistant: Noted.",
        at=NEW,
    )

    for order in ([fact, update], [update, fact]):
        assert [r["id"] for r in _dedupe(order)] == [update["id"]]
