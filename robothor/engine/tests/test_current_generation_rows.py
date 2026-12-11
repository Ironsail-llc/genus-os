"""Registry rows for GPT-6.2 Astra and the Gemini 4 models.

A manifest that names a model the registry does not carry is warned about at
validation, sized at the 128K fallback and priced from a guess. None of these
five is in litellm's bundled catalog, so each needs a curated row, under the id
a manifest names and under the bare id the provider reports back.

The request shape follows the rows already in use: the OpenAI model gets the
GPT-6.2 Sol shape (``reasoning_effort``, no ``temperature``, no ``thinking``);
the Gemini 4 models get the Gemini 3.8 Flash shape (tools, ``tool_choice`` and
``response_format`` through, no reasoning parameter, the model's own default
thinking level). Gemini 4 Argon and Carbon ignore sampling parameters, so they
are sent none.
"""

from __future__ import annotations

import logging
from typing import Any

import litellm
import pytest

from robothor.engine import llm_client, model_registry
from robothor.engine.config_schema import validate_manifest
from robothor.engine.llm_client import (
    LLMClient,
    is_openai_reasoning_model,
    llm_call,
    short_answer_kwargs,
)
from robothor.engine.model_registry import (
    _MODEL_REGISTRY,
    get_model_limits,
    list_models,
    set_reasoning_effort,
    supports_cache_control,
)

ASTRA = "openai/gpt-6.2-astra"
HYDROGEN = "vertex_ai/gemini-4-hydrogen"
NEON = "vertex_ai/gemini-4-neon"
ARGON = "vertex_ai/gemini-4-argon"
CARBON = "vertex_ai/gemini-4-carbon"
GEMINI_4 = [HYDROGEN, NEON, ARGON, CARBON]
NEW_IDS = [ASTRA, *GEMINI_4]


def _bare(model_id: str) -> str:
    return model_id.split("/", 1)[1]


ALL_IDS = [*NEW_IDS, *(_bare(m) for m in NEW_IDS)]

#: (max input, max output, input, output, cached input) per token, from the
#: providers' published pricing pages (standard tier; Vertex global endpoint).
PUBLISHED = {
    ASTRA: (272_000, 128_000, 8e-06, 4e-05, 4e-07),
    HYDROGEN: (1_048_576, 65_536, 1.5e-06, 7.5e-06, 7.5e-08),
    NEON: (1_048_576, 65_536, 3e-06, 1.5e-05, 1.5e-07),
    ARGON: (1_048_576, 32_768, 4e-06, 2e-05, 2e-07),
    CARBON: (1_048_576, 32_768, 4e-06, 2e-05, 2e-07),
}

MESSAGES = [{"role": "user", "content": "hi"}]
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


@pytest.fixture(autouse=True)
def _default_effort():
    set_reasoning_effort("medium")
    yield
    set_reasoning_effort("medium")


