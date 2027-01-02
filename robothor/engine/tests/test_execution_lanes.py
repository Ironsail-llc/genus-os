"""Interactive turns and background work run in separate lanes.

Every background loop the daemon starts (scheduler, hooks, watchdog, autodream,
curator, curiosity, capacity) shares the event loop's one default thread pool
with a person's chat turn, and hook runs share one fleet-wide semaphore. A burst
of scheduled runs therefore delays a reply: the turn's blocking calls queue for
a worker behind blocking background work.

So each lane gets its own concurrency limit and its own thread executor.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest

from robothor.engine import lanes
from robothor.engine.lanes import ExecutionLanes, Lane
from robothor.engine.models import TriggerType


@pytest.fixture(autouse=True)
def fresh_lanes(monkeypatch):
    """The real lanes object is a process-wide singleton."""
    monkeypatch.setattr(lanes, "_LANES", None)
    yield
    monkeypatch.setattr(lanes, "_LANES", None)


async def _hold(pool: ExecutionLanes, lane: Lane, started: asyncio.Event, release: asyncio.Event):
    async with pool.slot(lane):
        started.set()
        await release.wait()


class TestTriggersMapToLanes:
    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.TELEGRAM,
            TriggerType.WEBCHAT,
            TriggerType.SLACK,
            TriggerType.CHANNEL,
            TriggerType.MANUAL,
        ],
    )
    def test_a_person_waiting_is_interactive(self, trigger):
        assert lanes.lane_for_trigger(trigger) is Lane.INTERACTIVE

    @pytest.mark.parametrize(
        "trigger",
        [
            TriggerType.CRON,
            TriggerType.HOOK,
            TriggerType.WORKFLOW,
            TriggerType.EVENT,
            TriggerType.WEBHOOK,
            TriggerType.SUB_AGENT,
        ],
    )
    def test_nobody_waiting_is_background(self, trigger):
        assert lanes.lane_for_trigger(trigger) is Lane.BACKGROUND


class TestInteractiveIsNotQueuedBehindBackground:
    async def test_interactive_slot_within_100ms_while_background_is_saturated(self):
        pool = ExecutionLanes(interactive_limit=3, background_limit=2, yield_ms=200)
        release = asyncio.Event()
        holders = []
        for _ in range(2):
            started = asyncio.Event()
            holders.append(asyncio.create_task(_hold(pool, Lane.BACKGROUND, started, release)))
            await started.wait()
        assert pool.snapshot()["background"]["active"] == 2

        t0 = time.perf_counter()
        async with pool.slot(Lane.INTERACTIVE):
            waited = time.perf_counter() - t0
        assert waited < 0.1, f"interactive waited {waited * 1000:.1f} ms"

        release.set()
        await asyncio.gather(*holders)

    async def test_an_interactive_run_starts_within_100ms_through_the_run_gate(self, monkeypatch):
        pool = ExecutionLanes(interactive_limit=3, background_limit=2, yield_ms=200)
        monkeypatch.setattr(lanes, "_LANES", pool)
        release = asyncio.Event()
        started_at: dict[str, float] = {}

        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                started_at[agent_id] = time.perf_counter()
                if trigger_type is not TriggerType.WEBCHAT:
                    await release.wait()
                return agent_id

        runner = FakeRunner()
        background = [
            asyncio.create_task(runner.execute(f"bg-{i}", "sweep", trigger_type=TriggerType.CRON))
            for i in range(2)
        ]
        while pool.snapshot()["background"]["active"] < 2:
            await asyncio.sleep(0.001)

        t0 = time.perf_counter()
        await runner.execute("example-agent", "hello", trigger_type=TriggerType.WEBCHAT)
        assert started_at["example-agent"] - t0 < 0.1

        release.set()
        await asyncio.gather(*background)

    def test_the_real_runner_execute_is_gated(self):
        from robothor.engine.runner import AgentRunner

        assert getattr(AgentRunner.execute, "__lane_gated__", False) is True


class TestBackgroundLaneIsBounded:
    async def test_a_third_background_run_waits_for_a_free_slot(self):
        pool = ExecutionLanes(interactive_limit=3, background_limit=2, yield_ms=200)
        release = asyncio.Event()
        holders = []
        for _ in range(2):
            started = asyncio.Event()
            holders.append(asyncio.create_task(_hold(pool, Lane.BACKGROUND, started, release)))
            await started.wait()

        third_started = asyncio.Event()
        third = asyncio.create_task(_hold(pool, Lane.BACKGROUND, third_started, asyncio.Event()))
        await asyncio.sleep(0.05)
        assert not third_started.is_set()
        assert pool.snapshot()["background"]["waiting"] == 1

        release.set()
        await asyncio.wait_for(third_started.wait(), timeout=1.0)
        third.cancel()
        await asyncio.gather(*holders, third, return_exceptions=True)
        assert pool.snapshot()["background"]["active"] == 0

    async def test_a_nested_run_takes_no_second_slot(self, monkeypatch):
        """A run that starts a sub-agent must not wait on its own lane."""
        pool = ExecutionLanes(interactive_limit=1, background_limit=1, yield_ms=200)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: list[int] = []

        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                seen.append(pool.snapshot()["background"]["active"])
                if agent_id == "parent":
                    await self.execute("child", "sub", trigger_type=TriggerType.SUB_AGENT)
                return agent_id

        await asyncio.wait_for(
            FakeRunner().execute("parent", "go", trigger_type=TriggerType.CRON), timeout=1.0
        )
        assert seen == [1, 1]

    async def test_a_slot_is_released_when_the_run_raises(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=1, yield_ms=200)
        with pytest.raises(RuntimeError):
            async with pool.slot(Lane.BACKGROUND):
                raise RuntimeError("boom")
        assert pool.snapshot()["background"]["active"] == 0


class TestBackgroundYieldsToAWaitingInteractiveTurn:
    async def test_background_waits_at_most_the_yield_window(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=2, yield_ms=100)
        release = asyncio.Event()
        started = asyncio.Event()
        holder = asyncio.create_task(_hold(pool, Lane.INTERACTIVE, started, release))
        await started.wait()
        waiter = asyncio.create_task(_hold(pool, Lane.INTERACTIVE, asyncio.Event(), release))
        while pool.snapshot()["interactive"]["waiting"] < 1:
            await asyncio.sleep(0.001)

        t0 = time.perf_counter()
        async with pool.slot(Lane.BACKGROUND):
            waited = time.perf_counter() - t0
        # At least the window, and bounded: the interactive turn is still
        # waiting, so a background run that waited for it to clear never returns.
        assert waited >= 0.08, f"background waited only {waited * 1000:.1f} ms"
        assert pool.snapshot()["interactive"]["waiting"] == 1

        release.set()
        await asyncio.gather(holder, waiter)

    async def test_background_does_not_wait_when_nobody_is_waiting(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=2, yield_ms=500)
        t0 = time.perf_counter()
        async with pool.slot(Lane.BACKGROUND):
            waited = time.perf_counter() - t0
        assert waited < 0.05


class TestSeparateExecutors:
    async def test_saturated_background_executor_does_not_delay_interactive_to_thread(self):
        loop = asyncio.get_running_loop()
        executor = lanes.LaneExecutor(interactive_workers=2, background_workers=2)
        loop.set_default_executor(executor)
        try:
            with lanes.in_lane(Lane.BACKGROUND):
                blockers = [
                    asyncio.ensure_future(asyncio.to_thread(time.sleep, 0.5)) for _ in range(4)
                ]
            await asyncio.sleep(0.01)

            with lanes.in_lane(Lane.INTERACTIVE):
                t0 = time.perf_counter()
                await asyncio.to_thread(lambda: None)
                waited = time.perf_counter() - t0
            assert waited < 0.1, f"interactive to_thread waited {waited * 1000:.1f} ms"
            await asyncio.gather(*blockers)
        finally:
            executor.shutdown(wait=True)

    async def test_untagged_work_runs_on_the_background_executor(self):
        loop = asyncio.get_running_loop()
        executor = lanes.LaneExecutor(interactive_workers=1, background_workers=1)
        loop.set_default_executor(executor)
        try:
            import threading

            name = await asyncio.to_thread(lambda: threading.current_thread().name)
            assert "background" in name
            with lanes.in_lane(Lane.INTERACTIVE):
                name = await asyncio.to_thread(lambda: threading.current_thread().name)
            assert "interactive" in name
        finally:
            executor.shutdown(wait=True)


class TestHookRunsKeepTheFleetLimit:
    async def test_hook_runs_keep_the_single_fleet_semaphore(self):
        from robothor.engine.hooks import EventHooks

        config = SimpleNamespace(max_concurrent_agents=2)
        hooks = EventHooks(config, runner=None)
        sem = hooks._agent_runs
        await sem.acquire()
        await sem.acquire()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(sem.acquire(), timeout=0.05)
        sem.release()
        sem.release()


class TestOccupancyIsVisible:
    def test_snapshot_reports_each_lane(self):
        snap = ExecutionLanes(interactive_limit=3, background_limit=2, yield_ms=200).snapshot()
        assert snap["interactive"] == {"active": 0, "waiting": 0, "limit": 3}
        assert snap["background"] == {"active": 0, "waiting": 0, "limit": 2}

    def test_limits_come_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_MAX_CONCURRENT_INTERACTIVE", "4")
        monkeypatch.setenv("ROBOTHOR_MAX_CONCURRENT_BACKGROUND", "1")
        snap = lanes.get_lanes().snapshot()
        assert snap["interactive"]["limit"] == 4
        assert snap["background"]["limit"] == 1

    def test_limits_come_from_config_yaml(self, monkeypatch, tmp_path):
        """The three lane settings are declared settings, so config.yaml sets them."""
        for name in (
            "ROBOTHOR_MAX_CONCURRENT_INTERACTIVE",
            "ROBOTHOR_MAX_CONCURRENT_BACKGROUND",
            "ROBOTHOR_LANE_BACKGROUND_YIELD_MS",
        ):
            monkeypatch.delenv(name, raising=False)
        (tmp_path / ".robothor").mkdir()
        (tmp_path / ".robothor" / "config.yaml").write_text(
            "settings:\n"
            "  engine:\n"
            "    max_concurrent_interactive: 5\n"
            "    max_concurrent_background: 3\n"
            "    lane_background_yield_ms: 0\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("ROBOTHOR_WORKSPACE", str(tmp_path))
        pool = lanes.get_lanes()
        snap = pool.snapshot()
        assert snap["interactive"]["limit"] == 5
        assert snap["background"]["limit"] == 3
        assert pool._yield_s == 0

    def test_an_invalid_value_falls_back_to_the_defaults(self, monkeypatch):
        """A bad value must not stop every run from taking a slot."""
        monkeypatch.setenv("ROBOTHOR_MAX_CONCURRENT_BACKGROUND", "many")
        snap = lanes.get_lanes().snapshot()
        assert snap["background"]["limit"] == lanes.DEFAULT_BACKGROUND_LIMIT
        assert snap["interactive"]["limit"] == lanes.DEFAULT_INTERACTIVE_LIMIT

    def test_default_limits(self, monkeypatch):
        monkeypatch.delenv("ROBOTHOR_MAX_CONCURRENT_INTERACTIVE", raising=False)
        monkeypatch.delenv("ROBOTHOR_MAX_CONCURRENT_BACKGROUND", raising=False)
        snap = lanes.get_lanes().snapshot()
        # 0 = uncapped: interactive turns were never queued before, and a cap
        # would queue a person behind three open ask_user questions.
        assert snap["interactive"]["limit"] == 0
        assert snap["background"]["limit"] == 2

    async def test_prometheus_gauges_track_occupancy(self):
        from prometheus_client import REGISTRY

        pool = ExecutionLanes(interactive_limit=3, background_limit=2, yield_ms=200)
        async with pool.slot(Lane.BACKGROUND):
            assert REGISTRY.get_sample_value("robothor_lane_active", {"lane": "background"}) == 1
        assert REGISTRY.get_sample_value("robothor_lane_active", {"lane": "background"}) == 0
        assert REGISTRY.get_sample_value("robothor_lane_waiting", {"lane": "interactive"}) == 0

    def test_health_has_the_execution_lanes_block(self):
        from robothor.engine.tests.test_health_execution_mode import _health

        block = _health()["execution_lanes"]
        assert set(block) >= {"interactive", "background"}
        assert block["background"]["limit"] >= 1


class TestCancelledWaiters:
    async def test_a_cancelled_waiter_never_frees_a_slot_twice(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=2, yield_ms=0)
        await pool.acquire(Lane.BACKGROUND)
        await pool.acquire(Lane.BACKGROUND)
        waiter = asyncio.create_task(pool.acquire(Lane.BACKGROUND))
        await asyncio.sleep(0.01)
        waiter.cancel()
        pool.release(Lane.BACKGROUND)
        with pytest.raises(asyncio.CancelledError):
            await waiter
        # One run still holds its slot.
        assert pool.snapshot()["background"] == {"active": 1, "waiting": 0, "limit": 2}

    async def test_a_waiter_cancelled_after_the_handover_passes_the_slot_on(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=1, yield_ms=0)
        await pool.acquire(Lane.BACKGROUND)
        first = asyncio.create_task(pool.acquire(Lane.BACKGROUND))
        second = asyncio.create_task(pool.acquire(Lane.BACKGROUND))
        await asyncio.sleep(0.01)
        pool.release(Lane.BACKGROUND)  # handed to `first`, not yet resumed
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await asyncio.wait_for(second, timeout=1.0)
        assert pool.snapshot()["background"]["active"] == 1
        pool.release(Lane.BACKGROUND)
        assert pool.snapshot()["background"]["active"] == 0


class TestInteractiveIsUncappedByDefault:
    async def test_ten_concurrent_interactive_runs_all_start_at_once(self, monkeypatch):
        monkeypatch.delenv("ROBOTHOR_MAX_CONCURRENT_INTERACTIVE", raising=False)
        pool = lanes.get_lanes()
        release = asyncio.Event()
        started = [asyncio.Event() for _ in range(10)]
        holders = [
            asyncio.create_task(_hold(pool, Lane.INTERACTIVE, ev, release)) for ev in started
        ]
        t0 = time.perf_counter()
        await asyncio.wait_for(asyncio.gather(*(ev.wait() for ev in started)), timeout=1.0)
        assert time.perf_counter() - t0 < 0.1
        assert pool.snapshot()["interactive"] == {"active": 10, "waiting": 0, "limit": 0}
        release.set()
        await asyncio.gather(*holders)

    async def test_an_explicit_interactive_cap_still_bounds(self):
        pool = ExecutionLanes(interactive_limit=1, background_limit=1, yield_ms=0)
        release = asyncio.Event()
        first = asyncio.Event()
        holder = asyncio.create_task(_hold(pool, Lane.INTERACTIVE, first, release))
        await first.wait()
        second = asyncio.Event()
        waiter = asyncio.create_task(_hold(pool, Lane.INTERACTIVE, second, release))
        await asyncio.sleep(0.05)
        assert not second.is_set()
        release.set()
        await asyncio.gather(holder, waiter)


class TestWorkThatOutlivesItsRun:
    """A task created inside a run must not ride on the run's slot after it ends."""

    async def test_a_run_started_after_the_parent_released_takes_its_own_slot(self, monkeypatch):
        pool = ExecutionLanes(interactive_limit=0, background_limit=2, yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        parent_done = asyncio.Event()
        seen: dict[str, object] = {}
        forks: list[asyncio.Task[object]] = []

        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                if agent_id == "parent":
                    forks.append(asyncio.create_task(fork(self)))
                else:
                    seen["background_active"] = pool.snapshot()["background"]["active"]
                    seen["lane"] = lanes.current_lane()
                return agent_id

        async def fork(runner):
            await parent_done.wait()
            return await runner.execute("review", "r", trigger_type=TriggerType.SUB_AGENT)

        await FakeRunner().execute("parent", "hi", trigger_type=TriggerType.WEBCHAT)
        parent_done.set()
        await asyncio.wait_for(forks[0], timeout=1.0)
        assert seen == {"background_active": 1, "lane": Lane.BACKGROUND}

    async def test_work_left_running_after_an_interactive_run_is_background(self):
        """Its thread calls and local inference must not count as a person's turn."""
        pool = ExecutionLanes(interactive_limit=0, background_limit=2, yield_ms=0)
        parent_done = asyncio.Event()
        seen: list[object] = []

        async def leftover():
            await parent_done.wait()
            seen.append(lanes.current_lane())
            seen.append(lanes.is_interactive())

        tasks = []

        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                tasks.append(asyncio.create_task(leftover()))
                return agent_id

        import robothor.engine.lanes as mod

        mod._LANES = pool
        await FakeRunner().execute("parent", "hi", trigger_type=TriggerType.TELEGRAM)
        parent_done.set()
        await tasks[0]
        assert seen == [Lane.BACKGROUND, False]

    async def test_the_background_review_fork_is_detached_from_the_turn(self, monkeypatch):
        from robothor.engine import background_review

        seen: list[object] = []

        async def fake_review(session, **kwargs):
            seen.append(lanes.current_lane())
            seen.append(lanes._HOLDING.get())
            return

        monkeypatch.setattr(background_review, "spawn_background_review", fake_review)
        with lanes.in_lane(Lane.INTERACTIVE):
            token = lanes._HOLDING.set(lanes._Holder(Lane.INTERACTIVE))
            try:
                task = background_review.fire_and_forget(SimpleNamespace(run_id="r1"))
            finally:
                lanes._HOLDING.reset(token)
        await task
        assert seen == [Lane.BACKGROUND, None]


class TestLendingASlot:
    """A run waiting on another run gives its slot back (``lend_slot``)."""

    @staticmethod
    def _active(pool: ExecutionLanes) -> int:
        return int(pool.snapshot()["background"]["active"])

    @pytest.mark.asyncio
    async def test_a_run_started_while_the_slot_is_lent_takes_a_slot_of_its_own(self, monkeypatch):
        pool = ExecutionLanes(background_limit=2)
        monkeypatch.setattr(lanes, "_LANES", pool)
        async with lanes.run_slot(Lane.BACKGROUND):
            async with lanes.lend_slot():
                assert self._active(pool) == 0
                # A sibling branch of the same run starts an agent run meanwhile.
                async with lanes.run_slot(Lane.BACKGROUND):
                    assert self._active(pool) == 1
            assert self._active(pool) == 1
        assert self._active(pool) == 0

    @pytest.mark.asyncio
    async def test_the_slot_is_taken_back_only_when_the_last_waiting_branch_is_done(
        self, monkeypatch
    ):
        pool = ExecutionLanes(background_limit=1)
        monkeypatch.setattr(lanes, "_LANES", pool)
        first_done, second_done = asyncio.Event(), asyncio.Event()

        async def wait_in_branch(done: asyncio.Event) -> None:
            async with lanes.lend_slot():
                await done.wait()

        async with lanes.run_slot(Lane.BACKGROUND):
            first = asyncio.ensure_future(wait_in_branch(first_done))
            second = asyncio.ensure_future(wait_in_branch(second_done))
            await asyncio.sleep(0)
            assert self._active(pool) == 0
            first_done.set()
            await first
            # The second branch still waits: the run must not hold the slot.
            assert self._active(pool) == 0
            second_done.set()
            await second
            assert self._active(pool) == 1
        assert self._active(pool) == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("second_gives_up", [False, True])
    async def test_a_branch_lending_while_another_takes_the_slot_back_leaks_nothing(
        self, monkeypatch, second_gives_up
    ):
        pool = ExecutionLanes(background_limit=1)
        monkeypatch.setattr(lanes, "_LANES", pool)
        hog_started, hog_done = asyncio.Event(), asyncio.Event()
        first_done, second_entered, second_done = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def first_branch() -> None:
            async with lanes.lend_slot():
                await first_done.wait()
            # Back from the re-acquire, suspended while another run held the lane.

        async def second_branch() -> None:
            async with lanes.lend_slot():
                second_entered.set()
                await second_done.wait()
                if second_gives_up:
                    raise RuntimeError("gave up")

        async with lanes.run_slot(Lane.BACKGROUND):
            first = asyncio.ensure_future(first_branch())
            await asyncio.sleep(0)
            hog = asyncio.ensure_future(_hold(pool, Lane.BACKGROUND, hog_started, hog_done))
            await asyncio.wait_for(hog_started.wait(), timeout=2)
            first_done.set()
            await asyncio.sleep(0.01)  # the first branch now queues for the slot again
            second = asyncio.ensure_future(second_branch())
            await asyncio.wait_for(second_entered.wait(), timeout=2)
            hog_done.set()
            await hog
            await asyncio.wait_for(first, timeout=2)
            assert self._active(pool) == 0  # the second branch still waits
            second_done.set()
            await asyncio.wait_for(asyncio.gather(second, return_exceptions=True), timeout=2)
        assert self._active(pool) == 0

    @pytest.mark.asyncio
    async def test_a_branch_done_while_another_takes_the_slot_back_takes_no_second(
        self, monkeypatch
    ):
        pool = ExecutionLanes(background_limit=1)
        monkeypatch.setattr(lanes, "_LANES", pool)
        hog_started, hog_done = asyncio.Event(), asyncio.Event()
        first_done = asyncio.Event()

        async def first_branch() -> None:
            async with lanes.lend_slot():
                await first_done.wait()

        async def second_branch() -> None:
            async with lanes.lend_slot():
                await asyncio.sleep(0)

        async with lanes.run_slot(Lane.BACKGROUND):
            first = asyncio.ensure_future(first_branch())
            await asyncio.sleep(0)
            hog = asyncio.ensure_future(_hold(pool, Lane.BACKGROUND, hog_started, hog_done))
            await asyncio.wait_for(hog_started.wait(), timeout=2)
            first_done.set()
            await asyncio.sleep(0.01)  # the first branch queues for the slot again
            # The second branch lends and is done while the first is still queued:
            # it leaves the taking back to the first, and does not queue too.
            await asyncio.wait_for(second_branch(), timeout=1)
            hog_done.set()
            await hog
            await asyncio.wait_for(first, timeout=2)
            assert self._active(pool) == 1
        assert self._active(pool) == 0


class TestASubAgentWhoseParentLentItsSlot:
    """It is waited on exactly when its parent is, so it runs in its parent's lane.

    With the slot lent, or lost to a wait that gave up, the sub-agent takes a
    slot of its own. Its trigger alone would put that one in the background
    lane, queuing a person's turn behind scheduled work.
    """

    @staticmethod
    def _runner(pool: ExecutionLanes, seen: list[tuple[object, dict[str, int]]]):
        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                active = {name: state["active"] for name, state in pool.snapshot().items()}
                seen.append((lanes.current_lane(), {k: v for k, v in active.items() if v}))

        return FakeRunner()

    @staticmethod
    async def _give_up() -> None:
        with contextlib.suppress(TimeoutError):
            async with lanes.lend_slot():
                raise TimeoutError

    @pytest.mark.parametrize("lane", list(Lane))
    async def test_after_a_wait_that_gave_up(self, monkeypatch, lane):
        pool = ExecutionLanes(yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: list[tuple[object, dict[str, int]]] = []
        async with lanes.run_slot(lane):
            await self._give_up()
            await self._runner(pool, seen).execute("sub", "x", trigger_type=TriggerType.SUB_AGENT)
        assert seen == [(lane, {lane.value: 1})]
        assert not any(state["active"] for state in pool.snapshot().values())

    async def test_a_persons_sub_agent_does_not_queue_behind_background_runs(self, monkeypatch):
        pool = ExecutionLanes(background_limit=1, yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: list[tuple[object, dict[str, int]]] = []
        await pool.acquire(Lane.BACKGROUND)  # a scheduled run has the only slot
        async with lanes.run_slot(Lane.INTERACTIVE):
            await self._give_up()
            await asyncio.wait_for(
                self._runner(pool, seen).execute("sub", "x", trigger_type=TriggerType.SUB_AGENT),
                timeout=1.0,
            )
        assert [lane for lane, _ in seen] == [Lane.INTERACTIVE]

    async def test_while_the_wait_is_still_open(self, monkeypatch):
        """A parallel branch, with the interactive lane capped at one slot."""
        pool = ExecutionLanes(interactive_limit=1, yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: list[tuple[object, dict[str, int]]] = []
        lent, answered = asyncio.Event(), asyncio.Event()

        async def wait_on_a_peer() -> None:
            async with lanes.lend_slot():
                lent.set()
                await answered.wait()

        async def parent() -> None:
            async with lanes.run_slot(Lane.INTERACTIVE):
                waiting = asyncio.create_task(wait_on_a_peer())
                await lent.wait()
                await self._runner(pool, seen).execute(
                    "sub", "x", trigger_type=TriggerType.SUB_AGENT
                )
                answered.set()
                await waiting
                assert pool.snapshot()["interactive"]["active"] == 1  # taken back

        await asyncio.wait_for(parent(), timeout=1.0)
        assert seen == [(Lane.INTERACTIVE, {"interactive": 1})]
        assert pool.snapshot()["interactive"]["active"] == 0

    async def test_a_scheduled_run_keeps_the_lane_of_its_own_trigger(self, monkeypatch):
        pool = ExecutionLanes(yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: list[tuple[object, dict[str, int]]] = []
        async with lanes.run_slot(Lane.INTERACTIVE):
            await self._give_up()
            await self._runner(pool, seen).execute("job", "x", trigger_type=TriggerType.CRON)
        assert seen == [(Lane.BACKGROUND, {"background": 1})]


# Each test gives a fresh interpreter up to 120 s to import the engine; pytest
# must allow at least that, or a busy machine fails the test (test_suite_hygiene).
@pytest.mark.timeout(150)
class TestImportsStayLight:
    def test_lanes_and_workflow_import_without_a_database_driver(self):
        """The CI manifest validator imports the workflow engine with no psycopg2;
        lanes (imported by workflow.py) must not pull the database in."""
        import subprocess
        import sys

        code = (
            "import sys; sys.modules['psycopg2'] = None; "
            "import robothor.engine.lanes, robothor.engine.workflow"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
        )
        assert result.returncode == 0, result.stderr[-2000:]

    def test_workflow_imports_with_only_the_validators_dependencies(self):
        """CI's validate-agents job installs PyYAML and nothing else, then imports
        the workflow engine to check budgets; a failed import fails the job."""
        import subprocess
        import sys

        code = "\n".join(
            [
                "import sys",
                "class OnlyYaml:",
                "    def find_spec(self, name, path=None, target=None):",
                "        top = name.split('.')[0]",
                "        if top in sys.stdlib_module_names or top in ('yaml', '_yaml', 'robothor'):",
                "            return None",
                "        raise ModuleNotFoundError(f'No module named {top!r}')",
                "sys.meta_path.insert(0, OnlyYaml())",
                "import robothor.engine.workflow",
                "from robothor.engine.llm_budgets import REFERENCE_CHAIN",
                "from robothor.engine.workflow_budget import report_step_budgets",
            ]
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
        )
        assert result.returncode == 0, result.stderr[-2000:]


class TestLanesAreTheOnlyScheduler:
    """There is no switch: separate lanes are the one code path."""

    def test_feature_flags_has_no_lanes_reader(self):
        import inspect

        from robothor.engine import feature_flags

        assert not hasattr(feature_flags, "execution_lanes_enabled")
        assert "ROBOTHOR_EXECUTION_LANES" not in inspect.getsource(feature_flags)

    def test_the_lanes_module_has_no_switch(self):
        assert not hasattr(lanes, "lanes_enabled")

    def test_settings_declare_no_lanes_switch(self):
        from robothor.settings.registry import field_index

        assert "ROBOTHOR_EXECUTION_LANES" not in field_index()

    async def test_a_zero_in_the_environment_still_runs_each_run_in_its_lane(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EXECUTION_LANES", "0")
        pool = ExecutionLanes(interactive_limit=0, background_limit=2, yield_ms=0)
        monkeypatch.setattr(lanes, "_LANES", pool)
        seen: dict[str, tuple[Lane | None, int, int]] = {}

        class FakeRunner:
            @lanes.lane_gated
            async def execute(self, agent_id, message, trigger_type=TriggerType.MANUAL):
                snap = pool.snapshot()
                seen[agent_id] = (
                    lanes.current_lane(),
                    snap["interactive"]["active"],
                    snap["background"]["active"],
                )
                return agent_id

        runner = FakeRunner()
        await runner.execute("bg", "sweep", trigger_type=TriggerType.CRON)
        await runner.execute("fg", "hello", trigger_type=TriggerType.WEBCHAT)
        assert seen["bg"] == (Lane.BACKGROUND, 0, 1)
        assert seen["fg"] == (Lane.INTERACTIVE, 1, 0)

    def test_install_always_sets_the_lane_executor(self, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_EXECUTION_LANES", "0")
        loop = asyncio.new_event_loop()
        try:
            lanes.install_lane_executor(loop)
            assert isinstance(loop._default_executor, lanes.LaneExecutor)
        finally:
            loop.close()
