"""In shadow, nothing the agent says reaches a person outside the platform.

Tool calls are held at dispatch (``test_agent_shadow_mode.py``). This is the
other half: the run's own reply. A shadow run's final text is recorded on the
run (``output_text``) with ``delivery_status = "shadow"`` and is not sent --
not by announce delivery, not as a reply on a messaging channel, not streamed
while the model writes.

The one place it is shown: a signed-in person talking to the agent in the
platform's own chat (a ``webchat`` turn that is not a service caller). That
person is inside the platform and is the one rehearsing the agent.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import agent_mode
from robothor.engine.models import AgentConfig, AgentRun, DeliveryMode, RunStatus, TriggerType
from robothor.engine.runner import AgentRunner

AGENT = "test-agent"
MEMBER = "6f2c1b40-0c3e-4c1f-9c2a-000000000001"


def _config(mode: str = "shadow") -> AgentConfig:
    return AgentConfig(
        id=AGENT,
        name="Test Agent",
        model_primary="openrouter/test/model",
        timeout_seconds=30,
        delivery_mode=DeliveryMode.ANNOUNCE,
        delivery_to="12345",
        tools_allowed=["probe_read"],
        instruction_file="",
        mode=mode,
    )


def _shadow_run(**kw: Any) -> AgentRun:
    run = AgentRun(
        id="run-1",
        agent_id=AGENT,
        status=RunStatus.COMPLETED,
        output_text="Hello Bob, your order shipped.",
        **kw,
    )
    run.delivery_status = agent_mode.SHADOW_DELIVERY_STATUS
    return run


# ─── where the line is ───────────────────────────────────────────────


class TestTheLine:
    def test_live_holds_nothing(self):
        for trigger in TriggerType:
            assert agent_mode.reply_hold(agent_mode.LIVE, trigger, "user", MEMBER) is None

    def test_a_member_in_the_platform_chat_sees_the_reply(self):
        assert (
            agent_mode.reply_hold(agent_mode.SHADOW, TriggerType.WEBCHAT, "owner", MEMBER) is None
        )

    def test_a_service_caller_on_the_chat_api_does_not(self):
        hold = agent_mode.reply_hold(agent_mode.SHADOW, TriggerType.WEBCHAT, "service", "svc")
        assert hold == agent_mode.HOLD_ALL

    @pytest.mark.parametrize(
        "trigger", [TriggerType.TELEGRAM, TriggerType.SLACK, TriggerType.CHANNEL]
    )
    def test_a_messaging_channel_gets_nothing_not_even_a_stream(self, trigger):
        assert (
            agent_mode.reply_hold(agent_mode.SHADOW, trigger, "user", MEMBER) == agent_mode.HOLD_ALL
        )

    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.CRON,
            TriggerType.HOOK,
            TriggerType.WORKFLOW,
            TriggerType.MANUAL,
            TriggerType.WEBHOOK,
        ],
    )
    def test_every_other_run_has_its_delivery_held(self, trigger):
        assert (
            agent_mode.reply_hold(agent_mode.SHADOW, trigger, "service", "svc")
            == agent_mode.HOLD_REPLY
        )


# ─── announce delivery and the heartbeat ping ───────────────────────


async def test_a_shadow_run_is_recorded_not_announced(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import delivery

    sender = AsyncMock(return_value=[object()])
    delivery.set_telegram_sender(sender)
    persist = AsyncMock()
    monkeypatch.setattr(delivery, "_persist_delivery_status", persist)
    run = _shadow_run()
    try:
        assert await delivery.deliver(_config(), run) is True
    finally:
        delivery.set_telegram_sender(None)  # type: ignore[arg-type]
    sender.assert_not_called()
    assert run.delivery_status == "shadow"
    assert run.output_text == "Hello Bob, your order shipped.", "the would-be text is the record"
    persist.assert_awaited()


async def test_a_shadow_heartbeat_sends_no_status_ping(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import delivery, scheduler

    sender = AsyncMock()
    monkeypatch.setattr(delivery, "get_platform_sender", lambda name: sender)
    await scheduler._maybe_emit_heartbeat_status_ping(_config(), _shadow_run(), "hb")
    sender.assert_not_called()


# ─── a messaging channel's reply ─────────────────────────────────────


@pytest.mark.usefixtures("current_chat_cache")
async def test_a_channel_reply_is_held_and_not_remembered(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import chat_store
    from robothor.engine.channels import inbound
    from robothor.engine.channels.access import AccessDecision

    class _Session:
        history: list[Any] = []

    async def allow(*_a: Any, **_kw: Any) -> AccessDecision:
        return AccessDecision(allowed=True)

    saved = AsyncMock()
    monkeypatch.setattr(inbound, "get_shared_session", lambda key: _Session())
    monkeypatch.setattr(inbound.access, "evaluate", allow)
    monkeypatch.setattr(chat_store, "save_exchange_async", saved)
    runner = MagicMock()
    runner.execute = AsyncMock(return_value=_shadow_run())
    result = await inbound.handle_message(
        channel="teams",
        native_id="29:bob",
        text="where is my order?",
        runner=runner,
        tenant_id="test-tenant",
        session_key="agent:main:teams:19:x",
    )
    assert result.reply == "", "a held reply must send nothing"
    assert result.kind == "held"
    assert result.ran is True
    saved.assert_not_called()


async def test_a_telegram_reply_is_held(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import delivery
    from robothor.engine.telegram_delivery import TelegramDeliveryMixin
    from robothor.engine.telegram_progress import deliver_reply

    send = AsyncMock(return_value=[object()])
    run = _shadow_run()
    sent = await deliver_reply(None, run, "12345", send)
    send.assert_not_called()
    assert sent == []

    monkeypatch.setattr(delivery, "_persist_delivery_status", AsyncMock())
    await TelegramDeliveryMixin()._record_interactive_delivery(run, sent)
    assert run.delivery_status == "shadow", "a held reply is not a failed send"


async def test_the_chat_api_final_text_is_held_for_a_service_caller():
    from robothor.engine.chat_delivery import final_result

    result = await final_result(_shadow_run(), MagicMock())
    assert result["text"] == ""


# ─── the runner draws the line ───────────────────────────────────────


@pytest.fixture
def runner(engine_config):
    with patch("robothor.engine.runner.get_registry") as mock_reg:
        registry = MagicMock()
        registry.build_for_agent.return_value = [
            {"type": "function", "function": {"name": "probe_read"}}
        ]
        registry.get_tool_names.return_value = ["probe_read"]
        registry.execute = AsyncMock(return_value={"rows": []})
        mock_reg.return_value = registry
        r = AgentRunner(engine_config)
        r.registry = registry
        yield r


async def _run(runner, mock_litellm_response, cfg: AgentConfig, **kw: Any) -> tuple[Any, list[Any]]:
    tc = MagicMock()
    tc.id = "call_1"
    tc.function.name = "probe_read"
    tc.function.arguments = json.dumps({"q": "a"})
    first = mock_litellm_response(content=None, tool_calls=[tc])
    first.choices[0].message.content = None
    calls = iter([first, mock_litellm_response("Hello Bob.")])

    async def completion(**_kw: Any) -> Any:
        return next(calls)

    events: list[Any] = []

    async def on_tool(event: dict[str, Any]) -> None:
        events.append(event)

    with (
        patch("robothor.engine.runner.create_run"),
        patch("robothor.engine.runner.update_run"),
        patch("robothor.engine.run_finalizer.create_step"),
        patch("litellm.acompletion", side_effect=completion),
    ):
        run = await runner.execute(AGENT, "hello", agent_config=cfg, on_tool=on_tool, **kw)
    return run, events


class TestRunner:
    async def test_a_shadow_channel_run_streams_nothing_and_is_stamped(
        self, runner, mock_litellm_response
    ):
        run, events = await _run(
            runner,
            mock_litellm_response,
            _config(),
            trigger_type=TriggerType.CHANNEL,
            user_id="channel:teams:29:bob",
            user_role="user",
        )
        assert events == [], "a shadow run streamed progress to a messaging channel"
        assert run.delivery_status == "shadow"
        assert run.output_text, "the would-be reply is recorded on the run"

    async def test_a_member_in_the_platform_chat_sees_it_live(self, runner, mock_litellm_response):
        run, events = await _run(
            runner,
            mock_litellm_response,
            _config(),
            trigger_type=TriggerType.WEBCHAT,
            user_id=MEMBER,
            user_role="owner",
        )
        assert events, "the operator's own chat must still show the run"
        assert run.delivery_status != "shadow"

    async def test_a_scheduled_shadow_run_is_stamped(self, runner, mock_litellm_response):
        run, _ = await _run(runner, mock_litellm_response, _config(), trigger_type=TriggerType.CRON)
        assert run.delivery_status == "shadow"

    async def test_a_live_run_is_not_stamped(self, runner, mock_litellm_response):
        run, events = await _run(
            runner, mock_litellm_response, _config("live"), trigger_type=TriggerType.CRON
        )
        assert run.delivery_status is None
        assert events


# ─── round 3: the interim send, the chat API's other paths, Telegram's record ──


async def test_a_held_run_sends_no_interim_answer():
    """A follow-up arriving during the final model call makes the engine hand
    the superseded answer to the channel as an interim message. In shadow that
    is the agent's text reaching the sender, so it is held like the reply."""
    from robothor.engine.live_inbox import deliver_interim

    on_interim = AsyncMock()
    session = MagicMock()
    session.live_inbox.on_interim = on_interim
    session.run = _shadow_run()
    assert await deliver_interim(session, "Hello Bob, your order shipped.") is False
    on_interim.assert_not_awaited()

    session.run = AgentRun(id="run-2", agent_id=AGENT, status=RunStatus.COMPLETED)
    assert await deliver_interim(session, "Hello Bob.") is True
    on_interim.assert_awaited_once()


