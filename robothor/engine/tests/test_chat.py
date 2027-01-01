"""Tests for the chat HTTP endpoints — SSE streaming webchat."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from robothor.engine.chat import _sessions, init_chat, router
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.identity import IdentityContext


@pytest.fixture
def mock_runner(engine_config):
    """Create a mock AgentRunner."""
    runner = MagicMock()
    runner.config = engine_config
    return runner


@pytest.fixture
def chat_app(engine_config, mock_runner, current_chat_cache):
    """Create a FastAPI app with chat router mounted."""
    from fastapi import FastAPI

    # Clean sessions BEFORE init to avoid leftover state
    _sessions.clear()

    app = FastAPI()
    # Mock DB restore so real DB data doesn't pollute tests
    with patch("robothor.engine.chat.load_all_sessions", return_value={}):
        init_chat(mock_runner, engine_config)
    app.include_router(router)
    yield app
    # Clean up sessions between tests
    _sessions.clear()


@pytest.fixture
async def client(chat_app):
    """Async HTTP client for testing."""
    transport = ASGITransport(app=chat_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class TestChatSend:
    @pytest.mark.asyncio
    async def test_streams_sse_delta_and_done(self, client, mock_runner):
        """Verify delta + done events are streamed."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Hello from Robothor!",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            on_content = kwargs.get("on_content")
            if on_content:
                await on_content("Hello")
                await on_content("Hello from")
                await on_content("Hello from Robothor!")
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "test:main:web", "message": "hi"},
        )
        assert res.status_code == 200
        assert res.headers["content-type"] == "text/event-stream; charset=utf-8"

        body = res.text
        events = _parse_sse(body)

        # Should have delta events followed by done
        delta_events = [e for e in events if e["event"] == "delta"]
        done_events = [e for e in events if e["event"] == "done"]

        assert len(delta_events) >= 1
        assert len(done_events) == 1
        assert done_events[0]["data"]["text"] == "Hello from Robothor!"

    @pytest.mark.asyncio
    async def test_missing_message_returns_400(self, client):
        """The message is the only required field.

        ``session_key`` is no longer one: the Helm stopped sending it and the
        engine resolves the caller's own session (``_effective_session_key``),
        so an omitted key is the main key rather than a bad request.
        """
        res = await client.post("/chat/send", json={"session_key": "x"})
        assert res.status_code == 400

        res = await client.post("/chat/send", json={})
        assert res.status_code == 400

    @pytest.mark.asyncio
    # The suite-wide budget is 30s (pytest.ini) and this test awaits TWO
    # concurrent SSE bodies. Each stream can spend up to SSE_KEEPALIVE_INTERVAL
    # (15s) waiting on its queue, so 2x15 lands exactly on the global limit and
    # the test becomes a coin-flip decided by how loaded the event loop is: it
    # passes alone in 0.4s, passes in a 48s full run, and errors in a 77s one.
    # Raised rather than deleted because the assertions are still worth making,
    # and rather than "fixed" by loosening the global budget for 5,303 tests.
    @pytest.mark.timeout(90)
    async def test_concurrent_requests_both_succeed(self, client, mock_runner):
        """Two concurrent requests to same session both return 200."""
        call_count = 0

        async def fake_execute(**kwargs):
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.05)
            return AgentRun(
                status=RunStatus.COMPLETED,
                output_text=f"reply-{call_count}",
                trigger_type=TriggerType.WEBCHAT,
            )

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res1, res2 = await asyncio.gather(
            client.post(
                "/chat/send",
                json={"session_key": "conc:main:test", "message": "first"},
            ),
            client.post(
                "/chat/send",
                json={"session_key": "conc:main:test", "message": "second"},
            ),
        )
        assert res1.status_code == 200
        assert res2.status_code == 200


