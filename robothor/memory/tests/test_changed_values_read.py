"""The earlier value reaches the reader labelled, next to its current value.

``search_facts`` follows a current row that replaced a value with that earlier
row (``superseded``, ``superseded_at``, ``superseded_reason``,
``superseded_by``, and ``earlier_of`` naming its current row). Every surface
that shows rows to a model must keep the label, keep the earlier row directly
after its current row, drop it when its current row is cut, and never let it
take a ranked row's place.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.memory.bitemporal import MAX_EARLIER_ROWS, place_superseded
from robothor.memory.recall import RECALL_CONTEXT_CHARS, row_text, within_context_cap

_NOW = dt.datetime(2026, 11, 27, tzinfo=dt.UTC)
_WHEN = dt.datetime(2026, 5, 1, tzinfo=dt.UTC)


def _cur(fid: int, text: str, **kw: Any) -> dict[str, Any]:
    return {
        "id": fid,
        "kind": "fact",
        "fact_text": text,
        "category": "personal",
        "confidence": 0.9,
        "similarity": 0.8,
        "rrf_score": 0.03,
        "fused_rank": 0,
        "rerank_score": None,
        "leg_ranks": {"vector": 0},
        "leg_scores": {"vector": 0.8},
        "relevance": 0.9,
        "created_at": _NOW - dt.timedelta(days=1),
        "superseded_by": None,
        **kw,
    }


def _old(fid: int, text: str, by: int, **kw: Any) -> dict[str, Any]:
    return {
        "id": fid,
        "kind": "fact",
        "fact_text": text,
        "category": "personal",
        "confidence": 0.9,
        "created_at": _NOW - dt.timedelta(days=400),
        "superseded_by": by,
        "valid_to": _WHEN,
        "metadata": {"superseded_reason": "changed"},
        **kw,
    }


def _pair() -> list[dict[str, Any]]:
    """search_facts' output for 'Alice moved to Denver' replacing Boston."""
    return place_superseded(
        [_cur(2, "Alice moved to Denver.", metadata={"supersedes": [1]})],
        earlier={2: [_old(1, "Alice lives in Boston.", 2)]},
    )


class TestTheLabel:
    def test_row_text_says_it_is_the_earlier_value_and_when_it_was_replaced(self):
        old = _pair()[1]
        assert row_text(old) == "Earlier value, replaced 2026-05-01: Alice lives in Boston."

    def test_the_current_row_reads_plainly(self):
        assert row_text(_pair()[0]) == "Alice moved to Denver."


class TestAnOpenConflict:
    def test_row_text_says_the_value_is_in_an_unresolved_conflict(self):
        row = _cur(2, "Alice's manager is Carol.", conflict_open=True, conflict_with=1)
        assert row_text(row) == "Conflicting value, unresolved: Alice's manager is Carol."

    def test_the_tool_row_carries_the_conflict_fields(self):
        from robothor.memory.recall import superseded_fields

        row = _cur(2, "Alice's manager is Carol.", conflict_open=True, conflict_with=1)
        assert superseded_fields(row) == {"conflict_open": True, "conflict_with": 1}