def test_the_chat_api_result_text_is_held():
    """``/chat/plan`` and plan revise build their reply from ``result_text``."""
    from robothor.engine.chat_result import result_text

    assert result_text(_shadow_run()) == ""
    live = AgentRun(id="run-2", agent_id=AGENT, status=RunStatus.COMPLETED, output_text="hi")
    assert result_text(live) == "hi"


def test_telegram_keeps_no_answer_the_sender_never_got():
    """Telegram writes the answer into the chat's history, the chat store and
    conversation memory; a held answer was never given, so none of them."""
    from robothor.engine.telegram_delivery import kept_answer

    assert kept_answer(_shadow_run()) == ""
    live = AgentRun(id="run-2", agent_id=AGENT, status=RunStatus.COMPLETED, output_text="hi")
    assert kept_answer(live) == "hi"


# ─── round 4: a later workflow step reads the agent step's mode ──────


class TestTheModeIsReadable:
    """A workflow's later TOOL step runs with no agent mode bound, so it reads
    the agent step's effective mode from the step context: ``{{ steps.<id>.mode }}``.
    The run row carries it too, in ``runtime_context->>'mode'``."""

    def test_the_run_row_carries_the_mode(self):
        from robothor.engine.runtime.current import run_identity

        run = AgentRun(agent_id=AGENT)
        assert "mode" not in run_identity(run), "a run that resolved no mode records none"
        run.agent_mode = "shadow"
        assert run_identity(run)["mode"] == "shadow"

    def test_an_off_run_says_off(self):
        run = agent_mode.not_run(AGENT, "go", TriggerType.WORKFLOW, None, "test-tenant")
        assert run.agent_mode == "off"

    async def test_the_runner_records_the_effective_mode(self, runner, mock_litellm_response):
        run, _ = await _run(
            runner, mock_litellm_response, _config("shadow"), trigger_type=TriggerType.CRON
        )
        assert run.agent_mode == "shadow"
        run, _ = await _run(
            runner, mock_litellm_response, _config("live"), trigger_type=TriggerType.CRON
        )
        assert run.agent_mode == "live"
        with agent_mode.mode_scope(agent_mode.SHADOW):  # a parent in shadow: stricter wins
            run, _ = await _run(
                runner, mock_litellm_response, _config("live"), trigger_type=TriggerType.SUB_AGENT
            )
        assert run.agent_mode == "shadow"

    @pytest.mark.parametrize("parallel", [False, True])
    @pytest.mark.parametrize("mode", ["live", "shadow", "off"])
    async def test_a_later_step_reads_it(self, engine_config, monkeypatch, mode, parallel):
        from robothor.engine import config as config_module
        from robothor.engine import dedup, delivery
        from robothor.engine.models import WorkflowDef, WorkflowStepDef, WorkflowStepType
        from robothor.engine.workflow import WorkflowEngine, _render_template

        monkeypatch.setattr(
            config_module, "load_agent_config_or_reason", lambda *a, **k: (_config(mode), None)
        )
        monkeypatch.setattr(dedup, "try_acquire", AsyncMock(return_value=True))
        monkeypatch.setattr(dedup, "release", AsyncMock())
        monkeypatch.setattr(delivery, "deliver", AsyncMock())
        if mode == "off":
            agent_run = agent_mode.not_run(AGENT, "go", TriggerType.WORKFLOW, None, "t")
        else:
            agent_run = AgentRun(agent_id=AGENT, status=RunStatus.COMPLETED, output_text="ok")
            agent_run.agent_mode = mode
        runner = MagicMock()
        runner.execute = AsyncMock(return_value=agent_run)
        act = WorkflowStepDef(id="act", type=WorkflowStepType.AGENT, agent_id=AGENT, message="go")
        step = (
            WorkflowStepDef(id="fan", type=WorkflowStepType.PARALLEL, parallel_steps=[act])
            if parallel
            else act
        )
        engine = WorkflowEngine(engine_config, runner)
        engine._workflows["wf"] = WorkflowDef(id="wf", name="wf", steps=[step], timeout_seconds=60)
        engine._persist_run_start = MagicMock()
        engine._persist_run_end = MagicMock()
        engine._persist_step = MagicMock()
        run = await engine.execute("wf")

        assert run.context["steps"]["act"]["mode"] == mode
        assert _render_template("{{ steps.act.mode }}", run.context) == mode
        if mode == "off":
            assert run.context["steps"]["act"]["status"] == "failed"