class TestChatHistory:
    @pytest.mark.asyncio
    async def test_json_export_hides_stored_sender_fields_after_reload(self, client):
        from robothor.engine.chat import ChatSession

        key = "hist:main:export"
        message = {
            "role": "user",
            "content": "Review my list",
            "sender_user_id": "example-author",
            "sender_is_service": True,
        }
        session = ChatSession()
        session.history.append(message.copy())
        _sessions[key] = session
        res = await client.get("/chat/export", params={"format": "json", "session_key": key})
        assert res.status_code == 200
        assert res.json()["history"] == [{"role": "user", "content": "Review my list"}]
        assert session.history[0] == message

    @pytest.mark.asyncio
    async def test_empty_history(self, client):
        """Empty session returns empty messages."""
        res = await client.get("/chat/history?session_key=new-session")
        assert res.status_code == 200
        data = res.json()
        assert data["sessionKey"] == "new-session"
        assert data["messages"] == []

    @pytest.mark.asyncio
    async def test_history_after_send(self, client, mock_runner):
        """History includes messages after a chat.send."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="I'm here!",
            trigger_type=TriggerType.WEBCHAT,
        )
        mock_runner.execute = AsyncMock(return_value=run)

        # Send a message
        await client.post(
            "/chat/send",
            json={"session_key": "hist:main:test", "message": "hello"},
        )

        # Check history
        res = await client.get("/chat/history?session_key=hist:main:test")
        data = res.json()
        assert len(data["messages"]) == 2
        assert data["messages"][0]["role"] == "user"
        assert data["messages"][0]["content"] == "hello"
        assert data["messages"][1]["role"] == "assistant"
        assert data["messages"][1]["content"] == "I'm here!"

    @pytest.mark.asyncio
    async def test_missing_session_key_reads_the_callers_own_session(self, client):
        """No key means the caller's own session, not a bad request.

        The browser has nothing useful to say about which session it is in, so
        it stopped saying anything; the answer names the key the server chose.
        """
        res = await client.get("/chat/history")
        assert res.status_code == 200
        assert res.json()["sessionKey"]


class TestChatInject:
    @pytest.mark.asyncio
    async def test_inject_adds_system_message(self, client):
        """Inject adds a system message to history."""
        res = await client.post(
            "/chat/inject",
            json={
                "session_key": "inject:main:test",
                "message": "You have a canvas",
                "label": "canvas-init",
            },
        )
        assert res.status_code == 200
        assert res.json()["ok"] is True

        # Verify it's in history
        hist = await client.get("/chat/history?session_key=inject:main:test")
        messages = hist.json()["messages"]
        assert len(messages) == 1
        assert messages[0]["role"] == "system"
        assert messages[0]["content"] == "You have a canvas"


class TestChatAbort:
    @pytest.mark.asyncio
    async def test_abort_with_no_active_task(self, client):
        """Abort when nothing is running returns ok but aborted=False."""
        res = await client.post(
            "/chat/abort",
            json={"session_key": "abort:main:test"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["ok"] is True
        assert data["aborted"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "writer", "extra"),
    [
        ("inject", "save_message_async", {"message": "Use the new heading."}),
        ("clear", "clear_session_async", {}),
    ],
)
async def test_history_control_waits_for_the_ordered_write(client, route, writer, extra):
    """A subsequent page can read the database instead of the in-memory tail."""
    entered = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def write(*args, **kwargs):
        entered.set()
        await release.wait()
        finished.set()

    with patch(f"robothor.engine.chat.{writer}", side_effect=write) as persist:
        response = asyncio.create_task(
            client.post(f"/chat/{route}", json={"session_key": "history:controls", **extra})
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=3)
            assert not response.done(), "history change acknowledged before the write finished"
        finally:
            release.set()
            result = await asyncio.wait_for(response, timeout=3)
            await asyncio.wait_for(finished.wait(), timeout=3)
    assert result.json()["ok"] is True
    persist.assert_awaited_once()


class TestChatClear:
    @pytest.mark.asyncio
    async def test_clear_resets_session(self, client):
        """Clear removes all history."""
        # Add some messages
        await client.post(
            "/chat/inject",
            json={"session_key": "clear:main:test", "message": "msg1"},
        )
        await client.post(
            "/chat/inject",
            json={"session_key": "clear:main:test", "message": "msg2"},
        )

        # Verify they exist
        hist = await client.get("/chat/history?session_key=clear:main:test")
        assert len(hist.json()["messages"]) == 2

        # Clear
        res = await client.post(
            "/chat/clear",
            json={"session_key": "clear:main:test"},
        )
        assert res.status_code == 200
        assert res.json()["ok"] is True

        # Verify cleared
        hist = await client.get("/chat/history?session_key=clear:main:test")
        assert len(hist.json()["messages"]) == 0


class TestToolEvents:
    @pytest.mark.asyncio
    async def test_sse_includes_tool_start_and_end(self, client, mock_runner):
        """Verify tool_start and tool_end events appear in the SSE stream."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Found 3 tasks.",
            trigger_type=TriggerType.WEBCHAT,
            model_used="test-model",
            input_tokens=100,
            output_tokens=50,
            duration_ms=500,
        )

        async def fake_execute(**kwargs):
            on_content = kwargs.get("on_content")
            on_tool = kwargs.get("on_tool")

            # Simulate tool call
            if on_tool:
                await on_tool(
                    {
                        "event": "tool_start",
                        "tool": "list_tasks",
                        "args": {"status": "TODO"},
                        "call_id": "call_1",
                    }
                )
                await on_tool(
                    {
                        "event": "tool_end",
                        "tool": "list_tasks",
                        "call_id": "call_1",
                        "duration_ms": 42,
                        "result_preview": "[]",
                        "error": None,
                    }
                )

            # Simulate content
            if on_content:
                await on_content("Found 3 tasks.")

            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "tool:main:test", "message": "list tasks"},
        )
        assert res.status_code == 200

        events = _parse_sse(res.text)

        tool_start = [e for e in events if e["event"] == "tool_start"]
        tool_end = [e for e in events if e["event"] == "tool_end"]
        done = [e for e in events if e["event"] == "done"]

        assert len(tool_start) == 1
        assert tool_start[0]["data"]["tool"] == "list_tasks"
        assert tool_start[0]["data"]["call_id"] == "call_1"

        assert len(tool_end) == 1
        assert tool_end[0]["data"]["duration_ms"] == 42

        # Done event should include metadata
        assert len(done) == 1
        assert done[0]["data"]["model"] == "test-model"
        assert done[0]["data"]["input_tokens"] == 100
        assert done[0]["data"]["output_tokens"] == 50
        assert done[0]["data"]["duration_ms"] == 500

    @pytest.mark.asyncio
    async def test_done_event_enriched_with_metadata(self, client, mock_runner):
        """Done event includes model, tokens, and duration."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Hello!",
            trigger_type=TriggerType.WEBCHAT,
            model_used="openrouter/xiaomi/mimo-v2-pro",
            input_tokens=200,
            output_tokens=100,
            duration_ms=1234,
        )

        mock_runner.execute = AsyncMock(return_value=run)

        res = await client.post(
            "/chat/send",
            json={"session_key": "meta:main:test", "message": "hi"},
        )

        events = _parse_sse(res.text)
        done = [e for e in events if e["event"] == "done"]
        assert len(done) == 1
        data = done[0]["data"]
        assert data["model"] == "openrouter/xiaomi/mimo-v2-pro"
        assert data["input_tokens"] == 200
        assert data["output_tokens"] == 100
        assert data["duration_ms"] == 1234


class TestHistoryTrimming:
    @pytest.mark.asyncio
    async def test_max_history_cap(self, client, mock_runner):
        """History is trimmed to MAX_HISTORY entries."""
        from robothor.engine.chat import MAX_HISTORY, _get_session

        session = _get_session("trim:main:test")

        # Manually fill history beyond limit
        for i in range(MAX_HISTORY + 10):
            session.history.append({"role": "user", "content": f"msg {i}"})

        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="reply",
            trigger_type=TriggerType.WEBCHAT,
        )
        mock_runner.execute = AsyncMock(return_value=run)

        # Send triggers trim
        await client.post(
            "/chat/send",
            json={"session_key": "trim:main:test", "message": "trigger"},
        )

        assert len(session.history) <= MAX_HISTORY


class TestSSEKeepalive:
    @pytest.mark.asyncio
    async def test_keepalive_emitted_during_slow_execution(self, client, mock_runner):
        """SSE keepalive comments appear when agent execution is slow."""

        async def slow_execute(**kwargs):
            await asyncio.sleep(0.4)
            return AgentRun(
                status=RunStatus.COMPLETED,
                output_text="done",
                trigger_type=TriggerType.WEBCHAT,
            )

        mock_runner.execute = AsyncMock(side_effect=slow_execute)

        with patch("robothor.engine.chat.SSE_KEEPALIVE_INTERVAL", 0.1):
            res = await client.post(
                "/chat/send",
                json={"session_key": "keepalive:main:test", "message": "hi"},
            )

        assert res.status_code == 200
        body = res.text
        # Should contain keepalive comments
        assert ": keepalive" in body
        # Should still have a done event
        events = _parse_sse(body)
        done_events = [e for e in events if e["event"] == "done"]
        assert len(done_events) == 1


class TestConcurrentExecution:
    @pytest.mark.asyncio
    async def test_two_concurrent_requests_both_200(self, client, mock_runner):
        """Two concurrent requests return 200 — no 409 blocking."""

        async def fake_execute(**kwargs):
            await asyncio.sleep(0.05)
            return AgentRun(
                status=RunStatus.COMPLETED,
                output_text="ok",
                trigger_type=TriggerType.WEBCHAT,
            )

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res1, res2 = await asyncio.gather(
            client.post(
                "/chat/send",
                json={"session_key": "dual:main:test", "message": "a"},
            ),
            client.post(
                "/chat/send",
                json={"session_key": "dual:main:test", "message": "b"},
            ),
        )
        assert res1.status_code == 200
        assert res2.status_code == 200


class TestSSEStatusEvents:
    """Tests for on_status lifecycle events forwarded via SSE."""

    @pytest.mark.asyncio
    async def test_sse_emits_iteration_start(self, client, mock_runner):
        """POST /chat/send SSE stream includes iteration_start events."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Done",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            on_status = kwargs.get("on_status")
            on_content = kwargs.get("on_content")
            if on_status:
                await on_status({"event": "iteration_start", "iteration": 1, "max_iterations": 5})
            if on_content:
                await on_content("Done")
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "status:main:test", "message": "hi"},
        )
        assert res.status_code == 200

        events = _parse_sse(res.text)
        iter_events = [e for e in events if e["event"] == "iteration_start"]
        assert len(iter_events) == 1
        assert iter_events[0]["data"]["iteration"] == 1
        assert iter_events[0]["data"]["max_iterations"] == 5

    @pytest.mark.asyncio
    async def test_sse_emits_tools_lifecycle(self, client, mock_runner):
        """POST /chat/send SSE stream includes tools_start and tools_done events."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Found it",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            on_status = kwargs.get("on_status")
            on_content = kwargs.get("on_content")
            if on_status:
                await on_status(
                    {
                        "event": "tools_start",
                        "tools": ["search_memory"],
                        "count": 1,
                        "iteration": 1,
                    }
                )
                await on_status({"event": "tools_done", "iteration": 1})
            if on_content:
                await on_content("Found it")
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "tools:main:test", "message": "search"},
        )
        events = _parse_sse(res.text)

        tools_start = [e for e in events if e["event"] == "tools_start"]
        tools_done = [e for e in events if e["event"] == "tools_done"]
        assert len(tools_start) == 1
        assert len(tools_done) == 1
        assert tools_start[0]["data"]["tools"] == ["search_memory"]

    @pytest.mark.asyncio
    async def test_sse_emits_approval_required_with_the_row_id(self, client, mock_runner):
        """A webchat run has no channel to ask on, so this event IS the ask.

        The Helm renders it and answers through the bridge's approval endpoint,
        which needs the id — an event that announced a question without naming
        it would be a spinner with no button.
        """
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Waiting",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            on_status = kwargs.get("on_status")
            if on_status:
                # Shape emitted by the ask_user handler and by
                # PermissionEscalationManager._announce.
                await on_status(
                    {
                        "event": "approval_required",
                        "kind": "question",
                        "id": "00000000-0000-0000-0000-000000000001",
                        "run_id": "00000000-0000-0000-0000-0000000000ff",
                        "agent_id": "main",
                        "question": "Which vendor?",
                        "options": ["Acme", "Globex"],
                        "expires_at": "2026-01-01T00:00:00+00:00",
                    }
                )
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "approval:main:test", "message": "renew it"},
        )
        events = _parse_sse(res.text)

        asks = [e for e in events if e["event"] == "approval_required"]
        assert len(asks) == 1
        assert asks[0]["data"]["id"] == "00000000-0000-0000-0000-000000000001"
        assert asks[0]["data"]["kind"] == "question"
        assert asks[0]["data"]["options"] == ["Acme", "Globex"]

    @pytest.mark.asyncio
    async def test_a_tool_handler_emit_reaches_the_live_sse_stream(self, client, mock_runner):
        """The whole chain, driven rather than inspected.

        Every other test here calls ``on_status`` directly, and the runner
        wiring is asserted by reading its source. Neither proves that a tool
        handler — which holds only a ``ToolContext`` and has no ``on_status``
        anywhere in scope — can actually reach a browser. That is exactly the
        shape of control this project keeps finding built, merged and inert, so
        this one goes end to end: the real ``session_registry.register`` arms the
        real ``run_status`` sink with the real callback the chat route built, and
        the emit happens through ``run_status.emit_status`` the way
        ``ask_user`` and ``PermissionEscalationManager._announce`` do it.
        """
        from robothor.engine import run_status, session_registry

        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Waiting",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            # Stand in for AgentRunner.execute's own registration, verbatim.
            session = MagicMock()
            session.run_id = run.id
            session_registry.register(session, on_status=kwargs.get("on_status"))
            try:
                delivered = await run_status.emit_status(
                    run.id,
                    {
                        "event": "approval_required",
                        "kind": "question",
                        "id": "q-live",
                        "run_id": run.id,
                        "question": "Which vendor?",
                        "options": ["Acme"],
                    },
                )
                assert delivered, "no sink was armed for the live run"
            finally:
                session_registry.unregister(session)
            # And the sink must not outlive the run window.
            assert await run_status.emit_status(run.id, {"event": "approval_required"}) is False
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "live:main:test", "message": "renew it"},
        )
        events = _parse_sse(res.text)

        asks = [e for e in events if e["event"] == "approval_required"]
        assert len(asks) == 1
        assert asks[0]["data"]["id"] == "q-live"

    @pytest.mark.asyncio
    async def test_sse_tool_events_unchanged(self, client, mock_runner):
        """Adding on_status doesn't break existing on_tool event forwarding."""
        run = AgentRun(
            status=RunStatus.COMPLETED,
            output_text="Done",
            trigger_type=TriggerType.WEBCHAT,
        )

        async def fake_execute(**kwargs):
            on_tool = kwargs.get("on_tool")
            on_status = kwargs.get("on_status")
            if on_tool:
                await on_tool({"event": "tool_start", "tool": "read_file", "call_id": "c1"})
                await on_tool(
                    {
                        "event": "tool_end",
                        "tool": "read_file",
                        "call_id": "c1",
                        "duration_ms": 50,
                    }
                )
            if on_status:
                await on_status({"event": "iteration_start", "iteration": 1, "max_iterations": 5})
            return run

        mock_runner.execute = AsyncMock(side_effect=fake_execute)

        res = await client.post(
            "/chat/send",
            json={"session_key": "coexist:main:test", "message": "read"},
        )
        events = _parse_sse(res.text)

        tool_starts = [e for e in events if e["event"] == "tool_start"]
        tool_ends = [e for e in events if e["event"] == "tool_end"]
        iter_starts = [e for e in events if e["event"] == "iteration_start"]

        assert len(tool_starts) == 1
        assert len(tool_ends) == 1
        assert len(iter_starts) == 1


