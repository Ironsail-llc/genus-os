"""JSON mode needs the word in an input message; registry rows keep their tools.

Two failures on models the client library's bundled catalog does not know:

1. OpenAI answers ``response_format: json_object`` with an error unless an
   INPUT message contains the word "json". A system or developer turn becomes
   ``instructions`` on the Responses path and does not count, so an agent whose
   user message is plain data failed every run. Every JSON-mode request now
   carries the word in its last user message unless one already has it.
2. With parameter dropping off, the library refuses ``tool_choice`` for an
   OpenAI reasoning model it cannot find in its catalog
   (``UnsupportedParamsError: ['tool_choice']``), although the registry knows
   the model takes tools. The registry now tells the library so.

Every agent run, a spawned sub-agent and a workflow agent step all build their
request in ``LLMClient._build_llm_kwargs``; the planner, verifier, compaction
and workflow LLM steps go through ``pooled_completion.acompletion``; other
auxiliary calls go through ``llm_call``. Each is covered here.
"""

from __future__ import annotations

from typing import Any

import litellm
import pytest

from robothor.engine import llm_client
from robothor.engine.llm_client import LLMClient, llm_call
from robothor.engine.model_registry import register_pricing_with_litellm, set_reasoning_effort

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "Look something up.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
JSON_MODELS = [
    "openai/gpt-6.2-sol",
    "openai/gpt-6.2-astra",
    "vertex_ai/gemini-4-hydrogen",
    "vertex_ai/gemini-3.8-flash",
    "openrouter/anthropic/claude-opus-4.7",
]


def _input_text(messages: list[dict[str, Any]]) -> str:
    """Text of the messages that count as input: user turns only."""
    parts: list[str] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(block.get("text", "") for block in content if isinstance(block, dict))
    return "\n".join(parts)


@pytest.fixture(autouse=True)
def _default_effort():
    set_reasoning_effort("medium")
    yield
    set_reasoning_effort("medium")


@pytest.fixture
def json_object():
    token = llm_client._response_format_var.set("json_object")
    yield
    llm_client._response_format_var.reset(token)


@pytest.fixture
def captured(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return litellm.ModelResponse(model=kwargs.get("model"))

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    return seen


# ─── JSON mode: the word reaches an input message ────────────────────


@pytest.mark.parametrize("model", JSON_MODELS)
def test_an_agent_request_in_json_mode_names_json_in_a_user_message(json_object, model):
    messages = [
        {"role": "system", "content": "You are an agent."},
        {"role": "user", "content": "Reply with {}."},
    ]
    kwargs = LLMClient._build_llm_kwargs(model, messages, TOOLS, 100, 0.3)
    assert kwargs["response_format"] == {"type": "json_object"}
    assert "json" in _input_text(kwargs["messages"]).lower()
    assert kwargs["messages"][-1]["role"] == "user"
    assert kwargs["messages"][-1]["content"].startswith("Reply with {}.")
    # The caller's history is not edited in place.
    assert messages[-1]["content"] == "Reply with {}."


def test_a_user_message_that_already_names_json_is_left_alone(json_object):
    messages = [{"role": "user", "content": "Answer as a JSON object: {}."}]
    kwargs = LLMClient._build_llm_kwargs("openai/gpt-6.2-sol", messages, [], 100, 0.3)
    users = [m for m in kwargs["messages"] if m["role"] == "user"]
    assert users == [{"role": "user", "content": "Answer as a JSON object: {}."}]


def test_an_earlier_user_message_that_names_json_is_enough(json_object):
    messages = [
        {"role": "user", "content": "Always answer in json."},
        {"role": "assistant", "content": "{}"},
        {"role": "user", "content": "Next item."},
    ]
    kwargs = LLMClient._build_llm_kwargs("openai/gpt-6.2-sol", messages, [], 100, 0.3)
    assert [m["content"] for m in kwargs["messages"] if m["role"] == "user"] == [
        "Always answer in json.",
        "Next item.",
    ]


def test_a_multimodal_user_message_gets_a_text_part(json_object):
    messages = [
        {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}],
        }
    ]
    kwargs = LLMClient._build_llm_kwargs("openai/gpt-6.2-sol", messages, [], 100, 0.3)
    assert "json" in _input_text(kwargs["messages"]).lower()
    assert kwargs["messages"][-1]["content"][0]["type"] == "image_url"


def test_text_mode_adds_nothing():
    messages = [{"role": "user", "content": "Reply with {}."}]
    kwargs = LLMClient._build_llm_kwargs("openai/gpt-6.2-sol", messages, [], 100, 0.3)
    assert "response_format" not in kwargs
    assert kwargs["messages"][-1] == {"role": "user", "content": "Reply with {}."}


async def test_llm_call_in_json_mode_names_json_in_a_user_message(captured):
    messages = [{"role": "user", "content": "Reply with {}."}]
    await llm_call(messages, model="openai/gpt-6.2-sol", json_mode=True)
    assert "json" in _input_text(captured[-1]["messages"]).lower()
    assert messages == [{"role": "user", "content": "Reply with {}."}]


async def test_pooled_completion_in_json_mode_names_json_in_a_user_message(captured):
    from robothor.engine.pooled_completion import acompletion

    await acompletion(
        model="openai/gpt-6.2-sol",
        messages=[{"role": "user", "content": "Reply with {}."}],
        response_format={"type": "json_object"},
    )
    assert "json" in _input_text(captured[-1]["messages"]).lower()


# ─── Tools on a registry row the catalog does not know ───────────────


@pytest.mark.parametrize(
    "model", ["openai/gpt-6.2-sol", "openai/gpt-6.2-astra", "openai/gpt-6-luna"]
)
def test_the_library_accepts_tool_choice_for_a_registry_row_without_drop_params(
    monkeypatch, json_object, model
):
    """Reproduces ``UnsupportedParamsError: ['tool_choice']`` with parameter
    dropping off, as a local stack runs, on the bundled catalog."""
    from litellm.utils import get_optional_params

    monkeypatch.setattr(litellm, "drop_params", False)
    monkeypatch.delenv("LITELLM_DROP_PARAMS", raising=False)
    register_pricing_with_litellm()
    kwargs = LLMClient._build_llm_kwargs(
        model, [{"role": "user", "content": "hi"}], TOOLS, 100, 0.3
    )
    passed = {
        k: kwargs[k]
        for k in ("tools", "tool_choice", "max_tokens", "reasoning_effort", "response_format")
        if k in kwargs
    }
    optional = get_optional_params(
        model=model.split("/", 1)[1], custom_llm_provider="openai", **passed
    )
    assert optional["tool_choice"] == "auto"
    assert optional["reasoning_effort"] == "medium"


@pytest.mark.parametrize("model", ["openai/gpt-6.2-sol", "openai/gpt-6.2-astra"])
@pytest.mark.parametrize("reduced", [False, True])
@pytest.mark.parametrize("effort", ["low", "medium", "high", "max"])
def test_tools_never_reach_an_openai_reasoning_row_without_an_effort(model, reduced, effort):
    """OpenAI refuses function tools on these models when ``reasoning_effort``
    is absent; every request the agent loop builds with tools carries one."""
    set_reasoning_effort(effort)
    for stream in (False, True):
        kwargs = LLMClient._build_llm_kwargs(
            model,
            [{"role": "user", "content": "hi"}],
            TOOLS,
            100,
            0.3,
            stream=stream,
            thinking_reduced=reduced,
        )
        assert kwargs["tools"] == TOOLS
        assert kwargs.get("reasoning_effort"), (stream, reduced, effort)
