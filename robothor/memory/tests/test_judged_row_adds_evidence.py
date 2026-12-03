"""A conversation row judged in beside the head must add evidence the head lacks.

The judging rule exists to bring in conversation that holds what the head's
facts do not. A one-line exchange often only restates a head fact ("Heads up:
Wendy's work email is …" / "Noted."); judged in, it took the head's last
place and the near-duplicate rule then dropped the fact it restates. Such a
row is skipped and the next one is judged, or none.

What counts as adding evidence: the row's words, less its framing (words in
at least a quarter of the pool's conversation rows, so role labels and
acknowledgements, found from the pool itself), are not all inside one head
row. Containment in that direction only: a row that holds a head fact AND
says more (an old value and the new one) is still judged. The same for whole
segments and for windows. Pure: no database.
"""

from __future__ import annotations

from typing import Any

from robothor.memory.facts import _segment_to_judge

HEAD = 3


def _fact(i: int, text: str) -> dict[str, Any]:
    return {"id": i, "kind": "fact", "fact_text": text, "content": text}


def _conv(i: int, text: str) -> dict[str, Any]:
    return {"id": 1000 + i, "kind": "segment", "fact_text": text, "content": text}


def _head() -> list[dict[str, Any]]:
    return [
        _fact(1, "Wendy Larkmore's work email is wendy.larkmore@example.com."),
        _fact(2, "Deliveries for Example Tiling go to dock door 41."),
        _fact(3, "Wendy Larkmore prefers short weekly one-to-ones."),
    ]


#: Other conversation rows of the pool: they share the framing words.
OTHERS = [
    _conv(50, "User: Heads up: Bob prefers tea. | Assistant: Noted."),
    _conv(51, "User: FYI: Alice sits at desk 9. | Assistant: Noted."),
    _conv(52, "User: Heads up: the bins go out on Tuesday. | Assistant: Noted."),
]


def test_a_row_that_only_restates_a_head_fact_is_not_judged() -> None:
    restates = _conv(
        1,
        "User: Heads up: Wendy Larkmore's work email is wendy.larkmore@example.com. | "
        "Assistant: Noted.",
    )
    adds = _conv(2, "User: Wendy Larkmore's gate code is 2291. | Assistant: Noted.")

    picked = _segment_to_judge([*_head(), restates, adds, *OTHERS], HEAD)

    assert picked is adds


def test_none_is_judged_when_no_row_adds_evidence() -> None:
    restating = [
        _conv(
            1,
            "User: Heads up: Wendy Larkmore prefers short weekly one-to-ones. | Assistant: Noted.",
        ),
        _conv(
            2,
            "User: Heads up: Wendy Larkmore's work email is wendy.larkmore@example.com. | "
            "Assistant: Noted.",
        ),
    ]

    assert _segment_to_judge([*_head(), *restating], HEAD) is None


def test_a_row_that_holds_a_head_fact_and_a_new_value_is_still_judged() -> None:
    update = _conv(
        1,
        "User: Change of plan: deliveries for Example Tiling go to dock door 41 no more, "
        "they go to dock door 67 from this week. | Assistant: Noted.",
    )

    assert _segment_to_judge([*_head(), update, *OTHERS], HEAD) is update


def test_a_whole_segment_follows_the_same_rule() -> None:
    segment = _conv(
        1,
        "User: Heads up: Wendy Larkmore's work email is wendy.larkmore@example.com.\n"
        "Assistant: Noted.\nUser: Heads up: Wendy Larkmore prefers short weekly "
        "one-to-ones.\nAssistant: Noted.",
    )
    other = _conv(2, "User: Wendy Larkmore's locker is 17.\nAssistant: Noted.")

    assert _segment_to_judge([*_head(), segment, other, *OTHERS], HEAD) is other


def test_the_rule_is_unchanged_when_the_head_already_holds_a_conversation_row() -> None:
    head = [*_head()[:2], _conv(9, "User: Bob's locker is 4. | Assistant: Noted.")]

    assert (
        _segment_to_judge([*head, _conv(2, "User: anything | Assistant: x"), *OTHERS], HEAD) is None
    )
