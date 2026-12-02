# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""Conversation recall returns the window it ranked: ``search_facts`` and ``search_memory``.

The conversation leg's candidates are windows (``turn_windows``): the
reranker reads a window's whole text, and that text is the row returned, so
an answer deep in a long reply is neither diluted in a 4,000-character
vector nor cut away by the context cap.

Scratch database migrated through the last migration; embeddings are the
deterministic bag-of-words fake; the reranker is off unless a test replaces it.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.memory.tests.test_segment_recall_integration import (  # noqa: F401 - fixture
    MEMBER,
    MEMBER_UID,
    _conversation,
    _ctx,
    _fact,
    _search_facts,
    _search_memory,
    _segments,
    pg,
)

ITEM = "Brelford Joinery"
QUESTION = "Who did you say supplies the counters for the shop fit-out?"


def _long_answer(n_chars: int, at_fraction: float) -> str:
    """About ``n_chars`` of plain prose with the supplier at ``at_fraction`` of it."""
    sentences: list[str] = []
    k = 0
    while sum(len(s) + 1 for s in sentences) < n_chars:
        sentences.append(
            f"Step {k} of the shop fit-out covers shelving bay {k}, its lighting and its signage."
        )
        k += 1
    sentences.insert(
        int(len(sentences) * at_fraction), f"The counters for the shop are supplied by {ITEM}."
    )
    return " ".join(sentences)


def _exchange() -> list[tuple[str, str]]:
    return [
        ("user", "Can you lay out the whole shop fit-out plan, including the counters?"),
        ("assistant", _long_answer(3000, 0.85)),
    ]


FIT_OUT_FACTS = [
    "The shop fit-out plan was approved by the landlord in March, after the counters, the "
    "shelving and the signage drawings were checked against the lease and the fire exits. "
    "Who supplies each part of the fit-out is recorded in the purchase ledger. The ledger "
    "is reviewed every Friday by the store manager, who also signs off any change to the "
    "counters or shelving and files the delivery notes against each purchase order.",
    "Counters for the shop fit-out must be thirty inches deep, finished in oak veneer, with "
    "a lockable drawer under the till and a cable tray running the full length behind them, "
    "so that the card readers and the receipt printer can be moved without drilling. The "
    "counter tops are to be sealed twice before opening, and the joints between counter "
    "sections must sit at least a hand away from the till so drinks cannot run into it.",
    "The fit-out supplies budget for the shop is capped at forty thousand, split between the "
    "counters, the shelving bays, the lighting rig and the window graphics, with any overrun "
    "needing a second quote and sign-off from the finance lead before an order is placed. "
    "Invoices for the fit-out are paid on thirty-day terms, and every supplier has to "
    "send a certificate of insurance before its first delivery reaches the unit.",
    "Delivery of the shop fit-out supplies goes through the rear loading bay between seven "
    "and nine in the morning, and the counters arrive flat-packed on two pallets that need "
    "the pallet truck kept in the stockroom and two people to move safely into the unit. "
    "Nothing may be left in the loading bay overnight, and the bay door code is changed "
    "after the fit-out crew hands back its keys at the end of the installation week.",
]


def _windows_by_id(pg) -> dict[int, dict[str, Any]]:
    pg.cur.execute("SELECT id, text FROM memory_segment_windows")
    return {int(r["id"]): r for r in pg.cur.fetchall()}


@pytest.mark.integration
async def test_a_conversation_row_is_a_stored_window_returned_whole(pg) -> None:
    await _conversation(pg, MEMBER, _exchange())

    rows = _segments(await _search_facts(QUESTION))

    stored = _windows_by_id(pg)
    assert rows
    for r in rows:
        assert r["fact_text"] == stored[r["id"]]["text"]
        assert r["segment_id"]


@pytest.mark.integration
async def test_the_reranker_scores_exactly_the_text_that_is_returned(pg, monkeypatch) -> None:
    from robothor.rag import reranker

    await _conversation(pg, MEMBER, _exchange())
    scored: dict[tuple[str, Any], str] = {}

    async def capture(query: str, pool: list[dict[str, Any]], **kw: Any) -> list[dict[str, Any]]:
        out = []
        for r in pool[: kw.get("max_candidates") or 16]:
            scored[(r["kind"], r["id"])] = r["content"]
            out.append({**r, "rerank_score": 0.9 if ITEM in r["content"] else 0.6})
        out.sort(key=lambda r: -r["rerank_score"])
        return out[: kw.get("top_k", 10)]

    monkeypatch.setattr(reranker, "rerank_with_fallback", capture)

    rows = _segments(await _search_facts(QUESTION, use_reranker=True))

    assert rows
    for r in rows:
        if r.get("rerank_score") is not None:
            assert scored[("segment", r["id"])] == r["fact_text"]


@pytest.mark.integration
async def test_an_item_deep_in_a_long_answer_reaches_the_capped_context(pg) -> None:
    """The acceptance case: a 3,000-character answer, the asked-for item in
    its last third, recalled at the default context cap through the tool."""
    await _conversation(pg, MEMBER, _exchange())
    # Extracted facts about the same fit-out rank ahead of the conversation
    # and fill most of the cap, as they do in a real history.
    for text in FIT_OUT_FACTS:
        _fact(pg, text)

    results = await _search_memory(_ctx(user_id=MEMBER_UID, serving=True), QUESTION)

    assert sum(len(r["fact"]) for r in results) <= 4000
    assert any(ITEM in r["fact"] for r in results), [r["fact"][:80] for r in results]
