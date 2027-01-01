"""Task closure follows known work state independently of optional verification."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from robothor.engine.models import AgentRun, RunStatus
from robothor.engine.run_finalizer import RunFinalizationMixin
from robothor.engine.task_completion import capture_pending_items
from robothor.engine.todolist import TodoItem, TodoList


@pytest.mark.parametrize("mode", ["off", "observe", "alert", "enforce"])
@pytest.mark.parametrize("status", ["pending", "in_progress"])
def test_pending_work_prevents_resolution_in_every_mode(monkeypatch, mode, status):
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: mode)
    run = AgentRun(
        agent_id="worker", task_id="task", tenant_id="tenant-a", status=RunStatus.COMPLETED
    )
    session = SimpleNamespace(
        todo_list=TodoList([TodoItem("Check reply", "Checking reply", status)])
    )
    capture_pending_items(run, session)
    with (
        patch("robothor.crm.dal.resolve_task") as resolve,
        patch("robothor.crm.dal.set_next_action") as next_action,
    ):
        RunFinalizationMixin._update_task_for_run(run)
    resolve.assert_not_called()
    next_action.assert_called_once_with(
        task_id="task",
        next_action="Continue: Check reply",
        agent="worker",
        by="runtime",
        tenant_id="tenant-a",
    )


def test_repeated_finalization_without_session_preserves_pending_snapshot():
    run = AgentRun(pending_task_items=["Check reply"])
    capture_pending_items(run, None)
    assert run.pending_task_items == ["Check reply"]


def test_current_completed_checklist_clears_previous_pending_snapshot():
    run = AgentRun(pending_task_items=["Check reply"])
    todos = TodoList()
    todos.replace([TodoItem("Check reply", "Checking reply", "completed")])
    capture_pending_items(run, SimpleNamespace(todo_list=todos))
    assert run.pending_task_items == []


@pytest.mark.parametrize("status", ["pending", "in_progress", "completed"])
def test_loop_preparation_keeps_the_restored_checklist(status, sample_agent_config):
    from unittest.mock import Mock

    from robothor.engine.request_runtime import prepare_loop
    from robothor.engine.run_lifecycle import RunLifecycleMixin
    from robothor.engine.session import AgentSession

    sample_agent_config.todo_list_enabled = True
    session = AgentSession("worker", tenant_id="team")
    session.originating_message = "Continue the checks"
    saved = TodoList([TodoItem("Check reply", "Checking reply", status)])
    saved.record_turn(used_todo=False)
    checkpoint = {
        "messages": [{"role": "user", "content": "Continue the checks"}],
        "scratchpad": {"_todo_list": saved.to_dict()},
    }
    with patch("robothor.engine.checkpoint.CheckpointManager.load_latest", return_value=checkpoint):
        restored = RunLifecycleMixin()._resume_from_checkpoint("prior", session)
    assert session.todo_list.to_dict() == saved.to_dict()
    engine = Mock()
    engine._create_guardrails.return_value = None
    prepare_loop(engine, session, sample_agent_config, None, restored)
    assert session.todo_list.to_dict() == saved.to_dict()
    capture_pending_items(session.run, session)
    expected = [] if status == "completed" else ["Check reply"]
    assert session.run.pending_task_items == expected
