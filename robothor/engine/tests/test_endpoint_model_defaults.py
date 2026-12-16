"""Per-model request defaults on an inference endpoint (``model_defaults``).

An operator sets how a model is called once, on the endpoint that serves it,
and every agent using that model gets it. Precedence: a temperature the agent
manifest sets explicitly wins over the endpoint's default, which wins over the
engine's built-in default. Every wire assertion here reads the JSON body a
local stub server received, because kwargs handed to litellm can still be
dropped on the way out.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.engine.config import manifest_to_agent_config
from robothor.engine.endpoints import get_endpoints, reset_endpoints_cache
from robothor.engine.llm_client import LLMClient, llm_call
from robothor.engine.pooled_completion import acompletion as pooled_acompletion
from robothor.engine.tests.runtime_fixtures import PROMPT, FixtureGateway
from robothor.engine.tests.stub_openai_server import StubOpenAIServer
from robothor.engine.tests.test_runner import runner  # noqa: F401

TUNED = "endpoint/gw/tuned-model"
OTHER_TUNED = "endpoint/gw/second-tuned"
HOSTED = "endpoint/gw/hosted-model"

THINKING = {
    "temperature": 1.0,
    "top_p": 0.95,
    "top_k": 20,
    "min_p": 0.0,
    "repetition_penalty": 1.0,
    "chat_template_kwargs": {"reasoning_effort": "medium", "preserve_thinking": True},
}
THINKING_OFF = {
    "temperature": 0.7,
    "top_p": 0.8,
    "top_k": 20,
    "presence_penalty": 1.5,
    # Thinking stays off on a reduced call whatever the block says.
    "chat_template_kwargs": {"enable_thinking": True},
}
SECOND = {"thinking": {"temperature": 0.6, "top_k": 40}}

MESSAGES = [{"role": "user", "content": "Say hello."}]


def _endpoint(base_url: str, *, defaults: Any = None, dialect: str = "qwen_template") -> str:
    spec: dict[str, Any] = {
        "id": "gw",
        "base_url": base_url,
        "locality": "local",
        "models": ["tuned-model", "second-tuned", "hosted-model"],
        "reasoning_dialect": dialect,
    }
    if defaults is not None:
        spec["model_defaults"] = defaults
    return json.dumps([spec])


DEFAULTS = {
    "tuned-model": {"thinking": THINKING, "thinking_off": THINKING_OFF},
    "second-tuned": SECOND,
}


@pytest.fixture
def stub(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MIN", 0.0)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MAX", 0.0)
    with StubOpenAIServer() as server:
        yield server
    reset_endpoints_cache()


def _configure(monkeypatch, stub: StubOpenAIServer, **kwargs: Any) -> None:
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _endpoint(stub.base_url, **kwargs))
    reset_endpoints_cache()


async def _agent_call(
    models: list[str], *, temperature: float | None, streamed: bool = False
) -> None:
    client = LLMClient()
    if streamed:

        async def on_content(_text: str) -> None:
            return None

        await client._call_llm_streaming(
            MESSAGES, models, [], on_content, broken_models=set(), temperature=temperature
        )
    else:
        await client._call_llm(MESSAGES, models, [], broken_models=set(), temperature=temperature)


def _sampling(body: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "temperature",
        "top_p",
        "top_k",
        "min_p",
        "presence_penalty",
        "frequency_penalty",
        "repetition_penalty",
        "chat_template_kwargs",
    )
    return {k: body[k] for k in keys if k in body}


# ─── Parsing ──────────────────────────────────────────────────────────


class TestParsing:
    def test_endpoint_carries_its_model_defaults(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        spec = get_endpoints()["gw"]
        assert spec.model_defaults["tuned-model"]["thinking"] == THINKING
        assert spec.model_defaults["tuned-model"]["thinking_off"] == THINKING_OFF
        assert spec.model_defaults["second-tuned"] == SECOND

    def test_no_block_means_no_defaults(self, monkeypatch, stub):
        _configure(monkeypatch, stub)
        assert not get_endpoints()["gw"].model_defaults

    @pytest.mark.parametrize(
        "bad",
        [
            {"thinking": {"temperature": "hot"}},
            {"thinking": {"temperature": True}},
            {"thinking": {"top_k": None}},
            {"thinking": {"stop": ["x"]}},
            {"thinking": {"chat_template_kwargs": ["enable_thinking"]}},
            {"thinking": ["temperature", 1.0]},
            {"sometimes": {"temperature": 1.0}},
            "fast",
        ],
    )
    def test_a_bad_model_block_warns_and_is_ignored(self, monkeypatch, stub, caplog, bad):
        _configure(monkeypatch, stub, defaults={"tuned-model": bad, "second-tuned": SECOND})
        with caplog.at_level(logging.WARNING, logger="robothor.engine.endpoints"):
            spec = get_endpoints()["gw"]
        assert "tuned-model" not in spec.model_defaults
        assert spec.model_defaults["second-tuned"] == SECOND
        assert any("model_defaults" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("bad", ["fast", ["tuned-model"], 3])
    def test_a_bad_block_leaves_the_endpoint_running(self, monkeypatch, stub, caplog, bad):
        _configure(monkeypatch, stub, defaults=bad)
        with caplog.at_level(logging.WARNING, logger="robothor.engine.endpoints"):
            spec = get_endpoints()["gw"]
        assert not spec.model_defaults
        assert spec.models == ("tuned-model", "second-tuned", "hosted-model")
        assert any("model_defaults" in r.getMessage() for r in caplog.records)


# ─── The agent path: LLMClient, streamed and not ──────────────────────


@pytest.mark.parametrize("streamed", [False, True])
class TestAgentCalls:
    async def test_unset_temperature_takes_the_endpoints_thinking_defaults(
        self, monkeypatch, stub, streamed
    ):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await _agent_call([TUNED], temperature=None, streamed=streamed)
        body = stub.bodies[-1]
        assert body["model"] == "tuned-model"
        assert _sampling(body) == {
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "repetition_penalty": 1.0,
            "chat_template_kwargs": {
                "enable_thinking": True,
                "reasoning_effort": "medium",
                "preserve_thinking": True,
            },
        }

    async def test_an_explicit_temperature_wins_and_the_rest_still_applies(
        self, monkeypatch, stub, streamed
    ):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await _agent_call([TUNED], temperature=0.3, streamed=streamed)
        body = stub.bodies[-1]
        assert body["temperature"] == 0.3
        assert body["top_p"] == 0.95 and body["top_k"] == 20

    async def test_other_models_on_the_endpoint_are_byte_identical(
        self, monkeypatch, stub, streamed
    ):
        _configure(monkeypatch, stub)
        await _agent_call([HOSTED], temperature=None, streamed=streamed)
        without_block = stub.bodies[-1]
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await _agent_call([HOSTED], temperature=None, streamed=streamed)
        with_block = stub.bodies[-1]
        assert json.dumps(with_block) == json.dumps(without_block)
        assert with_block["temperature"] == 0.3
        assert "top_k" not in with_block

    async def test_without_a_block_unset_is_the_engine_default(self, monkeypatch, stub, streamed):
        _configure(monkeypatch, stub)
        await _agent_call([TUNED], temperature=0.3, streamed=streamed)
        explicit = stub.bodies[-1]
        await _agent_call([TUNED], temperature=None, streamed=streamed)
        assert json.dumps(stub.bodies[-1]) == json.dumps(explicit)

    async def test_each_fallback_model_gets_its_own_defaults(self, monkeypatch, stub, streamed):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        stub.fail("tuned-model", 400)
        await _agent_call([TUNED, OTHER_TUNED, HOSTED], temperature=None, streamed=streamed)
        by_model: dict[str, dict[str, Any]] = {}
        for body in stub.bodies:
            by_model.setdefault(body["model"], _sampling(body))
        assert by_model["tuned-model"]["temperature"] == 1.0
        assert by_model["tuned-model"]["top_k"] == 20
        assert by_model["second-tuned"] == {
            "temperature": 0.6,
            "top_k": 40,
            "chat_template_kwargs": {"enable_thinking": True},
        }
        assert "hosted-model" not in by_model


class TestReducedCalls:
    def test_a_reduced_call_takes_thinking_off_and_keeps_thinking_off(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        kwargs = LLMClient._build_llm_kwargs(TUNED, MESSAGES, [], 100, None, thinking_reduced=True)
        assert kwargs["temperature"] == 0.7
        assert kwargs["top_p"] == 0.8
        assert kwargs["presence_penalty"] == 1.5
        assert kwargs["extra_body"]["top_k"] == 20
        assert kwargs["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}

    def test_openai_dialect_merges_template_kwargs_and_keeps_its_effort(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS, dialect="openai")
        thinking = LLMClient._build_llm_kwargs(TUNED, MESSAGES, [], 100, None)
        assert thinking["extra_body"]["chat_template_kwargs"] == THINKING["chat_template_kwargs"]
        reduced = LLMClient._build_llm_kwargs(TUNED, MESSAGES, [], 100, None, thinking_reduced=True)
        assert reduced["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}


# ─── Helpers outside the agent loop ───────────────────────────────────


class TestHelpers:
    async def test_llm_call_without_a_temperature_takes_the_endpoint_default(
        self, monkeypatch, stub
    ):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await llm_call(MESSAGES, model=[TUNED])
        assert _sampling(stub.bodies[-1])["temperature"] == 1.0
        assert stub.bodies[-1]["top_k"] == 20

    async def test_llm_call_with_a_temperature_keeps_it(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await llm_call(MESSAGES, model=[TUNED], temperature=0.1)
        assert stub.bodies[-1]["temperature"] == 0.1
        assert stub.bodies[-1]["top_k"] == 20

    async def test_llm_call_fallback_gets_the_next_models_defaults(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        stub.fail("tuned-model", 400)
        await llm_call(MESSAGES, model=[TUNED, OTHER_TUNED])
        assert stub.bodies[-1]["model"] == "second-tuned"
        assert stub.bodies[-1]["temperature"] == 0.6
        assert stub.bodies[-1]["top_k"] == 40

    async def test_pooled_completion_adds_the_endpoint_defaults(self, monkeypatch, stub):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        await pooled_acompletion(model=TUNED, messages=MESSAGES, temperature=0.1)
        body = stub.bodies[-1]
        assert body["temperature"] == 0.1
        assert body["top_k"] == 20 and body["min_p"] == 0.0
        assert body["chat_template_kwargs"]["reasoning_effort"] == "medium"


# ─── The manifest: explicit versus unset ──────────────────────────────


class TestManifest:
    def test_a_manifest_without_temperature_leaves_it_unset(self):
        assert manifest_to_agent_config({"id": "bare", "model": {}}).temperature is None

    def test_a_manifest_temperature_is_explicit_even_at_the_engine_default(self):
        config = manifest_to_agent_config({"id": "set", "model": {"temperature": 0.3}})
        assert config.temperature == 0.3

    @pytest.mark.usefixtures("_mock_run_persistence")
    @pytest.mark.parametrize(("manifest", "wire"), [(None, 1.0), (0.3, 0.3)])
    async def test_a_run_sends_the_manifest_value_or_the_endpoint_default(
        self, request, monkeypatch, stub, sample_agent_config, manifest, wire
    ):
        _configure(monkeypatch, stub, defaults=DEFAULTS)
        engine = request.getfixturevalue("runner")
        gateway = FixtureGateway("fixture")
        sample_agent_config.model_primary = TUNED
        sample_agent_config.model_fallbacks = []
        sample_agent_config.task_protocol = False
        sample_agent_config.temperature = manifest
        engine.registry.build_for_agent.return_value = gateway.schemas
        engine.registry.get_tool_names.return_value = ["record"]
        engine.registry.execute = AsyncMock()
        await engine.execute("test-agent", PROMPT, agent_config=sample_agent_config)
        assert stub.bodies
        assert all(body["temperature"] == wire for body in stub.bodies)
        assert all(body["top_k"] == 20 for body in stub.bodies)
