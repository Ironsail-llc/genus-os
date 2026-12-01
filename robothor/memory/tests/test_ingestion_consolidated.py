"""Consolidated memory ingestion: the graph comes from the extraction itself,
and an obvious duplicate is skipped without a model call."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import robothor.memory.write_path as wp
from robothor.memory import conflicts, entities, facts
from robothor.memory.graph_schema import Origin


def _context() -> wp.WriteContext:
    return wp.WriteContext(
        tenant_id="test-tenant",
        source_channel="cli",
        content_type="conversation",
        origin=Origin.AGENT_GENERATED,
    )


class TestJointFactEntityExtraction:
    def test_parse_extraction_response_reads_entity_details_and_relation_type(self) -> None:
        """A model answering in the older joint shape (``entity_details``,
        ``relation_type``) still yields typed mentions and relations."""
        raw = json.dumps(
            [
                {
                    "fact_text": "Alice leads the Nimbus platform at Acme Corp.",
                    "category": "project",
                    "entities": ["Alice", "Nimbus", "Acme Corp"],
                    "entity_details": [
                        {"name": "Alice", "type": "person"},
                        {"name": "Nimbus", "type": "project"},
                        {"name": "Acme Corp", "type": "organization"},
                    ],
                    "relations": [
                        {"source": "Alice", "target": "Nimbus", "relation_type": "leads"},
                        {"source": "Nimbus", "target": "Acme Corp", "relation_type": "part_of"},
                    ],
                    "confidence": 0.95,
                }
            ]
        )
        parsed = facts.parse_extraction_response(raw)
        assert len(parsed) == 1
        assert parsed[0]["mentions"] == [
            {"surface_form": "Alice", "entity_type": "person"},
            {"surface_form": "Nimbus", "entity_type": "project"},
            {"surface_form": "Acme Corp", "entity_type": "organization"},
        ]
        assert parsed[0]["relations"] == [
            {"source": "Alice", "relation": "leads", "target": "Nimbus"},
            {"source": "Nimbus", "relation": "part_of", "target": "Acme Corp"},
        ]

    @pytest.mark.asyncio
    async def test_the_graph_is_written_from_the_extraction_without_a_second_model_call(
        self,
    ) -> None:
        extracted = [
            {
                "fact_text": "Alice leads the Nimbus platform at Acme Corp.",
                "category": "project",
                "mentions": [
                    {"surface_form": "Alice", "entity_type": "person"},
                    {"surface_form": "Nimbus", "entity_type": "project"},
                ],
                "relations": [{"source": "Alice", "relation": "leads", "target": "Nimbus"}],
                "confidence": 0.95,
            },
            {
                "fact_text": "Bob was overruled by an operator.",
                "category": "project",
                "mentions": [{"surface_form": "Bob", "entity_type": "person"}],
                "relations": [],
                "confidence": 0.9,
            },
        ]
        results = [
            {"action": "stored", "new_id": 11},
            {"action": "kept_confirmed", "new_id": 22, "existing_id": 1},
        ]
        mock_batch = AsyncMock()
        graph = MagicMock(return_value={"mentions_written": 2, "relations_stored": 1})
        with (
            patch.object(wp, "resolve_and_store", new=AsyncMock(side_effect=results)),
            patch.object(wp, "_write_graph", new=graph),
            patch.object(wp, "_embed", new=AsyncMock(return_value=[[0.0], [0.0]])),
            patch.object(entities, "extract_entities_batch", mock_batch),
        ):
            res = await wp.write_facts(
                extracted, source_content="Alice leads Nimbus.", context=_context()
            )

        mock_batch.assert_not_awaited()
        # Only Alice's stored fact (id 11) reaches the graph: the fact kept
        # under an operator-confirmed one is excluded.
        assert [c.args[1] for c in graph.call_args_list] == [11]
        assert graph.call_args.args[2]["relations"] == extracted[0]["relations"]
        assert res["mentions_written"] == 2
        assert res["relations_stored"] == 1

    @pytest.mark.asyncio
    async def test_a_fact_without_mentions_is_written_beside_one_with_them(self) -> None:
        extracted = [
            {
                "fact_text": "Alice leads the Nimbus platform at Acme Corp.",
                "category": "project",
                "mentions": [{"surface_form": "Alice", "entity_type": "person"}],
                "relations": [],
                "confidence": 0.95,
            },
            {
                "fact_text": "Carol manages release engineering for Acme Corp.",
                "category": "project",
                "confidence": 0.9,
            },
        ]
        results = [{"action": "stored", "new_id": 101}, {"action": "stored", "new_id": 102}]
        mock_batch = AsyncMock()
        graph = MagicMock(return_value={"mentions_written": 1, "relations_stored": 0})
        with (
            patch.object(wp, "resolve_and_store", new=AsyncMock(side_effect=results)),
            patch.object(wp, "_write_graph", new=graph),
            patch.object(wp, "_embed", new=AsyncMock(return_value=[[0.0], [0.0]])),
            patch.object(entities, "extract_entities_batch", mock_batch),
        ):
            res = await wp.write_facts(extracted, source_content="Team update", context=_context())

        mock_batch.assert_not_awaited()
        assert [c.args[1] for c in graph.call_args_list] == [101, 102]
        assert res["fact_ids"] == [101, 102]
        assert res["mentions_written"] == 2


class TestDuplicateShortCircuit:
    @pytest.mark.asyncio
    async def test_exact_normalized_text_skips_classify_relationship(self) -> None:
        existing = {
            "id": 10,
            "fact_text": "Alice prefers morning standups at 9 AM.",
            "category": "preference",
            "similarity": 0.88,
        }
        mock_classify = AsyncMock()
        with (
            patch.object(
                conflicts, "find_similar_facts", new_callable=AsyncMock, return_value=[existing]
            ),
            patch.object(conflicts, "classify_relationship", mock_classify),
            patch.object(conflicts, "record_conflict_decision"),
        ):
            res = await conflicts.resolve_and_store(
                fact={
                    "fact_text": "  alice prefers morning standups at 9 am. ",
                    "category": "personal",
                    "entities": ["Alice"],
                    "confidence": 0.9,
                },
                source_content="...",
                source_type="conversation",
            )

        mock_classify.assert_not_awaited()
        assert res["action"] == "skipped"

    @pytest.mark.asyncio
    async def test_high_cosine_cross_category_skips_classify_when_numbers_match(self) -> None:
        existing = {
            "id": 11,
            "fact_text": "Alice prefers dark mode in the dashboard.",
            "category": "preference",
            "similarity": 0.96,
        }
        mock_classify = AsyncMock()
        with (
            patch.object(
                conflicts, "find_similar_facts", new_callable=AsyncMock, return_value=[existing]
            ),
            patch.object(conflicts, "classify_relationship", mock_classify),
            patch.object(conflicts, "record_conflict_decision"),
        ):
            res = await conflicts.resolve_and_store(
                fact={
                    "fact_text": "Alice likes using dark mode in the dashboard.",
                    "category": "personal",
                    "entities": ["Alice"],
                    "confidence": 0.9,
                },
                source_content="...",
                source_type="conversation",
            )

        mock_classify.assert_not_awaited()
        assert res["action"] == "skipped"

    @pytest.mark.asyncio
    async def test_high_cosine_with_number_change_still_calls_classify_relationship(self) -> None:
        existing = {
            "id": 12,
            "fact_text": "Monthly budget is $100.",
            "category": "decision",
            "similarity": 0.98,
        }
        mock_classify = AsyncMock(
            return_value={"classification": "update", "reasoning": "budget changed"}
        )
        with (
            patch.object(
                conflicts, "find_similar_facts", new_callable=AsyncMock, return_value=[existing]
            ),
            patch.object(conflicts, "classify_relationship", mock_classify),
            patch.object(conflicts, "store_fact", new_callable=AsyncMock, return_value=99),
            patch.object(conflicts, "supersede_with_validity", MagicMock()),
            patch.object(conflicts, "record_conflict_decision"),
            patch.object(conflicts, "is_operator_confirmed", return_value=False),
        ):
            res = await conflicts.resolve_and_store(
                fact={
                    "fact_text": "Monthly budget is $150.",
                    "category": "project",
                    "entities": ["Budget"],
                    "confidence": 0.9,
                },
                source_content="...",
                source_type="conversation",
            )

        mock_classify.assert_awaited_once()
        assert res["action"] == "superseded"

    @pytest.mark.asyncio
    async def test_high_cosine_with_negation_change_still_calls_classify_relationship(self) -> None:
        existing = {
            "id": 15,
            "fact_text": "Alice approved the vendor contract.",
            "category": "decision",
            "similarity": 0.96,
        }
        mock_classify = AsyncMock(
            return_value={"classification": "contradiction", "reasoning": "negated"}
        )
        with (
            patch.object(
                conflicts, "find_similar_facts", new_callable=AsyncMock, return_value=[existing]
            ),
            patch.object(conflicts, "classify_relationship", mock_classify),
            patch.object(conflicts, "store_fact", new_callable=AsyncMock, return_value=105),
            patch.object(conflicts, "_mark_conflicts", MagicMock()) as mark,
            patch.object(conflicts, "record_conflict_decision"),
            patch.object(conflicts, "is_operator_confirmed", return_value=False),
        ):
            res = await conflicts.resolve_and_store(
                fact={
                    "fact_text": "Alice has not approved the vendor contract.",
                    "category": "project",
                    "entities": ["Alice"],
                    "confidence": 0.9,
                },
                source_content="...",
                source_type="conversation",
            )

        mock_classify.assert_awaited_once()
        # Two claims that cannot both hold, and nothing says which is current:
        # both stay active and the conflict is marked. Only an update closes.
        assert res["action"] == "stored"
        assert res["classification"] == "contradiction"
        mark.assert_called_once()

    @pytest.mark.asyncio
    async def test_high_cosine_with_a_different_name_still_calls_classify_relationship(
        self,
    ) -> None:
        existing = {
            "id": 16,
            "fact_text": "The release review is run with Bob every sprint.",
            "category": "project",
            "entities": ["Bob"],
            "similarity": 0.97,
        }
        mock_classify = AsyncMock(
            return_value={"classification": "update", "reasoning": "reviewer changed"}
        )
        with (
            patch.object(
                conflicts, "find_similar_facts", new_callable=AsyncMock, return_value=[existing]
            ),
            patch.object(conflicts, "classify_relationship", mock_classify),
            patch.object(conflicts, "store_fact", new_callable=AsyncMock, return_value=106),
            patch.object(conflicts, "supersede_with_validity", MagicMock()),
            patch.object(conflicts, "record_conflict_decision"),
            patch.object(conflicts, "is_operator_confirmed", return_value=False),
            patch.object(conflicts, "_same_resolved_entity", return_value=True),
        ):
            res = await conflicts.resolve_and_store(
                fact={
                    "fact_text": "The release review is run with Carol every sprint.",
                    "category": "decision",
                    "entities": ["Carol"],
                    "confidence": 0.9,
                },
                source_content="...",
                source_type="conversation",
            )

        mock_classify.assert_awaited_once()
        assert res["action"] != "skipped"
