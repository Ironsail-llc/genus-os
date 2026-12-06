"""Tests for Qwen4 262K registration and Ollama reasoning dialect hygiene."""

from __future__ import annotations

import pytest

from robothor.engine.llm_client import LLMClient, thinking_kwargs_for_call
from robothor.engine.model_registry import (
    get_model_limits,
    image_capability,
    set_reasoning_effort,
)


@pytest.fixture(autouse=True)
def _reset_reasoning_effort():
    set_reasoning_effort("medium")
    yield
    set_reasoning_effort("medium")


def test_qwen4_ollama_is_registered_with_262k_and_multimodal():
    limits = get_model_limits("ollama_chat/qwen4:35b-a3b")
    assert limits.max_input_tokens == 262_144
    assert limits.max_output_tokens == 32_768
    assert limits.supports_thinking is True
    assert limits.accepts_images is True
    assert limits.ttft_hint_ms == 2000
    assert image_capability("ollama_chat/qwen4:35b-a3b") == "accepts"


def test_ollama_chat_thinking_model_emits_reasoning_effort_not_anthropic_thinking():
    set_reasoning_effort("medium")
    tk = thinking_kwargs_for_call("ollama_chat/qwen4:35b-a3b", 8192)
    assert tk == {"reasoning_effort": "medium"}
    assert "thinking" not in tk

    tk_reduced = thinking_kwargs_for_call("ollama_chat/qwen4:35b-a3b", 8192, reduced=True)
    assert tk_reduced == {"reasoning_effort": "low"}
    assert "thinking" not in tk_reduced


def test_ollama_chat_qwen4_build_llm_kwargs_preserves_residency_and_uses_reasoning_effort():
    set_reasoning_effort("high")
    kwargs = LLMClient._build_llm_kwargs(
        "ollama_chat/qwen4:35b-a3b",
        [{"role": "user", "content": "Solve 2+2"}],
        [],
        100,
        0.3,
    )
    assert kwargs["reasoning_effort"] == "high"
    assert "thinking" not in kwargs
    assert kwargs["num_ctx"] == 262_144
    assert "keep_alive" in kwargs
