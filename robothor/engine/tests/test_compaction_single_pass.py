"""Tests for single-pass compaction (combined summary + fact extraction)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine.compaction import (
    RETAINED_CONTEXT_MARKER,
    SUMMARY_MARKER,
    compact,
    summarize_and_extract,
)

MODEL = "test/model-fast"


def _make_response(content: str) -> MagicMock:
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    resp.choices[0].message.reasoning = None
    return resp


class TestSinglePassCompaction:
    @pytest.mark.asyncio
    async def test_summarize_and_extract_parses_fenced_json(self) -> None:
        payload = {
            "summary": "Alice reviewed the database schema and picked PostgreSQL with pgvector for vector recall.",
            "facts": [
                {
                    "category": "decision",
                    "text": "Selected PostgreSQL with pgvector",
                    "priority": 5,
                },
                {"category": "file_path", "text": "Edited robothor/memory/facts.py", "priority": 4},
            ],
        }
        fenced = f"```json\n{json.dumps(payload)}\n```"
        mock_acomp = AsyncMock(return_value=_make_response(fenced))
        with patch("robothor.engine.compaction.pooled_acompletion", mock_acomp):
            summary, facts = await summarize_and_extract("", "user: pick a db", [MODEL])

        assert "PostgreSQL" in summary
        assert len(facts) == 2
        assert facts[0].category == "decision"
        assert facts[0].text == "Selected PostgreSQL with pgvector"
        assert mock_acomp.await_count == 1

    @pytest.mark.asyncio
    async def test_compact_makes_one_llm_call_per_chunk_for_summary_and_facts(self) -> None:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "System prompt."},
            *[
                {
                    "role": "user" if i % 2 == 0 else "assistant",
                    "content": f"Turn {i}: " + ("detailed work on Acme migration " * 12),
                }
                for i in range(28)
            ],
        ]
        combined_payload = json.dumps(
            {
                "summary": (
                    "The team completed phases 1 through 4 of the Acme migration, verified schema "
                    "compatibility on staging, and recorded the remaining cutover checklist items."
                ),
                "facts": [
                    {"category": "decision", "text": "Cutover runs at 04:00 UTC", "priority": 5}
                ],
            }
        )
        mock_acomp = AsyncMock(return_value=_make_response(combined_payload))
        with patch("robothor.engine.compaction.pooled_acompletion", mock_acomp):
            res = await compact(messages, models=[MODEL], threshold=100, drain_to=100)

        # Single LLM call instead of 2 (update_summary + extract_facts)
        assert mock_acomp.await_count == 1
        assert len(res.facts_extracted) == 1
        assert res.facts_extracted[0].text == "Cutover runs at 04:00 UTC"
        assert any(RETAINED_CONTEXT_MARKER in str(m.get("content", "")) for m in res.messages)
        assert any(SUMMARY_MARKER in str(m.get("content", "")) for m in res.messages)
