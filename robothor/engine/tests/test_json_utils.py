"""Tests for shared LLM JSON parser and wired LLM response parsers."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class TestParseLlmJson:
    """Core parsing behaviour of parse_llm_json."""

    def test_plain_object_and_array(self):
        from robothor.engine.json_utils import parse_llm_json

        assert parse_llm_json('{"a": 1, "b": "two"}') == {"a": 1, "b": "two"}
        assert parse_llm_json('[1, 2, {"c": true}]') == [1, 2, {"c": True}]

    def test_strips_think_and_reasoning_tags(self):
        from robothor.engine.json_utils import parse_llm_json

        raw = '<think>\nLet me check the schema...\n{"draft": true}\n</think>\n{"result": "ok"}'
        assert parse_llm_json(raw) == {"result": "ok"}

        raw_thinking = "<THINKING>step 1</THINKING>\n[1, 2, 3]"
        assert parse_llm_json(raw_thinking) == [1, 2, 3]

        raw_reasoning = '<reasoning>brief note</reasoning>{"score": 0.9}'
        assert parse_llm_json(raw_reasoning) == {"score": 0.9}

    def test_strips_markdown_fences_with_and_without_prose(self):
        from robothor.engine.json_utils import parse_llm_json

        fenced = '```json\n{"passed": true, "confidence": 0.95}\n```'
        assert parse_llm_json(fenced) == {"passed": True, "confidence": 0.95}

        bare_fence = '```\n[{"fact": "Alice works at Acme"}]\n```'
        assert parse_llm_json(bare_fence) == [{"fact": "Alice works at Acme"}]

        prose_wrapped = (
            "Sure! Here is the structured output you requested:\n\n"
            '```json\n{"action": "allow", "reason": "verified"}\n```\n\n'
            "Let me know if you need anything else."
        )
        assert parse_llm_json(prose_wrapped) == {"action": "allow", "reason": "verified"}

    def test_think_plus_prose_plus_fence(self):
        from robothor.engine.json_utils import parse_llm_json

        raw = (
            "<think>Evaluating carefully.</think>\n"
            "Output:\n"
            '```json\n{"classification": "update", "reasoning": "newer date"}\n```\n'
            "Done."
        )
        assert parse_llm_json(raw) == {"classification": "update", "reasoning": "newer date"}

    def test_balanced_span_fallback_ignores_trailing_prose_braces(self):
        from robothor.engine.json_utils import parse_llm_json

        raw = 'Result: {"msg": "brace } inside string", "ok": true} (note: {not json})'
        assert parse_llm_json(raw) == {"msg": "brace } inside string", "ok": True}

    def test_balanced_array_span_fallback(self):
        from robothor.engine.json_utils import parse_llm_json

        raw = 'Extracted facts:\n[{"fact_text": "Bob likes coffee"}]\nEnd of list.'
        assert parse_llm_json(raw) == [{"fact_text": "Bob likes coffee"}]

    def test_skips_non_json_fence_before_json_fence(self):
        from robothor.engine.json_utils import parse_llm_json

        raw = '```text\nnot json\n```\n```json\n{"ok": 1}\n```'
        assert parse_llm_json(raw) == {"ok": 1}

    def test_invalid_or_empty_raises_json_decode_error(self):
        from robothor.engine.json_utils import parse_llm_json

        for bad in ("", "   ", "plain prose without json", "<think>only thoughts</think>", "{bad"):
            with pytest.raises(json.JSONDecodeError):
                parse_llm_json(bad)


def _mock_litellm_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
    )


def _fake_db_ctx(rows: list[dict]):
    cur = MagicMock()
    cur.fetchall.return_value = rows
    conn = MagicMock()
    conn.cursor.return_value = cur

    @contextmanager
    def _ctx():
        yield conn

    return _ctx


class TestWiredLlmCallersAcceptFencedAndThinkOutput:
    """Call sites that previously used raw json.loads() must handle fenced/think LLM output."""

    @pytest.mark.asyncio
    async def test_planner_generate_plan_handles_think_and_fences(self):
        from robothor.engine.planner import generate_plan

        fenced = (
            "<think>Planning steps.</think>\n"
            "```json\n"
            '{"difficulty": "simple", "estimated_steps": 2, "plan": [{"step": 1, "action": "Check inbox"}], "risks": [], "success_criteria": "Done"}\n'
            "```"
        )
        with patch(
            "robothor.engine.planner.pooled_acompletion",
            new=AsyncMock(return_value=_mock_litellm_response(fenced)),
        ):
            result = await generate_plan(
                message="Check inbox",
                tools=["list_messages"],
                models=["test/model"],
            )
        assert result.success is True
        assert result.difficulty == "simple"
        assert len(result.plan) == 1

    @pytest.mark.asyncio
    async def test_planner_replan_handles_fences(self):
        from robothor.engine.planner import PlanResult, replan

        original = PlanResult(success=True, difficulty="moderate", estimated_steps=3)
        fenced = (
            "Updated plan:\n```json\n"
            '{"difficulty": "moderate", "estimated_steps": 1, "plan": [{"step": 1, "action": "Retry"}], "risks": [], "success_criteria": "Recovered"}\n'
            "```"
        )
        with patch(
            "robothor.engine.planner.pooled_acompletion",
            new=AsyncMock(return_value=_mock_litellm_response(fenced)),
        ):
            result = await replan(
                original_plan=original,
                completed_steps=[],
                failure_reason="timeout",
                tools=["list_messages"],
                models=["test/model"],
            )
        assert result.success is True
        assert result.success_criteria == "Recovered"

    @pytest.mark.asyncio
    async def test_verifier_verify_output_handles_fenced_prose(self):
        from robothor.engine.verifier import verify_output

        fenced = (
            "<think>Checking output.</think>\n"
            '```json\n{"passed": false, "confidence": 0.9, "issues": ["missing summary"], "suggestions": ["add summary"]}\n```\n'
            "Done."
        )
        with patch(
            "robothor.engine.verifier.pooled_acompletion",
            new=AsyncMock(return_value=_mock_litellm_response(fenced)),
        ):
            result = await verify_output(
                output_text="All systems healthy.",
                criteria="Must include summary",
                error_count=0,
                model="test/model",
            )
        assert result.passed is False
        assert result.confidence == 0.9
        assert result.issues == ["missing summary"]

    @pytest.mark.asyncio
    async def test_compaction_extract_facts_handles_fenced_json(self):
        from robothor.engine.compaction import extract_facts

        fenced = (
            "```json\n"
            '{"facts": [{"fact": "Alice approved budget", "category": "decision", "entities": ["Alice"]}]}\n'
            "```"
        )
        with patch(
            "robothor.engine.compaction.pooled_acompletion",
            new=AsyncMock(return_value=_mock_litellm_response(fenced)),
        ):
            facts = await extract_facts(
                [{"role": "user", "content": "Alice approved budget"}],
                model="test/model",
            )
        assert len(facts) == 1
        assert facts[0].fact == "Alice approved budget"

    @pytest.mark.asyncio
    async def test_hook_registry_agent_hook_handles_fenced_json(self):
        from robothor.engine.hook_registry import (
            HookAction,
            HookContext,
            HookEvent,
            HookRegistry,
            LifecycleHook,
        )

        registry = HookRegistry()
        hook = LifecycleHook(
            event=HookEvent.PRE_TOOL_USE,
            handler_type="agent",
            handler="reviewer-agent",
        )
        fake_run = SimpleNamespace(
            output_text='```json\n{"action": "block", "reason": "policy check"}\n```'
        )
        fake_runner = MagicMock()
        fake_runner.execute = AsyncMock(return_value=fake_run)
        with patch(
            "robothor.engine.tools.handlers.spawn.get_runner",
            return_value=fake_runner,
        ):
            res = await registry._run_agent(
                hook,
                HookContext(event=HookEvent.PRE_TOOL_USE, tool_name="exec"),
            )
        assert res.action == HookAction.BLOCK
        assert res.reason == "policy check"

    @pytest.mark.asyncio
    async def test_memory_conflicts_handles_fenced_json(self):
        from robothor.memory.conflicts import classify_relationship

        fenced = (
            "<think>Comparing facts.</think>\n"
            '```json\n{"classification": "update", "reasoning": "newer value"}\n```'
        )
        with patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)):
            res = await classify_relationship("Alice moved to Austin", "Alice lives in Boston")
        assert res["classification"] == "update"

    @pytest.mark.asyncio
    async def test_memory_entities_handles_fenced_json(self):
        from robothor.memory.entities import extract_entities

        fenced = (
            '```json\n{"entities": [{"name": "Alice", "type": "person"}], "relations": []}\n```'
        )
        with patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)):
            res = await extract_entities("Alice leads the platform team.")
        assert len(res["entities"]) == 1
        assert res["entities"][0]["name"] == "Alice"

    @pytest.mark.asyncio
    async def test_memory_episodes_handles_fenced_json(self):
        from datetime import UTC, datetime

        from robothor.memory.episodes import _summarize_cluster

        fenced = (
            '```json\n{"title": "Deploy review", "summary": "Reviewed deployment checklist."}\n```'
        )
        now = datetime.now(UTC)
        cluster = [
            {"fact_text": "Checked release notes", "created_at": now},
            {"fact_text": "Verified health", "created_at": now},
        ]
        with patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)):
            title, summary = await _summarize_cluster(cluster)
        assert title == "Deploy review"
        assert summary == "Reviewed deployment checklist."

    @pytest.mark.asyncio
    async def test_memory_intents_handles_fenced_json(self):
        from robothor.memory.intents import infer_intents_from_facts

        fenced = (
            "<think>Inferring goals.</think>\n"
            '```json\n[{"title": "Keep CI green", "description": "Always pass tests", "horizon": "ongoing", "confidence": 0.9}]\n```'
        )
        rows = [{"fact_text": "Always keep CI green before merging"}]
        with (
            patch("robothor.memory.intents.get_connection", new=_fake_db_ctx(rows)),
            patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)),
            patch(
                "robothor.memory.intents.upsert_intent", new=AsyncMock(return_value=42)
            ) as mock_upsert,
        ):
            created = await infer_intents_from_facts(tenant_id="test-tenant")
        assert created == [42]
        mock_upsert.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_memory_lifecycle_importance_handles_fenced_json(self):
        from robothor.memory.lifecycle import judge_importance

        fenced = '```json\n{"score": 0.85, "reason": "operational rule"}\n```'
        with patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)):
            score = await judge_importance("Team standup moves to 10am")
        assert score == pytest.approx(0.85)

    @pytest.mark.asyncio
    async def test_memory_preferences_handles_fenced_json(self):
        from robothor.memory.preferences import extract_preferences_from_facts

        fenced = '```json\n{"preference": "Prefers concise updates", "applies": true}\n```'
        rows = [{"id": 1, "fact_text": "User prefers concise updates"}]
        with (
            patch("robothor.memory.preferences.get_connection", new=_fake_db_ctx(rows)),
            patch("robothor.memory.preferences._load_preferences", return_value=[]),
            patch("robothor.memory.preferences._save_preferences") as mock_save,
            patch("robothor.memory.generation.generate", new=AsyncMock(return_value=fenced)),
        ):
            stats = await extract_preferences_from_facts(tenant_id="test-tenant")
        assert stats["new"] == 1
        mock_save.assert_called_once()
