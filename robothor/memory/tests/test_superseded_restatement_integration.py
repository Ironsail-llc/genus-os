# ruff: noqa: F811 - pytest fixtures are imported and requested by name
"""``search_facts`` marks a conversation row that restates a superseded fact; the tool drops it.

A superseded fact keeps ``superseded_by`` (the fact that replaced it). Recall
walks back from the facts it returns to the facts they replaced, and a
conversation row restating one of those is marked with the current fact's id
(``restates_superseded``); ``search_memory``'s packed context then holds the
current fact and not the old statement. Only the caller's tenant is walked.

Scratch database migrated through the last migration; bag-of-words fake
embeddings; reranker off.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.memory.tests.test_segment_recall_integration import (  # noqa: F401 - fixture
    MEMBER,
    MEMBER_UID,
    A,
    B,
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
QUESTION = "Where does Alice Varley live?"


def _said_old() -> list[tuple[str, str]]:
    return [("user", f"Quick update: {OLD}"), ("assistant", "Noted.")]


def _supersede(pg, old_id: int, new_id: int) -> None:
    pg.cur.execute(
        "UPDATE memory_facts SET superseded_by = %s, is_active = FALSE WHERE id = %s",
        (new_id, old_id),
    )


def _marked(rows: list[dict[str, Any]]) -> list[Any]:
    return [r.get("restates_superseded") for r in _segments(rows)]


@pytest.mark.integration
async def test_a_window_restating_a_superseded_fact_names_the_fact_that_replaced_it(pg) -> None:
    await _conversation(pg, MEMBER, _said_old())
    old, new = _fact(pg, OLD), _fact(pg, NEW)
    _supersede(pg, old, new)

    rows = await _search_facts(QUESTION)

    assert any(r.get("kind") == "fact" and r["id"] == new for r in rows)
    assert _marked(rows) == [[new]]


@pytest.mark.integration
async def test_the_walk_reaches_the_current_fact_through_a_chain(pg) -> None:
    await _conversation(pg, MEMBER, _said_old())
    old = _fact(pg, OLD)
    middle = _fact(pg, "In May 2022, Alice Varley moved from Orsby to Tharby.")
    new = _fact(pg, "In June 2024, Alice Varley moved from Tharby to Velby.")
    _supersede(pg, old, middle)
    _supersede(pg, middle, new)

    rows = await _search_facts(QUESTION)

    assert _marked(rows) == [[new]]


@pytest.mark.integration
async def test_another_tenants_supersession_marks_nothing(pg) -> None:
    await _conversation(pg, MEMBER, _said_old())
    new_a = _fact(pg, NEW)
    # Another tenant's old fact pointing at this tenant's current one: the walk
    # reads only the caller's tenant, so it is never found.
    _supersede(pg, _fact(pg, OLD, tenant=B), new_a)

    rows = await _search_facts(QUESTION, tenant_id=A)

    assert _marked(rows) == [None]


@pytest.mark.integration
@pytest.mark.parametrize("routed", [False, True], ids=["fallback", "rip15-routed"])
async def test_search_memory_returns_the_current_fact_and_not_the_old_statement(
    pg, monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    if routed:
        monkeypatch.setenv("ROBOTHOR_RIP_15_ENABLED", "1")
    await _conversation(pg, MEMBER, _said_old())
    old, new = _fact(pg, OLD), _fact(pg, NEW)
    _supersede(pg, old, new)

    results = await _search_memory(_ctx(user_id=MEMBER_UID, serving=True), QUESTION)

    texts = [str(r.get("fact") or r.get("text") or "") for r in results]
    assert any(NEW in t for t in texts), texts
    assert not any(OLD in t for t in texts), texts


@pytest.mark.integration
async def test_a_question_about_a_past_time_keeps_the_old_statement(pg) -> None:
    """Asked where she lived in 2020, the replaced value is the answer."""
    await _conversation(pg, MEMBER, _said_old())
    old, new = _fact(pg, OLD), _fact(pg, NEW)
    _supersede(pg, old, new)

    rows = await _search_facts("Where did Alice Varley live in 2020?")

    assert _segments(rows)
    assert _marked(rows) == [None]
