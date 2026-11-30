"""Neighbouring windows of one conversation, both selected, come back as one row.

Two windows that follow each other in a conversation (one exchange's parts,
or the last window of one exchange and the first of the next) would read as
two disconnected excerpts and repeat their overlap. When recall selects both,
they are joined into one row at the better one's place: the text of each, the
overlap once. Nothing is cut and nothing is added. Pure: no database.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from robothor.memory.segments import Turn
from robothor.memory.turn_windows import merge_neighbours, turn_windows

BASE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
KEY = "agent:main:primary"


def _answer() -> str:
    return " ".join(
        f"Step {k} of the fit-out covers shelving bay {k} and its lighting." for k in range(48)
    )


def _rows(pairs, key: str = KEY, first_ref: int = 1) -> list[dict[str, Any]]:
    """Window rows as ``search_facts`` returns them, in conversation order."""
    turns = [
        Turn(ref=first_ref + i, role=role, text=text, at=BASE + timedelta(minutes=i))
        for i, (role, text) in enumerate(pairs)
    ]
    out = []
    for seq, w in enumerate(turn_windows(turns)):
        out.append(
            {
                "id": 100 + seq,
                "kind": "segment",
                "source": "segment",
                "fact_text": w.text,
                "content": w.text,
                "source_kind": "conversation",
                "source_ref": key,
                "segment_id": 7,
                "conversation_seq": seq,
                "exchange_ref": w.exchange_ref,
                "exchange_part": w.exchange_part,
                "start_char": w.start_char,
                "end_char": w.end_char,
                "prefix_chars": w.prefix_chars,
                "start_ref": w.start_ref,
                "end_ref": w.end_ref,
                "started_at": w.started_at,
                "ended_at": w.ended_at,
                "rerank_score": 0.5,
            }
        )
    return out


def _fact(fid: int) -> dict[str, Any]:
    return {"id": fid, "kind": "fact", "fact_text": f"fact {fid}", "content": f"fact {fid}"}


def test_two_parts_of_one_exchange_join_with_their_overlap_once() -> None:
    question = "Lay out the fit-out plan."
    windows = _rows([("user", question), ("assistant", _answer())])
    first, second = windows[0], windows[1]
    exchange = f"User: {question}\nAssistant: {_answer()}"

    [merged] = merge_neighbours([second, first])

    assert merged["fact_text"] == exchange[first["start_char"] : second["end_char"]]
    assert merged["content"] == merged["fact_text"]
    assert merged["window_ids"] == [first["id"], second["id"]]
    assert merged["id"] == second["id"]  # the better-ranked window's identity and place
    assert (merged["start_ref"], merged["end_ref"]) == (first["start_ref"], second["end_ref"])


def test_a_continuation_keeps_its_opening_when_it_comes_first() -> None:
    windows = _rows([("user", "Lay out the fit-out plan."), ("assistant", _answer())])
    second, third = windows[1], windows[2]

    [merged] = merge_neighbours([third, second])

    assert merged["fact_text"].startswith(second["fact_text"])
    body = third["fact_text"][third["prefix_chars"] :]
    assert merged["fact_text"].endswith(body[second["end_char"] - third["start_char"] :])
    assert merged["fact_text"].count("[…]") == 1


def test_the_last_window_of_an_exchange_joins_the_first_of_the_next() -> None:
    rows = _rows(
        [
            ("user", "Which dock door?"),
            ("assistant", "Dock door 3."),
            ("user", "And the gate code?"),
            ("assistant", "2291."),
        ]
    )

    [merged] = merge_neighbours([rows[1], rows[0]])

    assert merged["fact_text"] == rows[0]["fact_text"] + "\n" + rows[1]["fact_text"]


def test_three_in_a_row_become_one_row_at_the_best_place() -> None:
    rows = _rows([("user", "a?"), ("assistant", "A."), ("user", "b?"), ("assistant", "B.")])
    rows += _rows([("user", "c?"), ("assistant", "C.")], first_ref=5)
    rows[2].update(conversation_seq=2, id=102)
    fact = _fact(1)

    out = merge_neighbours([fact, rows[1], rows[2], rows[0]])

    assert [r.get("kind") for r in out] == ["fact", "segment"]
    assert out[1]["window_ids"] == [rows[0]["id"], rows[1]["id"], rows[2]["id"]]


def test_windows_that_are_not_neighbours_stay_apart() -> None:
    rows = _rows([("user", "a?"), ("assistant", "A."), ("user", "b?"), ("assistant", "B.")])
    rows += _rows([("user", "c?"), ("assistant", "C.")], first_ref=5)
    rows[2].update(conversation_seq=2, id=102)

    out = merge_neighbours([rows[0], rows[2]])

    assert [r["id"] for r in out] == [rows[0]["id"], rows[2]["id"]]
    assert "window_ids" not in out[0]


def test_neighbouring_positions_in_two_conversations_stay_apart() -> None:
    one = _rows([("user", "a?"), ("assistant", "A.")])
    two = _rows([("user", "b?"), ("assistant", "B.")], key="agent:main:user:u-2")
    two[0]["conversation_seq"] = 1
    two[0]["id"] = 900

    out = merge_neighbours([one[0], two[0]])

    assert [r["id"] for r in out] == [one[0]["id"], 900]


def test_rows_that_are_not_windows_pass_through_in_order() -> None:
    rows = [_fact(1), {"id": 2, "kind": "segment", "fact_text": "old segment row"}, _fact(3)]

    assert merge_neighbours(rows) == rows


def test_packing_never_joins_two_exchanges_past_the_cap() -> None:
    """Joining two exchanges adds a line break; a context already full to the
    character keeps the two rows apart rather than go one over its cap."""
    from robothor.memory.recall import pack_rows, row_chars

    rows = _rows([("user", "a?"), ("assistant", "A."), ("user", "b?"), ("assistant", "B.")])
    # Undated rows: dated ones joined share one said-day label, which saves
    # more than the line break adds.
    for r in rows:
        r.update(started_at=None, ended_at=None)
    cap = sum(row_chars(r) for r in rows)

    packed = pack_rows(rows, cap)

    assert sum(row_chars(r) for r in packed) <= cap
    assert len(packed) == 2


def test_packing_joins_neighbours_the_cap_holds() -> None:
    from robothor.memory.recall import pack_rows

    rows = _rows([("user", "a?"), ("assistant", "A."), ("user", "b?"), ("assistant", "B.")])

    [joined] = pack_rows(rows, 4000)

    assert joined["window_ids"] == [rows[0]["id"], rows[1]["id"]]


def test_a_judged_window_cut_where_reached_stays_apart_from_its_neighbour() -> None:
    """The base rule cuts a judged-in row to the room left where it is reached;
    a window cut so no longer holds its whole body and is never joined."""
    from robothor.memory.recall import TRUNCATION_MARKER, pack_rows, row_chars

    windows = _rows([("user", "Lay out the fit-out plan."), ("assistant", _answer())])
    first, second = windows[0], windows[1]
    filler = [_fact(i) | {"fact_text": "f" * 700} for i in range(5)]
    judged = dict(second, judged_in=True)

    packed = pack_rows([*filler, judged, first], 4000)

    cut = [r for r in packed if r.get("id") == second["id"]]
    assert cut and cut[0]["fact_text"].endswith(TRUNCATION_MARKER)
    assert "window_ids" not in cut[0]
    assert sum(row_chars(r) for r in packed) <= 4000
