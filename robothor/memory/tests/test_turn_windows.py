"""Turn windows: a conversation cut into exchanges, a long exchange into small windows.

A segment embeds up to ~4,000 characters as one vector, so a detail deep in a
long answer is diluted in it. A window is the unit conversation recall returns
instead: one exchange (a user turn and the assistant's reply), and a long
exchange split into small overlapping windows, each one short enough for the
reranker to read whole and for the context to hold whole. The rule is pure:
no database, no model.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from robothor.memory.segments import Turn
from robothor.memory.turn_windows import (
    WINDOW_MAX_CHARS,
    WINDOW_OVERLAP_CHARS,
    turn_windows,
)

BASE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def _turns(pairs, start_ref: int = 1) -> list[Turn]:
    return [
        Turn(ref=start_ref + i, role=role, text=text, at=BASE + timedelta(minutes=i))
        for i, (role, text) in enumerate(pairs)
    ]


def _long_answer(n_chars: int, item: str, at_fraction: float) -> str:
    """Sentences of plain prose, ``item`` placed at ``at_fraction`` of the text."""
    sentences: list[str] = []
    k = 0
    while sum(len(s) + 1 for s in sentences) < n_chars:
        sentences.append(f"Step {k} of the fit-out covers shelving bay {k} and its lighting.")
        k += 1
    where = int(len(sentences) * at_fraction)
    sentences.insert(where, f"The supplier for the counters is {item}.")
    return " ".join(sentences)


def test_a_short_exchange_is_one_window_holding_both_turns() -> None:
    turns = _turns(
        [
            ("user", "What is the bike locker code?"),
            ("assistant", "The bike locker code is 4417."),
        ]
    )

    [w] = turn_windows(turns)

    assert w.text == "User: What is the bike locker code?\nAssistant: The bike locker code is 4417."
    assert (w.exchange_ref, w.start_ref, w.end_ref) == (1, 1, 2)
    assert w.speakers == ("user", "assistant")
    assert (w.started_at, w.ended_at) == (turns[0].at, turns[1].at)
    assert w.exchange_part == 0
    assert w.prefix_chars == 0


def test_each_user_turn_starts_an_exchange() -> None:
    turns = _turns(
        [
            ("assistant", "Good morning. Anything for the shop today?"),
            ("user", "Which dock door do deliveries use?"),
            ("assistant", "Dock door 3."),
            ("user", "And the gate code?"),
            ("user", "Sorry, the side gate."),
            ("assistant", "The side gate code is 2291."),
        ]
    )

    windows = turn_windows(turns)

    assert [(w.exchange_ref, w.start_ref, w.end_ref) for w in windows] == [
        (1, 1, 1),
        (2, 2, 3),
        (4, 4, 4),
        (5, 5, 6),
    ]
    assert windows[0].speakers == ("assistant",)
    assert windows[2].speakers == ("user",)


def test_turns_without_text_or_outside_the_conversation_are_left_out() -> None:
    turns = _turns(
        [
            ("system", "You are a helpful assistant."),
            ("user", "Which dock door?"),
            ("tool", "{}"),
            ("assistant", "   "),
            ("assistant", "Dock door 3."),
        ]
    )

    [w] = turn_windows(turns)

    assert w.text == "User: Which dock door?\nAssistant: Dock door 3."
    assert (w.start_ref, w.end_ref) == (2, 5)


def test_a_long_exchange_is_split_into_small_overlapping_windows() -> None:
    question = "Who supplies the counters for the shop fit-out?"
    answer = _long_answer(3000, "Brelford Joinery", 0.8)
    turns = _turns([("user", question), ("assistant", answer)])
    exchange = f"User: {question}\nAssistant: {answer}"

    windows = turn_windows(turns)

    assert len(windows) >= 3
    assert all(len(w.text) <= WINDOW_MAX_CHARS for w in windows)
    assert [w.exchange_part for w in windows] == list(range(len(windows)))
    assert {w.exchange_ref for w in windows} == {1}
    # Bodies are exact slices of the exchange, in order, each overlapping the last.
    for w in windows:
        assert w.text[w.prefix_chars :] == exchange[w.start_char : w.end_char]
    assert windows[0].start_char == 0 and windows[-1].end_char == len(exchange)
    for a, b in zip(windows, windows[1:], strict=False):
        assert a.start_char < b.start_char < a.end_char
        assert a.end_char - b.start_char <= WINDOW_OVERLAP_CHARS


def test_a_continuation_window_carries_the_exchanges_opening() -> None:
    question = "Who supplies the counters for the shop fit-out?"
    answer = _long_answer(3000, "Brelford Joinery", 0.8)

    windows = turn_windows(_turns([("user", question), ("assistant", answer)]))

    assert windows[0].prefix_chars == 0
    for w in windows[1:]:
        assert w.prefix_chars > 0
        assert w.text.startswith(f"User: {question}")
        assert w.speakers == ("assistant",)
        assert w.start_ref == w.end_ref == 2


def test_the_item_deep_in_a_long_answer_is_whole_in_one_small_window() -> None:
    answer = _long_answer(3000, "Brelford Joinery", 0.85)
    windows = turn_windows(
        _turns([("user", "Who supplies the counters for the shop fit-out?"), ("assistant", answer)])
    )

    holding = [w for w in windows if "The supplier for the counters is Brelford Joinery." in w.text]

    assert holding
    assert all(len(w.text) <= WINDOW_MAX_CHARS for w in holding)


def test_a_window_never_cuts_a_word() -> None:
    answer = _long_answer(3000, "Brelford Joinery", 0.5)
    windows = turn_windows(_turns([("user", "Tell me the whole plan."), ("assistant", answer)]))
    exchange = f"User: Tell me the whole plan.\nAssistant: {answer}"

    for w in windows:
        if w.start_char > 0:
            assert exchange[w.start_char - 1].isspace()
        if w.end_char < len(exchange):
            assert exchange[w.end_char - 1].isspace() or exchange[w.end_char].isspace()
