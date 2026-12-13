"""A task assigned to an agent starts that agent, once per assignment.

The CRM publishes ``crm:task.assigned``; an agent whose manifest hooks that
event with ``match: {assigned_to_agent: <its id>}`` is started with the task id
in its message, its run attached to the task, and the payload wrapped as
untrusted content. A busy agent's assignment waits (requeue); a failed run is
retried through the hook retry stream; a requeued or retried copy re-reads the
task and runs only if it is still open and still assigned to that agent.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from robothor.crm.models import task_to_dict
from robothor.engine.hooks import STREAM_PREFIX, EventHooks, build_event_triggers

TASK_ID = "6f1c2a9e-0000-4000-8000-000000000001"


class FakeRedis:
    """Just enough Redis for the hook consumer: SET (NX), GET, XADD, XACK."""

    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.xadd = AsyncMock()
        self.xack = AsyncMock()

    async def set(self, key, value, ex=None, nx=False):  # noqa: ARG002
        if nx and key in self.kv:
            return None
        self.kv[key] = value
        return True

    async def get(self, key):
        return self.kv.get(key)


def _make_run(status: str = "completed") -> MagicMock:
    run = MagicMock()
    run.status = SimpleNamespace(value=status)
    return run


def _trigger(agent_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "event_type": "task.assigned",
        "agent_id": agent_id,
        "message": "Work the task assigned to you.",
        "match": {"assigned_to_agent": agent_id},
        **extra,
    }


def _hooks(engine_config, *triggers: dict[str, Any]) -> EventHooks:
    hooks = EventHooks(engine_config, MagicMock())
    hooks._event_triggers = {"crm": list(triggers)}
    hooks._prefixed_to_bare = {f"{STREAM_PREFIX}crm": "crm"}
    hooks.runner.execute = AsyncMock(return_value=_make_run())
    return hooks


def _event(
    assignee: str, actor: str = "intake", task_id: str = TASK_ID, assignment: str = "a1", **extra
) -> dict:
    payload = {
        "task_id": task_id,
        "assignment_id": assignment,
        "assigned_to_agent": assignee,
        "tags": ["escalation"],
        "person_id": None,
        "company_id": None,
        "created_by_agent": actor,
    }
    data = {
        "type": "task.assigned",
        "actor": actor,
        "tenant_id": "test-tenant",
        "payload": json.dumps(payload),
        **extra,
    }
    return {k.encode(): str(v).encode() for k, v in data.items()}


def _copy(assignee: str, **fields: str) -> dict:
    """A retry or busy copy of the event, addressed to ``assignee``."""
    return _event(assignee, _retry_agents=assignee, **fields)


def _task(assignee: str = "example-agent", status: str = "TODO") -> dict:
    """The task as robothor.crm.dal.get_task returns it."""
    return task_to_dict({"id": TASK_ID, "assigned_to_agent": assignee, "status": status})


async def _fire(hooks, data, redis, msg_id=b"1-0", busy=(), registry=None, task=None):
    async def acquire(agent_id):
        return agent_id not in busy

    with (
        patch("robothor.engine.hooks.try_acquire", side_effect=acquire),
        patch("robothor.engine.hooks.release", new_callable=AsyncMock),
        patch("robothor.engine.hooks.deliver", new_callable=AsyncMock),
        patch("robothor.engine.config.load_agent_config", return_value=None),
        patch("robothor.engine.hooks.get_task_registry", return_value=registry or MagicMock()),
        patch("robothor.crm.dal.get_task", return_value=task),
    ):
        await hooks._handle_event(f"{STREAM_PREFIX}crm", msg_id, data, redis, "engine")


def _started(hooks) -> list[str]:
    return [c.kwargs["agent_id"] for c in hooks.runner.execute.await_args_list]


class TestTaskAssignedStartsTheAgent:
    @pytest.mark.asyncio
    async def test_assigned_agent_starts_with_the_task(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _event("example-agent"), FakeRedis())

        assert _started(hooks) == ["example-agent"]
        kwargs = hooks.runner.execute.await_args.kwargs
        assert kwargs["run_task_id"] == TASK_ID
        assert kwargs["trigger_detail"] == "crm:task.assigned"
        message = kwargs["message"]
        assert message.startswith("Work the task assigned to you.")
        assert f"Task id: {TASK_ID}" in message
        assert '<untrusted_content source="hook:crm">' in message

    @pytest.mark.asyncio
    async def test_task_for_another_agent_does_not_start_it(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _event("main"), FakeRedis())
        assert _started(hooks) == []

    @pytest.mark.asyncio
    async def test_self_assignment_does_not_start_a_run(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _event("example-agent", actor="example-agent"), FakeRedis())
        assert _started(hooks) == []

    def test_identical_hooks_on_one_agent_load_once(self, tmp_path):
        agents = tmp_path / "agents"
        agents.mkdir()
        hook = {"stream": "crm", "event_type": "task.assigned", "match": {"assigned_to_agent": "a"}}
        (agents / "a.yaml").write_text(yaml.dump({"id": "a", "hooks": [hook, dict(hook)]}))
        assert len(build_event_triggers(agents)["crm"]) == 1


class TestAnObserverHookIsAnOrdinaryHook:
    """Another agent hooked on task.assigned by tags is not given the task."""

    @staticmethod
    def _observer(**extra: Any) -> dict[str, Any]:
        return {
            "event_type": "task.assigned",
            "agent_id": "observer",
            "message": "An escalation was filed.",
            "match": {"tags": "escalation"},
            **extra,
        }

    @pytest.mark.asyncio
    async def test_its_run_is_not_attached_to_the_task(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"), self._observer())
        await _fire(hooks, _event("example-agent"), FakeRedis())
        calls = {c.kwargs["agent_id"]: c.kwargs for c in hooks.runner.execute.await_args_list}
        assert calls["example-agent"]["run_task_id"] == TASK_ID
        assert "run_task_id" not in calls["observer"]
        assert calls["observer"]["message"] == "An escalation was filed."

    @pytest.mark.asyncio
    async def test_a_busy_observer_is_dropped_like_any_hook(self, engine_config):
        hooks = _hooks(engine_config, self._observer())
        registry = MagicMock()
        await _fire(
            hooks, _event("example-agent"), FakeRedis(), busy={"observer"}, registry=registry
        )
        registry.spawn.assert_not_called()


class TestOncePerAssignment:
    @pytest.mark.asyncio
    async def test_a_second_event_for_the_same_assignment_is_ignored(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        redis = FakeRedis()
        await _fire(hooks, _event("example-agent"), redis, b"1-0")
        await _fire(hooks, _event("example-agent"), redis, b"2-0")
        assert _started(hooks) == ["example-agent"]

    @pytest.mark.asyncio
    async def test_unassigned_and_assigned_back_to_the_same_agent_runs_again(self, engine_config):
        """Unassigning publishes nothing; the assignment back is a new assignment."""
        hooks = _hooks(engine_config, _trigger("example-agent"))
        redis = FakeRedis()
        await _fire(hooks, _event("example-agent", assignment="a1"), redis, b"1-0")
        await _fire(hooks, _event("example-agent", assignment="a2"), redis, b"2-0")
        assert _started(hooks) == ["example-agent", "example-agent"]

    @pytest.mark.asyncio
    async def test_a_restart_replay_of_the_same_entry_runs(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        redis = FakeRedis()
        await _fire(hooks, _event("example-agent"), redis, b"1-0")
        await _fire(hooks, _event("example-agent"), redis, b"1-0")
        assert _started(hooks) == ["example-agent", "example-agent"]

    @pytest.mark.asyncio
    async def test_reassigned_away_and_back_runs_again(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        redis = FakeRedis()
        await _fire(hooks, _event("example-agent", assignment="a1"), redis, b"1-0")
        await _fire(hooks, _event("main", assignment="a2"), redis, b"2-0")
        await _fire(hooks, _event("example-agent", assignment="a3"), redis, b"3-0")
        assert _started(hooks) == ["example-agent", "example-agent"]


class TestBusyAndFailedRunsUseTheHookRetryPath:
    @pytest.mark.asyncio
    async def test_a_busy_agent_gets_the_assignment_requeued(self, engine_config):
        """No requeue_if_busy in the manifest: an assignment still waits."""
        hooks = _hooks(engine_config, _trigger("example-agent"))
        registry = MagicMock()
        await _fire(
            hooks, _event("example-agent"), FakeRedis(), busy={"example-agent"}, registry=registry
        )
        assert _started(hooks) == []
        registry.spawn.assert_called_once()
        registry.spawn.call_args.args[0].close()

    @pytest.mark.asyncio
    async def test_a_failed_run_is_retried_through_the_retry_stream(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        hooks.runner.execute = AsyncMock(return_value=_make_run("failed"))
        redis = FakeRedis()
        await _fire(hooks, _event("example-agent"), redis)
        retry = redis.xadd.await_args.args[1]
        assert retry["_retry_agents"] == "example-agent"
        assert retry["_retry_count"] == "1"

    @pytest.mark.asyncio
    async def test_a_requeued_assignment_runs_if_still_open_and_assigned(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _copy("example-agent"), FakeRedis(), task=_task())
        assert _started(hooks) == ["example-agent"]

    @pytest.mark.asyncio
    async def test_a_requeued_assignment_of_a_done_task_does_not_run(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _copy("example-agent"), FakeRedis(), task=_task(status="DONE"))
        assert _started(hooks) == []

    @pytest.mark.asyncio
    async def test_a_requeued_assignment_of_a_reassigned_task_does_not_run(self, engine_config):
        hooks = _hooks(engine_config, _trigger("example-agent"))
        await _fire(hooks, _copy("example-agent"), FakeRedis(), task=_task(assignee="main"))
        assert _started(hooks) == []


class TestTheRunnersAutoTaskDoesNotRestartItsAgent:
    @pytest.mark.asyncio
    async def test_the_auto_task_is_created_without_publishing_an_assignment(self, engine_config):
        """The run is the agent's work on its auto-task: no task.assigned for it."""
        import asyncio

        from robothor.engine.runner import AgentRunner
        from robothor.engine.tests.test_budget_ends_the_run import (
            _agent,
            _every_other_layer_dead,
            _response,
        )

        async def quick(**_kw):
            return _response(content="done")

        with patch("robothor.engine.runner.get_registry"):
            runner = AgentRunner(engine_config)
            runner.registry = MagicMock()
            runner.registry.build_for_agent.return_value = []
            runner.registry.get_tool_names.return_value = []
        create = MagicMock(return_value=TASK_ID)
        with (
            _every_other_layer_dead(quick),
            patch("robothor.crm.dal.create_task", create),
        ):
            await asyncio.wait_for(
                runner.execute(
                    "budgeted-agent",
                    "work",
                    agent_config=_agent(timeout_seconds=600, auto_task=True),
                ),
                timeout=30,
            )
        create.assert_called_once()
        assert create.call_args.kwargs["publish_assigned"] is False


