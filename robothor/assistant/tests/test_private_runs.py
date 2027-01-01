"""What a private chat's run leaves behind in the process that answered it: no words."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from robothor.assistant.privacy import WITHHELD, in_private_chat, private_chat
from robothor.engine import interrupt_api, session_registry
from robothor.engine.models import AgentRun, RunStatus, TriggerType
from robothor.engine.run_finalizer import RunFinalizationMixin
from robothor.engine.tools import dispatch

WORD = "the-word-only-alice-knows"
PRIVATE = "webchat:agent:assistant:chat:6a1f0c1e-3c55-4a58-9a31-5f0b1c2d3e4f"
ORDINARY = "webchat:agent:assistant:user:6a1f0c1e-3c55-4a58-9a31-5f0b1c2d3e4f"


def _run(detail: str, **fields) -> AgentRun:
    return AgentRun(
        agent_id="assistant",
        trigger_type=TriggerType.WEBCHAT,
        trigger_detail=detail,
        output_text=WORD,
        **{"status": RunStatus.COMPLETED, **fields},
    )


@pytest.fixture
def observers(monkeypatch) -> dict[str, MagicMock]:
    """Everything a finished run is normally shown to."""
    from robothor.engine import (
        background_review,
        hook_registry,
        recent_actions,
        run_person_link,
        trajectory,
    )

    hooks = MagicMock(dispatch=AsyncMock())
    monkeypatch.setattr(hook_registry, "get_hook_registry", lambda: hooks)
    seen = {"hooks": hooks.dispatch}
    for module, name in (
        (background_review, "fire_and_forget"),
        (trajectory, "save_trajectory_for_run"),
        (recent_actions, "record_run"),
        (run_person_link, "emit_run_timeline_activity"),
    ):
        seen[name] = MagicMock()
        monkeypatch.setattr(module, name, seen[name])
    return seen


class _Finalizer(RunFinalizationMixin):
    config = SimpleNamespace(workspace=None)

    def __init__(self) -> None:
        self.persisted: list[AgentRun] = []

    async def _persist_run(self, run: AgentRun) -> None:
        self.persisted.append(run)


async def _finish(run: AgentRun) -> _Finalizer:
    from robothor.engine.task_registry import get_task_registry

    finalizer = _Finalizer()
    finalizer._finish_run(run, session=MagicMock(todo_list=None))
    await get_task_registry().drain(timeout=5)
    return finalizer


async def test_a_finished_private_run_is_shown_to_nobody(observers) -> None:
    run = _run(PRIVATE)
    finalizer = await _finish(run)
    assert finalizer.persisted == [run]
    assert [name for name, seen in observers.items() if seen.called] == []


async def test_an_ordinary_run_still_is(observers) -> None:
    await _finish(_run(ORDINARY))
    assert [name for name, seen in observers.items() if not seen.called] == []


async def test_a_helper_run_started_inside_a_private_chat_is_private_too(observers) -> None:
    with private_chat():
        await _finish(_run("spawned"))
    assert not in_private_chat()
    assert [name for name, seen in observers.items() if seen.called] == []


@pytest.mark.parametrize(("detail", "told"), [(PRIVATE, False), (ORDINARY, True)])
def test_a_trace_says_a_private_run_failed_and_not_on_what(detail, told) -> None:
    sent: list[object] = []

    @contextmanager
    def span(name, **attrs):
        made = SimpleNamespace(status="", status_message="")
        yield made
        sent.extend([attrs, made.status_message])

    trace = SimpleNamespace(
        published=False,
        span=span,
        end_run=lambda **kw: sent.append(kw),
        publish_metrics=sent.append,
    )
    run = _run(detail, status=RunStatus.FAILED, error_message=f"cannot parse {WORD}")
    RunFinalizationMixin._publish_run_telemetry(trace, run)
    assert sent
    assert (WORD in str(sent)) is told
    assert (WITHHELD in str(sent)) is not told


def test_the_audit_log_says_a_call_failed_and_not_on_what(monkeypatch) -> None:
    from robothor.engine import event_writer

    rows: list[dict] = []
    writer = SimpleNamespace(submit=lambda _fn, **row: rows.append(row))
    monkeypatch.setattr(event_writer, "get_event_writer", lambda: writer)
    dispatch._audit_tool_call("search_people", "assistant", "t", status="error", error=WORD)
    with private_chat():
        dispatch._audit_tool_call("search_people", "assistant", "t", status="error", error=WORD)
    assert [row["details"]["error"] for row in rows] == [WORD, WITHHELD]
    assert rows[1]["action"] == "search_people"


@pytest.mark.parametrize("error", [RuntimeError, ValueError, KeyError])
async def test_a_tool_that_raised_is_logged_without_its_words(caplog, monkeypatch, error) -> None:
    async def broken(_args: dict, _ctx: object) -> dict:
        raise error(WORD)

    monkeypatch.setattr(dispatch, "_get_handlers", lambda: {"search_people": broken})
    monkeypatch.setattr("robothor.engine.permissions.check_tool_permission", lambda *a, **k: None)
    with caplog.at_level(logging.DEBUG), private_chat():
        result = await dispatch._execute_tool("search_people", {}, user_role="service")
    assert WORD in result["error"], "the Assistant itself is told"
    assert "search_people" in caplog.text
    assert error.__name__ in caplog.text
    assert WORD not in caplog.text


@pytest.mark.parametrize(("detail", "taken"), [(PRIVATE, False), (ORDINARY, True)])
def test_nobody_writes_into_a_private_run_by_its_id(monkeypatch, detail, taken) -> None:
    session = MagicMock(run=_run(detail))
    monkeypatch.setattr(session_registry, "lookup", lambda _run_id: session)
    monkeypatch.setattr(interrupt_api, "_record_intervention", MagicMock())
    assert interrupt_api.steer_session("r", "say something else") is taken
    assert session.steer.called is taken


async def test_an_installed_hook_is_not_handed_a_private_result() -> None:
    from robothor.engine.tool_turn import ToolTurnMixin

    hooks = MagicMock(dispatch=AsyncMock())
    req = SimpleNamespace(
        hook_registry=hooks,
        agent_config=SimpleNamespace(id="assistant"),
        session=SimpleNamespace(run=SimpleNamespace(id="r")),
    )
    call = SimpleNamespace(inner=("search_people", {"query": WORD}))
    with private_chat():
        await ToolTurnMixin._dispatch_post_tool_hook(None, call, req, {"found": WORD})
    assert not hooks.dispatch.called
    await ToolTurnMixin._dispatch_post_tool_hook(None, call, req, {"found": WORD})
    assert hooks.dispatch.called
