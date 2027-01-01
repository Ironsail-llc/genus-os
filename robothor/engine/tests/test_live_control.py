"""Steer, stop and progress for a conversation's live run, on any channel.

The engine has always been able to steer or halt a run by ``run_id``
(``interrupt_api``). A chat surface does not know the run id; it knows the
conversation. These tests pin the conversation-to-run lookup, the boundary at
which a steer and a halt land, and the channel-neutral progress line.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from robothor.engine import live_control, session_registry
from robothor.engine.loop_guards import GuardState, check_iteration_guards
from robothor.engine.models import RunStatus, StepType, TriggerType
from robothor.engine.request_runtime import observe_request
from robothor.engine.session import AgentSession

KEY = "agent:main:slack:C123"
TENANT = "tenant-a"


@pytest.fixture(autouse=True)
def _clear_registry():
    for run_id in session_registry.active_run_ids():
        session_registry.unregister(run_id)
    yield
    for run_id in session_registry.active_run_ids():
        session_registry.unregister(run_id)


def _session(tenant: str = TENANT) -> AgentSession:
    session = AgentSession("main", TriggerType.SLACK, None, tenant)
    session.start("system", "draft the report", [])
    return session


def _boundary(session: AgentSession) -> bool:
    """One pass of the loop's iteration guards: True means the loop stops."""
    return check_iteration_guards(
        session,
        SimpleNamespace(id="main"),
        watchdog=None,
        wallclock_deadline=None,
        wallclock_ceiling=0,
        state=GuardState(),
    )


def _steering_turns(session: AgentSession) -> list[str]:
    return [
        m["content"]
        for m in session.messages
        if m["role"] == "user" and str(m["content"]).startswith("[operator steering update]")
    ]


class TestConversationLookup:
    @pytest.mark.asyncio
    async def test_a_run_started_in_the_scope_is_found_by_its_conversation(self):
        session = _session()
        with live_control.conversation_scope(KEY):
            async with observe_request(session, None):
                assert live_control.find_live_run(KEY, tenant_id=TENANT) == session.run_id
        assert live_control.find_live_run(KEY, tenant_id=TENANT) is None

    @pytest.mark.asyncio
    async def test_a_run_outside_any_scope_belongs_to_no_conversation(self):
        session = _session()
        async with observe_request(session, None):
            assert live_control.find_live_run(KEY, tenant_id=TENANT) is None

    @pytest.mark.asyncio
    async def test_a_sub_agent_started_inside_the_run_is_not_the_conversations_run(self):
        parent, child = _session(), _session()
        with live_control.conversation_scope(KEY):
            async with observe_request(parent, None):
                async with observe_request(child, None):
                    assert live_control.find_live_run(KEY, tenant_id=TENANT) == parent.run_id

    @pytest.mark.asyncio
    async def test_a_verification_retry_keeps_the_runs_conversation(self):
        """run_lifecycle enters observe_request a second time on the same session."""
        session = _session()
        with live_control.conversation_scope(KEY):
            async with observe_request(session, None):
                pass
            async with observe_request(session, None):
                assert live_control.find_live_run(KEY, tenant_id=TENANT) == session.run_id

    @pytest.mark.asyncio
    async def test_another_tenants_run_is_never_found(self):
        session = _session(tenant="tenant-b")
        with live_control.conversation_scope(KEY):
            async with observe_request(session, None):
                assert live_control.find_live_run(KEY, tenant_id=TENANT) is None
                assert live_control.steer_conversation(KEY, "x", tenant_id=TENANT) is False
                assert live_control.interrupt_conversation(KEY, tenant_id=TENANT) is False
        assert _steering_turns(session) == []
        assert session.consume_interrupt() is None


