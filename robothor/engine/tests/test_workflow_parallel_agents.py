"""Agent steps that run in parallel, for a fleet of narrow agents handling bursts.

By default an agent runs one instance at a time: an agent step whose agent is
busy waits for it (``test_workflow_concurrency_key``), and a ``concurrent``
workflow may not have an agent step at all. Two opt-ins lift that, both
bounded:

* a hook trigger that sets ``concurrent: true`` with ``max_concurrent_runs: N``
  runs at most N of the workflow's events at once; the rest wait in the
  workflow's backlog, none dropped. Such a workflow may have agent steps, and
  an agent step in it waits for its agent instead of being skipped;
* an agent whose runs are isolated (``schedule.session_target: isolated``)
  may set ``v2.max_parallel_instances: N``: up to N workflow agent steps for it
  then run at once, and a further one waits for a free instance. A persistent
  session is one conversation, so it cannot opt in.

Everything that does not opt in runs one instance at a time.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import dedup
from robothor.engine import workflow as workflow_mod
from robothor.engine.config import manifest_to_agent_config
from robothor.engine.hooks import STREAM_PREFIX, EventHooks
from robothor.engine.manifest_schema import validate
from robothor.engine.models import (
    AgentConfig,
    RunStatus,
    WorkflowStepStatus,
)
from robothor.engine.tests.test_workflow_burst_drain import FakeRedis, VirtualTime
from robothor.engine.workflow import WorkflowEngine, parse_workflow

STREAM = f"{STREAM_PREFIX}platform"
EVENT = "platform.message.created"
AGENT = "example-agent"
_UNTRUSTED = re.compile(r"<untrusted_content[^>]*>(.*?)</untrusted_content>", re.DOTALL)


def _plain(message: str) -> str:
    """An agent step's message with its untrusted-content wrappers taken off."""
    return _UNTRUSTED.sub(r"\1", message)


