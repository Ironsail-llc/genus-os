"""A busy agent never yields a silent skip, and ``concurrency_key`` runs one event per key.

* An agent step whose agent is already running waits for it, bounded by the
  workflow's deadline, then runs. When the wait runs out the step FAILS with
  "busy" and the run does not read completed. A step is never SKIPPED because
  its agent was busy. This holds for every workflow.
* A workflow may set ``concurrency_key: "{{ event.payload.<field> }}"``. At
  most one run per (workflow, rendered key) is in flight; runs for different
  keys run at once; an event whose key is busy waits in the backlog behind the
  earlier runs of that key, in arrival order, and is never dropped. A key that
  does not render is a failed run. Such a workflow may have agent steps, and
  the same agent then runs once per key at the same time, while its own runs
  (cron, hooks, chat) keep the agent's single lock.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import dedup
from robothor.engine import workflow as workflow_mod
from robothor.engine.hooks import STREAM_PREFIX, EventHooks
from robothor.engine.models import AgentConfig, RunStatus, WorkflowStepStatus
from robothor.engine.tests.test_workflow_burst_drain import FakeRedis, VirtualTime
from robothor.engine.workflow import WorkflowEngine, parse_workflow

STREAM = f"{STREAM_PREFIX}platform"
KEY = "{{ event.payload.case_id }}"
EVENT = "platform.message.created"
AGENT = "example-agent"


def _agent_config(session_target: str = "isolated") -> AgentConfig:
    return AgentConfig(id=AGENT, name=AGENT, session_target=session_target)


def _engine(engine_config: Any, agent: Any, *defs: dict[str, Any]) -> WorkflowEngine:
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


async def _until(predicate: Any, tries: int = 500) -> None:
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture(autouse=True)
def _clean_locks(monkeypatch):
    monkeypatch.delenv("ROBOTHOR_HA_DEDUP_ENABLED", raising=False)
    monkeypatch.setattr(workflow_mod, "AGENT_INSTANCE_WAIT_SECONDS", 0.01, raising=False)
    monkeypatch.setattr(workflow_mod, "AGENT_INSTANCE_MAX_WAIT_SECONDS", 0.05, raising=False)
    monkeypatch.setattr(workflow_mod, "AGENT_BUSY_DEADLINE_MARGIN_SECONDS", 0.2, raising=False)
    dedup.clear()
    yield
    dedup.clear()


def _definition(wf_id: str = "example-intake", **top: Any) -> dict[str, Any]:
    return {
        "id": wf_id,
        "triggers": [{"type": "hook", "stream": "platform", "event_type": EVENT}],
        "steps": [
            {
                "id": "handle",
                "type": "agent",
                "agent_id": AGENT,
                "message": "{{ event.id }}",
            },
        ],
        **top,
    }


class _GatedAgent:
    """A stand-in for ``runner.execute``: each message waits for its own gate."""

    def __init__(self) -> None:
        self.gates: dict[str, asyncio.Event] = {}
        self.running: set[str] = set()
        self.started: list[str] = []
        self.peak = 0

    def gate(self, message: str) -> asyncio.Event:
        return self.gates.setdefault(message, asyncio.Event())

    async def execute(self, **kwargs: Any) -> Any:
        message = kwargs["message"]
        self.started.append(message)
        self.running.add(message)
        self.peak = max(self.peak, len(self.running))
        try:
            await asyncio.wait_for(self.gate(message).wait(), timeout=5)
        finally:
            self.running.discard(message)
        run = MagicMock()
        run.id = f"run-{message}"
        run.output_text = f"done {message}"
        run.status.value = "completed"
        run.error_message = None
        return run


def _keyed_engine(engine_config: Any, agent: Any, **top: Any) -> Any:
    return _engine(engine_config, agent, _definition(concurrency_key=KEY, **top))


async def _deliver(hooks: EventHooks, event_id: str, case_id: str | None) -> None:
    wf = hooks.workflow_engine.get_workflow("example-intake")
    payload = {} if case_id is None else {"case_id": case_id}
    envelope = {"id": event_id, "type": EVENT, "payload": json.dumps(payload)}
    await hooks._run_workflow(wf, "platform", EVENT, envelope, hooks.redis, STREAM)  # type: ignore[attr-defined]


def _step(run: Any) -> Any:
    return next(r for r in run.step_results if r.step_id == "handle")


# ── Rule 1: a busy agent waits, then runs or fails; never a silent skip ──


class TestBusyAgentStep:
    @pytest.mark.asyncio
    async def test_a_busy_agent_is_waited_for_then_the_step_runs(self, engine_config):
        agent = _GatedAgent()
        agent.gate("evt-1").set()
        engine = _engine(engine_config, agent, _definition() | {"triggers": []})
        load, deliver = _patch_agent(_agent_config())
        assert await dedup.try_acquire(AGENT)  # a cron run of the agent holds it
        with load, deliver:
            task = asyncio.ensure_future(
                engine.execute(
                    "example-intake",
                    trigger_type="cron",
                    initial_context={"event": {"id": "evt-1"}},
                )
            )
            await asyncio.sleep(0.1)
            assert agent.started == []  # still waiting, not skipped
            await dedup.release(AGENT)
            run = await task

        assert run.status == RunStatus.COMPLETED
        assert _step(run).status == WorkflowStepStatus.COMPLETED
        assert _step(run).output_text == "done evt-1"
        assert agent.started == ["evt-1"]

    @pytest.mark.asyncio
    async def test_busy_past_the_deadline_fails_the_step_and_the_run(self, engine_config):
        agent = _GatedAgent()
        definition = _definition(timeout_seconds=1) | {"triggers": []}
        engine = _engine(engine_config, agent, definition)
        load, deliver = _patch_agent(_agent_config())
        assert await dedup.try_acquire(AGENT)
        with load, deliver:
            run = await engine.execute(
                "example-intake", trigger_type="cron", initial_context={"event": {"id": "e"}}
            )

        step = _step(run)
        assert step.status == WorkflowStepStatus.FAILED
        assert "busy" in (step.error_message or "")
        assert run.status == RunStatus.FAILED
        assert "busy" in (run.error_message or "")
        assert agent.started == []
        assert dedup.is_running(AGENT)  # the other holder's lock is left alone

    @pytest.mark.asyncio
    async def test_on_failure_skip_still_applies_to_a_busy_failure(self, engine_config):
        agent = _GatedAgent()
        definition = _definition(timeout_seconds=1) | {"triggers": []}
        definition["steps"][0]["on_failure"] = "skip"
        engine = _engine(engine_config, agent, definition)
        load, deliver = _patch_agent(_agent_config())
        assert await dedup.try_acquire(AGENT)
        with load, deliver:
            run = await engine.execute(
                "example-intake", trigger_type="cron", initial_context={"event": {"id": "e"}}
            )

        # The operator chose skip for any failure; the reason says why.
        assert _step(run).status == WorkflowStepStatus.SKIPPED
        assert "busy" in (_step(run).error_message or "")

    @pytest.mark.asyncio
    async def test_a_workflow_without_a_key_still_runs_one_at_a_time(self, engine_config):
        agent = _GatedAgent()
        engine = _engine(engine_config, agent, _definition() | {"triggers": []})
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            first = asyncio.ensure_future(
                engine.execute(
                    "example-intake", trigger_type="cron", initial_context={"event": {"id": "a"}}
                )
            )
            await _until(lambda: agent.started == ["a"])
            second = await engine.execute(
                "example-intake", trigger_type="cron", initial_context={"event": {"id": "b"}}
            )
            agent.gate("a").set()
            await first

        assert second.status == RunStatus.SKIPPED
        assert second.error_message == "Skipped: workflow already running"


# ── Parsing concurrency_key ──────────────────────────────────────────


class TestParse:
    def test_unset_by_default(self):
        assert parse_workflow(_definition()).concurrency_key == ""

    def test_a_keyed_workflow_may_have_agent_steps(self):
        wf = parse_workflow(_definition(concurrency_key=KEY))
        assert wf.concurrency_key == KEY
        assert [s.id for s in wf.steps] == ["handle"]

    def test_a_plain_concurrent_workflow_still_may_not(self):
        data = _definition()
        data["triggers"][0]["concurrent"] = True
        with pytest.raises(ValueError, match="cannot have agent steps"):
            parse_workflow(data)

    def test_it_conflicts_with_concurrent(self):
        data = _definition(concurrency_key=KEY)
        data["triggers"][0]["concurrent"] = True
        with pytest.raises(ValueError, match="concurrency_key.*concurrent"):
            parse_workflow(data)

    @pytest.mark.parametrize("bad", ["", "   ", 3, ["x"]])
    def test_it_must_be_a_non_empty_string(self, bad):
        with pytest.raises(ValueError, match="concurrency_key must be a non-empty string"):
            parse_workflow(_definition(concurrency_key=bad))


# ── Runs per key ─────────────────────────────────────────────────────


class TestKeyedRuns:
    @pytest.mark.asyncio
    async def test_different_keys_run_at_once_with_the_same_agent(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "b1", "B")
            await _until(lambda: agent.running == {"a1", "b1"})
            # The agent's own lock stays free for its cron, hook and chat runs.
            assert not dedup.is_running(AGENT)
            agent.gate("a1").set()
            agent.gate("b1").set()
            await _until(lambda: len(runs) == 2)
            await hooks.backlog.stop()

        assert agent.peak == 2
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 2
        assert dedup.running_agents() == set()

    @pytest.mark.asyncio
    async def test_a_persistent_session_agent_runs_one_key_at_a_time(self, engine_config):
        # A persistent session is one conversation: two keys must not write it at once.
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config(session_target="persistent"))
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "b1", "B")
            await _until(lambda: len(agent.started) == 1)
            await asyncio.sleep(0.1)
            assert len(agent.running) == 1  # the other key waits for the agent
            assert dedup.is_running(AGENT)  # on the agent's own lock
            agent.gate("a1").set()
            agent.gate("b1").set()
            await _until(lambda: len(runs) == 2)
            await hooks.backlog.stop()

        assert agent.peak == 1
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 2
        assert dedup.running_agents() == set()

    @pytest.mark.asyncio
    async def test_the_same_key_runs_in_order_one_after_the_other(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            for n in range(3):
                await _deliver(hooks, f"a{n}", "A")
            await _until(lambda: agent.started == ["a0"])
            await asyncio.sleep(0.1)
            assert agent.started == ["a0"]  # the next waits, it is not dropped
            for n in range(3):
                agent.gate(f"a{n}").set()
                await _until(lambda n=n: len(runs) == n + 1)
            await hooks.backlog.stop()

        assert agent.started == ["a0", "a1", "a2"]
        assert agent.peak == 1
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 3
        assert hooks.backlog.stats("example-intake")[0] == 0

    @pytest.mark.asyncio
    async def test_a_busy_key_queues_behind_itself_only(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "b1", "B")
            await _deliver(hooks, "a2", "A")
            await _deliver(hooks, "c1", "C")
            # C starts though a2 is waiting ahead of it in the backlog.
            await _until(lambda: agent.running == {"a1", "b1", "c1"})
            assert "a2" not in agent.started
            agent.gate("a1").set()
            # a2 starts once a1 ends, while b1 is still running.
            await _until(lambda: agent.running == {"a2", "b1", "c1"})
            for name in ("a2", "b1", "c1"):
                agent.gate(name).set()
            await _until(lambda: len(runs) == 4)
            await hooks.backlog.stop()

        assert agent.started.index("a1") < agent.started.index("a2")
        assert [r.status for r in runs] == [RunStatus.COMPLETED] * 4

    @pytest.mark.asyncio
    async def test_a_key_that_does_not_render_fails_the_run(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            await _deliver(hooks, "no-case", None)
            await _until(lambda: len(runs) == 1)
            await hooks.backlog.stop()

        assert runs[0].status == RunStatus.FAILED
        assert "concurrency_key" in (runs[0].error_message or "")
        assert agent.started == []
        assert hooks.backlog.stats("example-intake")[0] == 0
        engine._persist_run_end.assert_called()  # recorded, not a silent drop

    @pytest.mark.asyncio
    async def test_a_direct_run_without_the_event_fails_too(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent, triggers=[])
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            run = await engine.execute("example-intake", trigger_type="cron")

        assert run.status == RunStatus.FAILED
        assert "concurrency_key" in (run.error_message or "")
        assert agent.started == []

    @pytest.mark.asyncio
    async def test_a_direct_run_of_a_busy_key_is_refused_like_a_busy_workflow(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent, triggers=[])
        load, deliver = _patch_agent(_agent_config())

        def ctx(event_id: str, case: str) -> dict[str, Any]:
            return {"event": {"id": event_id, "payload": {"case_id": case}}}

        with load, deliver:
            first = asyncio.ensure_future(
                engine.execute(
                    "example-intake", trigger_type="cron", initial_context=ctx("a1", "A")
                )
            )
            await _until(lambda: agent.started == ["a1"])
            same = await engine.execute(
                "example-intake", trigger_type="cron", initial_context=ctx("a2", "A")
            )
            other = asyncio.ensure_future(
                engine.execute(
                    "example-intake", trigger_type="cron", initial_context=ctx("b1", "B")
                )
            )
            await _until(lambda: "b1" in agent.running)
            agent.gate("a1").set()
            agent.gate("b1").set()
            results = [await first, await other]

        assert same.status == RunStatus.SKIPPED
        assert [r.status for r in results] == [RunStatus.COMPLETED] * 2


# ── Review: no lock-order stall, no run started during a stop ───────


class TestWaitGivesUpItsLaneSlot:
    @pytest.mark.asyncio
    async def test_a_cron_holding_the_agent_and_waiting_for_a_slot_is_not_stalled(
        self, engine_config, monkeypatch
    ):
        # The cron takes the agent's lock, then queues for the only background
        # slot, which the workflow holds while its step waits for that lock.
        from robothor.engine import lanes

        monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
        agent = _GatedAgent()
        agent.gate("evt-1").set()
        engine = _engine(engine_config, agent, _definition(timeout_seconds=5) | {"triggers": []})
        load, deliver = _patch_agent(_agent_config())
        cron_ran = asyncio.Event()

        def background_active() -> int:
            return int(lanes.get_lanes().snapshot()["background"]["active"])

        async def cron_waiting_for_a_slot() -> None:
            try:
                async with lanes.run_slot(lanes.Lane.BACKGROUND):
                    cron_ran.set()
            finally:
                await dedup.release(AGENT)

        # The step has reached its agent wait, with the run inside its slot.
        reached = asyncio.Event()
        real_acquire = engine._acquire_agent_instance

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            reached.set()
            return await real_acquire(*args, **kwargs)

        engine._acquire_agent_instance = acquire  # type: ignore[method-assign]

        assert await dedup.try_acquire(AGENT)
        with load, deliver:
            run_task = asyncio.ensure_future(
                engine.execute(
                    "example-intake",
                    trigger_type="cron",
                    initial_context={"event": {"id": "evt-1"}},
                )
            )
            await asyncio.wait_for(reached.wait(), timeout=5)
            cron = asyncio.ensure_future(cron_waiting_for_a_slot())
            await asyncio.wait_for(cron_ran.wait(), timeout=2)
            run = await run_task
            await cron

        assert run.status == RunStatus.COMPLETED
        assert _step(run).status == WorkflowStepStatus.COMPLETED
        assert background_active() == 0  # every slot given back, none twice

    @pytest.mark.asyncio
    async def test_a_deadline_while_queued_for_the_slot_again_releases_the_agent(
        self, engine_config, monkeypatch
    ):
        # The step takes the agent's lock, then queues for its slot again; the
        # workflow's deadline cancels it there. The agent must not stay locked.
        from robothor.engine import lanes

        monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
        agent = _GatedAgent()
        engine = _engine(engine_config, agent, _definition(timeout_seconds=2) | {"triggers": []})
        load, deliver = _patch_agent(_agent_config())
        reached = asyncio.Event()
        real_acquire = engine._acquire_agent_instance

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            reached.set()
            return await real_acquire(*args, **kwargs)

        engine._acquire_agent_instance = acquire  # type: ignore[method-assign]
        hog_has_slot = asyncio.Event()
        hog_done = asyncio.Event()

        async def hog() -> None:
            async with lanes.run_slot(lanes.Lane.BACKGROUND):
                hog_has_slot.set()
                await hog_done.wait()

        assert await dedup.try_acquire(AGENT)
        with load, deliver:
            run_task = asyncio.ensure_future(
                engine.execute(
                    "example-intake",
                    trigger_type="cron",
                    initial_context={"event": {"id": "evt-1"}},
                )
            )
            await asyncio.wait_for(reached.wait(), timeout=5)
            hog_task = asyncio.ensure_future(hog())
            await asyncio.wait_for(hog_has_slot.wait(), timeout=5)  # the lent slot
            await dedup.release(AGENT)  # the step takes the lock, then queues
            run = await asyncio.wait_for(run_task, timeout=10)
            hog_done.set()
            await hog_task

        assert run.status != RunStatus.COMPLETED
        assert agent.started == []
        assert not dedup.is_running(AGENT)
        assert int(lanes.get_lanes().snapshot()["background"]["active"]) == 0

    @pytest.mark.asyncio
    async def test_giving_up_on_a_busy_agent_does_not_queue_for_the_slot_again(
        self, engine_config, monkeypatch
    ):
        # Another run took the lent slot and keeps it. The step gives up at the
        # deadline margin and fails as busy; it does not spend the margin
        # queued for a slot and let the run time out instead.
        from robothor.engine import lanes

        monkeypatch.setattr(lanes, "_LANES", lanes.ExecutionLanes(background_limit=1))
        agent = _GatedAgent()
        engine = _engine(engine_config, agent, _definition(timeout_seconds=2) | {"triggers": []})
        load, deliver = _patch_agent(_agent_config())
        reached = asyncio.Event()
        real_acquire = engine._acquire_agent_instance

        async def acquire(*args: Any, **kwargs: Any) -> Any:
            reached.set()
            return await real_acquire(*args, **kwargs)

        engine._acquire_agent_instance = acquire  # type: ignore[method-assign]
        hog_has_slot = asyncio.Event()
        hog_done = asyncio.Event()

        async def hog() -> None:
            async with lanes.run_slot(lanes.Lane.BACKGROUND):
                hog_has_slot.set()
                await hog_done.wait()

        assert await dedup.try_acquire(AGENT)  # stays busy throughout
        with load, deliver:
            run_task = asyncio.ensure_future(
                engine.execute(
                    "example-intake",
                    trigger_type="cron",
                    initial_context={"event": {"id": "evt-1"}},
                )
            )
            await asyncio.wait_for(reached.wait(), timeout=5)
            hog_task = asyncio.ensure_future(hog())
            await asyncio.wait_for(hog_has_slot.wait(), timeout=5)
            run = await asyncio.wait_for(run_task, timeout=10)
            hog_done.set()
            await hog_task

        assert _step(run).status == WorkflowStepStatus.FAILED
        assert "busy" in (_step(run).error_message or "")
        assert int(lanes.get_lanes().snapshot()["background"]["active"]) == 0


class TestKeyedStop:
    @pytest.mark.asyncio
    async def test_a_stop_starts_no_further_run_of_a_key(self, engine_config):
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "a2", "A")
            await _until(lambda: agent.started == ["a1"])
            stopping = asyncio.ensure_future(hooks.backlog.stop(timeout=1))
            await asyncio.sleep(0.05)
            agent.gate("a1").set()  # a1 ends inside the stop's grace window
            await stopping

        # a2 never started: it stays in the backlog, unclaimed, for the next start.
        assert agent.started == ["a1"]
        redis = hooks.redis  # type: ignore[attr-defined]
        key = hooks.backlog.key("example-intake")
        entries = await redis.xrange(key, min="-", max="+")
        assert len(entries) == 1
        started = await redis.hget(hooks.backlog.started_key("example-intake"), entries[0][0])
        assert started is None


class TestKeyedBacklogBounds:
    @pytest.mark.asyncio
    async def test_the_backlog_holds_a_bounded_number_of_entries_in_memory(
        self, engine_config, monkeypatch
    ):
        from robothor.engine import workflow_backlog

        monkeypatch.setattr(workflow_backlog, "MAX_CONCURRENT_RUNS", 2)
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            for n in range(4):
                await _deliver(hooks, f"a{n}", "A")
            await _deliver(hooks, "none", None)  # no key: a chain of its own
            await _until(lambda: agent.started == ["a0"])
            await asyncio.sleep(0.1)
            # Read from Redis no faster than the runs it may start: the rest
            # wait there, not in this process.
            assert len(hooks.backlog._inflight["example-intake"]) <= 2
            assert len(hooks.backlog._runs["example-intake"]) <= 2
            for n in range(4):
                agent.gate(f"a{n}").set()
            await _until(lambda: len(runs) == 5)
            await hooks.backlog.stop()

        assert agent.started == ["a0", "a1", "a2", "a3"]
        assert hooks.backlog.stats("example-intake")[0] == 0

    @pytest.mark.asyncio
    async def test_a_key_whose_run_raises_leaves_no_entry_stranded(
        self, engine_config, monkeypatch
    ):
        from robothor.engine import workflow_backlog

        monkeypatch.setattr(workflow_backlog, "ERROR_RETRY_SECONDS", 0.01)
        agent = _GatedAgent()
        for name in ("a1", "a2"):
            agent.gate(name).set()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        release = asyncio.Event()
        real_admit = hooks.backlog._admit
        calls = 0

        async def admit(wf: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                await release.wait()  # a2 queues behind a1 meanwhile
                raise RuntimeError("limiter unavailable")
            return await real_admit(wf)

        hooks.backlog._admit = admit  # type: ignore[method-assign]
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "a2", "A")
            await asyncio.sleep(0.05)
            release.set()
            await _until(lambda: len(runs) == 2)
            await hooks.backlog.stop()

        # Both entries ran, in arrival order, and nothing is left behind.
        assert agent.started == ["a1", "a2"]
        assert hooks.backlog.stats("example-intake")[0] == 0

    @pytest.mark.asyncio
    async def test_a_later_event_of_a_failed_key_runs_after_the_ones_handed_back(
        self, engine_config, monkeypatch
    ):
        from robothor.engine import workflow_backlog

        monkeypatch.setattr(workflow_backlog, "ERROR_RETRY_SECONDS", 0.01)
        monkeypatch.setattr(workflow_backlog, "MAX_CONCURRENT_RUNS", 2)
        agent = _GatedAgent()
        for name in ("a1", "a2", "a3"):
            agent.gate(name).set()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        release = asyncio.Event()
        real_admit = hooks.backlog._admit
        calls = 0

        async def admit(wf: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                await release.wait()
                raise RuntimeError("limiter unavailable")
            return await real_admit(wf)

        hooks.backlog._admit = admit  # type: ignore[method-assign]
        load, deliver = _patch_agent(_agent_config())
        with load, deliver:
            for name in ("a1", "a2", "a3"):  # a3 waits for room in memory
                await _deliver(hooks, name, "A")
            await asyncio.sleep(0.05)
            release.set()
            await _until(lambda: len(runs) == 3)
            await hooks.backlog.stop()

        assert agent.started == ["a1", "a2", "a3"]

    @pytest.mark.asyncio
    async def test_a_key_held_by_a_direct_run_keeps_its_events_in_order(
        self, engine_config, monkeypatch
    ):
        from robothor.engine import workflow_backlog

        monkeypatch.setattr(workflow_backlog, "LOCK_WAIT_SECONDS", 0.01)
        agent = _GatedAgent()
        engine = _keyed_engine(engine_config, agent)
        hooks, runs = _hooks(engine_config, engine)
        load, deliver = _patch_agent(_agent_config())
        assert await dedup.try_acquire("workflow:example-intake:key:A")  # a direct run
        with load, deliver:
            await _deliver(hooks, "a1", "A")
            await _deliver(hooks, "a2", "A")
            await asyncio.sleep(0.1)
            assert agent.started == []  # waiting for the direct run, not dropped
            await dedup.release("workflow:example-intake:key:A")
            await _until(lambda: agent.started == ["a1"])
            await asyncio.sleep(0.05)
            assert agent.started == ["a1"]
            agent.gate("a1").set()
            agent.gate("a2").set()
            await _until(lambda: len([r for r in runs if r.status != RunStatus.SKIPPED]) == 2)
            await hooks.backlog.stop()

        assert agent.started == ["a1", "a2"]