class TestSteerAndStopLandAtTheBoundary:
    @pytest.mark.asyncio
    async def test_a_steer_during_a_run_is_consumed_at_the_next_iteration_boundary(self):
        session = _session()
        steered = asyncio.Event()
        boundary_results: list[bool] = []

        async def run() -> None:
            with live_control.conversation_scope(KEY):
                async with observe_request(session, None):
                    await steered.wait()
                    assert _steering_turns(session) == [], "nothing lands before the boundary"
                    boundary_results.append(_boundary(session))

        task = asyncio.create_task(run())
        while live_control.find_live_run(KEY, tenant_id=TENANT) is None:
            await asyncio.sleep(0)
        assert live_control.steer_conversation(KEY, "use the EU region", tenant_id=TENANT)
        steered.set()
        await task

        assert boundary_results == [False], "a steer never stops the run"
        assert _steering_turns(session) == ["[operator steering update]\nuse the EU region"]

    @pytest.mark.asyncio
    async def test_an_interrupt_ends_the_run_cancelled_not_failed(self):
        session = _session()
        with live_control.conversation_scope(KEY):
            async with observe_request(session, None):
                assert live_control.interrupt_conversation(KEY, tenant_id=TENANT)
                assert _boundary(session) is True
        assert session.was_interrupted
        run = session.cancelled(session._interrupt_note)
        assert run.status == RunStatus.CANCELLED

    def test_nothing_running_means_nothing_found(self):
        assert live_control.steer_conversation(KEY, "x", tenant_id=TENANT) is False
        assert live_control.interrupt_conversation(KEY, tenant_id=TENANT) is False

    def test_an_empty_steer_is_refused(self):
        assert live_control.steer_conversation(KEY, "   ", tenant_id=TENANT) is False


class TestProgressLine:
    def test_tool_start_names_the_tool_and_the_elapsed_time(self):
        line = live_control.format_progress_line(
            {"event": "tool_start", "tool": "web_search", "args": {"q": "secret query"}},
            elapsed_s=4.2,
        )
        assert line is not None
        assert "web search" in line.lower()
        assert "4s" in line
        assert "secret query" not in line

    def test_tool_end_gives_the_duration_and_marks_a_failure(self):
        ok = live_control.format_progress_line(
            {
                "event": "tool_end",
                "tool": "read_file",
                "duration_ms": 1500,
                "error": None,
                "result_preview": "TOP SECRET CONTENTS",
            },
            elapsed_s=9,
        )
        failed = live_control.format_progress_line(
            {"event": "tool_end", "tool": "read_file", "duration_ms": 200, "error": "boom"},
            elapsed_s=10,
        )
        assert ok is not None and failed is not None
        assert "1.5s" in ok and "TOP SECRET" not in ok
        assert ok != failed
        assert "failed" in failed.lower()

    def test_iteration_start_is_a_step_line(self):
        line = live_control.format_progress_line(
            {"event": "iteration_start", "iteration": 3}, elapsed_s=12
        )
        assert line is not None and "Step 3" in line and "12s" in line

    @pytest.mark.parametrize(
        ("args", "shown"),
        [
            ({"name": " web_search ", "arguments": {}}, "Running web search"),
            ({"name": "tool_call"}, "Running tool call"),
            ({"name": "  "}, "Running tool call"),
            ({"name": 7}, "Running tool call"),
            ("not a dict", "Running tool call"),
        ],
    )
    def test_a_wrapped_call_names_the_tool_inside_it(self, args, shown):
        line = live_control.format_progress_line(
            {"event": "tool_start", "tool": "tool_call", "args": args}, elapsed_s=1
        )
        assert line is not None and line.startswith(shown + " ·")

    def test_other_events_give_no_line(self):
        assert live_control.format_progress_line({"event": "delta"}, elapsed_s=1) is None

    def test_a_line_is_compact_however_long_the_tool_name(self):
        line = live_control.format_progress_line(
            {"event": "tool_start", "tool": "x" * 500}, elapsed_s=1
        )
        assert line is not None and len(line) <= 120 and "\n" not in line


class _FakeChannel:
    def __init__(self) -> None:
        self.posts: list[str] = []
        self.edits: list[tuple[str, str]] = []

    async def post(self, text: str) -> str:
        self.posts.append(text)
        return "msg-1"

    async def edit(self, handle: str, text: str) -> None:
        self.edits.append((handle, text))


