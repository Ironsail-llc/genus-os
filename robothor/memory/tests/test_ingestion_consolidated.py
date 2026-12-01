"""Tests for consolidated memory ingestion (joint entities/relations + duplicate short-circuit)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.memory import conflicts, facts, ingestion


class TestJointFactEntityExtraction:
    def test_parse_extraction_response_preserves_joint_entity_details_and_relations(self) -> None:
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
        assert len(parsed[0]["entity_details"]) == 3
        assert len(parsed[0]["relations"]) == 2
        assert parsed[0]["relations"][0]["relation_type"] == "leads"

    @pytest.mark.asyncio
    async def test_ingest_content_stores_joint_graph_without_extra_llm_batch_call(self) -> None:
        extracted = [
            {
                "fact_text": "Alice leads the Nimbus platform at Acme Corp.",
                "category": "project",
                "entities": ["Alice", "Nimbus"],
                "entity_details": [
                    {"name": "Alice", "type": "person"},
                    {"name": "Nimbus", "type": "project"},
                ],
                "relations": [{"source": "Alice", "target": "Nimbus", "relation_type": "leads"}],
                "confidence": 0.95,
            },
            {
                "fact_text": "Bob was overruled by an operator.",
                "category": "project",
                "entities": ["Bob"],
                "entity_details": [{"name": "Bob", "type": "person"}],
                "relations": [],
                "confidence": 0.9,
            },
        ]
        mock_batch = AsyncMock(return_value={"entities_stored": 0, "relations_stored": 0})
        mock_store_joint = AsyncMock(return_value={"entities_stored": 2, "relations_stored": 1})

        async def fake_resolve(fact, **_kw):
            if "Bob" in fact["fact_text"]:
                return {"action": "kept_confirmed", "new_id": 22, "existing_id": 1}
            return {"action": "stored", "new_id": 11}

        with (
            patch.object(
                ingestion, "extract_facts", new_callable=AsyncMock, return_value=extracted
            ),
            patch.object(ingestion, "resolve_and_store", side_effect=fake_resolve),
            patch.object(ingestion, "extract_entities_batch", mock_batch),
            patch.object(ingestion, "store_joint_entities_and_relations", mock_store_joint),
            patch.object(ingestion, "_set_source_channel"),
            patch("robothor.memory.vault._vault_populate_enabled", return_value=False),
        ):
            res = await ingestion.ingest_content("Alice leads Nimbus.", "cli", "conversation")

        mock_batch.assert_not_awaited()
        mock_store_joint.assert_awaited_once()
        # Only Alice's stored fact (id 11) passed — Bob's kept_confirmed fact excluded
        stored_pairs = mock_store_joint.await_args.args[0]
        assert [fid for fid, _ in stored_pairs] == [11]
        assert res["entities_stored"] == 2
        assert res["relations_stored"] == 1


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
    async def test_mixed_batch_runs_joint_and_batch_fallback_without_dropping_facts(self) -> None:
        extracted = [
            {
                "fact_text": "Alice leads the Nimbus platform at Acme Corp.",
                "category": "project",
                "entities": ["Alice", "Nimbus"],
                "entity_details": [{"name": "Alice", "type": "person"}],
                "relations": [],
                "confidence": 0.95,
            },
            {
                "fact_text": "Carol manages release engineering for Acme Corp.",
                "category": "project",
                "entities": ["Carol", "Acme Corp"],
                "confidence": 0.9,
            },
        ]
        mock_batch = AsyncMock(return_value={"entities_stored": 2, "relations_stored": 1})
        mock_store_joint = AsyncMock(return_value={"entities_stored": 1, "relations_stored": 0})
        ids = iter([101, 102])

        with (
            patch.object(
                ingestion, "extract_facts", new_callable=AsyncMock, return_value=extracted
            ),
            patch.object(
                ingestion,
                "resolve_and_store",
                side_effect=lambda **_kw: {"action": "stored", "new_id": next(ids)},
            ),
            patch.object(ingestion, "extract_entities_batch", mock_batch),
            patch.object(ingestion, "store_joint_entities_and_relations", mock_store_joint),
            patch.object(ingestion, "_set_source_channel"),
            patch("robothor.memory.vault._vault_populate_enabled", return_value=False),
        ):
            res = await ingestion.ingest_content("Team update", "cli", "conversation")

        assert [fid for fid, _ in mock_store_joint.await_args.args[0]] == [101]
        assert mock_batch.await_args.args[0] == [102]
        assert res["entities_stored"] == 3
        assert res["relations_stored"] == 1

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
            patch.object(conflicts, "supersede_with_validity", MagicMock()),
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
        assert res["action"] == "superseded"