class TestIdentityThreading:
    """Task 2 — chat.py resolves identity once per request and passes it to
    every execute()/execute_deep() call. Service-typ tokens (no human on the
    other end) get identity=None."""

    @pytest.mark.asyncio
    async def test_send_passes_resolved_identity(self, client, mock_runner):
        identity = IdentityContext(
            tenant_id="test-tenant",
            channel="webchat",
            identifier="loopback-development-operator",
            verified=True,
            display_name="Alice",
        )
        run = AgentRun(
            status=RunStatus.COMPLETED, output_text="hi", trigger_type=TriggerType.WEBCHAT
        )
        mock_runner.execute = AsyncMock(return_value=run)

        with patch("robothor.identity.resolve_identity", return_value=identity) as mock_resolve:
            res = await client.post(
                "/chat/send",
                json={"session_key": "idtest:main:web", "message": "hi"},
            )

        assert res.status_code == 200
        mock_resolve.assert_called_once_with(
            "webchat", "loopback-development-operator", "test-tenant"
        )
        assert mock_runner.execute.call_args.kwargs["identity"] is identity

    @pytest.mark.asyncio
    async def test_send_service_auth_gets_no_identity(self, client, mock_runner):
        """A service-typ token (agent/engine → bridge) is not a human —
        resolve_identity is never called and identity=None reaches execute()."""
        from robothor.auth.deps import AuthContext

        service_auth = AuthContext(
            user_id="svc-agent",
            tenant_id="test-tenant",
            role="service",
            typ="service",
            agent_id="main",
        )
        run = AgentRun(
            status=RunStatus.COMPLETED, output_text="hi", trigger_type=TriggerType.WEBCHAT
        )
        mock_runner.execute = AsyncMock(return_value=run)

        with (
            patch("robothor.engine.chat._auth_context", return_value=service_auth),
            patch("robothor.identity.resolve_identity") as mock_resolve,
            patch("robothor.engine.chat.save_exchange_async", new_callable=AsyncMock) as save,
            patch("robothor.engine.chat.remember_exchange"),
        ):
            res = await client.post(
                "/chat/send",
                json={"session_key": "idtest:main:svc", "message": "hi"},
            )
            assert save.call_args.kwargs["user_extras"] == {
                "sender_user_id": "svc-agent",
                "sender_is_service": True,
            }

        assert res.status_code == 200
        mock_resolve.assert_not_called()
        assert mock_runner.execute.call_args.kwargs["identity"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["plan", "approved", "deep-approved", "deep"])
    async def test_service_turns_keep_their_origin_outside_normal_chat(
        self, client, mock_runner, kind, current_chat_cache
    ):
        from robothor.auth.deps import AuthContext

        service = AuthContext(
            user_id="svc-agent", tenant_id="test-tenant", role="service", typ="service"
        )
        key = "agent:main:user:svc-agent"
        initial = AgentRun(status=RunStatus.COMPLETED, output_text="Save the plan [PLAN_READY]")
        final = AgentRun(status=RunStatus.COMPLETED, output_text="Work complete")
        mock_runner.execute = AsyncMock(side_effect=[initial, final])
        mock_runner.execute_deep = AsyncMock(return_value=final)
        with (
            patch("robothor.engine.chat._auth_context", return_value=service),
            patch("robothor.engine.chat.save_exchange_async", new_callable=AsyncMock) as save,
            patch("robothor.engine.chat.save_plan_state_async", new_callable=AsyncMock),
            patch("robothor.engine.chat_plan_claim.claim_plan", return_value=True),
            patch("robothor.engine.chat_plan_claim.clear_claim"),
        ):
            if kind == "deep":
                result = await client.post(
                    "/chat/deep/start", json={"session_key": key, "query": "Review my list"}
                )
            else:
                result = await client.post(
                    "/chat/plan/start",
                    json={
                        "session_key": key,
                        "message": "Review my list",
                        "deep_plan": kind == "deep-approved",
                    },
                )
                if kind.endswith("approved"):
                    save.reset_mock()
                    result = await client.post(
                        "/chat/plan/approve",
                        json={"session_key": key, "plan_id": _sessions[key].active_plan.plan_id},
                    )
            assert result.status_code == 200
            save.assert_called_once()
            assert save.call_args.kwargs.get("user_extras") == {
                "sender_user_id": "svc-agent",
                "sender_is_service": True,
            }

    @pytest.mark.asyncio
    async def test_interrupted_service_request_keeps_its_origin(self):
        from types import SimpleNamespace

        from robothor.auth.deps import AuthContext
        from robothor.engine.chat import ChatSession
        from robothor.engine.chat_delivery import deliver_interruption
        from robothor.engine.runtime.current import active_context

        service = AuthContext(
            user_id="svc-agent", tenant_id="test-tenant", role="service", typ="service"
        )
        request = SimpleNamespace(
            tenant_id=service.tenant_id, principal_id=service.user_id, request_id="example"
        )
        saved = {"text": "Work stopped", "run_id": "example"}
        session = ChatSession()
        marker = active_context.set(request)
        try:
            with (
                patch("robothor.engine.chat_delivery._saved_request", return_value=saved),
                patch(
                    "robothor.engine.chat_store.save_exchange_async", new_callable=AsyncMock
                ) as save,
            ):
                assert await deliver_interruption(
                    asyncio.Queue(),
                    session,
                    service,
                    "agent:main:user:svc-agent",
                    "Review my list",
                )
                save.assert_called_once()
                assert save.call_args.kwargs["user_extras"] == {
                    "sender_user_id": "svc-agent",
                    "sender_is_service": True,
                }
                await asyncio.sleep(0)
                assert "sender_is_service" not in str(session.history)
                assert "sender_user_id" not in str(session.history)
        finally:
            active_context.reset(marker)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "author_service,approver_kind",
        [("example-writer", "service"), ("example-writer", "user"), (None, "service")],
    )
    async def test_interrupted_plan_preserves_the_writer(self, author_service, approver_kind):
        from types import SimpleNamespace

        from robothor.auth.deps import AuthContext
        from robothor.engine.chat import ChatSession
        from robothor.engine.chat_delivery import deliver_plan_interruption
        from robothor.engine.models import PlanState
        from robothor.engine.runtime.current import active_context
        from robothor.memory.conversation_ingest import _Authors

        reviewer = AuthContext(
            user_id="example-reviewer",
            tenant_id="test-tenant",
            role="service" if approver_kind == "service" else "member",
            typ=approver_kind,
        )
        key = "agent:main:user:example-member"
        plan = PlanState(
            "example-plan", "Read the list", "Review my list", request_service_id=author_service
        )
        request = SimpleNamespace(
            tenant_id=reviewer.tenant_id, principal_id=reviewer.user_id, request_id="example"
        )
        saved = {"text": "Work stopped", "run_id": "example"}
        session = ChatSession()
        marker = active_context.set(request)
        try:
            with (
                patch("robothor.engine.chat_delivery._saved_request", return_value=saved),
                patch("robothor.engine.chat_plan_claim.finish_plan", new_callable=AsyncMock),
                patch(
                    "robothor.engine.chat_store.save_exchange_async", new_callable=AsyncMock
                ) as save,
            ):
                await deliver_plan_interruption(
                    asyncio.Queue(), session, reviewer, key, plan, asyncio.CancelledError()
                )
                await asyncio.sleep(0)
                save.assert_awaited_once()
                assert save.call_args.args[1] == plan.original_message
                extra = save.call_args.kwargs["user_extras"]
                expected = (
                    {"sender_user_id": author_service, "sender_is_service": True}
                    if author_service
                    else None
                )
                assert extra == expected
                authors = _Authors(reviewer.tenant_id, "person:example", key, "agent:main:primary")
                assert authors.is_owner(extra or {}) is (author_service is None)
                assert "sender_is_service" not in str(session.history)
                assert "sender_user_id" not in str(session.history)
        finally:
            active_context.reset(marker)

    @pytest.mark.asyncio
    async def test_plan_start_passes_resolved_identity(self, client, mock_runner):
        identity = IdentityContext(
            tenant_id="test-tenant",
            channel="webchat",
            identifier="loopback-development-operator",
            verified=True,
            display_name="Alice",
        )
        run = AgentRun(
            status=RunStatus.COMPLETED, output_text="[PLAN_READY]", trigger_type=TriggerType.WEBCHAT
        )
        mock_runner.execute = AsyncMock(return_value=run)

        with patch("robothor.identity.resolve_identity", return_value=identity):
            res = await client.post(
                "/chat/plan/start",
                json={"session_key": "idtest:main:plan", "message": "do a thing"},
            )

        assert res.status_code == 200
        assert mock_runner.execute.call_args.kwargs["identity"] is identity

    @pytest.mark.asyncio
    async def test_deep_start_passes_resolved_identity(self, client, mock_runner):
        identity = IdentityContext(
            tenant_id="test-tenant",
            channel="webchat",
            identifier="loopback-development-operator",
            verified=True,
            display_name="Alice",
        )
        run = AgentRun(status=RunStatus.COMPLETED, output_text="deep answer")
        mock_runner.execute_deep = AsyncMock(return_value=run)

        with patch("robothor.identity.resolve_identity", return_value=identity):
            res = await client.post(
                "/chat/deep/start",
                json={"session_key": "idtest:main:deep", "query": "what's up"},
            )

        assert res.status_code == 200
        assert mock_runner.execute_deep.call_args.kwargs["identity"] is identity