class TestThePlacedRow:
    def test_an_earlier_row_has_the_full_row_shape_with_zero_scores(self):
        # Callers format rows with round(r.get("similarity", 0), 4): a score
        # key is a number, never None (rerank_score keeps its documented None,
        # "not reranked").
        cur, old = _pair()
        assert set(cur) - {"metadata"} <= set(old)
        assert old["similarity"] == 0.0 and old["rrf_score"] == 0.0
        assert old["rerank_score"] is None
        assert old["fused_rank"] == cur["fused_rank"]
        assert round(old.get("similarity", 0), 4) == 0.0
        assert old["leg_scores"] == {}
        assert old["leg_ranks"] == cur["leg_ranks"]
        assert old["earlier_of"] == 2

    def test_it_inherits_the_current_rows_position_markers(self):
        rows = place_superseded(
            [_cur(2, "Alice moved to Denver.", budget_tail=True)],
            earlier={2: [_old(1, "Alice lives in Boston.", 2)]},
        )
        assert rows[1]["budget_tail"] is True

    def test_a_cycle_of_closed_rows_does_not_crash(self):
        rows = place_superseded([_old(1, "A.", 2), _old(2, "B.", 1)])
        assert sorted(r["id"] for r in rows) == [1, 2]

    def test_earlier_rows_are_bounded(self):
        currents = [_cur(10 + i, f"Person{i} moved to Denver.") for i in range(6)]
        earlier = {10 + i: [_old(20 + i, f"Person{i} lives in Boston.", 10 + i)] for i in range(6)}
        rows = place_superseded(currents, earlier=earlier)
        assert len(rows) == 6 + MAX_EARLIER_ROWS
        assert [r["id"] for r in rows if not r.get("superseded")] == [10 + i for i in range(6)]

    def test_an_earlier_row_duplicating_another_kept_row_is_dropped(self):
        rows = place_superseded(
            [_cur(2, "Alice moved to Denver."), _cur(3, "Alice lives in Boston.")],
            earlier={2: [_old(1, "Alice lives in Boston.", 2)]},
        )
        assert [r["id"] for r in rows] == [2, 3]

    def test_a_reversal_is_kept_next_to_its_own_current_row(self):
        rows = place_superseded(
            [_cur(2, "Bob prefers coffee over tea.")],
            earlier={2: [_old(1, "Bob prefers tea over coffee.", 2)]},
        )
        assert [r["id"] for r in rows] == [2, 1]


class TestEveryCallerOfSearchFacts:
    """Each consumer of search_facts rows must take an earlier row: the RAG
    pipeline's compat wrapper and its context formatter, deep reason, and the
    nightly preference drift check."""

    def test_the_rag_wrapper_labels_and_formats_an_earlier_row(self):
        from robothor.memory import facts
        from robothor.rag.context import format_merged_context

        with patch.object(facts, "search_facts", AsyncMock(return_value=_pair())):
            rows = facts.search_facts_compat("Where does Alice live?")
        assert [r["id"] for r in rows] == [2, 1]
        assert rows[1]["content"].startswith("Earlier value, replaced 2026-05-01: ")
        assert all(isinstance(r["similarity"], float) for r in rows)
        context = format_merged_context(rows, [])
        assert "Earlier value, replaced 2026-05-01: Alice lives in Boston." in context

    def test_deep_reason_search_memory_takes_an_earlier_row(self, monkeypatch):
        import json as _json

        from robothor.engine import rlm_tool

        monkeypatch.setattr("robothor.memory.facts.search_facts", AsyncMock(return_value=_pair()))
        monkeypatch.setattr(rlm_tool, "_as_tenant", lambda _t, call: call())
        out = _json.loads(rlm_tool._make_search_memory_fn(tenant_id="test-tenant")("Alice"))
        assert out[1]["fact"].startswith("Earlier value, replaced 2026-05-01: ")
        assert out[1]["similarity"] == 0.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("age", "stale"),
        [
            pytest.param(dt.timedelta(), True, id="recent"),
            pytest.param(dt.timedelta(days=30, microseconds=-1), True, id="just-inside"),
            pytest.param(dt.timedelta(days=30), False, id="cutoff"),
            pytest.param(dt.timedelta(days=30, microseconds=1), False, id="just-outside"),
        ],
    )
    async def test_the_drift_check_takes_an_earlier_row(self, monkeypatch, age, stale):
        from robothor.memory import preferences

        rows = _pair()
        for r in rows:
            r["created_at"] = _NOW - age
        monkeypatch.setattr("robothor.memory.facts.search_facts", AsyncMock(return_value=rows))
        prefs = [{"preference": "Alice lives in Boston", "last_confirmed": "2026-01-01"}]
        monkeypatch.setattr(preferences, "_load_preferences", lambda _t: prefs)
        cur = MagicMock()
        cur.fetchall.return_value = [(2, "Alice moved to Denver.")]
        cur.fetchone.return_value = (json.dumps({"preferences": prefs}), 10000, None)
        connection = MagicMock()
        connection.return_value.__enter__.return_value.cursor.return_value = cur
        monkeypatch.setattr(preferences, "get_connection", connection)
        # The pair uses a fixed UTC fixture. Keep parsing and subtraction real.
        with patch.object(preferences, "datetime", wraps=dt.datetime) as clock:
            clock.now.return_value = _NOW
            out = await preferences.detect_drift("test-tenant")
        assert out == {"checked": 1, "marked_stale": int(stale)}
        saved = [
            json.loads(params[0])["preferences"]
            for (sql, params), _ in cur.execute.call_args_list
            if sql.startswith("UPDATE agent_memory_blocks")
        ]
        # Only the current row counts as evidence. A check with no new
        # evidence must leave the stored block untouched.
        if stale:
            assert saved == [[{**prefs[0], "stale": True, "stale_evidence_fact_ids": [2]}]]
            assert cur.execute.call_args_list[0].args[1][1] == [2]
        else:
            assert not saved
            connection.assert_not_called()


