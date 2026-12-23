"""An endpoint with its own address is called on ``/v1/chat/completions`` only.

litellm moves a GPT-5.4-or-later call to ``/v1/responses`` once it carries
function tools and a thinking level, and the engine always sends a level. OpenAI
serves that path; a gateway that serves chat completions only answers 404, so
the model behind it failed for every agent with tools. The engine's default
temperature stopped the same calls earlier still: litellm refuses it beside a
level, unless it is set to drop what a model does not take.

Every assertion reads what a local server received, or what was about to leave
for OpenAI's own address.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest

from robothor.engine.endpoints import reset_endpoints_cache
from robothor.engine.llm_client import LLMClient, llm_call
from robothor.engine.model_registry import set_reasoning_effort
from robothor.engine.pooled_completion import acompletion as pooled_acompletion
from robothor.engine.tests.runtime_fixtures import PROMPT, FixtureGateway
from robothor.engine.tests.stub_openai_server import StubOpenAIServer
from robothor.engine.tests.test_runner import runner  # noqa: F401

CHAT = "/v1/chat/completions"
GPT = "endpoint/own/gpt-6.2-sol"
MESSAGES = [{"role": "user", "content": "Store the report."}]
TOOLS = FixtureGateway("fixture").schemas
TOOL_CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "record", "arguments": '{"key":"report","value":"delivered"}'},
}
ASKS_FOR_THE_TOOL = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}

#: Addresses of OpenAI and of Azure OpenAI (commercial, US government, regional), by the
#: endpoint id they have here.
THEIR_OWN = {
    "openai": "https://us.api.openai.com/v1",
    "azure": "https://example.openai.azure.com/openai/v1",
    "azure-services": "https://example.cognitiveservices.azure.com/openai/v1",
    "azure-foundry": "https://example.services.ai.azure.com/openai/v1",
    "azure-region": "https://eastus.api.cognitive.microsoft.com/openai/v1",
    "gov": "https://example.openai.azure.us/openai/v1",
    "gov-services": "https://example.cognitiveservices.azure.us/openai/v1",
    "gov-foundry": "https://example.services.ai.azure.us/openai/v1",
    "gov-region": "https://virginia.api.cognitive.microsoft.us/openai/v1",
}


def _endpoints(own_address: str) -> str:
    def spec(name: str, base_url: str, *models: str, **more: Any) -> dict[str, Any]:
        return {
            "id": name,
            "base_url": base_url,
            "locality": "self_hosted_cloud",
            "supports_thinking": True,
            "models": list(models),
            **more,
        }

    own = ("gpt-6.2-sol", "gpt-5.5-pro", "gpt-5.4", "gpt-5.1", "gpt-4o", "house-model")
    return json.dumps(
        [
            spec("own", own_address, *own, "responses/gpt-6.2-sol", "openai/gpt-6.2-sol"),
            spec("library", own_address, "openai/gpt-6.2-sol", protocol="litellm"),
            spec("machine", "https://gateway.eastus.cloudapp.azure.com/v1", "gpt-6.2-sol"),
            *(spec(name, address, "gpt-6.2-sol") for name, address in THEIR_OWN.items()),
        ]
    )


@pytest.fixture
def server(monkeypatch):
    """A server for chat completions only, with litellm as it is out of the box."""
    monkeypatch.setattr(litellm, "drop_params", False)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MIN", 0.0)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MAX", 0.0)
    set_reasoning_effort("medium")
    with StubOpenAIServer() as stub:
        monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", _endpoints(stub.base_url))
        reset_endpoints_cache()
        yield stub
    reset_endpoints_cache()
    set_reasoning_effort("medium")


@pytest.fixture
def outgoing(monkeypatch, server):
    """Address and body of every request, caught before it leaves."""
    monkeypatch.setattr(litellm, "drop_params", True)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key")
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    left: list[tuple[str, dict[str, Any]]] = []

    async def caught(_client, req, **_kwargs):
        left.append((str(req.url), json.loads(await req.aread())))
        return httpx.Response(404, request=req, json={"error": {"message": "caught"}})

    monkeypatch.setattr(httpx.AsyncClient, "send", caught)
    return left


async def _turn(model: str, tools: Any, *, streamed: bool = False) -> Any:
    client = LLMClient()
    if streamed:

        async def on_content(_text: str) -> None:
            return None

        return await client._call_llm_streaming(
            MESSAGES, [model], tools, on_content, broken_models=set()
        )
    return await client._call_llm(MESSAGES, [model], tools, broken_models=set())


def _parameters(body: dict[str, Any]) -> dict[str, Any]:
    """The body without its messages, its tools and what streaming adds."""
    aside = {"messages", "model", "tools", "tool_choice", "stream", "stream_options"}
    return {k: v for k, v in body.items() if k not in aside}


# ─── A GPT model on an endpoint's own address ─────────────────────────


@pytest.mark.parametrize("drop_params", [False, True], ids=["as-shipped", "drop-params"])
@pytest.mark.parametrize("streamed", [False, True], ids=["whole", "streamed"])
@pytest.mark.parametrize(
    "model",
    [
        GPT,
        "endpoint/own/gpt-5.4",
        "endpoint/own/openai/gpt-6.2-sol",
        "endpoint/library/openai/gpt-6.2-sol",
    ],
)
async def test_a_turn_with_tools_keeps_its_path_its_tools_and_its_level(
    monkeypatch, server, model, streamed, drop_params
):
    monkeypatch.setattr(litellm, "drop_params", drop_params)
    set_reasoning_effort("high")
    server.queue(ASKS_FOR_THE_TOOL)

    response = await _turn(model, TOOLS, streamed=streamed)

    assert server.paths == [CHAT]
    body = server.bodies[0]
    assert body["tools"] == TOOLS
    assert bool(body.get("stream")) is streamed
    assert _parameters(body) == {"max_completion_tokens": 8192, "reasoning_effort": "high"}
    assert response.choices[0].message.tool_calls[0].function.name == "record"


async def test_a_model_the_library_calls_on_responses_only_stays_on_chat_too(monkeypatch, server):
    monkeypatch.setattr(litellm, "drop_params", True)
    await _turn("endpoint/own/gpt-5.5-pro", TOOLS)
    assert server.paths == [CHAT]
    assert server.bodies[0]["tools"] == TOOLS


async def test_the_second_try_after_a_thought_without_an_answer_sends_the_lower_level(server):
    server.queue(
        {"role": "assistant", "content": None, "reasoning_content": "Still thinking."},
        ASKS_FOR_THE_TOOL,
    )
    response = await _turn(GPT, TOOLS)
    assert server.paths == [CHAT, CHAT]
    assert [body["reasoning_effort"] for body in server.bodies] == ["medium", "low"]
    assert server.bodies[1]["tools"] == TOOLS
    assert response.choices[0].message.tool_calls


async def test_the_calls_around_the_loop_reach_the_model_too(server):
    """Planner, verifier and compaction pass a temperature; compaction also a level."""
    await pooled_acompletion(model=GPT, messages=MESSAGES, temperature=0.1, max_tokens=300)
    await pooled_acompletion(
        model=GPT, messages=MESSAGES, temperature=0.1, max_tokens=300, reasoning_effort="low"
    )
    await llm_call(MESSAGES, model=[GPT], temperature=0.1, max_tokens=300)
    assert server.paths == [CHAT] * 3
    assert [_parameters(body) for body in server.bodies] == [
        {"max_completion_tokens": 300, "reasoning_effort": "medium"},
        {"max_completion_tokens": 300, "reasoning_effort": "low"},
        {"max_completion_tokens": 300, "reasoning_effort": "medium"},
    ]


@pytest.mark.usefixtures("_mock_run_persistence")
@pytest.mark.parametrize(
    ("streamed", "drop_params"),
    [(False, True), (True, False)],
    ids=["whole-drop-params", "streamed-as-shipped"],
)
async def test_the_fallback_finishes_the_run_when_the_first_model_is_down(
    request, monkeypatch, server, sample_agent_config, streamed, drop_params
):
    monkeypatch.setattr(litellm, "drop_params", drop_params)
    engine = request.getfixturevalue("runner")
    gateway = FixtureGateway("fixture")
    sample_agent_config.model_primary = "endpoint/own/house-model"
    sample_agent_config.model_fallbacks = [GPT]
    sample_agent_config.temperature = None
    sample_agent_config.task_protocol = False
    sample_agent_config.tools_allowed = ["record"]
    engine.registry.build_for_agent.return_value = gateway.schemas
    engine.registry.get_tool_names.return_value = ["record"]

    async def dispatch(name, args, **kwargs):
        return await gateway.invoke("fixture", name, args)

    async def on_content(_text: str) -> None:
        return None

    engine.registry.execute = AsyncMock(side_effect=dispatch)
    server.fail("house-model", 503)
    server.queue(ASKS_FOR_THE_TOOL, {"role": "assistant", "content": "Stored and verified."})

    run = await engine.execute(
        "test-agent",
        PROMPT,
        agent_config=sample_agent_config,
        on_content=on_content if streamed else None,
    )

    assert str(run.status) == "completed", run.error_message
    assert run.output_text == "Stored and verified."
    assert gateway.writes == 1
    assert set(server.paths) == {CHAT}
    answered = [body for body in server.bodies if body["model"] == "gpt-6.2-sol"]
    assert len(answered) >= 2
    assert all(body["tools"] and body["reasoning_effort"] == "medium" for body in answered)


# ─── What stays as it was ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "tools", "parameters"),
    [
        (
            "house-model",
            TOOLS,
            {"temperature": 0.3, "max_tokens": 8192, "reasoning_effort": "medium"},
        ),
        ("gpt-4o", TOOLS, {"temperature": 0.3, "max_tokens": 8192}),
        ("gpt-5.1", TOOLS, {"max_completion_tokens": 8192, "reasoning_effort": "medium"}),
        ("gpt-5.4", [], {"max_completion_tokens": 8192, "reasoning_effort": "medium"}),
    ],
)
async def test_every_other_request_is_the_same(monkeypatch, server, model, tools, parameters):
    monkeypatch.setattr(litellm, "drop_params", True)
    await _turn(f"endpoint/own/{model}", tools)
    assert server.paths == [CHAT]
    assert _parameters(server.bodies[0]) == parameters


async def test_a_model_listed_by_its_responses_name_is_called_there(monkeypatch, server):
    monkeypatch.setattr(litellm, "drop_params", True)
    await _turn("endpoint/own/responses/gpt-6.2-sol", TOOLS)
    assert set(server.paths) == {"/v1/responses"}


@pytest.mark.parametrize(
    ("model", "address"),
    [
        ("openai/gpt-6.2-sol", "https://api.openai.com/v1"),
        *((f"endpoint/{name}/gpt-6.2-sol", address) for name, address in THEIR_OWN.items()),
    ],
)
async def test_openais_own_addresses_keep_the_responses_path(outgoing, model, address):
    await _turn(model, TOOLS)
    assert {url for url, _ in outgoing} == {f"{address}/responses"}
    assert outgoing[0][1]["reasoning"] == {"effort": "medium"}


async def test_a_gateway_on_a_machine_in_azure_has_an_address_of_its_own(outgoing):
    await _turn("endpoint/machine/gpt-6.2-sol", TOOLS)
    assert {url for url, _ in outgoing} == {
        "https://gateway.eastus.cloudapp.azure.com/v1/chat/completions"
    }
    assert outgoing[0][1]["tools"] == TOOLS
    assert outgoing[0][1]["reasoning_effort"] == "medium"