class TestProgressMessage:
    @pytest.mark.asyncio
    async def test_a_burst_is_one_post_and_at_most_one_edit_a_second(self):
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=1.0)
        for i in range(50):
            await progress.on_event({"event": "tool_start", "tool": f"tool_{i}"})
        await asyncio.sleep(0.2)
        assert len(fake.posts) == 1
        assert len(fake.posts) + len(fake.edits) <= 2
        await progress.close()
        written = fake.posts + [text for _, text in fake.edits]
        assert "tool 49" in written[-1], "the latest state is what the channel shows"

    @pytest.mark.asyncio
    async def test_close_with_a_final_line_writes_it(self):
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=1.0)
        await progress.on_event({"event": "tool_start", "tool": "web_search"})
        await asyncio.sleep(0.05)
        await progress.close("Done")
        assert fake.edits[-1] == ("msg-1", "Done")

    @pytest.mark.asyncio
    async def test_a_close_during_the_first_post_still_finishes_the_message(self):
        """The run ended while the first post was on its way: it must still read Done."""
        fake = _FakeChannel()
        landed = asyncio.Event()

        async def slow_post(text: str) -> str:
            await landed.wait()
            return await fake.post(text)

        progress = live_control.ProgressMessage(slow_post, fake.edit, min_interval=1.0)
        await progress.on_event({"event": "tool_start", "tool": "web_search"})
        await asyncio.sleep(0.01)
        closing = asyncio.create_task(progress.close("Done"))
        await asyncio.sleep(0.01)
        landed.set()
        await asyncio.wait_for(closing, timeout=5)
        assert len(fake.posts) == 1
        assert fake.edits == [("msg-1", "Done")]

    @pytest.mark.asyncio
    async def test_a_run_that_calls_no_tool_posts_nothing(self):
        """A one-line reply is one message: no "Step 1" line beside it."""
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=0.01)
        await progress.on_event({"event": "iteration_start", "iteration": 1})
        await asyncio.sleep(0.05)
        await progress.close("Done.")
        assert fake.posts == [] and fake.edits == []

    @pytest.mark.asyncio
    async def test_steps_after_the_first_tool_are_shown(self):
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=0.01)
        await progress.on_event({"event": "iteration_start", "iteration": 1})
        await progress.on_event({"event": "tool_start", "tool": "web_search"})
        await asyncio.sleep(0.05)
        await progress.on_event({"event": "iteration_start", "iteration": 2})
        await asyncio.sleep(0.05)
        await progress.close()
        assert fake.posts and fake.posts[0].startswith("Running web search")
        assert fake.edits and fake.edits[-1][1].startswith("Step 2")

    @pytest.mark.asyncio
    async def test_a_wrapped_tools_end_names_the_tool_its_start_did(self):
        """``tool_end`` carries no arguments: it is named by its call id."""
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=0.01)
        await progress.on_event(
            {
                "event": "tool_start",
                "tool": "tool_call",
                "args": {"name": "web_search", "arguments": {}},
                "call_id": "call-1",
            }
        )
        await asyncio.sleep(0.05)
        await progress.on_event(
            {"event": "tool_end", "tool": "tool_call", "call_id": "call-1", "duration_ms": 900}
        )
        await asyncio.sleep(0.05)
        await progress.close()
        assert fake.posts[0].startswith("Running web search")
        assert fake.edits[-1][1].startswith("web search done in 0.9s")

    @pytest.mark.asyncio
    async def test_no_event_means_nothing_is_ever_posted(self):
        fake = _FakeChannel()
        progress = live_control.ProgressMessage(fake.post, fake.edit, min_interval=1.0)
        await progress.close("Done")
        assert fake.posts == [] and fake.edits == []

    @pytest.mark.asyncio
    async def test_a_channel_failure_never_reaches_the_run(self):
        async def broken_post(text: str) -> str:
            raise RuntimeError("platform down")

        async def edit(handle: str, text: str) -> None:  # pragma: no cover - never reached
            raise AssertionError

        progress = live_control.ProgressMessage(broken_post, edit, min_interval=0.01)
        await progress.on_event({"event": "tool_start", "tool": "web_search"})
        await asyncio.sleep(0.05)
        await progress.close("Done")


