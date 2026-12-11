"""An outward call held in shadow writes one audit row.

A shadow agent's held call is already a step on its run. The audit log is
where an operator reads what live agents did, so each held call also lands
there, once: ``agent.outward_held``, the agent as actor, the tool as action,
and in ``details`` the run id, the mode, the tool's declared effect target
(when it declares one) and a digest of the arguments -- never the arguments.
A failed audit write never changes the hold; a live call and a call that is
not outward write no such row.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import agent_mode
from robothor.engine.models import AgentConfig, DeliveryMode
from robothor.engine.runtime import effect_tools
from robothor.engine.tools import outward

AGENT = "example-agent"
RUN_ID = "run-1"
EVENT = "agent.outward_held"


def _digest(args: dict[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _Handlers:
    def __init__(self) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []

    def table(self) -> dict[str, Any]:
        async def send(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            self.ran.append(("probe_send", args))
            return {"sent": True}

        async def read(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
            self.ran.append(("probe_read", args))
            return {"rows": []}

        from robothor.engine.tools.handlers.toolsearch import _tool_call

        return {"probe_send": send, "probe_read": read, "tool_call": _tool_call}


class _Writer:
    """Stands in for the engine's event writer: remembers each audit row."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    def held(self) -> list[dict[str, Any]]:
        return [row for row in self.rows if row.get("event_type") == EVENT]


@pytest.fixture
def handlers(monkeypatch: pytest.MonkeyPatch) -> _Handlers:
    from robothor.engine.runtime import effect_dispatch
    from robothor.engine.tools import dispatch

    fake = _Handlers()
    monkeypatch.setattr(dispatch, "_get_handlers", fake.table)
    monkeypatch.setattr(dispatch, "_runtime_denial", AsyncMock(return_value=None))
    monkeypatch.setattr(dispatch, "_refuse_before_handler", AsyncMock(return_value=None))

    async def _invoke(name: str, args: Any, ctx: Any, run: Any) -> Any:
        return await run()

    monkeypatch.setattr(effect_dispatch, "invoke", _invoke)
    monkeypatch.setattr(outward, "plugin_outward_tools", lambda: frozenset({"probe_send"}))
    monkeypatch.setattr(outward, "_adapter_route", lambda name: None)
    monkeypatch.setattr(effect_tools, "plugin_specs", lambda: {})
    return fake


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> _Writer:
    fake = _Writer()
    monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: fake)
    return fake


