"""Prompt-cache layout (``robothor.engine.cache_layout``).

Every provider that caches prompts caches a PREFIX: Anthropic up to an explicit
``cache_control`` breakpoint, OpenAI automatically for prefixes of 1024+
tokens, Gemini implicitly. The system prompt used to end with
``Current time: <weekday, date, HH:MM>``, so the very first message changed
every minute and no provider could reuse anything past it: not the guardrail
summary appended after the time, not one message of the conversation history.

The kwargs builder:

* takes the time line out of the system message and sends it as an engine
  context turn immediately before the latest user message, so the system
  message is byte-identical from one run to the next;
* on Anthropic direct, places breakpoints on the last tool definition, the
  system message, and the last user/tool message before the final two turns;
* sends no ``cache_control`` at all to OpenAI-family, Gemini or OpenRouter
  routes, which cache the now-stable prefix on their own.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime as _real_datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.engine import config as engine_config_module
from robothor.engine.llm_client import LLMClient

ANTHROPIC_DIRECT = "anthropic/claude-sonnet-4-6"
VERTEX_GEMINI = "vertex_ai/gemini-2.5-pro"
GEMINI = "gemini/gemini-2.5-flash"
OPENAI = "openai/gpt-5.1"
OPENROUTER = "openrouter/anthropic/claude-sonnet-4-6"
NO_MARKER_MODELS = [VERTEX_GEMINI, GEMINI, OPENAI, OPENROUTER]
ALL_MODELS = [ANTHROPIC_DIRECT, *NO_MARKER_MODELS]

STATIC_BODY = "You are example-agent.\n\n---\n\n" + ("Rule: be precise and brief. " * 300)
GUARDRAIL = "## Guardrails\nThe following policies are enforced: no_destructive_writes."

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": f"tool_{i}",
            "description": f"Example tool number {i}.",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
        },
    }
    for i in range(3)
]


def _limits() -> Any:
    m = MagicMock()
    m.max_input_tokens = 200_000
    m.cache_write_cost_per_token = 0.0
    m.cache_read_cost_per_token = 0.0
    m.supports_thinking = False
    m.default_output_tokens = 16_384
    m.max_output_tokens = 64_000
    return m


def _system_at(hour: int, minute: int) -> str:
    """The system prompt the engine builds at a given wall-clock minute."""

    class _Frozen(_real_datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return _real_datetime(2026, 3, 4, hour, minute, tzinfo=tz)

    with patch.object(engine_config_module, "datetime", _Frozen):
        parts = engine_config_module._prompt_with_time(STATIC_BODY, "UTC")
    # request_runtime.prepare_loop appends the guardrail summary after the tail.
    return parts.full_text() + f"\n\n---\n\n{GUARDRAIL}"


def _history(n: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        out.append({"role": role, "content": f"Turn {i}: " + ("lorem ipsum dolor " * 25)})
    return out


def _messages(system: str, history: list[dict[str, Any]], user: str) -> list[dict[str, Any]]:
    return [{"role": "system", "content": system}, *history, {"role": "user", "content": user}]


def _build(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None):
    with (
        patch("robothor.engine.model_registry.get_model_limits", return_value=_limits()),
        patch("robothor.engine.model_registry.get_output_tokens", return_value=4096),
    ):
        return LLMClient._build_llm_kwargs(
            model, messages, TOOLS if tools is None else tools, input_est=1000, temperature=0.3
        )


def _dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


# ─── The system message is the stable prefix ─────────────────────────────


RUN_MODELS = [ANTHROPIC_DIRECT, VERTEX_GEMINI, OPENAI, OPENROUTER]


async def _two_runs(engine_config, agent_config, mock_litellm_response) -> list[list[dict]]:
    """Two separate runs through ``AgentRunner.execute`` (what ``engine run`` does),
    their system prompts built a minute apart. Returns each run's wire messages."""
    from unittest.mock import AsyncMock

    from robothor.engine.runner import AgentRunner

    sent: list[list[dict]] = []

    async def provider(**kwargs):
        sent.append(copy.deepcopy(kwargs["messages"]))
        return mock_litellm_response(content="Done.")

    with patch("robothor.engine.runner.get_registry") as get_registry:
        registry = MagicMock()
        registry.build_for_agent.return_value = []
        registry.get_tool_names.return_value = []
        get_registry.return_value = registry
        runner = AgentRunner(engine_config)
        runner.registry = registry
        for minute in (41, 42):

            class _Frozen(_real_datetime):
                @classmethod
                def now(cls, tz=None, _m=minute):  # type: ignore[override]
                    return _real_datetime(2026, 3, 4, 9, _m, tzinfo=tz)

            with (
                patch.object(engine_config_module, "datetime", _Frozen),
                patch("robothor.engine.runner.create_run"),
                patch("robothor.engine.runner.update_run", new=MagicMock()),
                patch("robothor.engine.run_finalizer.create_step"),
                patch("litellm.acompletion", new=AsyncMock(side_effect=provider)),
            ):
                await runner.execute("test-agent", "say hi", agent_config=agent_config)
    assert len(sent) >= 2
    return [sent[0], sent[-1]]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", RUN_MODELS)