#: The switch steer once shipped behind, spelled so this file never matches it.
_SWITCH = "ROBOTHOR_" + "STEER_EVERYWHERE"


def test_no_module_mentions_the_steer_switch():
    """Steer, stop and progress are the only path: there is no switch to read."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    here = Path(__file__).resolve()
    roots = ["robothor", "plugins", "app/src", "app/e2e", "docs", "changelog.d", "infra"]
    hits = [
        str(path.relative_to(root))
        for top in roots
        if (root / top).exists()
        for path in (root / top).rglob("*")
        if path.is_file()
        and path.resolve() != here
        and "node_modules" not in path.parts
        and path.suffix in {".py", ".ts", ".tsx", ".md", ".yaml", ".yml", ".json"}
        and _SWITCH in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert hits == []


def test_the_settings_declare_no_steer_switch():
    from robothor.settings.model import GenusSettings

    assert not hasattr(GenusSettings().channels, "steer_everywhere")


class TestAnInboundRunIsTheConversations:
    """Every channel's run is steerable and reports progress, whatever the env says."""

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("current_chat_cache")
    async def test_the_run_starts_inside_the_conversations_scope_with_progress(self, monkeypatch):
        from robothor.engine.channels import access, inbound
        from robothor.engine.channels.access import AccessDecision

        monkeypatch.setenv(_SWITCH, "0")

        async def _allow(*_a, **_kw):
            return AccessDecision(allowed=True)

        class _Shared:
            history: list = []

        monkeypatch.setattr(access, "evaluate", _allow)
        monkeypatch.setattr(inbound, "get_shared_session", lambda key: _Shared())
        seen: dict = {}

        class _Runner:
            async def execute(self, **kw):
                claimed = SimpleNamespace()
                live_control.claim_conversation(claimed)
                seen["key"] = getattr(claimed, "conversation_key", None)
                seen["kwargs"] = kw
                return SimpleNamespace(output_text="", status=RunStatus.COMPLETED, id="r")

        async def _progress(event):
            return None

        await inbound.handle_message(
            channel="slack",
            native_id="U1",
            text="search it",
            runner=_Runner(),
            tenant_id=TENANT,
            session_key=KEY,
            record_turn=False,
            on_progress=_progress,
        )
        assert seen["key"] == KEY
        assert seen["kwargs"]["on_tool"] is _progress
        assert seen["kwargs"]["on_status"] is _progress


class TestASteerDuringTheFinalAnswer:
    """The model answered without tools while the steer was on its way."""

    @pytest.mark.asyncio
    async def test_the_run_takes_another_turn_with_the_steer(self):
        from robothor.engine.live_inbox import keep_going_after_answer

        session = _session()  # a Slack-style run: no live inbox
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        session.steer("use the EU region")
        assert await keep_going_after_answer(session, None, "Here is the report.") is True
        assert _steering_turns(session) == ["[operator steering update]\nuse the EU region"]

    @pytest.mark.asyncio
    async def test_a_webchat_run_shows_the_superseded_answer_as_interim(self):
        from robothor.engine.live_inbox import LiveInbox, keep_going_after_answer

        session = _session()
        inbox = LiveInbox()
        shown: list[str] = []

        async def on_interim(text: str) -> None:
            shown.append(text)

        inbox.on_interim = on_interim
        session.live_inbox = inbox
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        session.steer("use the EU region")
        assert await keep_going_after_answer(session, None, "Here is the report.") is True
        assert shown == ["Here is the report."]

    @pytest.mark.asyncio
    async def test_with_no_interim_delivered_the_answer_is_still_the_result(self):
        """A Slack or Teams run has no interim channel: a steer at the final answer
        and then /stop must still send the answer the model wrote."""
        from robothor.engine.live_inbox import keep_going_after_answer

        session = _session()  # no live inbox, so no interim can be delivered
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        session.steer("use the EU region")
        assert await keep_going_after_answer(session, None, "Here is the report.") is True
        session.interrupt("stop")
        assert _boundary(session) is True
        assert session.get_final_text() == "Here is the report."

    @pytest.mark.asyncio
    async def test_a_delivered_interim_is_never_the_result_again(self):
        from robothor.engine.live_inbox import LiveInbox, keep_going_after_answer

        session = _session()
        inbox = LiveInbox()

        async def on_interim(text: str) -> None:
            return None

        inbox.on_interim = on_interim
        session.live_inbox = inbox
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        session.steer("use the EU region")
        assert await keep_going_after_answer(session, None, "Here is the report.") is True
        assert session.get_final_text() is None

    @pytest.mark.asyncio
    async def test_no_steer_means_the_answer_stands(self):
        from robothor.engine.live_inbox import keep_going_after_answer

        session = _session()
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        assert await keep_going_after_answer(session, None, "Here is the report.") is False


