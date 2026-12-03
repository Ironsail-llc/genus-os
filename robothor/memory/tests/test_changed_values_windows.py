# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""A changed value and a conversation window that restates it, together.

Two rules meet here. A fact whose value changed carries its earlier value
directly after it, labelled (``recall.attach_earlier``, "Earlier value,
replaced ..."). A conversation window restating a replaced value is left out
of a context that holds the fact that replaced it (``restates_superseded``,
``recall.pack_rows``), unless the question asks about a past time. Together:
the earlier value reaches the model once, labelled on its fact, and never as
the user's own dated words that read as current; asked about a past time,
both are kept.

The pure half needs no database; the integration half uses the scratch
database migrated through the last migration, bag-of-words fake embeddings
and the reranker off.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.memory.recall import pack_rows, row_text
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

OLD = "Since March 2019, Alice Varley has lived in Orsby."
NEW = "In June 2024, Alice Varley moved from Orsby to Velby."


def _said(text: str) -> str:
    return f"User: Quick update: {text}\nAssistant: Noted."


# ── pure: packing ──────────────────────────────────────────────────────────


def _rows() -> list[dict[str, Any]]:
    current = {"kind": "fact", "id": 20, "fact_text": NEW}
    earlier = {
        "kind": "fact",
        "id": 3,
        "fact_text": OLD,
        "earlier_of": 20,
        "superseded": True,
        "superseded_at": "2024-06-01",
        "superseded_by": 20,
    }
    window = {"kind": "segment", "id": 7, "fact_text": _said(OLD), "restates_superseded": [20]}
    return [window, current, earlier]


def test_the_window_leaves_and_the_fact_keeps_its_earlier_value() -> None:
    packed = pack_rows(_rows(), 4000)

    assert [(r["kind"], r["id"]) for r in packed] == [("fact", 20), ("fact", 3)]
    assert row_text(packed[1]).startswith("Earlier value, replaced 2024-06-01: ")


def test_an_unmarked_window_stays_beside_the_fact_and_its_earlier_value() -> None:
    rows = _rows()
    del rows[0]["restates_superseded"]

    packed = pack_rows(rows, 4000)

    assert [(r["kind"], r["id"]) for r in packed] == [("segment", 7), ("fact", 20), ("fact", 3)]


def test_the_eval_context_drops_the_window_and_keeps_the_earlier_value() -> None:
    from types import SimpleNamespace

    from robothor.memory import eval_systems as es

    handle = SimpleNamespace(
        turn_id={1: "trn-0001"}.get, fact_id={20: "fct-0020", 3: "fct-0003"}.get
    )
    rows = _rows()
    rows[0].update(
        source_ref="agent:main:primary",
        conversation_seq=0,
        exchange_ref=1,
        exchange_part=0,
        start_ref=1,
        end_ref=1,
    )

    items = es.recall_context(rows, handle, 1000)

    assert [i.id for i in items] == ["fct-0020", "fct-0003"]
    assert items[1].text.startswith("Earlier value")


# ── integration: search_facts and search_memory ────────────────────────────


def _change(pg, old_id: int, new_id: int) -> None:
    """``old_id`` replaced by ``new_id``, linked both ways as conflict resolution links them."""
    pg.cur.execute(
        "UPDATE memory_facts SET superseded_by = %s, is_active = FALSE, valid_to = now() "
        "WHERE id = %s",
        (new_id, old_id),
    )
    pg.cur.execute(
        "UPDATE memory_facts SET metadata = COALESCE(metadata, '{}'::jsonb) "
        "|| jsonb_build_object('supersedes', jsonb_build_array(%s::int)) WHERE id = %s",
        (old_id, new_id),
    )


async def _changed(pg) -> tuple[int, int]:
    await _conversation(pg, MEMBER, [("user", f"Quick update: {OLD}"), ("assistant", "Noted.")])
    old, new = _fact(pg, OLD), _fact(pg, NEW)
    _change(pg, old, new)
    return old, new


@pytest.mark.integration
@pytest.mark.parametrize("routed", [False, True], ids=["fallback", "rip15-routed"])
async def test_search_memory_shows_the_earlier_value_on_the_fact_not_as_the_window(
    pg, monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    if routed:
        monkeypatch.setenv("ROBOTHOR_RIP_15_ENABLED", "1")
    await _changed(pg)

    results = await _search_memory(
        _ctx(user_id=MEMBER_UID, serving=True), "Where does Alice Varley live?"
    )

    texts = [r["fact"] for r in results]
    assert any(t == NEW for t in texts), texts
    assert any(t.startswith("Earlier value") and OLD in t for t in texts), texts
    assert not any("Quick update" in t for t in texts), texts


@pytest.mark.integration
@pytest.mark.parametrize("routed", [False, True], ids=["fallback", "rip15-routed"])
async def test_a_past_time_question_keeps_the_earlier_value_and_the_window(
    pg, monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    if routed:
        monkeypatch.setenv("ROBOTHOR_RIP_15_ENABLED", "1")
    old, new = await _changed(pg)

    rows = await _search_facts("Where did Alice Varley live in 2020?")

    assert [r.get("restates_superseded") for r in _segments(rows)] == [None]
    assert any(r.get("earlier_of") == new and r["id"] == old for r in rows)

    results = await _search_memory(
        _ctx(user_id=MEMBER_UID, serving=True), "Where did Alice Varley live in 2020?"
    )
    texts = [r["fact"] for r in results]
    assert any("Quick update" in t and OLD in t for t in texts), texts
    assert any(t.startswith("Earlier value") and OLD in t for t in texts), texts


def test_the_routed_path_keeps_the_mark_through_normalisation() -> None:
    """``router.recall`` normalises rows before ``pack_rows``: the mark must survive it."""
    from robothor.memory.router import _normalize_fact

    window = {"kind": "segment", "id": 7, "fact_text": _said(OLD), "restates_superseded": [20]}

    assert _normalize_fact(window).get("restates_superseded") == [20]


def test_an_earlier_value_a_window_restates_still_follows_its_fact() -> None:
    """The earlier value is dropped as a near-duplicate of another *fact*; a
    conversation window saying the same gives way to it, as ``facts._survivor``
    keeps a fact over a window restating it."""
    from robothor.memory.bitemporal import place_superseded

    window = {"kind": "segment", "id": 7, "fact_text": _said(OLD)}
    current = {"kind": "fact", "id": 20, "fact_text": NEW, "metadata": {"supersedes": [3]}}
    old = {"kind": "fact", "id": 3, "fact_text": OLD, "superseded_by": 20}

    rows = place_superseded([window, current], earlier={20: [old]})

    assert [(r["kind"], r["id"]) for r in rows] == [("segment", 7), ("fact", 20), ("fact", 3)]