async def test_system_message_byte_identical_across_two_runs(
    model, engine_config, sample_agent_config, mock_litellm_response
):
    sample_agent_config.model_primary = model
    sample_agent_config.model_fallbacks = []
    first, second = await _two_runs(engine_config, sample_agent_config, mock_litellm_response)
    assert _dump(first[0]) == _dump(second[0])
    # The per-run task record still reaches the model, just not in the prefix.
    assert "CURRENT TASK CONTEXT" in _dump(first[-2])
    assert "CURRENT TASK CONTEXT" not in _dump(first[0])


@pytest.mark.parametrize("model", ALL_MODELS)
def test_guardrail_summary_stays_in_the_system_prefix(model):
    kwargs = _build(model, _messages(_system_at(9, 41), _history(2), "hello"))
    assert json.dumps(GUARDRAIL)[1:-1] in _dump(kwargs["messages"][0])  # JSON-escaped
    assert "Current time:" not in _dump(kwargs["messages"][0])


@pytest.mark.parametrize("model", ALL_MODELS)
def test_time_goes_in_an_engine_turn_just_before_the_latest_user_message(model):
    kwargs = _build(model, _messages(_system_at(9, 41), _history(4), "what next?"))
    msgs = kwargs["messages"]
    holders = [i for i, m in enumerate(msgs) if "Current time:" in _dump(m)]
    assert holders == [len(msgs) - 2]
    assert "09:41 AM" in _dump(msgs[-2])
    assert msgs[-2]["role"] in {"developer", "user"}
    # The operator's own text is never edited.
    assert msgs[-1] == {"role": "user", "content": "what next?"}


def test_time_turn_is_engine_labelled_on_anthropic():
    kwargs = _build(ANTHROPIC_DIRECT, _messages(_system_at(9, 41), _history(2), "hi"))
    turn = kwargs["messages"][-2]
    assert turn["role"] == "user"  # Anthropic hoists developer turns; it is rewritten
    assert _dump(turn).count("[engine]") == 1


def test_openai_gets_a_native_developer_turn():
    kwargs = _build(OPENAI, _messages(_system_at(9, 41), _history(2), "hi"))
    assert kwargs["messages"][-2]["role"] == "developer"


def test_session_messages_are_not_mutated():
    messages = _messages(_system_at(9, 41), _history(6), "hi")
    tools = copy.deepcopy(TOOLS)
    before_msgs, before_tools = copy.deepcopy(messages), copy.deepcopy(tools)
    _build(ANTHROPIC_DIRECT, messages, tools)
    assert messages == before_msgs
    assert tools == before_tools


# ─── Breakpoints ──────────────────────────────────────────────────────────


