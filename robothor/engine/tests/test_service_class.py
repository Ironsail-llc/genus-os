"""A gateway is told which model calls have a person waiting on them.

An endpoint may declare ``service_class``: the request header its gateway reads
and the two values that header takes. Every call to that endpoint then says
whether someone is waiting (``interactive``) or not (``background``), so a busy
gateway can answer people first. An endpoint without the setting is sent
nothing new.

The wire assertions read the headers a local stub server received.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.engine import lanes
from robothor.engine.endpoints import get_endpoints, reset_endpoints_cache
from robothor.engine.lanes import Lane, in_lane
from robothor.engine.llm_client import LLMClient, llm_call
from robothor.engine.models import TriggerType
from robothor.engine.pooled_completion import acompletion as pooled_acompletion
from robothor.engine.run_context import benchmark_run_scope
from robothor.engine.tests.runtime_fixtures import PROMPT, FixtureGateway
from robothor.engine.tests.stub_openai_server import StubOpenAIServer
from robothor.engine.tests.test_runner import runner  # noqa: F401

CAPABLE = "endpoint/gw/example-model"
SECOND = "endpoint/gw/second-model"
PLAIN = "endpoint/plain/example-model"
HEADER = "X-Example-Priority"
WIRE = HEADER.lower()
SETTING = {"header": HEADER, "interactive": "people", "background": "batch"}
MESSAGES = [{"role": "user", "content": "Say hello."}]


@pytest.fixture
def stub(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_INFERENCE_PROFILE", raising=False)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MIN", 0.0)
    monkeypatch.setattr("robothor.engine.llm_client.TRANSIENT_RETRY_JITTER_MAX", 0.0)
    monkeypatch.setattr(lanes, "_LANES", None)
    with StubOpenAIServer() as server:
        yield server
    monkeypatch.setattr(lanes, "_LANES", None)
    reset_endpoints_cache()


def _configure(monkeypatch, stub: StubOpenAIServer, setting: Any = SETTING) -> None:
    """``gw`` declares ``setting``; ``plain`` is the same server without it."""
    base = {
        "base_url": stub.base_url,
        "locality": "local",
        "models": ["example-model", "second-model"],
    }
    capable: dict[str, Any] = {"id": "gw", **base}
    if setting is not None:
        capable["service_class"] = setting
    # A distinct URL, so a URL lookup can tell the two apart.
    plain = {"id": "plain", **base, "base_url": stub.base_url.replace("127.0.0.1", "localhost")}
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([capable, plain]))
    reset_endpoints_cache()


def _sent(stub: StubOpenAIServer) -> list[str | None]:
    return [headers.get(WIRE) for headers in stub.headers]


# ─── The setting ──────────────────────────────────────────────────────


class TestParsing:
    def test_the_endpoint_carries_the_header_and_both_values(self, monkeypatch, stub):
        _configure(monkeypatch, stub)
        declared = get_endpoints()["gw"].service_class
        assert (declared.header, declared.interactive, declared.background) == (
            HEADER,
            "people",
            "batch",
        )

    def test_the_values_default_to_the_class_names(self, monkeypatch, stub):
        _configure(monkeypatch, stub, {"header": HEADER})
        declared = get_endpoints()["gw"].service_class
        assert (declared.interactive, declared.background) == ("interactive", "background")

    def test_unset_is_none(self, monkeypatch, stub, caplog):
        with caplog.at_level(logging.WARNING, logger="robothor.engine.endpoints"):
            _configure(monkeypatch, stub, None)
            assert get_endpoints()["gw"].service_class is None
        assert not caplog.records

    @pytest.mark.parametrize(
        "bad",
        [
            HEADER,
            [],
            {},
            {"interactive": "people", "background": "batch"},
            {"header": "has space"},
            {"header": "X-A\r\nX-B"},
            {"header": 3},
            {"header": "Authorization"},
            {"header": "content-type"},
            {"header": HEADER, "background": "a\r\nX-B: c"},
            {"header": HEADER, "background": ""},
            {"header": HEADER, "background": None},
            {"header": HEADER, "backgruond": "batch"},
        ],
    )
    def test_a_bad_setting_warns_and_leaves_the_endpoint_running(
        self, monkeypatch, stub, caplog, bad
    ):
        _configure(monkeypatch, stub, bad)
        with caplog.at_level(logging.WARNING, logger="robothor.engine.endpoints"):
            spec = get_endpoints()["gw"]
        assert spec.service_class is None
        assert spec.models == ("example-model", "second-model")
        assert any("service_class" in r.getMessage() for r in caplog.records)


# ─── Every way the engine calls a model ───────────────────────────────


async def _blocking(models: list[str]) -> None:
    await LLMClient()._call_llm(MESSAGES, models, [], broken_models=set())


async def _streamed(models: list[str]) -> None:
    await LLMClient()._call_llm_streaming(
        MESSAGES, models, [], AsyncMock(return_value=None), broken_models=set()
    )


async def _chain(models: list[str]) -> None:
    await llm_call(MESSAGES, model=models)


async def _pooled(models: list[str]) -> None:
    await pooled_acompletion(model=models[0], messages=MESSAGES)


ROUTES = [_blocking, _streamed, _chain, _pooled]


@pytest.mark.parametrize("call", ROUTES)
class TestEveryRoute:
    async def test_a_waiting_person_is_interactive(self, monkeypatch, stub, call):
        _configure(monkeypatch, stub)
        with in_lane(Lane.INTERACTIVE):
            await call([CAPABLE])
        assert _sent(stub) == ["people"]

    @pytest.mark.parametrize("lane", [Lane.BACKGROUND, Lane.HOOKS])
    async def test_other_lanes_are_background(self, monkeypatch, stub, call, lane):
        _configure(monkeypatch, stub)
        with in_lane(lane):
            await call([CAPABLE])
        assert _sent(stub) == ["batch"]

    async def test_work_that_never_said_is_background(self, monkeypatch, stub, call):
        _configure(monkeypatch, stub)
        await call([CAPABLE])
        assert _sent(stub) == ["batch"]

    async def test_an_endpoint_without_the_setting_is_sent_nothing_new(
        self, monkeypatch, stub, call
    ):
        _configure(monkeypatch, stub, None)
        for lane in (Lane.INTERACTIVE, Lane.BACKGROUND):
            with in_lane(lane):
                await call([CAPABLE])
        assert len(stub.headers) == 2
        assert all(WIRE not in headers for headers in stub.headers)
        assert set(stub.headers[0]) == set(stub.headers[1])


#: Both classes: an unlabelled call is background, so a test of background
#: alone would pass with the class lost on the way.
BOTH = pytest.mark.parametrize(
    ("lane", "expected"), [(Lane.BACKGROUND, "batch"), (Lane.INTERACTIVE, "people")]
)


@BOTH
@pytest.mark.parametrize("call", [_blocking, _streamed, _chain])
async def test_a_fallback_sends_what_its_own_endpoint_declares(
    monkeypatch, stub, call, lane, expected
):
    _configure(monkeypatch, stub)
    stub.fail("second-model", 400)
    with in_lane(lane):
        await call([SECOND, CAPABLE])
        assert len(stub.headers) >= 2
        assert set(_sent(stub)) == {expected}
        assert stub.bodies[-1]["model"] == "example-model"

        stub.headers.clear()
        await call([SECOND, PLAIN])
    assert _sent(stub)[0] == expected
    assert _sent(stub)[-1] is None


@pytest.mark.parametrize("protocol", ["openai", "anthropic", "ollama", "gemini", "litellm"])
async def test_every_protocol_carries_the_header(monkeypatch, stub, protocol):
    # The stub answers chat completions only; the others are refused after it
    # has recorded the request, which is all this needs.
    model = "openai/example-model" if protocol == "litellm" else "example-model"
    spec = {
        "id": "gw",
        "protocol": protocol,
        "base_url": stub.base_url,
        "locality": "local",
        "models": [model],
        "service_class": SETTING,
    }
    monkeypatch.setenv("ROBOTHOR_INFERENCE_ENDPOINTS", json.dumps([spec]))
    reset_endpoints_cache()
    with contextlib.suppress(Exception):
        await pooled_acompletion(model=f"endpoint/gw/{model}", messages=MESSAGES)
    assert stub.headers
    assert set(_sent(stub)) == {"batch"}


@BOTH
@pytest.mark.parametrize("call", [_blocking, _streamed])
async def test_a_retry_of_the_same_model_keeps_the_class(monkeypatch, stub, call, lane, expected):
    _configure(monkeypatch, stub)
    stub.queue(503)
    with in_lane(lane):
        await call([CAPABLE])
    assert len(stub.headers) >= 2
    assert set(_sent(stub)) == {expected}


async def test_headers_the_caller_already_set_are_kept(monkeypatch, stub):
    _configure(monkeypatch, stub)
    mine = {"X-Mine": "1"}
    await pooled_acompletion(model=CAPABLE, messages=MESSAGES, extra_headers=mine)
    assert stub.headers[-1]["x-mine"] == "1"
    assert _sent(stub) == ["batch"]
    assert mine == {"X-Mine": "1"}


# ─── Whole runs ───────────────────────────────────────────────────────


@pytest.fixture
def run_agent(monkeypatch, stub, runner, sample_agent_config):  # noqa: F811
    """Run the real runner against the stub; ``during`` runs inside its tool call."""
    _configure(monkeypatch, stub)
    gateway = FixtureGateway("fixture")
    sample_agent_config.model_primary = CAPABLE
    sample_agent_config.model_fallbacks = []
    sample_agent_config.task_protocol = False
    runner.registry.build_for_agent.return_value = gateway.schemas
    runner.registry.get_tool_names.return_value = ["record"]

    async def run(trigger: TriggerType, during: Any = None, **overrides: Any) -> None:
        async def tool(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if during is not None:
                await during()
            return {"ok": True}

        runner.registry.execute = AsyncMock(side_effect=tool)
        if during is not None:
            call = {
                "id": "c1",
                "type": "function",
                "function": {"name": "record", "arguments": "{}"},
            }
            stub.queue({"role": "assistant", "content": None, "tool_calls": [call]})
        for name, value in overrides.items():
            monkeypatch.setattr(sample_agent_config, name, value)
        await runner.execute(
            "test-agent",
            PROMPT,
            agent_config=sample_agent_config,
            trigger_type=trigger,
            user_id="00000000-0000-4000-8000-000000000001",
            user_role="owner",
        )

    return run


class TestRuns:
    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.WEBCHAT,
            TriggerType.TELEGRAM,
            TriggerType.SLACK,
            TriggerType.CHANNEL,
            TriggerType.IDE,
            TriggerType.MANUAL,
        ],
    )
    async def test_a_persons_turn_is_interactive(self, stub, run_agent, trigger):
        await run_agent(trigger)
        assert stub.headers
        assert set(_sent(stub)) == {"people"}

    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.CRON,
            TriggerType.HOOK,
            TriggerType.EVENT,
            TriggerType.WORKFLOW,
            TriggerType.WEBHOOK,
            TriggerType.FEDERATION,
            # Wakes an agent to read what the fleet posted: nobody asked.
            TriggerType.CHANNEL_EVENT,
        ],
    )
    async def test_a_run_nobody_waits_for_is_background(self, stub, run_agent, trigger):
        await run_agent(trigger)
        assert stub.headers
        assert set(_sent(stub)) == {"batch"}

    async def test_a_benchmark_run_is_background_whatever_triggered_it(self, stub, run_agent):
        await run_agent(TriggerType.MANUAL, is_benchmark=True)
        assert stub.headers
        assert set(_sent(stub)) == {"batch"}

    @pytest.mark.parametrize(
        ("parent", "child", "expected"),
        [
            (TriggerType.WEBCHAT, TriggerType.SUB_AGENT, "people"),
            (TriggerType.CRON, TriggerType.SUB_AGENT, "batch"),
            (TriggerType.CHANNEL_EVENT, TriggerType.SUB_AGENT, "batch"),
            # Started from a chat, but a scheduled-style run (a room's update).
            (TriggerType.WEBCHAT, TriggerType.CRON, "batch"),
        ],
    )
    async def test_a_nested_run_and_the_parent_after_it(
        self, stub, run_agent, parent, child, expected
    ):
        seen: list[str | None] = []

        async def nested() -> None:
            before = len(stub.headers)
            await run_agent(child)
            seen.extend(_sent(stub)[before:])

        await run_agent(parent, during=nested)
        assert seen
        assert set(seen) == {expected}
        # The parent has its own class back for the call after the tool.
        assert _sent(stub)[-1] == _sent(stub)[0]

    async def test_a_benchmark_started_from_a_chat_is_background_to_the_bottom(
        self, stub, run_agent
    ):
        seen: list[str | None] = []

        async def suite() -> None:
            before = len(stub.headers)
            with benchmark_run_scope(True, agent_id="test-agent"):
                await run_agent(TriggerType.SUB_AGENT)
            seen.extend(_sent(stub)[before:])

        await run_agent(TriggerType.WEBCHAT, during=suite)
        assert set(seen) == {"batch"}
        assert _sent(stub)[-1] == "people"

    @pytest.mark.parametrize("wait", ["answered", "timed out", "still open"])
    async def test_a_sub_agent_beside_a_wait_on_a_peer_is_interactive(self, stub, run_agent, wait):
        """Waiting on a peer lends the turn's slot; the person waits all the same."""
        from robothor.a2a.dispatcher import A2ADispatcher

        seen: list[str | None] = []

        async def message_then_spawn() -> None:
            answered = asyncio.Event()
            if wait == "answered":
                answered.set()
            peers = A2ADispatcher.__new__(A2ADispatcher)
            peers._waiters = {"t": answered}
            peers.get_task = AsyncMock(return_value=None)
            waiting = asyncio.create_task(
                peers._await_if_requested(
                    SimpleNamespace(id="t"), 30 if wait == "still open" else 1, "test-tenant"
                )
            )
            if wait == "still open":
                await asyncio.sleep(0.01)  # the slot is lent now
            else:
                await waiting
            before = len(stub.headers)
            await run_agent(TriggerType.SUB_AGENT)
            seen.extend(_sent(stub)[before:])
            answered.set()
            await waiting

        await run_agent(TriggerType.WEBCHAT, during=message_then_spawn)
        assert seen
        assert set(seen) == {"people"}

    async def test_memory_extraction_deferred_by_a_turn_is_background(
        self, monkeypatch, stub, run_agent
    ):
        """The tool answers "queued" at once: the turn is not waiting for it."""
        from robothor.engine.tools.handlers import memory
        from robothor.memory import write_jobs

        seen: list[str | None] = []
        done = asyncio.Event()

        async def extract(_job_id: int) -> None:
            before = len(stub.headers)
            await _pooled([CAPABLE])
            seen.extend(_sent(stub)[before:])
            done.set()

        monkeypatch.setattr(write_jobs, "async_write_enabled", lambda: True)
        monkeypatch.setattr(write_jobs, "enqueue_write", AsyncMock(return_value=1))
        monkeypatch.setattr(write_jobs, "process_write_job", extract)

        async def store() -> None:
            ctx = SimpleNamespace(tenant_id="test-tenant", agent_id="test-agent", run_id="r")
            assert (await memory._store_memory({"content": "x"}, ctx))["status"] == "queued"
            await asyncio.wait_for(done.wait(), 30)

        await run_agent(TriggerType.WEBCHAT, during=store)
        assert seen == ["batch"]

    async def test_remembering_an_exchange_is_background(self, monkeypatch, stub, run_agent):
        """Capture starts as the answer goes out, which can be inside the turn."""
        from robothor.engine.conversation_memory import remember_exchange

        seen: list[str | None] = []
        done = asyncio.Event()

        async def ingest(**_kwargs: Any) -> None:
            before = len(stub.headers)
            await _pooled([CAPABLE])
            seen.extend(_sent(stub)[before:])
            done.set()

        monkeypatch.setattr(
            "robothor.memory.conversation_ingest.ingest_conversation_session", ingest
        )

        async def answer() -> None:
            remember_exchange(
                session_key="k",
                history=[],
                agent_id="test-agent",
                channel="webchat",
                run_id="r",
                tenant_id="test-tenant",
                name="capture",
            )
            await asyncio.wait_for(done.wait(), 30)

        await run_agent(TriggerType.WEBCHAT, during=answer)
        assert seen == ["batch"]