class TestPacking:
    def test_an_earlier_row_never_survives_without_its_current_row(self):
        long_current = _cur(2, "Alice moved to Denver " + "x" * RECALL_CONTEXT_CHARS)
        head = _cur(5, "Bob visited Paris.")
        rows = place_superseded(
            [head, long_current], earlier={2: [_old(1, "Alice lives in Boston.", 2)]}
        )
        packed = within_context_cap(rows)
        assert 1 not in [r["id"] for r in packed]

    def test_an_earlier_row_never_displaces_a_ranked_row(self):
        size = RECALL_CONTEXT_CHARS // 2 - 1
        rows = place_superseded(
            [_cur(2, "D" * size), _cur(3, "E" * size)],
            earlier={2: [_old(1, "Alice lives in Boston.", 2)]},
        )
        assert [r["id"] for r in within_context_cap(rows)] == [2, 3]

    def test_an_earlier_row_that_fits_follows_its_current_row(self):
        assert [r["id"] for r in within_context_cap(_pair())] == [2, 1]


class TestTheTool:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("rip15", ["", "1"])
    async def test_search_memory_shows_the_label_and_the_fields(self, monkeypatch, rip15):
        from robothor.engine.tools.dispatch import ToolContext
        from robothor.engine.tools.handlers import memory as memmod

        monkeypatch.setenv("ROBOTHOR_RIP_15_ENABLED", rip15)
        ctx = ToolContext(tenant_id="test-tenant")
        with patch("robothor.memory.facts.search_facts", AsyncMock(return_value=_pair())):
            out = await memmod.HANDLERS["search_memory"]({"query": "Where does Alice live?"}, ctx)
        rows = out["results"]
        assert [r["id"] for r in rows] == [2, 1]
        old = rows[1]
        assert old["fact"].startswith("Earlier value, replaced 2026-05-01: ")
        assert old["superseded"] is True
        assert old["superseded_at"].startswith("2026-05-01")
        assert old["superseded_by"] == 2
        assert old["superseded_reason"] == "changed"
        assert not rows[0].get("superseded")

    @pytest.mark.asyncio
    async def test_mcp_search_memory_shows_the_label_and_the_fields(self, monkeypatch):
        from robothor.api.mcp import handle_tool_call

        monkeypatch.setenv("ROBOTHOR_TENANT_ID", "test-tenant")
        monkeypatch.setenv("ROBOTHOR_DEFAULT_TENANT", "test-tenant")
        with patch("robothor.memory.facts.search_facts", AsyncMock(return_value=_pair())):
            out = await handle_tool_call("search_memory", {"query": "Where does Alice live?"})
        old = out["results"][1]
        assert old["fact"].startswith("Earlier value, replaced 2026-05-01: ")
        assert (old["superseded"], old["superseded_by"]) == (True, 2)
        assert old["superseded_at"].startswith("2026-05-01")


