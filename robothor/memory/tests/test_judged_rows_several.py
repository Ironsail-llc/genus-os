# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""When the head holds no conversation row, the leg's first three rows are judged.

One judged pair was enough while a conversation row was a whole segment: the
first segment usually held the whole session, answer included. A window is a
single exchange, and look-alike conversations (another company's note of the
same shape, with its own order reference) rank beside the right one, so the
first window past the head is often the wrong one. The first
``JUDGED_ROWS`` conversation rows that add evidence are therefore judged as
extra pairs; every one judged relevant takes one of the head's last places,
best score first, marked ``judged_in``. Judged irrelevant, a row displaces
nothing. The reranker scores at most ``JUDGED_ROWS`` more pairs.
"""

from __future__ import annotations

import pytest

from robothor.memory import facts
from robothor.memory.tests.test_segment_fusion import (  # noqa: F401 - fixture
    _both_legs,
    _recording,
    _scored,
    _search_with_segments,
    _segment_row,
    _two_leg_facts,
    env,
)
from robothor.rag import reranker

RIGHT = "User: notes from Fescue Plastering: order reference SO-59540.\nAssistant: Noted."
LOOKALIKE = "User: notes from Fescue Tiling: order reference SO-11111.\nAssistant: Noted."


def test_three_rows_are_judged() -> None:
    assert facts.JUDGED_ROWS == 3


@pytest.mark.asyncio
async def test_the_right_window_ranked_second_by_its_leg_is_judged_and_kept(
    env: pytest.MonkeyPatch,
) -> None:
    rows = [_segment_row(9001, LOOKALIKE), _segment_row(9002, RIGHT)]
    seen, pair = _recording({"SO-59540": 0.97, "SO-11111": 0.2})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reranker, "rerank_pair", pair)
        out = await _search_with_segments(_two_leg_facts(), _both_legs(*rows), limit=10)

    kept = _scored(out)
    assert [r["id"] for r in kept] == [9002]
    assert kept[0]["judged_in"] is True
    assert any("SO-11111" in d for d in seen), "the look-alike was judged too"


@pytest.mark.asyncio
async def test_every_relevant_judged_row_is_kept_best_first(env: pytest.MonkeyPatch) -> None:
    rows = [_segment_row(9001, LOOKALIKE), _segment_row(9002, RIGHT)]
    seen, pair = _recording({"SO-59540": 0.97, "SO-11111": 0.7})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reranker, "rerank_pair", pair)
        out = await _search_with_segments(_two_leg_facts(), _both_legs(*rows), limit=10)

    head = [r for r in out if r.get("rerank_score") is not None]
    assert [r["id"] for r in head[-2:]] == [9002, 9001]
    assert all(r.get("judged_in") for r in head[-2:])
    assert head[0]["kind"] == "fact"


@pytest.mark.asyncio
async def test_no_more_than_three_extra_pairs_are_scored(env: pytest.MonkeyPatch) -> None:
    rows = [
        _segment_row(9000 + i, f"User: notes {i}: order reference SO-2000{i}.\nAssistant: Noted.")
        for i in range(5)
    ]
    seen, pair = _recording({"SO-20000": 0.9})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reranker, "rerank_pair", pair)
        await _search_with_segments(_two_leg_facts(), _both_legs(*rows), limit=10)

    assert len(seen) == reranker.RERANK_MAX_CANDIDATES + 3
    assert not any("SO-20003" in d or "SO-20004" in d for d in seen)