class TestASteerIsARunStep:
    """The Runs drawer and the run steps API read `run.steps`: a steer the run
    took must be there, with its text, where it landed."""

    def test_a_steer_taken_at_the_boundary_is_recorded_as_a_step(self):
        session = _session()
        session.steer("use the EU region")
        _boundary(session)
        steers = [s for s in session.run.steps if s.step_type == StepType.STEER]
        assert len(steers) == 1
        assert steers[0].tool_input == {"text": "use the EU region"}
        assert steers[0].run_id == session.run_id and steers[0].step_number > 0

    @pytest.mark.asyncio
    async def test_a_steer_taken_at_the_final_answer_is_recorded_too(self):
        from robothor.engine.live_inbox import keep_going_after_answer

        session = _session()
        session.messages.append({"role": "assistant", "content": "Here is the report."})
        session.steer("use the EU region")
        await keep_going_after_answer(session, None, "Here is the report.")
        assert [s.tool_input for s in session.run.steps if s.step_type == StepType.STEER] == [
            {"text": "use the EU region"}
        ]

    def test_a_card_number_in_a_persons_steer_is_masked(self):
        """The backstop a follow-up gets: the model, the step and the log never see it."""
        session = AgentSession("main", TriggerType.WEBCHAT, None, TENANT)  # a person typed this
        session.start("system", "draft the report", [])
        session.steer("charge 4111 1111 1111 1111 instead")
        _boundary(session)
        steers = [s for s in session.run.steps if s.step_type == StepType.STEER]
        assert "4111 1111 1111 1111" not in str(steers[0].tool_input)
        assert all("4111 1111 1111 1111" not in str(m["content"]) for m in session.messages)

    @pytest.mark.asyncio
    async def test_a_steer_is_masked_before_it_is_recorded_as_an_intervention(self, monkeypatch):
        from robothor.engine import interrupt_api

        recorded: list[str | None] = []
        monkeypatch.setattr(
            interrupt_api, "_record_intervention", lambda _s, _k, detail: recorded.append(detail)
        )
        session = _session()
        with live_control.conversation_scope(KEY):
            async with observe_request(session, None):
                assert live_control.steer_conversation(
                    KEY, "use 4111 1111 1111 1111", tenant_id=TENANT
                )
        assert recorded and "4111 1111 1111 1111" not in str(recorded[0])

    def test_an_automated_steer_is_left_as_written(self):
        """Cron and goal steers are not a person typing: no mask."""
        session = AgentSession("main", TriggerType.CRON, None, TENANT)
        session.start("system", "draft the report", [])
        session.steer("ref 4111 1111 1111 1111")
        _boundary(session)
        assert "[operator steering update]\nref 4111 1111 1111 1111" in _steering_turns(session)

    def test_no_steer_records_no_step(self):
        session = _session()
        _boundary(session)
        assert not [s for s in session.run.steps if s.step_type == StepType.STEER]