def test_anthropic_direct_breakpoints_after_tools_system_and_before_last_two():
    history = _history(40)
    kwargs = _build(ANTHROPIC_DIRECT, _messages(_system_at(9, 41), history, "next?"))
    msgs = kwargs["messages"]

    tools = kwargs["tools"]
    assert tools[-1].get("cache_control") == {"type": "ephemeral"}
    assert all("cache_control" not in _dump(t) for t in tools[:-1])

    assert "cache_control" in _dump(msgs[0])

    marked = [i for i, m in enumerate(msgs) if i > 0 and "cache_control" in _dump(m)]
    assert len(marked) == 1
    idx = marked[0]
    assert idx <= len(msgs) - 3
    assert msgs[idx]["role"] in {"user", "tool"}
    # The nearest eligible message before the final two turns.
    assert all(msgs[j]["role"] not in {"user", "tool"} for j in range(idx + 1, len(msgs) - 2))

    assert _dump(kwargs).count("cache_control") == 3  # Anthropic allows at most 4


def test_anthropic_breakpoint_lands_on_a_tool_result():
    messages = [
        {"role": "system", "content": _system_at(9, 41)},
        {"role": "user", "content": "look it up"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "tool_0", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "result " * 50},
        {"role": "assistant", "content": "Found it."},
        {"role": "user", "content": "thanks"},
    ]
    kwargs = _build(ANTHROPIC_DIRECT, messages)
    msgs = kwargs["messages"]
    marked = [m for m in msgs[1:] if "cache_control" in _dump(m)]
    assert len(marked) == 1
    assert marked[0]["role"] == "tool"
    assert marked[0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.parametrize("model", NO_MARKER_MODELS)
def test_no_cache_control_sent_to_implicit_cache_routes(model):
    kwargs = _build(model, _messages(_system_at(9, 41), _history(40), "next?"))
    assert "cache_control" not in _dump(kwargs)


# ─── Measurement: shared prefix across two consecutive chat turns ─────────


def _est_tokens(obj: Any) -> int:
    return max(1, len(_dump(obj)) // 4)


def shared_prefix_tokens(model: str) -> tuple[int, int]:
    """(tokens shared with the previous turn's request, tokens in this request).

    Turn N has a 40-message history; turn N+1 is the same conversation one
    exchange later, its system prompt built a minute later. Counted in the
    order providers hash: tools, then messages, stopping at the first
    difference.
    """
    history = _history(40)
    turn_n = _build(model, _messages(_system_at(9, 41), history, "question one"))
    later = [*history, {"role": "user", "content": "question one"}]
    later.append({"role": "assistant", "content": "Answer one."})
    turn_n1 = _build(model, _messages(_system_at(9, 42), later, "question two"))

    def _strip(obj: Any) -> Any:
        # A breakpoint marker is not content: providers hash the content.
        if isinstance(obj, dict):
            return {k: _strip(v) for k, v in obj.items() if k != "cache_control"}
        if isinstance(obj, list):
            return [_strip(v) for v in obj]
        return obj

    a = [_strip(turn_n["tools"]), *(_strip(m) for m in turn_n["messages"])]
    b = [_strip(turn_n1["tools"]), *(_strip(m) for m in turn_n1["messages"])]
    shared = 0
    for x, y in zip(a, b, strict=False):
        if _dump(x) != _dump(y):
            break
        shared += _est_tokens(x)
    return shared, sum(_est_tokens(x) for x in b)


@pytest.mark.parametrize("model", ALL_MODELS)
def test_forty_message_history_shares_at_least_ninety_percent(model):
    shared, total = shared_prefix_tokens(model)
    assert shared / total >= 0.9


# ─── One layout, no switch ────────────────────────────────────────────────


def test_feature_flags_has_no_cache_layout_reader():
    import inspect

    from robothor.engine import feature_flags

    assert not [name for name in dir(feature_flags) if "cache_layout" in name]
    assert "ROBOTHOR_CACHE_LAYOUT" not in inspect.getsource(feature_flags)


def test_old_switch_in_the_env_does_not_bring_the_clock_back(monkeypatch):
    monkeypatch.setenv("ROBOTHOR_CACHE_LAYOUT_V2", "0")
    kwargs = _build(ANTHROPIC_DIRECT, _messages(_system_at(9, 41), _history(40), "next?"))
    assert "Current time:" not in _dump(kwargs["messages"][0])
    assert kwargs["tools"][-1].get("cache_control") == {"type": "ephemeral"}
    assert any("cache_control" in _dump(m) for m in kwargs["messages"][1:-2])


def test_a_catalog_no_cache_override_stops_every_anthropic_marker():
    """A curated ``supports_cache_control=False`` wins over the ``anthropic/`` prefix."""
    with patch("robothor.engine.model_registry.supports_cache_control", return_value=False):
        kwargs = _build(ANTHROPIC_DIRECT, _messages(_system_at(9, 41), _history(40), "next?"))
    assert "cache_control" not in _dump(kwargs)


# ─── Self-hosted OpenAI-compatible endpoints & determinism ────────────────


def _endpoint_payload(*, supports_developer_role: bool) -> list[dict[str, Any]]:
    return [
        {
            "id": "local-gw",
            "base_url": "https://gateway.example.com/v1",
            "protocol": "openai",
            "locality": "self_hosted_cloud",
            "models": ["chat-model"],
            "supports_developer_role": supports_developer_role,
            "supports_thinking": True,
            "reasoning_dialect": "openai",
        }
    ]


@pytest.mark.parametrize("supports_developer_role", [True, False])
def test_openai_endpoint_system_prompt_byte_identical_across_turn1_and_turn2(
    monkeypatch, supports_developer_role: bool
):
    """Turn 1 across runs and Turn 1 -> Turn 2 share a byte-identical messages[0]."""
    from robothor.engine.endpoints import reset_endpoints_cache
    from robothor.engine.task_context import install_context, make_context

    monkeypatch.setenv(
        "ROBOTHOR_INFERENCE_ENDPOINTS",
        json.dumps(_endpoint_payload(supports_developer_role=supports_developer_role)),
    )
    reset_endpoints_cache()
    try:
        model = "endpoint/local-gw/chat-model"
        expected_engine_role = "developer" if supports_developer_role else "user"

        run1_t1_msgs = _messages(_system_at(9, 41), [], "hello from run 1")
        install_context(run1_t1_msgs, make_context("hello from run 1", [], run_id="run-1"))

        run2_t1_msgs = _messages(_system_at(9, 42), [], "hello from run 2")
        install_context(run2_t1_msgs, make_context("hello from run 2", [], run_id="run-2"))

        run1_t2_history = [
            {"role": "user", "content": "hello from run 1"},
            {"role": "assistant", "content": "hi there"},
        ]
        run1_t2_msgs = _messages(_system_at(9, 42), run1_t2_history, "follow up question")
        install_context(
            run1_t2_msgs, make_context("follow up question", run1_t2_history, run_id="run-1")
        )

        # Also check Turn 1 with a pre-existing engine_context turn (e.g. warmup/mode preamble)
        run3_t1_msgs = [
            {"role": "system", "content": _system_at(9, 43)},
            {"role": "developer", "content": "Warmup context for run 3."},
            {"role": "user", "content": "hello from run 3"},
        ]
        install_context(run3_t1_msgs, make_context("hello from run 3", [], run_id="run-3"))

        kw_r1_t1 = LLMClient._build_llm_kwargs(model, run1_t1_msgs, TOOLS, 1000, 0.3)
        kw_r2_t1 = LLMClient._build_llm_kwargs(model, run2_t1_msgs, TOOLS, 1000, 0.3)
        kw_r1_t2 = LLMClient._build_llm_kwargs(model, run1_t2_msgs, TOOLS, 1000, 0.3)
        kw_r3_t1 = LLMClient._build_llm_kwargs(model, run3_t1_msgs, TOOLS, 1000, 0.3)

        sys_r1_t1 = kw_r1_t1["messages"][0]
        assert isinstance(sys_r1_t1["content"], str)
        assert GUARDRAIL in sys_r1_t1["content"]
        assert "Current time:" not in sys_r1_t1["content"]
        assert "CURRENT TASK CONTEXT" not in sys_r1_t1["content"]
        assert "run-1" not in sys_r1_t1["content"]
        assert "cache_control" not in _dump(kw_r1_t1)

        # Exact byte identity of messages[0] across Turn 1 runs, Turn 2, and warmup turns.
        assert json.dumps(sys_r1_t1) == json.dumps(kw_r2_t1["messages"][0])
        assert json.dumps(sys_r1_t1) == json.dumps(kw_r1_t2["messages"][0])
        assert json.dumps(sys_r1_t1) == json.dumps(kw_r3_t1["messages"][0])

        # Volatile engine context sits immediately before the latest user message.
        for kw, expected_user in [
            (kw_r1_t1, "hello from run 1"),
            (kw_r2_t1, "hello from run 2"),
            (kw_r1_t2, "follow up question"),
            (kw_r3_t1, "hello from run 3"),
        ]:
            msgs = kw["messages"]
            assert msgs[-1] == {"role": "user", "content": expected_user}
            assert msgs[-2]["role"] == expected_engine_role
            assert str(msgs[-2]["content"]).startswith("[engine] ")
            assert "Current time:" in str(msgs[-2]["content"])
            assert "CURRENT TASK CONTEXT" in str(msgs[-2]["content"])

        # Shared prefix ratio across a 40-message conversation stays >= 90%.
        shared, total = shared_prefix_tokens(model)
        assert shared / total >= 0.9
    finally:
        reset_endpoints_cache()


def test_task_context_wire_serialization_is_key_order_independent():
    """Reordered keys in the task_context dict produce byte-identical wire messages."""
    from robothor.engine import cache_layout
    from robothor.engine.task_context import install_context

    history = [
        {"role": "user", "content": "earlier question"},
        {"role": "assistant", "content": "earlier answer"},
    ]
    rec_a = {
        "version": 1,
        "request": "check status",
        "mode": "execute",
        "plan_id": "",
        "run_id": "run-42",
        "steering": [],
        "recent_context": history,
    }
    rec_b = {
        "steering": [],
        "run_id": "run-42",
        "recent_context": history,
        "plan_id": "",
        "mode": "execute",
        "request": "check status",
        "version": 1,
    }

    msgs_a = _messages(_system_at(9, 41), history, "check status")
    msgs_b = _messages(_system_at(9, 41), history, "check status")
    install_context(msgs_a, rec_a)
    install_context(msgs_b, rec_b)

    wire_a = cache_layout.move_time_to_engine_turn(msgs_a)
    wire_b = cache_layout.move_time_to_engine_turn(msgs_b)
    assert wire_a == wire_b

    # Also verify with compaction active (where recent_context stays in the wire copy).
    compacted_a = [
        {"role": "system", "content": _system_at(9, 41)},
        {"role": "system", "content": "[RETAINED CONTEXT]\n- Checked status"},
        {"role": "user", "content": "check status"},
    ]
    compacted_b = copy.deepcopy(compacted_a)
    install_context(compacted_a, rec_a)
    install_context(compacted_b, rec_b)
    assert cache_layout.move_time_to_engine_turn(compacted_a) == (
        cache_layout.move_time_to_engine_turn(compacted_b)
    )


def test_tool_registry_goal_tools_order_is_deterministic_across_hash_seeds():
    """Auto-appended GOAL_TOOLS must appear in sorted order regardless of set iteration."""
    from robothor.engine.models import AgentConfig
    from robothor.engine.tools import registry as registry_mod

    reg = registry_mod.ToolRegistry()
    cfg = AgentConfig(id="worker", name="Worker", tools_allowed=["read_file"])

    # Simulate an arbitrary frozenset iteration order by patching GOAL_TOOLS with a
    # reverse-sorted tuple; the registry must still emit tools in deterministic sorted order.
    reversed_goals = ("update_goal", "get_goal", "create_goal")
    with patch.object(registry_mod, "GOAL_TOOLS", reversed_goals):
        names = reg._get_filtered_names(cfg)
    goal_slice = [n for n in names if n in set(reversed_goals)]
    assert goal_slice == sorted(reversed_goals)
