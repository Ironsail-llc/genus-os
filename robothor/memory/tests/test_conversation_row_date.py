"""A conversation row says when it was said; a fact row says nothing new.

Precise windows bring back what someone said years ago beside what they said
last week; without a date the reader cannot tell which is the later. The one
formatter every surface uses (``recall.row_text``) opens a conversation row
with the day it was said. Fact rows stay as they are: a date on fact rows made
the answer model prefer the latest-dated row whatever it was about. Packing
counts the date, so the cap still holds. Pure: no database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from robothor.memory import eval_systems as es
from robothor.memory import recall

SAID = datetime(2024, 8, 12, 9, 30, tzinfo=UTC)


def _window(text: str, **kw: Any) -> dict[str, Any]:
    row = {
        "id": 7,
        "kind": "segment",
        "fact_text": text,
        "source_kind": "conversation",
        "source_ref": "agent:main:primary",
        "started_at": SAID,
        "ended_at": SAID,
        "start_ref": 1,
        "end_ref": 2,
    }
    row.update(kw)
    return row


def test_a_conversation_row_opens_with_the_day_it_was_said() -> None:
    row = _window("User: Trent has lived in Daskholt since 2019.\nAssistant: Noted.")

    assert recall.row_text(row) == (
        "(said 2024-08-12) User: Trent has lived in Daskholt since 2019.\nAssistant: Noted."
    )


def test_a_row_over_several_days_names_both() -> None:
    row = _window("User: a\nAssistant: b", ended_at=datetime(2024, 8, 14, tzinfo=UTC))

    assert recall.row_text(row).startswith("(said 2024-08-12 to 2024-08-14) ")


def test_an_iso_date_from_a_formatted_row_is_read_too() -> None:
    row = _window("User: a", started_at=SAID.isoformat(), ended_at=SAID.isoformat())

    assert recall.row_text(row).startswith("(said 2024-08-12) ")


def test_a_fact_row_carries_no_date() -> None:
    fact = {"id": 1, "kind": "fact", "fact_text": "Trent lives in Heskholt.", "created_at": SAID}

    assert recall.row_text(fact) == "Trent lives in Heskholt."


def test_packing_counts_the_date_so_the_cap_holds() -> None:
    # Four fit undated (3,960 of 4,000); dated, only three do.
    rows = [_window("x" * 990, id=i, conversation_seq=i * 2) for i in range(6)]

    packed = recall.within_context_cap(rows)

    assert sum(len(recall.row_text(r)) for r in packed) <= recall.recall_context_chars()
    assert all(recall.row_chars(r) == len(recall.row_text(r)) for r in packed)


def test_a_conversation_row_cut_to_fit_keeps_its_date_inside_the_room() -> None:
    row = _window("y" * 5000)

    cut = recall.truncate_row(row, 1000)

    assert len(recall.row_text(cut)) == 1000
    assert recall.row_text(cut).startswith("(said 2024-08-12) ")


def test_the_eval_context_shows_the_date_on_conversation_items_only() -> None:
    handle = SimpleNamespace(turn_id={1: "trn-1"}.get, fact_id={5: "fct-5"}.get)
    rows = [
        {"id": 5, "kind": "fact", "fact_text": "Trent lives in Heskholt.", "created_at": SAID},
        _window("User: Trent has lived in Daskholt since 2019.\nAssistant: Noted."),
    ]

    items = es.recall_context(rows, handle, 1000)

    assert [i.text for i in items] == [
        "Trent lives in Heskholt.",
        "(said 2024-08-12) User: Trent has lived in Daskholt since 2019.\nAssistant: Noted.",
    ]