def _parse_sse(body: str) -> list[dict]:
    """Parse SSE text into a list of {event, data} dicts."""
    events = []
    current_event = ""
    for line in body.split("\n"):
        if line.startswith(":"):
            continue  # SSE comment (keepalive)
        if line.startswith("event: "):
            current_event = line[7:].strip()
        elif line.startswith("data: "):
            try:
                data = json.loads(line[6:])
            except json.JSONDecodeError:
                data = line[6:]
            events.append({"event": current_event, "data": data})
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("send_early", [False, True])
async def test_chat_reply_finishes_but_memory_waits_for_the_save(
    client, mock_runner, monkeypatch, send_early
):
    from robothor.engine import chat
    from robothor.engine.tests.pending_exchange import pending_exchange

    async def execute(**kwargs):
        run = AgentRun(
            status=RunStatus.COMPLETED, output_text="Recorded.", trigger_type=TriggerType.WEBCHAT
        )
        if send_early:
            await kwargs["on_complete"](run)
        return run

    mock_runner.execute = AsyncMock(side_effect=execute)
    async with pending_exchange(monkeypatch, chat):
        response = await client.post(
            "/chat/send",
            json={"session_key": "test:main:web", "message": "I prefer written updates."},
        )
        assert response.status_code == 200
        assert "event: done" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