@pytest.fixture(autouse=True)
def _clean_locks(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_HA_DEDUP_ENABLED", raising=False)
    monkeypatch.setattr(workflow_mod, "AGENT_INSTANCE_WAIT_SECONDS", 0.01, raising=False)
    dedup.clear()
    yield
    dedup.clear()


def _definition(wf_id: str = "example-intake", **trigger: Any) -> dict[str, Any]:
    return {
        "id": wf_id,
        "triggers": [{"type": "hook", "stream": "platform", "event_type": EVENT, **trigger}],
        "steps": [
            {"id": "handle", "type": "agent", "agent_id": AGENT, "message": "{{ event.id }}"},
        ],
    }


def _agent_config(instances: int = 1, session_target: str = "isolated") -> AgentConfig:
    return AgentConfig(
        id=AGENT,
        name=AGENT,
        session_target=session_target,
        max_parallel_instances=instances,
    )


class _Agent:
    """A stand-in for ``runner.execute``: counts instances in flight at once."""

    def __init__(self, hold: float = 0.05) -> None:
        self.hold = hold
        self.running = 0
        self.peak = 0
        self.messages: list[str] = []
        self.gate: asyncio.Event | None = None

    async def execute(self, **kwargs: Any) -> Any:
        self.running += 1
        self.peak = max(self.peak, self.running)
        self.messages.append(_plain(kwargs["message"]))
        try:
            if self.gate is not None:
                await asyncio.wait_for(self.gate.wait(), timeout=5)
            else:
                await asyncio.sleep(self.hold)
        finally:
            self.running -= 1
        run = MagicMock()
        run.id = f"run-{len(self.messages)}"
        run.output_text = "ok"
        run.status.value = "completed"
        run.error_message = None
        return run


def _engine(engine_config: Any, agent: _Agent, *defs: dict[str, Any]) -> WorkflowEngine:
    runner = MagicMock()
    runner.execute = AsyncMock(side_effect=agent.execute)
    engine = WorkflowEngine(engine_config, runner=runner)
    for data in defs:
        wf = parse_workflow(data)
        engine._workflows[wf.id] = wf
    engine._persist_run_start = MagicMock()  # type: ignore[method-assign]
    engine._persist_run_end = MagicMock()  # type: ignore[method-assign]
    engine._persist_step = MagicMock()  # type: ignore[method-assign]
    engine._persist_step_start = MagicMock()  # type: ignore[method-assign]
    return engine


def _patch_agent(config: AgentConfig):
    return (
        patch(
            "robothor.engine.config.load_agent_config_or_reason",
            return_value=(config, ""),
        ),
        patch("robothor.engine.delivery.deliver", new=AsyncMock()),
    )


def _hooks(engine_config: Any, engine: WorkflowEngine) -> tuple[EventHooks, list[Any]]:
    hooks = EventHooks(engine_config, MagicMock())
    hooks.workflow_engine = engine
    hooks.redis = FakeRedis(VirtualTime())  # type: ignore[attr-defined]
    runs: list[Any] = []
    real_execute = engine.execute

    async def execute(*args: Any, **kwargs: Any) -> Any:
        runs.append(await real_execute(*args, **kwargs))
        return runs[-1]

    engine.execute = execute  # type: ignore[method-assign]
    return hooks, runs


async def _deliver(hooks: EventHooks, wf_id: str, event_id: str) -> None:
    wf = hooks.workflow_engine.get_workflow(wf_id)
    redis = hooks.redis  # type: ignore[attr-defined]
    envelope = {"id": event_id, "type": EVENT, "payload": "{}"}
    await hooks._run_workflow(wf, "platform", EVENT, envelope, redis, STREAM)


async def _until(predicate: Any, tries: int = 500) -> None:
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def _agent_step_statuses(run: Any) -> list[WorkflowStepStatus]:
    return [r.status for r in run.step_results if r.step_id == "handle"]


# ── The workflow trigger: max_concurrent_runs ─────────────────────────


class TestMaxConcurrentRunsField:
    def test_unset_by_default(self):
        wf = parse_workflow(_definition(concurrent=True, **{}) | {"steps": []})
        assert wf.triggers[0].max_concurrent_runs == 0
        assert wf.max_concurrent_runs == 0

    def test_parsed_from_the_trigger(self):
        wf = parse_workflow(_definition(concurrent=True, max_concurrent_runs=4))
        assert wf.triggers[0].max_concurrent_runs == 4
        assert wf.max_concurrent_runs == 4

    def test_a_bounded_concurrent_workflow_may_have_agent_steps(self):
        data = _definition(concurrent=True, max_concurrent_runs=3)
        data["steps"].append(
            {
                "id": "fan",
                "type": "parallel",
                "parallel_steps": [
                    {"id": "branch-agent", "type": "agent", "agent_id": AGENT, "message": "m"}
                ],
            }
        )
        wf = parse_workflow(data)
        assert [s.id for s in wf.steps] == ["handle", "fan"]

    def test_an_unbounded_concurrent_workflow_still_may_not(self):
        with pytest.raises(ValueError, match="concurrent.*'handle'.*max_concurrent_runs"):
            parse_workflow(_definition(concurrent=True))

    def test_it_needs_a_concurrent_trigger(self):
        with pytest.raises(ValueError, match="max_concurrent_runs.*concurrent"):
            parse_workflow(_definition(max_concurrent_runs=2))

    @pytest.mark.parametrize("bad", [0, -1, "3", True, 1.5, 101])
    def test_it_must_be_an_integer_from_1_to_100(self, bad):
        with pytest.raises(ValueError, match="max_concurrent_runs must be an integer from 1 to"):
            parse_workflow(_definition(concurrent=True, max_concurrent_runs=bad))


class TestBoundedBacklog:
    @pytest.mark.asyncio
    async def test_n_events_run_up_to_the_limit_at_once_and_none_is_dropped(self, engine_config):
        agent = _Agent(hold=0.05)
        engine = _engine(engine_config, agent, _definition(concurrent=True, max_concurrent_runs=2))
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config(instances=5))
        with load, deliver:
            for n in range(5):
                await _deliver(hooks, "example-intake", f"evt-{n}")
            await _until(lambda: len(runs) == 5)
            await hooks.backlog.stop()

        assert agent.peak == 2  # ran in parallel, and never past the limit
        assert sorted(agent.messages) == [f"evt-{n}" for n in range(5)]
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 5
        assert all(_agent_step_statuses(r) == [WorkflowStepStatus.COMPLETED] for r in runs)
        assert hooks.backlog.stats("example-intake")[0] == 0
        assert hooks.redis.dlq() == 0  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_an_agent_that_did_not_opt_in_takes_its_events_in_turn(self, engine_config):
        # The workflow overlaps, the agent does not: its steps wait for it,
        # one at a time, instead of being skipped.
        agent = _Agent(hold=0.02)
        engine = _engine(engine_config, agent, _definition(concurrent=True, max_concurrent_runs=3))
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config(instances=1))
        with load, deliver:
            for n in range(3):
                await _deliver(hooks, "example-intake", f"evt-{n}")
            await _until(lambda: len(runs) == 3)
            await hooks.backlog.stop()

        assert agent.peak == 1
        assert all(_agent_step_statuses(r) == [WorkflowStepStatus.COMPLETED] for r in runs)


# ── The agent manifest: v2.max_parallel_instances ─────────────────────


def _two_workflows() -> tuple[dict[str, Any], dict[str, Any]]:
    a = _definition("intake-a") | {"triggers": []}
    b = _definition("intake-b") | {"triggers": []}
    return a, b


async def _run_both(engine: WorkflowEngine) -> list[Any]:
    return list(
        await asyncio.gather(
            engine.execute("intake-a", trigger_type="cron", initial_context={"event": {"id": "a"}}),
            engine.execute("intake-b", trigger_type="cron", initial_context={"event": {"id": "b"}}),
        )
    )