@pytest.fixture
def captured(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return litellm.ModelResponse(model=kwargs.get("model"))

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    return seen


@pytest.fixture
def json_object():
    token = llm_client._response_format_var.set("json_object")
    yield
    llm_client._response_format_var.reset(token)


async def _sent(model: str, captured: list[dict[str, Any]]) -> dict[str, Any]:
    kwargs = LLMClient._build_llm_kwargs(model, MESSAGES, TOOLS, 100, 0.3)
    await LLMClient()._call_with_image_fallback(model=model, messages=MESSAGES, kwargs=kwargs)
    sent = dict(captured[-1])
    sent.pop("messages")
    sent.pop("timeout")
    return sent


# ─── Registry: limits and price, under every id ──────────────────────


@pytest.mark.parametrize("model_id", ALL_IDS)
def test_each_id_has_a_curated_row_and_no_fallback(model_id, caplog):
    with caplog.at_level(logging.WARNING, logger="robothor.engine.model_registry"):
        limits = get_model_limits(model_id)
    assert model_id in _MODEL_REGISTRY
    assert limits is not model_registry._FALLBACK
    assert "Unknown model" not in caplog.text


@pytest.mark.parametrize("model_id", NEW_IDS)
def test_each_row_carries_the_published_limits_and_prices(model_id):
    limits = get_model_limits(model_id)
    got = (
        limits.max_input_tokens,
        limits.max_output_tokens,
        limits.input_cost_per_token,
        limits.output_cost_per_token,
        limits.cache_read_cost_per_token,
    )
    assert got == pytest.approx(PUBLISHED[model_id])
    assert limits.default_output_tokens <= limits.max_output_tokens
    assert limits.accepts_images


@pytest.mark.parametrize("model_id", NEW_IDS)
def test_the_bare_id_is_the_same_row(model_id):
    assert get_model_limits(_bare(model_id)) == get_model_limits(model_id)


@pytest.mark.parametrize("model_id", ALL_IDS)
def test_a_response_under_each_id_is_priced(model_id):
    assert LLMClient()._calculate_cost(model_id, 1_000, 100) > 0


def test_astra_prices_its_priority_lane_at_twice_the_standard_rate():
    assert get_model_limits(ASTRA).priority_cost_multiplier == 2.0


@pytest.mark.parametrize("model_id", NEW_IDS)
def test_each_new_row_is_offered_as_current(model_id):
    listed = {row.model_id: row.status for row in list_models()}
    assert listed.get(model_id) == "current"


# ─── Manifest validation ─────────────────────────────────────────────


@pytest.mark.parametrize("model_id", NEW_IDS)
def test_a_manifest_naming_the_id_validates(model_id):
    data = {
        "id": "example-agent",
        "model": {"primary": model_id, "fallbacks": [m for m in NEW_IDS if m != model_id]},
    }
    warnings = validate_manifest(data)
    assert not any("model registry" in w for w in warnings), warnings


# ─── Request shape: GPT-6.2 Astra ────────────────────────────────────


@pytest.mark.parametrize("model", [ASTRA, _bare(ASTRA)])
async def test_astra_gets_reasoning_effort_and_no_temperature_or_thinking(captured, model):
    assert await _sent(model, captured) == {
        "model": model,
        "max_tokens": 16_384,
        "tools": TOOLS,
        "tool_choice": "auto",
        "reasoning_effort": "medium",
    }
    assert is_openai_reasoning_model(model)


async def test_astra_keeps_json_object(captured, json_object):
    sent = await _sent(ASTRA, captured)
    assert sent["response_format"] == {"type": "json_object"}
    assert sent["tool_choice"] == "auto"


# ─── Request shape: Gemini 4 ─────────────────────────────────────────


@pytest.mark.parametrize("model", [HYDROGEN, NEON])
async def test_gemini_4_with_sampling_gets_the_flash_shape(captured, json_object, model):
    assert await _sent(model, captured) == {
        "model": model,
        "max_tokens": 16_384,
        "tools": TOOLS,
        "tool_choice": "auto",
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }


@pytest.mark.parametrize("model", [ARGON, CARBON, _bare(ARGON), _bare(CARBON)])
async def test_gemini_4_that_ignores_sampling_is_sent_no_temperature(captured, json_object, model):
    assert await _sent(model, captured) == {
        "model": model,
        "max_tokens": 16_384,
        "tools": TOOLS,
        "tool_choice": "auto",
        "response_format": {"type": "json_object"},
    }


@pytest.mark.parametrize("model", [ARGON, CARBON])
async def test_auxiliary_calls_send_argon_and_carbon_no_temperature(captured, model):
    await llm_call(MESSAGES, model=model, temperature=0.1)
    assert "temperature" not in captured[-1]

    from robothor.engine.pooled_completion import acompletion

    await acompletion(model=model, messages=MESSAGES, temperature=0.1)
    assert "temperature" not in captured[-1]


@pytest.mark.parametrize("model", [HYDROGEN, NEON])
async def test_auxiliary_calls_keep_temperature_for_hydrogen_and_neon(captured, model):
    await llm_call(MESSAGES, model=model, temperature=0.1)
    assert captured[-1]["temperature"] == 0.1


@pytest.mark.parametrize("model", GEMINI_4)
def test_litellm_carries_tools_and_json_to_vertex(json_object, model):
    """What the engine builds survives litellm's Vertex translation: no
    parameter is refused, ``tool_choice`` and the JSON mode reach the request,
    and nothing turns on a thinking configuration the engine did not ask for."""
    from litellm.utils import get_optional_params

    kwargs = LLMClient._build_llm_kwargs(model, MESSAGES, TOOLS, 100, 0.3)
    passed = {
        k: kwargs[k]
        for k in ("tools", "tool_choice", "temperature", "max_tokens", "response_format")
        if k in kwargs
    }
    optional = get_optional_params(model=_bare(model), custom_llm_provider="vertex_ai", **passed)
    assert optional["tool_choice"] == {"functionCallingConfig": {"mode": "AUTO"}}
    assert optional["response_mime_type"] == "application/json"
    assert "thinkingConfig" not in optional


@pytest.mark.parametrize("model", GEMINI_4)
def test_gemini_4_rows_get_no_cache_marker_and_short_answer_headroom(model):
    assert supports_cache_control(model) is False
    assert get_model_limits(model).supports_thinking is False
    kwargs = short_answer_kwargs(model, 300)
    assert kwargs == {"max_tokens": 300 + llm_client.REASONING_ANSWER_HEADROOM}


# ─── Existing chains are untouched ───────────────────────────────────


def test_an_existing_manifest_keeps_its_chain(tmp_path, monkeypatch):
    import yaml

    import robothor.engine.config as config_mod

    monkeypatch.setattr(config_mod, "last_resort_model", lambda: "")
    manifest_dir = tmp_path / "docs" / "agents"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "example-agent.yaml").write_text(
        yaml.dump(
            {
                "id": "example-agent",
                "name": "Example agent",
                "model": {
                    "primary": "openai/gpt-6.2-sol",
                    "fallbacks": ["vertex_ai/gemini-3.8-flash"],
                },
            }
        )
    )
    config_mod.reset_defaults_cache()
    config = config_mod.load_agent_config("example-agent", manifest_dir)
    assert config is not None
    assert (config.model_primary, config.model_fallbacks) == (
        "openai/gpt-6.2-sol",
        ["vertex_ai/gemini-3.8-flash"],
    )
