"""A conversation row restating a superseded value leaves a context that holds its successor.

A user's own words are dated and precise ("Since 2019, Alice has lived in
Orsby"), so when the value changed later the old statement reads as current
beside the fact that replaced it, and the answer takes the old value. Recall
marks a conversation row whose text restates a fact that was superseded
(``restates_superseded``: the ids of the current facts that replaced it), and
the packer drops such a row from a context that holds one of those facts; the
fact stays, and the room goes to the next row. Without the successor in the
context, the row stays: it is then the only evidence there is.
"""

from __future__ import annotations

from typing import Any

from robothor.memory.recall import pack_rows

OLD = "Since March 2019, Alice Varley has lived in Orsby."
NEW = "In June 2024, Alice Varley moved from Orsby to Velby."


def _fact(id_: int, text: str) -> dict[str, Any]:
    return {"kind": "fact", "id": id_, "fact_text": text}


def _window(id_: int, text: str, **kw: Any) -> dict[str, Any]:
    return {"kind": "segment", "id": id_, "fact_text": text, **kw}


def _mark_restatements(rows: list[dict[str, Any]], predecessors: list[tuple[str, int]]) -> None:
    from robothor.memory.facts import mark_restatements

    mark_restatements(rows, predecessors)


def _said(text: str, reply: str = "Noted.") -> str:
    return f"User: Quick update: {text}\nAssistant: {reply}"


# ── which rows restate a superseded value ──────────────────────────────────


def test_a_window_restating_a_superseded_fact_is_marked_with_its_successor() -> None:
    rows = [_fact(20, NEW), _window(7, _said(OLD))]

    _mark_restatements(rows, [(OLD, 20)])

    assert rows[1]["restates_superseded"] == [20]
    assert "restates_superseded" not in rows[0]


def test_a_window_saying_the_new_value_is_not_marked() -> None:
    rows = [_window(7, _said(NEW))]

    _mark_restatements(rows, [(OLD, 20)])

    assert "restates_superseded" not in rows[0]


def test_a_window_that_says_much_else_besides_is_not_marked() -> None:
    other = (
        "We also went through the shop fit-out: the counters come from Brelford Joinery, "
        "the shelving bays are delivered on Tuesday, the lighting rig needs a second quote, "
        "and the window graphics are printed by the agency the store manager picked."
    )
    rows = [_window(7, _said(f"{OLD} {other}"))]

    _mark_restatements(rows, [(OLD, 20)])

    assert "restates_superseded" not in rows[0]


def test_a_fact_row_is_never_marked() -> None:
    rows = [_fact(3, OLD)]

    _mark_restatements(rows, [(OLD, 20)])

    assert "restates_superseded" not in rows[0]


# ── packing ────────────────────────────────────────────────────────────────


def test_the_restatement_leaves_a_context_that_holds_its_successor() -> None:
    rows = [_window(7, _said(OLD), restates_superseded=[20]), _fact(20, NEW)]

    packed = pack_rows(rows, 4000)

    assert [(r["kind"], r["id"]) for r in packed] == [("fact", 20)]


def test_the_restatement_stays_when_its_successor_is_not_in_the_context() -> None:
    rows = [_window(7, _said(OLD), restates_superseded=[20]), _fact(21, "Bob likes tea.")]

    packed = pack_rows(rows, 4000)

    assert ("segment", 7) in [(r["kind"], r["id"]) for r in packed]


def test_the_room_it_leaves_goes_to_the_next_row() -> None:
    filler = "Alice Varley's manager is Bob Penmere, who joined the team in 2021."
    rows = [
        _fact(20, NEW),
        _window(7, _said(OLD), restates_superseded=[20]),
        _fact(22, filler),
    ]
    cap = len(NEW) + len(_said(OLD)) + 30

    packed = pack_rows(rows, cap)

    assert [r["id"] for r in packed] == [20, 22]


# ── the eval measures the same context ─────────────────────────────────────


def test_the_eval_context_drops_the_restatement_as_the_tool_does() -> None:
    from types import SimpleNamespace

    from robothor.memory import eval_systems as es

    handle = SimpleNamespace(turn_id={1: "trn-0001"}.get, fact_id={20: "fct-0020"}.get)
    window = _window(
        7,
        _said(OLD),
        restates_superseded=[20],
        source_ref="agent:main:primary",
        conversation_seq=0,
        exchange_ref=1,
        exchange_part=0,
        start_ref=1,
        end_ref=1,
    )

    items = es.recall_context([window, _fact(20, NEW)], handle, 1000)

    assert [i.id for i in items] == ["fct-0020"]


# ── a question about a past time wants the old value ───────────────────────


def _asks_about_a_past_time(query: str) -> bool:
    from robothor.memory.facts import asks_about_a_past_time

    return asks_about_a_past_time(query)


def test_a_question_naming_a_past_time_asks_about_it() -> None:
    for query in (
        "Where did Alice Varley live on 4 March 2021?",
        "Which organisation did Bob work for in 2019?",
        "Where was Alice based in June?",
        "Where did Alice use to live?",
        "Who was her manager before the reorganisation?",
        "Where did Alice live previously?",
        "What was the dock door two years ago?",
        "Which supplier did we use last year?",
    ):
        assert _asks_about_a_past_time(query), query


def test_a_question_about_now_does_not() -> None:
    for query in (
        "Where does Alice Varley live now?",
        "Which city is Bob Penmere based in?",
        "Where is Alice employed?",
        "Which dock door do deliveries go to?",
        "What is the order reference for the spring catalogue?",
    ):
        assert not _asks_about_a_past_time(query), query
