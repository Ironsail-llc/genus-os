"""Tests for prompt hygiene, compaction preferred model, verifier skips, and prompt caching."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from robothor.engine import cache_layout
from robothor.engine.compaction import _summary_chain
from robothor.engine.llm_client import LLMClient, apply_service_tier
from robothor.engine.models import AgentConfig, TriggerType
from robothor.engine.output_validation import output_validation_scope
from robothor.engine.session import AgentSession
from robothor.engine.task_context import install_context, make_context
from robothor.engine.verifier import should_verify


class TestTaskContextHygiene:
    """task_context drops duplicate objective and omits recent_context until compaction."""

    def test_make_context_drops_duplicate_objective_field(self):
        record = make_context("Ship the release", [])
        assert record["request"] == "Ship the release"
        assert "objective" not in record

    def test_make_context_omits_recent_context_when_history_empty(self):
        record = make_context("Single shot task", [])
        assert "recent_context" not in record

    def test_wire_omits_recent_context_before_compaction(self):
        history = [
            {"role": "user", "content": "Earlier question about billing"},
            {"role": "assistant", "content": "Earlier answer about billing"},
        ]
        messages = [
            {"role": "system", "content": "You are an assistant."},
            *history,
            {"role": "user", "content": "Now check deployments"},
        ]
        install_context(messages, make_context("Now check deployments", history))
        wire = cache_layout.move_time_to_engine_turn(messages)
        engine_turn = wire[-2]["content"]
        assert "CURRENT TASK CONTEXT" in engine_turn
        assert "recent_context" not in engine_turn
        assert "Earlier question about billing" not in engine_turn

    def test_wire_keeps_recent_context_after_compaction(self):
        history = [
            {"role": "user", "content": "Earlier question about billing"},
            {"role": "assistant", "content": "Earlier answer about billing"},
        ]
        messages = [
            {"role": "system", "content": "You are an assistant."},
            {"role": "system", "content": "[RETAINED CONTEXT]\n- Billing checked"},
            {"role": "user", "content": "Now check deployments"},
        ]
        install_context(messages, make_context("Now check deployments", history))
        wire = cache_layout.move_time_to_engine_turn(messages)
        engine_turn = wire[-2]["content"]
        assert "recent_context" in engine_turn
        assert "Earlier question about billing" in engine_turn

    def test_wire_keeps_recent_context_after_summary_only_compaction(self):
        from robothor.engine.compaction import SUMMARY_MARKER

        history = [
            {"role": "user", "content": "Earlier question about billing"},
            {"role": "assistant", "content": "Earlier answer about billing"},
        ]
        messages = [
            {"role": "system", "content": "You are an assistant."},
            {"role": "user", "content": f"{SUMMARY_MARKER}\nBilling was discussed."},
            {"role": "user", "content": "Now check deployments"},
        ]
        install_context(messages, make_context("Now check deployments", history))
        wire = cache_layout.move_time_to_engine_turn(messages)
        engine_turn = wire[-2]["content"]
        assert "recent_context" in engine_turn
        assert "Earlier question about billing" in engine_turn


class TestCompactionPreferredModel:
    """model.compaction is used even when outside the primary fallback chain."""

    @pytest.mark.asyncio
    async def test_preferred_model_outside_chain_is_used_first(self):
        chain = await _summary_chain(
            models=["anthropic/claude-sonnet-4-6", "openai/gpt-5.1"],
            broken_models=set(),
            preferred_model="openai/gpt-5-mini",
        )
        assert chain[0] == "openai/gpt-5-mini"
        assert chain[1:] == ["anthropic/claude-sonnet-4-6", "openai/gpt-5.1"]

    @pytest.mark.asyncio
    async def test_broken_preferred_model_is_skipped(self):
        chain = await _summary_chain(
            models=["anthropic/claude-sonnet-4-6", "openai/gpt-5.1"],
            broken_models={"openai/gpt-5-mini"},
            preferred_model="openai/gpt-5-mini",
        )
        assert "openai/gpt-5-mini" not in chain
        assert chain[0] == "anthropic/claude-sonnet-4-6"


class TestVerifierSkipConditions:
    """Verifier skips all interactive triggers and runs with deterministic output validation."""

    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.TELEGRAM,
            TriggerType.WEBCHAT,
            TriggerType.CHANNEL,
            TriggerType.SLACK,
            TriggerType.IDE,
        ],
    )
    def test_skips_all_interactive_triggers(self, trigger: TriggerType):
        cfg = AgentConfig(id="chat-agent", name="Chat", verification_enabled=False)
        session = AgentSession("chat-agent")
        session.run.trigger_type = trigger
        route = SimpleNamespace(verification=True)
        assert should_verify(cfg, route, session=session) is False

    def test_skips_llm_verification_when_output_validation_scope_active(self):
        cfg = AgentConfig(id="wf-agent", name="WF", verification_enabled=True)
        session = AgentSession("wf-agent")
        session.run.trigger_type = TriggerType.WORKFLOW
        route = SimpleNamespace(verification=True)
        assert should_verify(cfg, route, session=session) is True
        with output_validation_scope(lambda run, text: None):
            assert should_verify(cfg, route, session=session) is False


def _mock_limits():
    m = MagicMock()
    m.max_input_tokens = 200_000
    m.supports_thinking = False
    m.default_output_tokens = 4096
    m.max_output_tokens = 16_384
    return m


class TestPromptCachingAndServiceTier:
    """OpenAI prompt_cache_key, flex service tier, Bedrock/Vertex Claude breakpoints, and 1h TTL."""

    def test_openai_direct_includes_prompt_cache_key(self):
        from robothor.engine.model_registry import set_prompt_cache_key

        set_prompt_cache_key("tenant-a", "worker-1")
        try:
            with (
                patch(
                    "robothor.engine.model_registry.get_model_limits", return_value=_mock_limits()
                ),
                patch("robothor.engine.model_registry.get_output_tokens", return_value=4096),
            ):
                kwargs = LLMClient._build_llm_kwargs(
                    "openai/gpt-5.1",
                    [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
                    [],
                    input_est=100,
                    temperature=0.2,
                )
            assert kwargs["prompt_cache_key"] == "tenant-a:worker-1"

            with (
                patch(
                    "robothor.engine.model_registry.get_model_limits", return_value=_mock_limits()
                ),
                patch("robothor.engine.model_registry.get_output_tokens", return_value=4096),
            ):
                anth_kwargs = LLMClient._build_llm_kwargs(
                    "anthropic/claude-sonnet-4-6",
                    [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
                    [],
                    input_est=100,
                    temperature=0.2,
                )
            assert "prompt_cache_key" not in anth_kwargs
        finally:
            set_prompt_cache_key("", "")

    def test_apply_service_tier_accepts_flex_on_openai_direct(self):
        from robothor.engine.model_registry import set_service_tier

        set_service_tier("flex")
        try:
            out = apply_service_tier("openai/gpt-5.1", {})
            assert out["service_tier"] == "flex"
            other = apply_service_tier("anthropic/claude-sonnet-4-6", {"service_tier": "flex"})
            assert "service_tier" not in other
        finally:
            set_service_tier("default")

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            ("anthropic/claude-sonnet-4-6", True),
            ("bedrock/anthropic.claude-sonnet-4-6-v1:0", True),
            ("vertex_ai/claude-sonnet-4-6@20260101", True),
            ("openai/gpt-5.1", False),
            ("openrouter/anthropic/claude-sonnet-4-6", False),
            ("vertex_ai/gemini-2.5-pro", False),
        ],
    )
    def test_has_explicit_breakpoints_covers_bedrock_and_vertex_claude(
        self, model: str, expected: bool
    ):
        assert cache_layout.has_explicit_breakpoints(model) is expected

    def test_anthropic_1h_cache_ttl_applied_when_configured(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_ANTHROPIC_CACHE_TTL", "1h")
        reset_settings()
        try:
            msgs = [
                {"role": "system", "content": "System instructions."},
                {"role": "user", "content": "Turn 1"},
                {"role": "assistant", "content": "Reply 1"},
                {"role": "user", "content": "Turn 2"},
                {"role": "assistant", "content": "Reply 2"},
                {"role": "user", "content": "Turn 3"},
            ]
            tools = [{"type": "function", "function": {"name": "t1", "parameters": {}}}]
            with (
                patch(
                    "robothor.engine.model_registry.get_model_limits", return_value=_mock_limits()
                ),
                patch("robothor.engine.model_registry.get_output_tokens", return_value=4096),
                patch("robothor.engine.model_registry.supports_cache_control", return_value=True),
            ):
                kwargs = LLMClient._build_llm_kwargs(
                    "anthropic/claude-sonnet-4-6",
                    msgs,
                    tools,
                    input_est=1000,
                    temperature=0.2,
                )
            dumped = json.dumps(kwargs)
            assert '"ttl": "1h"' in dumped
            assert kwargs["messages"][0]["content"][0]["cache_control"] == {
                "type": "ephemeral",
                "ttl": "1h",
            }
            assert kwargs["tools"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
        finally:
            monkeypatch.delenv("ROBOTHOR_ANTHROPIC_CACHE_TTL", raising=False)
            reset_settings()