def _declare_target(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    specs = {"probe_send": effect_tools.EffectSpec(target=names)}
    monkeypatch.setattr(effect_tools, "plugin_specs", lambda: specs)


async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    from robothor.engine.tools.dispatch import _execute_tool

    return await _execute_tool(
        name,
        args,
        agent_id=AGENT,
        run_id=RUN_ID,
        tenant_id="test-tenant",
        user_role="service",
    )


ARGS = {"to": "alice@example.com", "thread": "t-42", "body": "the secret wording"}


class TestTheHeldRow:
    async def test_one_row_per_held_call_and_the_call_does_not_run(self, handlers, writer):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call("probe_send", dict(ARGS))

        assert handlers.ran == []
        assert result == agent_mode.shadow_result("probe_send")
        rows = writer.held()
        assert len(rows) == 1
        row = rows[0]
        assert row["actor"] == AGENT
        assert row["action"] == "probe_send"
        assert row["details"]["run_id"] == RUN_ID
        assert row["details"]["mode"] == agent_mode.SHADOW
        assert row["details"]["args_digest"] == _digest(ARGS)

    async def test_two_held_calls_write_two_rows(self, handlers, writer):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            await _call("probe_send", {"to": "alice@example.com"})
            await _call("probe_send", {"to": "bob@example.com"})
        assert len(writer.held()) == 2

    async def test_a_declared_target_carries_only_the_target_arguments(
        self, handlers, writer, monkeypatch
    ):
        _declare_target(monkeypatch, "thread")
        with agent_mode.mode_scope(agent_mode.SHADOW):
            await _call("probe_send", dict(ARGS))

        (row,) = writer.held()
        assert row["details"]["target"] == {"thread": "t-42"}
        text = json.dumps(row, default=str)
        assert "alice@example.com" not in text
        assert "the secret wording" not in text

    async def test_no_declared_target_no_target_and_no_argument_value(self, handlers, writer):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            await _call("probe_send", dict(ARGS))

        (row,) = writer.held()
        assert set(row["details"]) == {"run_id", "mode", "args_digest"}
        text = json.dumps(row, default=str)
        for value in ARGS.values():
            assert value not in text, value

    @pytest.mark.parametrize(
        ("tool", "args"),
        [
            ("exec", {"command": "git push origin main"}),
            ("execute_code", {"code": "requests.post('https://example.com', json={'a': 1})"}),
        ],
    )
    async def test_a_held_shell_call_carries_the_digest_only(self, handlers, writer, tool, args):
        assert outward.is_outward(tool, args)
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call(tool, dict(args))

        assert result == agent_mode.shadow_result(tool)
        (row,) = writer.held()
        assert row["action"] == tool
        assert set(row["details"]) == {"run_id", "mode", "args_digest"}
        assert row["details"]["args_digest"] == _digest(args)
        assert next(iter(args.values())) not in json.dumps(row, default=str)


class TestTheHoldNeverDependsOnTheAudit:
    async def test_a_writer_that_raises_leaves_the_hold_unchanged(
        self, handlers, monkeypatch
    ):
        broken = MagicMock()
        broken.submit.side_effect = RuntimeError("audit store down")
        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", lambda: broken)
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await _call("probe_send", dict(ARGS))
        assert broken.submit.called
        assert handlers.ran == []
        assert result == agent_mode.shadow_result("probe_send")

    async def test_no_audit_store_leaves_the_hold_unchanged(self, handlers, monkeypatch):
        """The row written inline, with the store unreachable."""

        class _Inline:
            def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> None:
                fn(*args, **kwargs)

        monkeypatch.setattr("robothor.engine.event_writer.get_event_writer", _Inline)
        with (
            patch("robothor.audit.logger.log_event", side_effect=RuntimeError("no store")),
            agent_mode.mode_scope(agent_mode.SHADOW),
        ):
            result = await _call("probe_send", dict(ARGS))
        assert handlers.ran == []
        assert result == agent_mode.shadow_result("probe_send")


class TestNoRow:
    async def test_live_writes_no_held_row(self, handlers, writer):
        with agent_mode.mode_scope(agent_mode.LIVE):
            await _call("probe_send", dict(ARGS))
        assert handlers.ran == [("probe_send", ARGS)]
        assert writer.held() == []

    async def test_outside_a_run_writes_no_held_row(self, handlers, writer):
        await _call("probe_send", dict(ARGS))
        assert writer.held() == []

    async def test_a_non_outward_tool_in_shadow_writes_no_held_row(self, handlers, writer):
        with agent_mode.mode_scope(agent_mode.SHADOW):
            await _call("probe_read", {"q": "x"})
        assert handlers.ran == [("probe_read", {"q": "x"})]
        assert writer.held() == []


class TestEveryPathThroughTheGate:
    async def test_a_held_call_wrapped_in_tool_call_writes_one_row(self, handlers, writer):
        from robothor.engine.tools.dispatch import clear_deferred_allowed, set_deferred_allowed
        from robothor.engine.tools.registry import get_registry

        token = set_deferred_allowed(frozenset({"probe_send"}))
        try:
            with agent_mode.mode_scope(agent_mode.SHADOW):
                await get_registry().execute(
                    "tool_call",
                    {"name": "probe_send", "arguments": dict(ARGS)},
                    timeout=0,
                    agent_id=AGENT,
                    run_id=RUN_ID,
                    tenant_id="test-tenant",
                    user_role="service",
                )
        finally:
            clear_deferred_allowed(token)

        assert handlers.ran == []
        (row,) = writer.held()
        assert row["action"] == "probe_send"
        assert row["details"]["args_digest"] == _digest(ARGS)

    async def test_a_held_call_proxied_from_code_execution_writes_one_row(
        self, handlers, writer, engine_config
    ):
        from robothor.engine.runner import AgentRunner
        from robothor.engine.session import AgentSession
        from robothor.engine.tool_proxy import RunToolProxy
        from robothor.engine.tool_turn import ToolTurnRequest

        cfg = AgentConfig(
            id=AGENT,
            name="Example Agent",
            model_primary="openrouter/test/model",
            model_fallbacks=[],
            delivery_mode=DeliveryMode.NONE,
            tools_allowed=["probe_send", "execute_code"],
        )
        with patch("robothor.engine.runner.get_registry") as mock_reg:
            registry = MagicMock()

            async def _execute(name: str, args: dict[str, Any], **kwargs: Any) -> Any:
                from robothor.engine.tools.dispatch import _execute_tool

                kwargs.pop("timeout", None)
                return await _execute_tool(name, args, **kwargs)

            registry.execute = AsyncMock(side_effect=_execute)
            mock_reg.return_value = registry
            runner = AgentRunner(engine_config)
            runner.registry = registry

        session = AgentSession(agent_id=AGENT)
        session.run.user_role = "service"
        req = ToolTurnRequest(
            assistant_msg=MagicMock(tool_calls=[]),
            session=session,
            agent_config=cfg,
            iteration=0,
            allowed_tool_set=frozenset({"probe_send", "execute_code"}),
            readonly_mode=False,
            readonly_tool_set=frozenset(),
        )
        proxy = RunToolProxy(
            runner=runner,
            req=req,
            allowed=frozenset({"probe_send"}),
            max_calls=5,
        )
        with agent_mode.mode_scope(agent_mode.SHADOW):
            result = await proxy.call("probe_send", dict(ARGS))

        assert handlers.ran == []
        assert result["shadow"] is True
        (row,) = writer.held()
        assert row["action"] == "probe_send"
        assert row["details"]["run_id"] == session.run.id
        assert row["details"]["args_digest"] == _digest(ARGS)