class TestTheRouter:
    @staticmethod
    async def _recall(rows: list[dict[str, Any]], query: str, limit: int) -> list[dict[str, Any]]:
        from robothor.memory import router

        with patch("robothor.memory.facts.search_facts", AsyncMock(return_value=rows)):
            out = await router.recall(query, tenant_id="test-tenant", limit=limit)
        return out["results"]

    @pytest.mark.asyncio
    async def test_a_recency_sort_keeps_the_earlier_row_after_its_current_one(self):
        head = _cur(5, "Bob visited Paris last week.", created_at=_NOW - dt.timedelta(days=3))
        current = _cur(2, "Alice moved to Denver.", created_at=_NOW - dt.timedelta(days=10))
        rows = place_superseded(
            [head, current], earlier={2: [_old(1, "Alice lives in Boston.", 2)]}
        )
        out = await self._recall(rows, "What happened last week with Alice?", 10)
        ids = [r["id"] for r in out]
        assert ids.index(1) == ids.index(2) + 1
        assert out[ids.index(1)]["superseded"] is True

    @pytest.mark.asyncio
    async def test_a_graph_only_current_row_keeps_its_earlier_row_after_it(self):
        head = _cur(5, "Bob visited Paris last week.")
        current = _cur(2, "Alice moved to Denver.", leg_ranks={"graph": 0})
        rows = place_superseded(
            [head, current], earlier={2: [_old(1, "Alice lives in Boston.", 2)]}
        )
        out = await self._recall(rows, "What happened last week with Alice?", 10)
        ids = [r["id"] for r in out]
        assert ids.index(1) == ids.index(2) + 1

    @pytest.mark.asyncio
    async def test_an_earlier_row_never_pushes_a_ranked_row_past_the_limit(self):
        current = _cur(2, "Alice moved to Denver.")
        many = [_cur(100 + i, f"Fact {i}.") for i in range(4)]
        rows = place_superseded(
            [current, *many], earlier={2: [_old(1, "Alice lives in Boston.", 2)]}
        )
        out = await self._recall(rows, "Where does Alice live", 5)
        ids = [r["id"] for r in out]
        assert [i for i in ids if i != 1] == [2, 100, 101, 102, 103]
        assert ids.index(1) == ids.index(2) + 1