# ─── Callers that build their own HTTP request ────────────────────────


@pytest.mark.parametrize(("lane", "expected"), [(None, "batch"), (Lane.INTERACTIVE, "people")])
async def test_memory_generation_over_a_plain_base_url(monkeypatch, stub, lane, expected):
    """It dials a base URL, not an ``endpoint/`` model: matched by that URL."""
    from robothor.memory import generation

    _configure(monkeypatch, stub)
    monkeypatch.setattr(generation, "_base_url", lambda: stub.base_url)
    monkeypatch.setattr(generation, "_openai_compat_model", lambda: "example-model")
    monkeypatch.setattr(generation, "_api_key_env", lambda: "")

    async def extract() -> None:
        await generation._openai_compat_chat(MESSAGES, temperature=0.1, max_tokens=64, format=None)

    if lane is None:
        await extract()
    else:
        with in_lane(lane):
            await extract()
    assert _sent(stub) == [expected]


async def test_memory_generation_at_an_undeclared_url_sends_nothing(monkeypatch, stub):
    from robothor.memory import generation

    _configure(monkeypatch, stub)
    plain = stub.base_url.replace("127.0.0.1", "localhost")
    monkeypatch.setattr(generation, "_base_url", lambda: plain)
    monkeypatch.setattr(generation, "_openai_compat_model", lambda: "example-model")
    monkeypatch.setattr(generation, "_api_key_env", lambda: "")
    await generation._openai_compat_chat(MESSAGES, temperature=0.1, max_tokens=64, format=None)
    assert _sent(stub) == [None]


