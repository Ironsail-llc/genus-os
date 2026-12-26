"""Lexical overlap must not erase rules for distinct record identifiers."""

from __future__ import annotations

from itertools import permutations
from typing import Any

import pytest

from robothor.memory.facts import _dedupe, _fill_from_pool


def _rule(row: int, code: str, count: int = 20) -> dict[str, Any]:
    return {
        "id": row,
        "kind": "fact",
        "fact_text": (
            f"Route manifest. Queue {code} must use the north loading ramp for "
            f"shipments with fewer than {count} crates. Larger shipments go to the warehouse."
        ),
    }


@pytest.mark.parametrize(("left", "right"), [("H304", "H305"), ("Q1", "q2"), ("23DX", "24DX")])
def test_templates_for_distinct_identifiers_survive_any_ranking(left: str, right: str) -> None:
    rows = [_rule(1, left), _rule(2, right), _rule(3, "Z912", 26)]
    for order in permutations(rows):
        assert _dedupe(list(order)) == list(order)


def test_repeated_identifier_still_deduplicates_a_restatement() -> None:
    a = _rule(1, "H304")
    b = _rule(2, "h304")
    b["fact_text"] += " Understood."
    assert _dedupe([a, b]) == [a]
    assert _dedupe([b, a]) == [b]


def test_repeated_header_code_alone_does_not_collapse_distinct_rules() -> None:
    a, b = _rule(1, "H304"), _rule(2, "H305")
    for row in [a, b]:
        row["fact_text"] = "Depot A9. " + row["fact_text"]
    assert _dedupe([a, b]) == [a, b]


def test_tail_fill_preserves_codes_without_reviving_a_rejected_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEMORY_DEDUP", "1")
    first, missing, other = _rule(1, "H304"), _rule(2, "H305"), _rule(3, "H306")
    rows = [first, _rule(4, "H304"), missing, other]
    assert _fill_from_pool([first], rows, 2, {("fact", 2)}) == [first, other]
    assert _fill_from_pool([first], rows, 1) == [first]