class TestParallelInstances:
    @pytest.mark.asyncio
    async def test_two_runs_reaching_an_opted_in_agent_both_run_at_once(self, engine_config):
        agent = _Agent()
        agent.gate = asyncio.Event()
        engine = _engine(engine_config, agent, *_two_workflows())
        load, deliver = _patch_agent(_agent_config(instances=2))
        with load, deliver:
            task = asyncio.ensure_future(_run_both(engine))
            await _until(lambda: agent.running == 2)  # both inside the agent together
            agent.gate.set()
            runs = await task

        assert agent.peak == 2
        for run in runs:
            assert run.status == RunStatus.COMPLETED
            assert _agent_step_statuses(run) == [WorkflowStepStatus.COMPLETED]

    @pytest.mark.asyncio
    async def test_past_its_instances_a_step_waits_rather_than_skips(self, engine_config):
        agent = _Agent(hold=0.05)
        defs = [_definition(f"intake-{n}") | {"triggers": []} for n in range(3)]
        engine = _engine(engine_config, agent, *defs)
        load, deliver = _patch_agent(_agent_config(instances=2))
        with load, deliver:
            runs = await asyncio.gather(
                *(engine.execute(d["id"], trigger_type="cron") for d in defs)
            )

        assert agent.peak == 2
        assert all(_agent_step_statuses(r) == [WorkflowStepStatus.COMPLETED] for r in runs)

    @pytest.mark.asyncio
    async def test_an_agent_that_did_not_opt_in_runs_its_steps_in_turn(self, engine_config):
        # One instance: the second step waits for the first, it is never skipped.
        agent = _Agent()
        agent.gate = asyncio.Event()
        engine = _engine(engine_config, agent, *_two_workflows())
        load, deliver = _patch_agent(_agent_config(instances=1))
        with load, deliver:
            task = asyncio.ensure_future(_run_both(engine))
            await _until(lambda: agent.running == 1)
            await asyncio.sleep(0.05)
            assert agent.running == 1
            agent.gate.set()
            runs = await task

        statuses = [s for r in runs for s in _agent_step_statuses(r)]
        assert statuses == [WorkflowStepStatus.COMPLETED] * 2
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 2
        assert agent.peak == 1

    @pytest.mark.asyncio
    async def test_a_persistent_session_agent_runs_one_instance_whatever_it_sets(
        self, engine_config
    ):
        agent = _Agent()
        agent.gate = asyncio.Event()
        engine = _engine(engine_config, agent, *_two_workflows())
        load, deliver = _patch_agent(_agent_config(instances=4, session_target="persistent"))
        with load, deliver:
            task = asyncio.ensure_future(_run_both(engine))
            await _until(lambda: agent.running == 1)
            await asyncio.sleep(0.05)
            agent.gate.set()
            runs = await task

        assert agent.peak == 1
        statuses = [s for r in runs for s in _agent_step_statuses(r)]
        assert statuses == [WorkflowStepStatus.COMPLETED] * 2

    @pytest.mark.asyncio
    async def test_every_instance_is_released(self, engine_config):
        agent = _Agent(hold=0.01)
        engine = _engine(engine_config, agent, *_two_workflows())
        load, deliver = _patch_agent(_agent_config(instances=2))
        with load, deliver:
            await _run_both(engine)
        assert dedup.running_agents() == set()


class TestManifest:
    @staticmethod
    def _manifest(**v2: Any) -> dict[str, Any]:
        return {
            "id": AGENT,
            "name": "Example",
            "description": "Handles one inbound event",
            "version": "2026-12-01",
            "department": "operations",
            "model": {"primary": "openrouter/x/y", "fallbacks": ["openrouter/x/z"]},
            "schedule": {"timezone": "UTC", "max_iterations": 10, "session_target": "isolated"},
            "delivery": {"mode": "none"},
            "v2": v2,
        }

    def test_defaults_to_one_instance(self):
        config = manifest_to_agent_config(self._manifest())
        assert config.max_parallel_instances == 1
        assert config.parallel_instances == 1

    def test_read_from_v2(self):
        config = manifest_to_agent_config(self._manifest(max_parallel_instances=4))
        assert config.max_parallel_instances == 4
        assert config.parallel_instances == 4

    def test_an_isolated_agent_validates_clean(self):
        issues = validate(self._manifest(max_parallel_instances=4), strict=True)
        assert [i for i in issues if i.severity == "error"] == []
        assert not [i for i in issues if i.path == "v2.max_parallel_instances"]

    def test_a_persistent_session_agent_cannot_opt_in(self):
        data = self._manifest(max_parallel_instances=4)
        data["schedule"]["session_target"] = "persistent"
        errors = [i for i in validate(data) if i.severity == "error"]
        assert [i.code for i in errors] == ["parallel_instances_need_isolated"]
        assert errors[0].path == "v2.max_parallel_instances"
        # And the engine never runs it in parallel even when the schema is not enforced.
        assert manifest_to_agent_config(data).parallel_instances == 1

    def test_one_instance_is_fine_for_a_persistent_agent(self):
        data = self._manifest(max_parallel_instances=1)
        data["schedule"]["session_target"] = "persistent"
        assert [i for i in validate(data) if i.severity == "error"] == []

    @pytest.mark.parametrize("bad", [0, 101])
    def test_out_of_range_is_reported(self, bad):
        issues = validate(self._manifest(max_parallel_instances=bad))
        assert any(
            i.path == "v2.max_parallel_instances" and i.code == "out_of_range" for i in issues
        )