@pytest.mark.parametrize(("lane", "expected"), [(None, "batch"), (Lane.INTERACTIVE, "people")])
async def test_an_image_description_says_its_class(monkeypatch, stub, lane, expected):
    from robothor.engine.tools.handlers import images

    _configure(monkeypatch, stub)
    monkeypatch.setattr(
        "robothor.engine.endpoints.vision_endpoint_config",
        lambda _model="": (stub.base_url, "example-model", "not-needed"),
    )
    describe = images.describe_image_bytes
    if lane is None:
        await describe(b"\x89PNG", "What is this?")
    else:
        with in_lane(lane):
            await describe(b"\x89PNG", "What is this?")
    assert _sent(stub) == [expected]


# ─── A person waiting outside any run ─────────────────────────────────


async def test_a_dashboard_completion_is_interactive(monkeypatch, stub):
    from robothor.engine.dashboards import completions

    _configure(monkeypatch, stub)
    payload = SimpleNamespace(purpose="render", system_prompt="s", user_prompt="u")
    monkeypatch.setattr(completions, "request_context", lambda _request: None)
    monkeypatch.setattr(completions, "dashboard_model_chain", lambda: [CAPABLE])
    monkeypatch.setattr(completions, "_validated_payload", AsyncMock(return_value=payload))
    await completions.dashboard_completion(SimpleNamespace())
    assert _sent(stub) == ["people"]