class TestDisputedCorrection:
    @staticmethod
    def _pair():
        return [
            _cur(
                2,
                "Use a blue box.",
                conflict_open=True,
                conflict_with=1,
                dispute_source="staff",
                created_at=_WHEN,
            ),
            _cur(
                1,
                "Use yellow linen.",
                conflict_open=True,
                conflict_with=2,
                dispute_source="extraction",
            ),
        ]

    def test_packing_charges_for_dispute_labels_and_keeps_the_edit_first(self):
        from robothor.memory.recall import pack_rows, row_chars

        rows = self._pair()
        cap = len(row_text(rows[0]))
        assert [r["id"] for r in pack_rows(rows, cap)] == [2]
        assert sum(row_chars(r) for r in rows) == sum(len(row_text(r)) for r in rows)
        for limit in (cap - 2, cap, cap + 4, 1):
            assert sum(len(row_text(r)) for r in pack_rows(rows, limit)) <= limit

    @pytest.mark.asyncio
    async def test_a_rewritten_link_never_restores_the_extraction_to_a_settled_answer(self):
        from robothor.engine.tools.handlers.memory import _format_results
        from robothor.memory import router
        from robothor.memory.recall import pack_rows, row_chars

        earlier = _cur(1, "The box is under the bench.", previously_disputed=True)
        with patch("robothor.memory.facts.search_facts", AsyncMock(return_value=[earlier])):
            result = await router.recall("Where is the box now?", limit=1)
        rows = result["results"]
        receipt = _format_results(rows, result["query_class"])["results"][0]
        text = receipt["fact"]
        assert "current value unverified" in text.lower() and "under the bench" in text
        assert not receipt.get("conflict_with") and not receipt.get("conflict_open")
        assert len(text) == row_chars(rows[0])
        for limit in (1, len(text) - 1, len(text)):
            assert sum(len(row_text(r)) for r in pack_rows(rows, limit)) <= limit

    def test_too_little_room_for_the_correction_cannot_leave_only_the_extraction(self):
        from robothor.memory.recall import pack_rows

        edited, passive = self._pair()
        edited["fact_text"] = "The latest packing instruction. " * 20
        other = _cur(8, "Open the side door.")
        kept = pack_rows([other, edited, passive], 168)
        assert [row["id"] for row in kept] == [8]

    @pytest.mark.asyncio
    async def test_temporal_sort_preserves_the_confirmed_correction_and_labels(self):
        from robothor.engine.tools.handlers.memory import _format_results
        from robothor.memory import router

        with patch("robothor.memory.facts.search_facts", AsyncMock(return_value=self._pair())):
            result = await router.recall("Current packing instructions", limit=2)
        assert result["query_class"] == "temporal"
        formatted = _format_results(result["results"], "temporal")["results"]
        assert [row["id"] for row in formatted] == [2, 1]
        assert "Staff confirmed" in formatted[0]["fact"]
        assert "Chat extraction" in formatted[1]["fact"]
        assert all(row["conflict_open"] and "unresolved" in row["fact"] for row in formatted)
        assert all("metadata" not in row for row in formatted)


@pytest.mark.parametrize("metadata", ["unknown", ["not a mapping"], 1, None])
def test_invalid_dispute_metadata_cannot_authorize_a_promotion(metadata):
    from robothor.memory.facts import _current_dispute_row

    assert not _current_dispute_row({"is_active": True, "valid_now": True, "metadata": metadata})


@pytest.mark.asyncio
async def test_an_already_leading_correction_labels_both_dispute_sources():
    """Even when search already returned the correction first, label both sources."""
    from robothor.memory.facts import _place_missing_corrections
    from robothor.memory.recall import pack_rows, row_chars

    current = _cur(40, "Pack in the blue crate.", conflict_open=True, conflict_with=31)
    passive = _cur(31, "Use linen.", conflict_open=True, conflict_with=40)
    unrelated = _cur(8, "Bring a label.")
    rows = [current, unrelated, passive]
    before_scores = [(r["id"], r["relevance"]) for r in rows]
    live = {
        40: dict(
            current,
            is_active=True,
            valid_now=True,
            metadata={"operator_confirmed": True, "conflict_open": [31]},
        ),
        31: dict(
            passive,
            source_type="conversation",
            is_active=True,
            valid_now=True,
            metadata={"extraction": "conversation", "conflict_open": [40]},
        ),
    }
    result = await _place_missing_corrections(rows, live, [], "packing", "local", 3, set())
    assert [(r["id"], r["relevance"]) for r in result] == before_scores
    assert (
        row_text(result[0])
        == "Conflicting value, unresolved: Staff confirmed — Pack in the blue crate."
    )
    assert row_text(result[1]) == "Bring a label."
    assert row_text(result[2]) == "Conflicting value, unresolved: Chat extraction — Use linen."
    assert sum(map(row_chars, result)) == sum(len(row_text(r)) for r in result)
    # The temporal path can invert the pair later. It must still prefer the edit.
    repacked = pack_rows([passive, unrelated, current], None)
    assert [r["id"] for r in repacked] == [40, 8, 31]
    assert [r["id"] for r in pack_rows([unrelated, passive], None)] == [8]
