"""A tool run on an ``endpoint/`` model replays the model's own reasoning on the wire.

Driven through ``AgentRunner.execute`` against a local stub server, so the
assertion is on the JSON body of the second request, not on engine internals.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from robothor.engine.endpoints import reset_endpoints_cache
from robothor.engine.tests.runtime_fixtures import PROMPT, FixtureGateway
from robothor.engine.tests.stub_openai_server import StubOpenAIServer
from robothor.engine.tests.test_runner import runner  # noqa: F401

MODEL = "endpoint/stub/think-model"
THOUGHT = "The user wants report stored; call record."

TOOL_CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "record", "arguments": '{"key":"report","value":"delivered"}'},
}


@pytest.fixture
def stub(monkeypatch):
    with StubOpenAIServer() as server:
        monkeypatch.setenv(
            "ROBOTHOR_INFERENCE_ENDPOINTS",
            json.dumps(
                [
                    {
                        "id": "stub",
                        "base_url": server.base_url,
                        "locality": "local",
                        "models": ["think-model"],
                        "reasoning_dialect": "qwen_template",
                    }
                ]
            ),
        )
        reset_endpoints_cache()
        yield server
    reset_endpoints_cache()


@pytest.mark.usefixtures("_mock_run_persistence")
@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
@pytest.mark.parametrize("streamed", [False, True])
async def test_second_request_carries_the_models_own_reasoning(
    request, stub, sample_agent_config, field, streamed
):
    engine = request.getfixturevalue("runner")
    gateway = FixtureGateway("fixture")
    sample_agent_config.model_primary = MODEL
    sample_agent_config.model_fallbacks = []
    sample_agent_config.task_protocol = False
    sample_agent_config.tools_allowed = ["record"]
    engine.registry.build_for_agent.return_value = gateway.schemas
    engine.registry.get_tool_names.return_value = ["record"]

    async def dispatch(name, args, **kwargs):
        return await gateway.invoke("fixture", name, args)

    engine.registry.execute = AsyncMock(side_effect=dispatch)
    stub.queue(
        {"role": "assistant", "content": None, field: THOUGHT, "tool_calls": [TOOL_CALL]},
        {"role": "assistant", "content": "Stored and verified."},
    )

    async def on_content(_text: str) -> None:
        return None

    await engine.execute(
        "test-agent",
        PROMPT,
        agent_config=sample_agent_config,
        on_content=on_content if streamed else None,
    )

    assert len(stub.bodies) >= 2, stub.bodies
    assert bool(stub.bodies[0].get("stream")) is streamed
    replayed = [m for m in stub.bodies[1]["messages"] if m.get("role") == "assistant"]
    assert replayed, stub.bodies[1]["messages"]
    assert replayed[-1].get("tool_calls"), replayed[-1]
    # litellm reads a server's ``reasoning`` onto ``reasoning_content``, so the
    # replay always goes back under the name chat templates read.
    assert replayed[-1].get("reasoning_content") == THOUGHT, replayed[-1]