async def test_the_doctors_one_token_probe_asks_as_a_turn_would(monkeypatch, stub):
    """Its verdict is whether a turn can be answered, so it must not queue as background."""
    from robothor.doctor.checks import models

    _configure(monkeypatch, stub)
    monkeypatch.setattr(models, "_configured", lambda: True)
    monkeypatch.setattr(models, "_fleet_model", lambda: CAPABLE)

    async def run_blocking(fn: Any) -> Any:
        return fn()

    await models._completion(
        SimpleNamespace(offline=False, timeout_s=10.0, run_blocking=run_blocking)
    )
    assert _sent(stub) == ["people"]


async def test_compressing_an_idle_chat_before_its_turn_is_interactive(monkeypatch, stub):
    from robothor.engine.telegram import TelegramBot

    class Stop(BaseException):
        """Leave the turn once the compression has called the model."""

    async def compress(_messages: Any, **_kwargs: Any) -> None:
        await _pooled([CAPABLE])
        raise Stop

    _configure(monkeypatch, stub)
    monkeypatch.setattr("robothor.engine.context.maybe_compress", compress)
    bot = TelegramBot.__new__(TelegramBot)
    bot._open_live_inbox = lambda *_args: None
    bot._last_message_at = {"1": 0.001}
    bot._idle_timeout = 0
    bot._get_session_lock = lambda _chat: asyncio.Lock()
    with pytest.raises(Stop):
        await bot._run_interactive("1", "key", SimpleNamespace(history=[{}] * 6), "hi")
    assert _sent(stub) == ["people"]


