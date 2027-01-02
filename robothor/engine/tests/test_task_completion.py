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


def _assigned_run():
    from robothor.engine.models import AgentConfig
    from robothor.engine.spawn_context import make_spawn_context

    run = AgentRun(
        id="parent", task_id="task", agent_id="lead", tenant_id="team", status=RunStatus.COMPLETED
    )
    session = SimpleNamespace(run=run, todo_list=None)
    context = make_spawn_context(
        AgentConfig(id="lead", name="Lead", can_spawn_agents=True), session, None
    )
    return session, context


def _finish_child(context, *, tenant="team", task="task", root="parent", status="pending"):
    from dataclasses import replace

    child = AgentRun(tenant_id=tenant, task_id=task, parent_run_id=root, status=RunStatus.COMPLETED)
    todos = TodoList([TodoItem("Check reply", "Checking reply", status)])
    capture_pending_items(
        child, SimpleNamespace(todo_list=todos), replace(context, parent_task_id=task)
    )


@pytest.mark.parametrize("difference", ["none", "task", "run", "tenant", "no-hold"])
async def test_worker_result_reports_a_hold_only_to_the_same_assignment(monkeypatch, difference):
    from unittest.mock import AsyncMock

    from robothor.engine.models import AgentConfig
    from robothor.engine.tools.handlers import spawn

    _, context = _assigned_run()
    if difference != "no-hold":
        _finish_child(context)
    # The next worker has finished its own list. The first still matters.
    child = AgentRun(
        tenant_id="other" if difference == "tenant" else "team",
        task_id="other" if difference == "task" else "task",
        parent_run_id="other" if difference == "run" else "parent",
        status=RunStatus.COMPLETED,
        output_text="Finished.",
    )
    runner = SimpleNamespace(config=object(), execute=AsyncMock(return_value=child))
    worker = AgentConfig(id="worker", name="Worker")
    monkeypatch.setattr(
        "robothor.engine.spawn_release.load_child_config", AsyncMock(return_value=(worker, ""))
    )
    monkeypatch.setattr(spawn, "_build_parent_context_block", lambda *_a, **_k: None)
    token = spawn._current_spawn_context.set(context)
    try:
        result = await spawn._handle_spawn_agent(
            {"agent_id": worker.id, "message": "Check the record", "parent_task_id": child.task_id},
            agent_id="lead",
            _runner=runner,
        )
    finally:
        spawn._current_spawn_context.reset(token)

    assert result["status"] == "completed" and result["output_text"] == "Finished."
    if difference == "none":
        assert "verify" in result.get("task_hold", "").lower()
    else:
        assert "task_hold" not in result


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("retention", ["offload", "thin"])
@pytest.mark.parametrize("difference", ["held", "clear", "unrelated"])
async def test_long_worker_hold_survives_retained_result(monkeypatch, batch, retention, difference):
    from unittest.mock import AsyncMock

    from robothor.engine.models import AgentConfig
    from robothor.engine.session import AgentSession
    from robothor.engine.tools.handlers import spawn

    _, context = _assigned_run()
    if difference != "clear":
        _finish_child(context)
    child = AgentRun(
        tenant_id="team",
        task_id="other" if difference == "unrelated" else "task",
        parent_run_id="parent",
        status=RunStatus.COMPLETED,
        output_text="Verified result. " * 50,
    )
    runner = SimpleNamespace(config=object(), execute=AsyncMock(return_value=child))
    worker = AgentConfig(id="worker", name="Worker")
    monkeypatch.setattr(
        "robothor.engine.spawn_release.load_child_config", AsyncMock(return_value=(worker, ""))
    )
    monkeypatch.setattr(spawn, "_build_parent_context_block", lambda *_a, **_k: None)
    token = spawn._current_spawn_context.set(context)
    try:
        one = await spawn._handle_spawn_agent(
            {
                "agent_id": "worker",
                "message": "Check the record",
                "parent_task_id": child.task_id,
            },
            agent_id="lead",
            _runner=runner,
        )
        if batch:
            monkeypatch.setattr(spawn, "_handle_spawn_agent", AsyncMock(return_value=one))
            result = await spawn._handle_spawn_agents(
                {"agents": [{"agent_id": "worker", "message": "Check the record"}]},
                agent_id="lead",
            )
        else:
            result = one
    finally:
        spawn._current_spawn_context.reset(token)

    if difference != "held":
        assert list(result) == (
            ["results", "total", "completed", "failed"]
            if batch
            else [
                "agent_id",
                "run_id",
                "status",
                "output_text",
                "duration_ms",
                "input_tokens",
                "output_tokens",
                "total_cost_usd",
                "steps",
            ]
        )
    session = AgentSession("lead", tool_offload_threshold=500 if retention == "offload" else 0)
    session.record_tool_call(
        "spawn_agents" if batch else "spawn_agent",
        {},
        result,
        "call-1",
    )
    if retention == "thin":
        session.thin_previous_tool_results(len(session.messages))
    retained = session.messages[-1]["content"]
    if difference == "held":
        assert "task_hold" in retained
        if batch:
            assert "completed: 1" in retained
            assert "total: 1" in retained
        else:
            assert "agent_id: worker" in retained
            assert "status: completed" in retained
        assert "Verify pending work before resolving." in retained
    else:
        assert "task_hold" not in retained