async def test_a_plan_keeps_the_service_that_wrote_the_request(client, mock_runner, restore):
    """Approval saves a second copy of the original request, not a new statement."""
    from robothor.auth.deps import AuthContext
    from robothor.engine.chat_restore import apply_restored_sessions

    writer = AuthContext(
        user_id="example-author", tenant_id="test-tenant", role="service", typ="service"
    )
    approver = AuthContext(
        user_id="example-reviewer", tenant_id="test-tenant", role="service", typ="service"
    )
    key = "agent:main:user:shared-plan"
    mock_runner.execute = AsyncMock(
        side_effect=[
            AgentRun(status=RunStatus.COMPLETED, output_text="Review the steps [PLAN_READY]"),
            AgentRun(status=RunStatus.COMPLETED, output_text="Completed"),
        ]
    )
    with (
        patch("robothor.engine.chat._auth_context", return_value=writer) as source,
        patch("robothor.engine.chat.save_exchange_async", new_callable=AsyncMock) as save,
        patch("robothor.engine.chat.save_plan_state_async", new_callable=AsyncMock) as persist,
        patch("robothor.engine.chat_plan_claim.claim_plan", return_value=True),
        patch("robothor.engine.chat_plan_claim.clear_claim"),
        patch("robothor.engine.chat.remember_exchange"),
    ):
        started = await client.post(
            "/chat/plan/start", json={"session_key": key, "message": "Please review."}
        )
        assert started.status_code == 200
        assert "event: plan" in started.text
        assert writer.user_id not in started.text
        plan_id = _sessions[key].active_plan.plan_id
        initial = save.call_args.kwargs["user_extras"]
        assert initial == {"sender_user_id": writer.user_id, "sender_is_service": True}
        if restore:
            row = persist.await_args.args[1]
            _sessions.clear()
            apply_restored_sessions({key: {"plan_state": row}})
            assert _sessions[key].active_plan.plan_id == plan_id
        save.reset_mock()
        source.return_value = approver
        result = await client.post(
            "/chat/plan/approve", json={"session_key": key, "plan_id": plan_id}
        )
        assert result.status_code == 200
        save.assert_awaited_once()
        assert save.call_args.args[1] == "Please review."
        assert save.call_args.kwargs["user_extras"] == initial
        exported = await client.get("/chat/export", params={"session_key": key, "format": "json"})
        assert exported.status_code == 200
        assert "Please review." in exported.text
        assert writer.user_id not in exported.text
        assert "sender_is_service" not in exported.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raises", "empty"])