async def test_describing_an_inbound_photo_is_interactive(monkeypatch, stub):
    """It happens before the turn exists, while the sender waits for the turn."""
    from robothor.engine import attachments
    from robothor.engine.telegram import TelegramBot

    _configure(monkeypatch, stub)
    monkeypatch.setattr(
        "robothor.engine.endpoints.vision_endpoint_config",
        lambda _model="": (stub.base_url, "example-model", "not-needed"),
    )
    bot = TelegramBot.__new__(TelegramBot)
    bot._model_override = {}
    noted = attachments.NotedAttachment(row={})
    photo = SimpleNamespace(name="p.png", mime="image/png", kind="image")
    await bot._enrich_attachment(noted, b"\x89PNG", photo, "1")
    assert noted.vision
    assert _sent(stub) == ["people"]


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        ({}, "people"),  # the dashboard and other callers say nothing
        ({"service_class": "interactive"}, "people"),
        ({"service_class": "background"}, "batch"),
    ],
)
async def test_the_camera_service_looks_as_its_caller_asks(monkeypatch, stub, asked, expected):
    """A request is a person's unless it says not; the watch loop's own are background."""
    from robothor.vision import service as vision

    _configure(monkeypatch, stub)
    camera = SimpleNamespace(read=lambda: object(), release=lambda: None)
    monkeypatch.setattr(vision, "CameraStream", lambda _url: camera)
    monkeypatch.setattr(
        vision,
        "_get_cv2",
        lambda: SimpleNamespace(
            imencode=lambda _ext, _frame: (True, SimpleNamespace(tobytes=lambda: b"jpg"))
        ),
    )
    monkeypatch.setattr(
        "robothor.engine.endpoints.vision_endpoint_config",
        lambda _model="": (stub.base_url, "example-model", "not-needed"),
    )
    service = vision.VisionService.__new__(vision.VisionService)
    service.rtsp_url, service.current_mode = "", "armed"
    service.save_snapshot = lambda _frame: None
    await service._route_request("POST", "/look", json.dumps(asked))
    await service.analyze_vlm(object())
    assert _sent(stub) == [expected, "batch"]


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [(TriggerType.WEBCHAT, "interactive"), (TriggerType.CRON, "background")],
)
async def test_the_look_tool_says_whether_its_run_is_waited_on(
    monkeypatch, run_agent, trigger, expected
):
    from robothor.engine.tools.handlers import vision

    posted = AsyncMock(return_value={"description": "a door"})
    monkeypatch.setattr(vision, "call_service", posted)
    monkeypatch.setattr(vision, "_cfg", lambda: SimpleNamespace(vision_url="http://camera.test"))

    async def look() -> None:
        await vision._look({"prompt": "Who is there?"}, SimpleNamespace())

    await run_agent(trigger, during=look)
    assert posted.await_args.kwargs["json"] == {
        "prompt": "Who is there?",
        "service_class": expected,
    }