# ─── an agent switched off says nothing either ───────────────────────


def _off_run(trigger: TriggerType = TriggerType.TELEGRAM) -> AgentRun:
    return agent_mode.not_run(AGENT, "hello?", trigger, None, "test-tenant")


async def test_an_off_agent_posts_nothing_to_telegram(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import delivery
    from robothor.engine.telegram_delivery import TelegramDeliveryMixin
    from robothor.engine.telegram_progress import deliver_reply

    send = AsyncMock(return_value=[object()])
    run = _off_run()
    assert run.error_message, "the off run carries its reason, for the run record"
    sent = await deliver_reply(None, run, "12345", send)
    send.assert_not_called()
    assert sent == []

    monkeypatch.setattr(delivery, "_persist_delivery_status", AsyncMock())
    await TelegramDeliveryMixin()._record_interactive_delivery(run, sent)
    assert run.delivery_status == agent_mode.OFF_DELIVERY_STATUS


@pytest.mark.usefixtures("current_chat_cache")
async def test_an_off_agent_answers_nothing_on_a_channel(monkeypatch: pytest.MonkeyPatch):
    from robothor.engine import chat_store
    from robothor.engine.channels import inbound
    from robothor.engine.channels.access import AccessDecision

    class _Session:
        history: list[Any] = []

    async def allow(*_a: Any, **_kw: Any) -> AccessDecision:
        return AccessDecision(allowed=True)

    saved = AsyncMock()
    monkeypatch.setattr(inbound, "get_shared_session", lambda key: _Session())
    monkeypatch.setattr(inbound.access, "evaluate", allow)
    monkeypatch.setattr(chat_store, "save_exchange_async", saved)
    runner = MagicMock()
    runner.execute = AsyncMock(return_value=_off_run(TriggerType.CHANNEL))
    result = await inbound.handle_message(
        channel="teams",
        native_id="29:bob",
        text="anyone there?",
        runner=runner,
        tenant_id="test-tenant",
        session_key="agent:main:teams:19:x",
    )
    assert result.reply == ""
    assert result.reply != inbound.NO_OUTPUT_REPLY
    assert result.kind == "held"
    saved.assert_not_called()


class _Cursor:
    """Answers each run query with only the columns its last SELECT names."""

    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def execute(self, sql: str, _params: Any = None) -> None:
        head = sql.rsplit("SELECT", 1)[1].split("FROM", 1)[0]
        columns = [c.strip().split(" AS ")[-1].removeprefix("r.") for c in head.split(",")]
        self._rows = [{c: self._row.get(c) for c in columns}]

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


@pytest.mark.parametrize(
    ("status", "text"),
    [("shadow", "Hello Bob, your order shipped."), ("suppressed_off", "")],
)
def test_the_chat_outcome_does_not_show_a_held_reply(monkeypatch, status, text):
    from contextlib import contextmanager, nullcontext
    from types import SimpleNamespace

    from robothor.engine import chat_recovery

    row = {
        "id": "run-1",
        "agent_id": AGENT,
        "status": "completed",
        "output_text": text,
        "error_message": None,
        "verified_status": None,
        "delivery_status": status,
    }

    @contextmanager
    def connection() -> Any:
        conn = MagicMock()
        conn.cursor.return_value = _Cursor(row)
        yield conn

    monkeypatch.setattr(chat_recovery, "get_connection", connection)
    monkeypatch.setattr(chat_recovery, "tenant_scope", lambda _t: nullcontext())
    monkeypatch.setattr(chat_recovery, "request_key", lambda *a: "req-1")
    for name in ("family_calendar_receipts", "family_effect_receipts", "family_goal_receipts"):
        monkeypatch.setattr(chat_recovery, name, lambda *a: [])
    auth = SimpleNamespace(tenant_id="test-tenant", user_id="u-1")
    outcome = chat_recovery.read_outcome(auth, "session", "client")
    assert outcome["text"] == ""