@pytest.mark.parametrize("revision", [0, 1])
async def test_webchat_retry_uses_only_the_current_attempt(
    client, mock_runner, monkeypatch, failure, revision
):
    from robothor.engine import chat, chat_store
    from robothor.engine.chat_history import HistoryRead

    exists = bool(revision)

    def current(key, *, tenant_id, limit):
        if not exists:
            return None
        return HistoryRead(tenant_id, key, 31, revision), [] if revision else None

    def upsert(key, *, tenant_id, channel):
        nonlocal exists
        assert channel == "webchat"
        exists = True
        return 31

    monkeypatch.setattr(chat_store, "open_chat_session", upsert)
    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", current)
    monkeypatch.setattr(chat, "remember_exchange", lambda **kwargs: None)
    monkeypatch.setattr(chat, "deliver_interruption", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "save_exchange_async", AsyncMock(return_value=[]))
    empty = AgentRun(status=RunStatus.COMPLETED, output_text="", trigger_type=TriggerType.WEBCHAT)
    valid = AgentRun(
        status=RunStatus.COMPLETED, output_text="Ready", trigger_type=TriggerType.WEBCHAT
    )
    outcomes = ([valid] if revision else []) + [
        ValueError("Offline") if failure == "raises" else empty,
        valid,
        valid,
    ]
    mock_runner.execute = AsyncMock(side_effect=outcomes)

    async def ask(message):
        response = await client.post(
            "/chat/send", json={"session_key": "test:main:web", "message": message}
        )
        assert response.status_code == 200

    if revision:
        await ask("Retired request")
    await ask("Check the stock")
    await ask("Please try again")
    history = mock_runner.execute.await_args.kwargs["conversation_history"] or []
    contents = [row["content"] for row in history]
    assert "Check the stock" in contents
    assert "Retired request" not in contents
    exists = False
    await ask("Start over")
    assert not mock_runner.execute.await_args.kwargs["conversation_history"]