class TestTheRunAttachedToItsTaskNeedsNoAutoTask:
    @pytest.mark.asyncio
    async def test_an_auto_task_agent_started_for_a_task_keeps_that_task(self, engine_config):
        import asyncio

        from robothor.engine.runner import AgentRunner
        from robothor.engine.tests.test_budget_ends_the_run import (
            _agent,
            _every_other_layer_dead,
            _response,
        )

        async def quick(**_kw):
            return _response(content="done")

        with patch("robothor.engine.runner.get_registry"):
            runner = AgentRunner(engine_config)
            runner.registry = MagicMock()
            runner.registry.build_for_agent.return_value = []
            runner.registry.get_tool_names.return_value = []
        create = MagicMock(return_value="auto-task")
        with _every_other_layer_dead(quick), patch("robothor.crm.dal.create_task", create):
            run = await asyncio.wait_for(
                runner.execute(
                    "budgeted-agent",
                    "work",
                    agent_config=_agent(timeout_seconds=600, auto_task=True),
                    run_task_id=TASK_ID,
                ),
                timeout=30,
            )
        create.assert_not_called()
        assert run.task_id == TASK_ID


class TestAHandedOffTaskIsLeftToItsNewOwner:
    """The finalizer does not close or reopen a task the hooked run handed on."""

    @staticmethod
    def _run(status: str = "completed") -> Any:
        from robothor.engine.models import AgentRun, RunStatus

        run = AgentRun(agent_id="example-agent", tenant_id="test-tenant")
        run.task_id = TASK_ID
        run.trigger_detail = "crm:task.assigned"
        run.status = RunStatus(status)
        run.output_text = "done"
        return run

    @staticmethod
    def _finalize(run, task):
        from robothor.engine.run_finalizer import RunFinalizationMixin

        with (
            patch("robothor.crm.dal.get_task", return_value=task),
            patch("robothor.crm.dal.resolve_task") as resolve,
            patch("robothor.crm.dal.update_task") as update,
            patch("robothor.engine.feature_flags.run_verification_mode", return_value="off"),
        ):
            RunFinalizationMixin._update_task_for_run(run)
        return resolve, update

    def test_a_task_handed_to_another_agent_is_not_closed(self):
        resolve, _ = self._finalize(self._run(), _task(assignee="main", status="IN_PROGRESS"))
        resolve.assert_not_called()

    def test_a_task_handed_to_a_person_is_not_closed(self):
        task = task_to_dict(
            {
                "id": TASK_ID,
                "assigned_to_agent": "example-agent",
                "status": "IN_PROGRESS",
                "requires_human": True,
            }
        )
        resolve, _ = self._finalize(self._run(), task)
        resolve.assert_not_called()

    def test_a_failed_run_does_not_reopen_a_handed_off_task(self):
        _, update = self._finalize(
            self._run("failed"), _task(assignee="main", status="IN_PROGRESS")
        )
        update.assert_not_called()

    def test_a_task_still_its_own_is_closed_as_before(self):
        resolve, _ = self._finalize(self._run(), _task(status="IN_PROGRESS"))
        resolve.assert_called_once()
