"""The eval's recall context is built from conversation windows the way the tool builds it.

``search_facts`` returns conversation windows; the tool packs them into its
cap and joins two neighbours the context holds. The eval must measure that
same context: two windows of one long answer are two items (not one id
twice, the second dropped), and two neighbours it holds read as one item.
No database: a world handle that maps message ids to transcript turn ids.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from robothor.memory import eval_systems as es

TURNS = {1: "trn-0001", 2: "trn-0002", 3: "trn-0003", 4: "trn-0004"}


def _handle() -> Any:
    return SimpleNamespace(turn_id=TURNS.get, fact_id=lambda _i: None)


def _window(wid: int, seq: int, part: int, start_ref: int, text: str, **kw: Any) -> dict[str, Any]:
    row = {
        "id": wid,
        "kind": "segment",
        "fact_text": text,
        "source_kind": "conversation",
        "source_ref": "agent:main:primary",
        "conversation_seq": seq,
        "exchange_ref": 1,
        "exchange_part": part,
        "start_ref": start_ref,
        "end_ref": start_ref,
        "start_char": 0,
        "end_char": len(text),
        "prefix_chars": 0,
    }
    row.update(kw)
    return row


def test_two_windows_of_one_long_answer_are_two_items() -> None:
    rows = [
        _window(11, 1, 1, 2, "Q […]\nfirst part of the long answer"),
        _window(13, 3, 3, 2, "Q […]\nlast part of the long answer"),
    ]

    items = es.recall_context(rows, _handle(), 1000)

    assert [i.text for i in items] == [r["fact_text"] for r in rows]
    assert len({i.id for i in items}) == 2
    assert all(i.kind == "turn" for i in items)
    assert all(i.meta["start_turn_id"] == "trn-0002" for i in items)


def test_two_neighbours_the_context_holds_are_one_item() -> None:
    exchange = "User: Which dock door?\nAssistant: Dock door 3, then the side gate code 2291."
    first = _window(10, 0, 0, 1, exchange[:40], end_char=40)
    second = _window(
        11,
        1,
        1,
        2,
        "User: Which dock door? […]\n" + exchange[30:],
        start_char=30,
        end_char=len(exchange),
        prefix_chars=len("User: Which dock door? […]\n"),
    )

    [item] = es.recall_context([second, first], _handle(), 1000)

    assert item.text == exchange
    assert item.id == "trn-0002#1"
    assert item.meta == {"start_turn_id": "trn-0001", "end_turn_id": "trn-0002"}


def test_a_window_cut_to_fit_is_not_joined() -> None:
    first = _window(10, 0, 0, 1, "a" * 380)
    second = _window(11, 1, 1, 2, "b" * 4000)

    items = es.recall_context([first, second], _handle(), 200)

    assert len(items) == 2
    assert items[1].text.endswith(" [truncated]")
    assert items[1].meta == {"start_turn_id": "trn-0002", "end_turn_id": "trn-0002"}