@pytest.mark.asyncio
async def test_rejection_feedback_expires_with_the_next_withdrawal(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from robothor.engine import chat_plan_changes, chat_store
    from robothor.engine.chat import ChatSession
    from robothor.engine.chat_history import HistoryRead, model_history
    from robothor.engine.models import PlanState

    session = ChatSession()
    session.history.append({"role": "assistant", "content": "A retired draft."})
    session.active_plan = PlanState(
        plan_id="draft",
        plan_text="Start",
        original_message="Help",
        created_at=datetime.now(UTC).isoformat(),
    )
    monkeypatch.setattr(chat_plan_changes, "replace_pending_async", AsyncMock(return_value=True))
    revision = 1

    def current(key, *, tenant_id, limit):
        return HistoryRead(tenant_id, key, 10, revision), []

    monkeypatch.setattr(chat_store, "load_model_history_if_withdrawn", current)
    reply = await chat_plan_changes.reject_plan(
        session, SimpleNamespace(tenant_id="sample"), "session", "draft", "Use the short template"
    )
    assert reply.status_code == 200
    rows = await model_history("session", session.history, tenant_id="sample")
    assert len(rows) == 1 and "short template" in rows[0]["content"]
    revision += 1
    assert await model_history("session", session.history, tenant_id="sample") == []
