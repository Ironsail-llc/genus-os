"""The restated-old-value rule on the routed path, and when its lookup fails.

The router rebuilds every ``search_facts`` row before packing. The rule needs
two things to survive that: which rows are facts, and which current facts a
conversation row's old statement was replaced by. A failed lookup of what the
facts replaced must cost the rule, not the recall.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.memory import facts
from robothor.memory.recall import pack_rows
from robothor.memory.router import _normalize_fact

OLD = "(said 2019-03-02) Since March 2019, Alice Varley has lived in Orsby."
NEW = "In June 2024, Alice Varley moved from Orsby to Velby."


def _fact_row(id_: int, text: str) -> dict[str, Any]:
    return {"kind": "fact", "id": id_, "fact_text": text, "category": "personal"}


def _window_row(id_: int, text: str, **kw: Any) -> dict[str, Any]:
    return {"kind": "segment", "id": id_, "fact_text": text, "category": "conversation", **kw}


def test_a_normalised_fact_row_is_still_a_fact() -> None:
    assert _normalize_fact(_fact_row(7, NEW))["kind"] == "fact"


def test_a_row_of_another_store_gains_no_kind() -> None:
    """A vault or procedure row has no kind, and its id can equal a fact's."""
    assert "kind" not in _normalize_fact({"id": 7, "content": "a note", "source": "vault"})


def test_a_normalised_window_keeps_what_it_restates() -> None:
    row = _normalize_fact(_window_row(200001, OLD, restates_superseded=[7]))
    assert row["restates_superseded"] == [7]


def test_the_routed_context_leaves_the_restatement_out() -> None:
    rows = [
        _normalize_fact(_fact_row(7, NEW)),
        _normalize_fact(_window_row(200001, OLD, restates_superseded=[7])),
    ]
    packed = pack_rows(rows, 4000)
    assert [r["id"] for r in packed] == [7]


@pytest.mark.asyncio
async def test_a_failed_supersession_lookup_marks_nothing_and_raises_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(ids: list[int], tenant_id: str) -> list[tuple[str, int]]:
        raise RuntimeError("statement timeout")

    monkeypatch.setattr(facts, "_superseded_predecessors", broken)
    rows = [_fact_row(7, NEW), _window_row(200001, OLD)]
    with caplog.at_level("WARNING"):
        await facts._mark_superseded_restatements(rows, "test-tenant", "Where does Alice live?")
    assert "restates_superseded" not in rows[1]
    assert any("supersed" in r.getMessage().lower() for r in caplog.records)
