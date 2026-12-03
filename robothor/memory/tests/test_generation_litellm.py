"""Tests for LiteLLM (pooled_acompletion) provider in robothor.memory.generation."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.memory import generation


def _fake_litellm_response(content: str, finish_reason: str = "stop") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, reasoning=None),
                finish_reason=finish_reason,
            )
        ]
    )


class TestLiteLLMMemoryGeneration:
    @pytest.mark.asyncio
    async def test_litellm_provider_routes_through_pooled_acompletion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(generation.PROVIDER_ENV, "litellm")
        monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "vertex_ai/gemini-2.5-flash")
        monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

        mock_pool = AsyncMock(
            return_value=_fake_litellm_response('{"items": [{"fact_text": "Alice ships"}]}')
        )
        with patch("robothor.engine.pooled_completion.acompletion", mock_pool):
            out = await generation.generate(
                prompt="Alice ships code daily.",
                system="Extract facts.",
                temperature=0.1,
                max_tokens=512,
                think=False,
                format={"type": "array"},
            )

        assert out == '[{"fact_text": "Alice ships"}]'
        mock_pool.assert_awaited_once()
        kwargs = mock_pool.await_args.kwargs
        assert kwargs["model"] == "vertex_ai/gemini-2.5-flash"
        assert kwargs["response_format"]["type"] == "json_schema"
        assert kwargs["response_format"]["json_schema"]["strict"] is False
        assert kwargs["response_format"]["json_schema"]["schema"]["type"] == "object"
        # Non-OpenRouter providers must not receive OpenRouter-specific reasoning extra_body
        assert "extra_body" not in kwargs

    @pytest.mark.asyncio
    async def test_litellm_provider_retries_429_before_falling_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(generation.PROVIDER_ENV, "litellm")
        monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "vertex_ai/gemini-2.5-flash")
        monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

        class _RateLimitError(RuntimeError):
            status_code = 429

        mock_pool = AsyncMock(
            side_effect=[_RateLimitError("429"), _fake_litellm_response("recovered")]
        )
        with (
            patch("robothor.engine.pooled_completion.acompletion", mock_pool),
            patch("robothor.memory.generation.asyncio.sleep", new_callable=AsyncMock),
        ):
            out = await generation.chat([{"role": "user", "content": "hi"}], think=False)

        assert out == "recovered"
        assert mock_pool.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [500, 502, 504])
    async def test_litellm_provider_retries_transient_5xx_before_falling_back(
        self, monkeypatch: pytest.MonkeyPatch, status: int
    ) -> None:
        monkeypatch.setenv(generation.PROVIDER_ENV, "litellm")
        monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "vertex_ai/gemini-2.5-flash")
        monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

        class _GatewayError(RuntimeError):
            status_code = status

        mock_pool = AsyncMock(
            side_effect=[_GatewayError(str(status)), _fake_litellm_response("recovered")]
        )
        with (
            patch("robothor.engine.pooled_completion.acompletion", mock_pool),
            patch("robothor.memory.generation.asyncio.sleep", new_callable=AsyncMock),
        ):
            out = await generation.chat([{"role": "user", "content": "hi"}], think=False)

        assert out == "recovered"
        assert mock_pool.await_count == 2

    @pytest.mark.asyncio
    async def test_litellm_provider_uses_fleet_fast_tier_when_remote_model_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(generation.PROVIDER_ENV, "litellm")
        monkeypatch.delenv(generation.REMOTE_MODEL_ENV, raising=False)
        monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

        mock_pool = AsyncMock(return_value=_fake_litellm_response("<think>hmm</think>ok"))
        with (
            patch("robothor.engine.pooled_completion.acompletion", mock_pool),
            patch(
                "robothor.engine.model_tiers.resolve_tier_model",
                return_value="openai/gpt-4o-mini",
            ),
        ):
            out = await generation.chat(
                [{"role": "user", "content": "Say ok"}],
                max_tokens=64,
                think=False,
            )

        assert out == "ok"
        assert mock_pool.await_args.kwargs["model"] == "openai/gpt-4o-mini"

    @pytest.mark.asyncio
    async def test_litellm_provider_falls_back_to_ollama_on_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(generation.PROVIDER_ENV, "litellm")
        monkeypatch.setenv(generation.REMOTE_MODEL_ENV, "vertex_ai/gemini-2.5-flash")
        monkeypatch.setenv(generation.MIN_INTERVAL_ENV, "0")

        mock_pool = AsyncMock(side_effect=RuntimeError("provider unavailable"))
        mock_ollama = AsyncMock(return_value="local fallback reply")
        with (
            patch("robothor.engine.pooled_completion.acompletion", mock_pool),
            patch("robothor.memory.generation.ollama.chat", mock_ollama),
            patch("robothor.memory.generation._note_fallback", new_callable=AsyncMock),
        ):
            out = await generation.chat([{"role": "user", "content": "hello"}], think=False)

        assert out == "local fallback reply"
        mock_ollama.assert_awaited_once()