@pytest.mark.parametrize("status", ["pending", "in_progress"])
def test_later_completed_sibling_cannot_hide_a_pending_delegation(status):
    from robothor.engine.task_completion import keep_completed_task_open

    session, context = _assigned_run()
    _finish_child(context, status=status)
    _finish_child(context, status="completed")
    # The parent does not need its own todo list to honor a worker's remaining work.
    capture_pending_items(session.run, session)
    assert keep_completed_task_open(session.run, {"status": "IN_PROGRESS"})
    assert not session.run.pending_task_items


@pytest.mark.parametrize(
    "other",
    [
        {"tenant": "other"},
        {"root": "other"},
        {"task": "elsewhere"},
        {"task": None},
        {"status": "completed"},
    ],
)
def test_unrelated_work_or_old_note_does_not_hold_the_assigned_task(other):
    from robothor.engine.task_completion import keep_completed_task_open

    session, context = _assigned_run()
    _finish_child(context, **other)
    capture_pending_items(session.run, session)
    assert not keep_completed_task_open(
        session.run, {"status": "IN_PROGRESS", "nextAction": "Continue: Check reply"}
    )


@pytest.mark.parametrize(
    "mode", ["same", "new-task", "other-tenant", "another-owner", "other-run", "unbound"]
)
async def test_checkpoint_respects_the_original_pending_assignment(mode):
    import json
    from unittest.mock import Mock

    from robothor.engine.checkpoint import save_iteration
    from robothor.engine.run_lifecycle import RunLifecycleMixin
    from robothor.engine.session import AgentSession
    from robothor.engine.task_completion import keep_completed_task_open

    source, context = _assigned_run()
    _finish_child(context)
    source.messages = [{"role": "user", "content": "Continue the checks"}]
    source._step_counter = 2
    checkpoint = Mock()
    checkpoint.should_checkpoint.return_value = True
    await save_iteration(
        checkpoint, source, agent_config=None, scratchpad=None, plan_result=None, hook_registry=None
    )
    stored = json.dumps(checkpoint.save.call_args.kwargs)
    assert "Check reply" not in stored

    prior = "other" if mode == "other-run" else source.run.id
    resumed = AgentSession(
        "operator" if mode == "another-owner" else "lead",
        tenant_id="elsewhere" if mode == "other-tenant" else source.run.tenant_id,
    )
    resumed.originating_message = "Resume"
    resumed.run.task_id = {"new-task": "other", "unbound": None}.get(mode, source.run.task_id)
    target = resumed.run.task_id
    with patch(
        "robothor.engine.checkpoint.CheckpointManager.load_latest", return_value=json.loads(stored)
    ):
        restore = RunLifecycleMixin()._resume_from_checkpoint
        if mode != "same":
            with pytest.raises(RuntimeError, match="reconcile"):
                restore(prior, resumed)
            assert resumed.run.task_id == target
            return
        restore(prior, resumed)
    capture_pending_items(resumed.run, resumed)
    assert keep_completed_task_open(resumed.run, {"status": "IN_PROGRESS"})


