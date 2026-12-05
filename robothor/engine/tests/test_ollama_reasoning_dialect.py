"""Local Ollama models ask for reasoning in Ollama's dialect, not Anthropic's.

Switching main to ``ollama_chat/qwen4:35b-a3b`` (2026-12-04) was the first time
a local model carried ``supports_thinking=True``. Every other local row in the
registry returns ``{}`` from ``supports_thinking``, so the Anthropic-shaped
``thinking={"type": "enabled", "budget_tokens": N}`` block had never once been
built for the ollama route -- the bug was latent until now.

litellm's ollama route has no ``thinking`` param to receive it: it 400s before
the request leaves the process (``OllamaApiException - status_code: 400,
message={"error":"thinking: field required"}``), the primary fails, and the run
falls through to the fallback chain -- so the model the operator just chose to
run on never answers. The route does take ``reasoning_effort``, which litellm
maps onto Ollama's own ``think`` field: that is the switch that turns qwen4's
reasoning on.

These tests capture what actually reaches ``litellm.acompletion`` for the local
route, the same way ``test_openai_reasoning_params`` does for OpenAI.
"""

from __future__ import annotations

from typing import Any

import litellm
import pytest

from robothor.engine.llm_client import LLMClient, thinking_kwargs_for_call
from robothor.engine.model_registry import set_reasoning_effort

OLLAMA_THINKING = "ollama_chat/qwen4:35b-a3b"
OLLAMA_PLAIN = "ollama_chat/qwen3.8:27b"
MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _default_effort():
    set_reasoning_effort("medium")
    yield
    set_reasoning_effort("medium")


@pytest.fixture
def captured(monkeypatch) -> list[dict[str, Any]]:
    """A fake ``litellm.acompletion`` that records the kwargs it was handed."""
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return litellm.ModelResponse(model=kwargs.get("model"))

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    return seen


def _kwargs(model: str, *, temperature: float = 0.3) -> dict:
    return LLMClient._build_llm_kwargs(model, MESSAGES, [], 100, temperature)


def test_the_anthropic_thinking_block_never_reaches_the_ollama_route() -> None:
    """The 400 itself: no ``thinking`` key, at any effort rung."""
    for effort in ("low", "medium", "high", "max"):
        set_reasoning_effort(effort)
        assert "thinking" not in _kwargs(OLLAMA_THINKING), effort


def test_the_local_model_asks_for_reasoning_in_the_dialect_the_route_takes() -> None:
    assert _kwargs(OLLAMA_THINKING)["reasoning_effort"] == "medium"


def test_the_rungs_are_distinguishable_on_the_local_route() -> None:
    """The I3 regression, restated for ollama: every rung used to be one number."""
    seen = []
    for effort in ("low", "medium", "high"):
        set_reasoning_effort(effort)
        seen.append(_kwargs(OLLAMA_THINKING)["reasoning_effort"])
    assert len(set(seen)) == 3, seen


def test_a_local_model_that_does_not_reason_still_gets_nothing() -> None:
    """``supports_thinking=False`` rows are untouched by the ollama branch.

    The branch sits AFTER the flag's gate on purpose: firing first would switch
    reasoning on for qwen3.8:27b and qwen3:8b, which the registry deliberately
    registers as non-reasoning.
    """
    assert thinking_kwargs_for_call(OLLAMA_PLAIN, 8_192) == {}
    assert "reasoning_effort" not in _kwargs(OLLAMA_PLAIN)
    assert "thinking" not in _kwargs(OLLAMA_PLAIN)


def test_temperature_is_not_forced_to_one_for_a_local_model() -> None:
    """Only Anthropic's API demands temperature=1.0 alongside thinking."""
    assert _kwargs(OLLAMA_THINKING, temperature=0.3)["temperature"] == 0.3


def test_the_context_window_still_reaches_the_route() -> None:
    """``num_ctx`` is what keeps a 160,000-token window from being truncated."""
    assert _kwargs(OLLAMA_THINKING)["num_ctx"] == 160_000