@pytest.mark.parametrize("first_ok", [True, False])
async def test_first_worker_hold_is_saved_immediately_and_retried_until_written(first_ok):
    from robothor.engine.checkpoint import CheckpointManager, save_iteration

    session, context = _assigned_run()
    session.messages = [{"role": "user", "content": "Finish both checks"}]
    session._step_counter = 1
    checkpoint = CheckpointManager(run_id=session.run.id, clock=lambda: 0.0)

    async def tick():
        checkpoint.record_success()
        assert not checkpoint.should_checkpoint()
        await save_iteration(
            checkpoint,
            session,
            agent_config=None,
            scratchpad=None,
            plan_result=None,
            hook_registry=None,
        )
        session._step_counter += 1

    with patch.object(checkpoint, "save", side_effect=[first_ok, True]) as write:
        await tick()
        write.assert_not_called()
        _finish_child(context)
        await tick()
        assert write.call_count == 1
        saved = write.call_args.kwargs
        assert saved["step_number"] == 2
        assert saved["scratchpad"]["_pending_delegation"] == ["parent", "team", "lead", "task"]
        await tick()
        await tick()
        assert write.call_count == (1 if first_ok else 2)


@pytest.mark.integration
@pytest.mark.parametrize(
    "condition",
    [
        "current",
        "explicit",
        "wrong-task",
        "other-agent",
        "reassigned",
        "human",
        "closed",
        "reopened",
        "older-closure",
        "deleted",
        "spawn",
        "mismatch",
    ],
)
async def test_resume_rechecks_the_current_assignment_before_entering_the_runner(condition):
    import os
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import psycopg2

    from robothor.engine.checkpoint import CheckpointManager
    from robothor.engine.runtime.contracts import ExecutionContext, RunRequest, StateEnvelope
    from robothor.engine.runtime.current import CurrentRuntime
    from robothor.engine.tracking import create_run

    dsn = os.environ.get("ROBOTHOR_TEST_DB_DSN", "")
    if "host=/tmp/runtime-migrated-" not in dsn:
        pytest.skip("requires disposable canonical migration harness")
    tenant, task = "assignment-" + uuid4().hex, str(uuid4())
    agent = "other" if condition == "other-agent" else "lead"
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO crm_tenants(id, display_name) VALUES (%s,%s)", (tenant, tenant))
        cur.execute(
            """INSERT INTO crm_tasks(id, tenant_id, title, status, assigned_to_agent, requires_human)
               VALUES (%s,%s,'Continue the checks',%s,%s,%s)""",
            (
                task,
                tenant,
                "DONE" if condition == "closed" else "IN_PROGRESS",
                "other" if condition == "reassigned" else "lead",
                condition == "human",
            ),
        )
        if condition == "deleted":
            cur.execute("UPDATE crm_tasks SET deleted_at=NOW() WHERE id=%s", (task,))
    source = AgentRun(
        tenant_id=tenant,
        agent_id="lead",
        task_id=task,
        status=RunStatus.CANCELLED,
        started_at=datetime.now(UTC),
        error_message="daemon_restart",
    )
    create_run(source)
    if condition in {"reopened", "older-closure"}:
        with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO crm_task_history(task_id,tenant_id,from_status,to_status,created_at)
                   SELECT task_id,tenant_id,'DONE','TODO', created_at + %s * INTERVAL '1 second'
                     FROM agent_runs WHERE id=%s AND tenant_id=%s""",
                (0 if condition == "reopened" else -60, source.id, tenant),
            )
            assert cur.rowcount == 1
    saved_task = str(uuid4()) if condition == "mismatch" else task
    assert CheckpointManager(source.id).save(
        2,
        [{"role": "user", "content": "Check both items"}],
        scratchpad={"_pending_delegation": [source.id, tenant, "lead", saved_task]},
    )
    options = {}
    if condition in {"explicit", "wrong-task"}:
        options["run_task_id"] = task if condition == "explicit" else str(uuid4())
    if condition == "spawn":
        options["spawn_context"] = SimpleNamespace(parent_task_id=task)
    request = RunRequest(
        ExecutionContext(tenant, "service:" + agent, str(uuid4())),
        agent,
        "Resume",
        options,
        source.id,
        StateEnvelope(),
    )
    execute = AsyncMock(return_value=AgentRun(status=RunStatus.COMPLETED))
    runtime = CurrentRuntime(execute)
    if condition in {"current", "explicit", "older-closure"}:
        await runtime.run(request)
        execute.assert_awaited_once()
        assert execute.await_args.kwargs["run_task_id"] == task
        assert execute.await_args.kwargs["resume_from_run_id"] == source.id
    else:
        with pytest.raises(ValueError, match="assignment|reconcile"):
            await runtime.run(request)
        execute.assert_not_awaited()


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.COMPLETED])
@pytest.mark.parametrize(
    "change", ["same", "other-agent", "human", "closed", "missing", "reopened"]
)
def test_restarted_run_respects_assignment_changes_at_finalization(status, change):
    session, context = _assigned_run()
    _finish_child(context)
    run = session.run
    run.status = status
    run.resume_from_run_id = "earlier"
    run.trigger_detail = "resume:earlier"
    task = {
        "assignedToAgent": "other" if change == "other-agent" else run.agent_id,
        "requiresHuman": change == "human",
        "status": "DONE" if change == "closed" else "IN_PROGRESS",
        "tags": ["keep", "failed"] if status == RunStatus.COMPLETED else ["keep"],
    }
    with (
        patch("robothor.db.connection.get_connection") as checkout,
        patch("robothor.crm.dal.get_task", return_value=None if change == "missing" else task),
        patch("robothor.crm.dal.update_task") as update,
        patch("robothor.crm.dal.resolve_task") as resolve,
    ):
        cursor = checkout.return_value.__enter__.return_value.cursor.return_value
        cursor.fetchone.return_value = (
            None
            if change == "reopened"
            else {"agent_id": run.agent_id, "task_id": run.task_id, "revision": 412}
        )
        RunFinalizationMixin._update_task_for_run(run)
    resolve.assert_not_called()
    if change != "same":
        update.assert_not_called()
        return
    update.assert_called_once()
    assert update.call_args.kwargs["expected_rev"] == 412
    if status == RunStatus.FAILED:
        assert update.call_args.kwargs["status"] == "TODO"
        assert set(update.call_args.kwargs["tags"]) == {"keep", "lead", "failed"}
    else:
        assert update.call_args.kwargs["tags"] == ["keep"]


def test_restarted_run_records_its_own_pending_step_and_tags_in_one_conditional_write():
    session, context = _assigned_run()
    _finish_child(context)
    run = session.run
    run.resume_from_run_id = "earlier"
    run.trigger_detail = "resume:earlier"
    run.pending_task_items = ["Verify the second result"]
    task = {"status": "IN_PROGRESS", "tags": ["keep", "failed"], "assignedToAgent": run.agent_id}
    with (
        patch("robothor.db.connection.get_connection") as checkout,
        patch("robothor.crm.dal.get_task", return_value=task),
        patch("robothor.crm.dal.update_task", return_value=False) as update,
        patch("robothor.crm.dal.set_next_action") as next_action,
        patch("robothor.crm.dal.resolve_task") as resolve,
    ):
        cursor = checkout.return_value.__enter__.return_value.cursor.return_value
        cursor.fetchone.return_value = {
            "agent_id": run.agent_id,
            "task_id": run.task_id,
            "revision": 24,
        }
        RunFinalizationMixin._update_task_for_run(run)
    update.assert_called_once()
    fields = update.call_args.kwargs
    assert fields["expected_rev"] == 24
    assert fields["tags"] == ["keep"]
    assert fields["next_action"] == "Continue: Verify the second result"
    assert fields["next_action_agent"] == run.agent_id
    assert "status" not in fields
    next_action.assert_not_called()
    resolve.assert_not_called()


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
@pytest.mark.parametrize("stop", ["breaker", "wrapup"])
def test_engine_stop_keeps_its_assignment_and_failure_tags(monkeypatch, mode, stop):
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: mode)
    run = AgentRun(
        agent_id="worker",
        tenant_id="team",
        task_id="task",
        status=RunStatus.COMPLETED,
        budget_exhausted=stop == "breaker",
        error_message="internal stop detail",
        output_text="A summary of progress so far.",
    )
    row = {
        "status": "IN_PROGRESS",
        "assignedToAgent": "worker",
        "tags": ["failed", "triage"],
        "updatedAt": "2026-05-03T10:00:01.123456+00:00",
    }
    with (
        patch("robothor.crm.dal.get_task", return_value=row),
        patch("robothor.crm.dal.resolve_task") as resolve,
        patch("robothor.crm.dal.update_task", return_value=False) as update,
        patch("robothor.crm.dal.set_next_action") as write_plan,
    ):
        RunFinalizationMixin._update_task_for_run(run)
    resolve.assert_not_called()
    write_plan.assert_not_called()
    # A lost revision race must never retry over a newer plan or fall through to close.
    update.assert_called_once()
    fields = update.call_args.kwargs
    assert set(fields) == {
        "tenant_id",
        "changed_by",
        "next_action",
        "next_action_agent",
        "expected_rev",
    }
    assert fields["tenant_id"] == "team" and fields["next_action_agent"] == "worker"
    assert fields["expected_rev"] == 1777802401123456
    assert "verify" in fields["next_action"].lower()
    assert run.error_message not in fields["next_action"]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "DONE"},
        {"status": "CANCELLED"},
        {"assignedToAgent": "other"},
        {"requiresHuman": True},
        {"nextAction": "Use the existing plan"},
        {"nextActionAgent": "another"},
        {"updatedAt": None},
        {"followUpAt": "2999-01-01T00:00:00Z"},
    ],
)
def test_stopped_run_never_replaces_a_decision_or_existing_plan(change):
    run = AgentRun(
        agent_id="worker",
        tenant_id="team",
        task_id="task",
        status=RunStatus.COMPLETED,
        budget_exhausted=True,
        error_message="stopped",
    )
    row = {
        "status": "TODO",
        "assignedToAgent": "worker",
        "tags": ["failed"],
        "updatedAt": "2026-05-03T10:00:01.123456+00:00",
        **change,
    }
    with (
        patch("robothor.crm.dal.get_task", return_value=row),
        patch("robothor.crm.dal.resolve_task") as resolve,
        patch("robothor.crm.dal.update_task") as update,
        patch("robothor.crm.dal.set_next_action") as plan,
    ):
        RunFinalizationMixin._update_task_for_run(run)
    resolve.assert_not_called()
    update.assert_not_called()
    plan.assert_not_called()


@pytest.mark.parametrize("bound", [True, False])
@pytest.mark.parametrize("has_session", [True, False])
@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED]
)
def test_worker_stop_without_a_checklist_reaches_only_its_owner(bound, has_session, status):
    from dataclasses import replace

    from robothor.engine.task_completion import has_pending_delegation

    session, context = _assigned_run()
    child = AgentRun(
        tenant_id="team",
        task_id="task",
        parent_run_id="parent",
        status=status,
        budget_exhausted=status == RunStatus.COMPLETED,
    )
    ctx = replace(context, parent_task_id="task" if bound else "other")
    capture_pending_items(child, SimpleNamespace(todo_list=None) if has_session else None, ctx)
    assert has_pending_delegation(session.run) is bound


def test_interrupted_owner_keeps_its_first_concrete_step_after_verification():
    from robothor.engine.task_completion import keep_completed_task_open

    session, _ = _assigned_run()
    session.run.budget_exhausted = True
    session.run.pending_task_items = ["Check the receipt " + "x" * 500, "Next item"]
    task = {"status": "IN_PROGRESS", "assignedToAgent": "lead"}
    with patch("robothor.crm.dal.update_task") as update:
        assert keep_completed_task_open(session.run, task, expected_rev=42)
    update.assert_called_once()
    assert update.call_args.kwargs["expected_rev"] == 42
    step = update.call_args.kwargs["next_action"]
    assert step.lower().startswith("verify")
    assert "Check the receipt" in step and len(step) <= 500


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED])
def test_worker_failure_must_not_reopen_or_retag_the_parent_task(status):
    child = AgentRun(
        agent_id="worker", tenant_id="team", task_id="task", parent_run_id="parent", status=status
    )
    with (
        patch(
            "robothor.crm.dal.get_task", return_value={"status": "IN_PROGRESS", "tags": ["keep"]}
        ),
        patch("robothor.crm.dal.update_task") as update,
    ):
        RunFinalizationMixin._update_task_for_run(child)
    update.assert_not_called()


@pytest.mark.parametrize("resuming", [True, False])
def test_failed_worker_verification_and_old_failure_cleanup_use_one_revision(resuming):
    from dataclasses import replace

    from robothor.engine.task_completion import keep_completed_task_open

    session, context = _assigned_run()
    child = AgentRun(
        tenant_id="team", task_id="task", parent_run_id="parent", status=RunStatus.FAILED
    )
    capture_pending_items(child, None, replace(context, parent_task_id="task"))
    task = {
        "status": "IN_PROGRESS",
        "assignedToAgent": "lead",
        "updatedAt": "2026-01-01T00:00:00.123456+00:00",
        "tags": ["keep", "failed", "lead"],
    }
    with patch("robothor.crm.dal.update_task", return_value=False) as update:
        assert keep_completed_task_open(session.run, task, expected_rev=42 if resuming else None)
    update.assert_called_once()
    changes = update.call_args.kwargs
    assert changes["expected_rev"] == (42 if resuming else 1767225600123456)
    assert changes["tags"] == ["keep"]
    assert changes["next_action_agent"] == "lead"
    assert "verify" in changes["next_action"].lower()
    assert "status" not in changes
