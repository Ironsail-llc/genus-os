"""A paused workflow: nothing starts it, and every event that arrives meanwhile runs later, once.

The events go through the real hook consumer, backlog and workflow engine over a
fake Redis, in the virtual time of ``test_workflow_burst_drain``. The table that
holds a paused workflow's events is a list here (``Kept``); its SQL runs in
``robothor/tests/test_migration_200_workflow_pause.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import logging
import math
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from robothor.engine import workflow_backlog, workflow_waiting
from robothor.engine.fleet_breakers import get_fleet_breakers
from robothor.engine.guardrails import DEFAULT_RATE_LIMIT
from robothor.engine.hooks import REPLAY_MAX_AGE_SECONDS
from robothor.engine.models import RunStatus, WorkflowRun, WorkflowStepStatus
from robothor.engine.tests.test_workflow_burst_drain import (
    EVENT,
    GROUP,
    START,
    STREAM,
    Burst,
    _definition,
    _expected,
    _real_sleep,
    _slow_second_step,
    _two_steps,
    virtual_time,
)
from robothor.engine.workflow import parse_workflow

pytestmark = pytest.mark.asyncio

WF = "order-flow"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
DAY = 24 * 3600


class Kept:
    """``workflow_waiting`` over a list: one row per workflow and source event."""

    def __init__(self) -> None:
        self.rows: list[workflow_waiting.Waiting] = []
        self._ids = itertools.count(1)
        self.fail = 0  # how many of the next calls the database refuses

    def _answer(self) -> None:
        if self.fail:
            self.fail -= 1
            raise ConnectionError("the database is unreachable")

    def keep(self, tenant_id: str, events: list[workflow_waiting.Waiting]) -> None:
        self._answer()
        for event in events:
            held = {(r.workflow_id, r.source) for r in self.rows}
            if (event.workflow_id, event.source) not in held:
                self.rows.append(dataclasses.replace(event, id=next(self._ids)))

    def oldest(
        self, tenant_id: str, workflow_id: str, limit: int
    ) -> list[workflow_waiting.Waiting]:
        self._answer()
        return [r for r in self.rows if r.workflow_id == workflow_id][:limit]

    def remove(self, tenant_id: str, ids: list[int]) -> None:
        self._answer()
        self.rows = [r for r in self.rows if r.id not in ids]

    def counts(self, tenant_id: str) -> dict[str, tuple[int, float]]:
        self._answer()
        out: dict[str, tuple[int, float]] = {}
        for row in self.rows:
            n, since = out.get(row.workflow_id, (0, row.at))
            out[row.workflow_id] = (n + 1, min(since, row.at))
        return out


class SyncRedis:
    """The fake Redis as a synchronous client sees it (its coroutines never wait)."""

    def __init__(self, fake: Any) -> None:
        self._fake = fake

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                getattr(self._fake, name)(*args, **kwargs).send(None)
            except StopIteration as done:
                return done.value
            raise AssertionError(f"{name} waited")

        return call


class Killed(BaseException):
    """The process dies here: nothing after this line runs."""


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> Kept:
    store = Kept()
    for name in ("keep", "oldest", "remove", "counts"):
        monkeypatch.setattr(workflow_waiting, name, getattr(store, name))
    return store


@pytest.fixture
def vt(kept: Kept) -> Any:
    with virtual_time() as clock:
        yield clock


class Instance(Burst):
    """One engine over an instance's files; ``restart`` loads them into a new engine.

    ``data`` is the shipped workflow, or its file's text.
    """

    def __init__(self, engine_config: Any, vt: Any, data: dict[str, Any] | str) -> None:
        text = data if isinstance(data, str) else yaml.safe_dump(data)
        self.shipped = engine_config.workspace / "docs" / "workflows" / f"{WF}.yaml"
        self.shipped.parent.mkdir(parents=True, exist_ok=True)
        self.shipped.write_text(text)
        self.data = data
        super().__init__(engine_config, vt, yaml.safe_load(text))
        self.engine.load_workflows(self.shipped.parent)

    def new_hooks(self) -> Any:
        self.engine.texts.streams = frozenset({"platform"})
        return super().new_hooks()

    async def pause(self, by: str = ALICE) -> None:
        await self.engine.edits.pause(WF, by)

    async def resume(self, by: str = ALICE) -> None:
        await self.engine.edits.resume(WF, by)

    async def restart(self) -> None:
        """The process ends; a new one reads the files, the table and Redis as it left them."""
        with contextlib.suppress(Killed):
            await self.hooks.backlog.stop(timeout=0)
        await self.vt.settle()
        redis, calls = self.redis, self.calls
        Instance.__init__(self, self.config, self.vt, self.data)
        self.redis, self.calls = redis, calls
        redis.on_retry = self._consume_retry
        self.hooks = self.new_hooks()
        await self.hooks.resume_workflow_backlog(redis)

    async def deliver(self, n: int, entry: str) -> None:
        """Event ``n``, read off the stream as ``entry``; a replay reads the same entry."""
        data = {b"type": EVENT.encode(), b"id": f"evt-{n}".encode(), b"payload": b"{}"}
        await self.hooks._handle_event(STREAM, entry.encode(), data, self.redis, GROUP)

    def waiting(self) -> tuple[int, float | None]:
        """How many events have not started, and when the oldest of them arrived."""
        tenant = self.config.tenant_id
        found = workflow_backlog.waiting_events(SyncRedis(self.redis), tenant, [WF])
        return found.get(WF, (0, None))


@pytest.fixture
def instance(engine_config: Any, vt: Any) -> Any:
    def build(data: dict[str, Any] | None = None) -> Instance:
        return Instance(engine_config, vt, data or _definition())

    return build


# ─── Paused: nothing runs, nothing is lost ───────────────────────────


async def test_events_that_arrive_while_paused_wait_and_none_runs(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.run_until()

    assert b.handled() == []
    assert b.waiting() == (3, START)
    assert len(b.redis.acked) == 3
    assert b.redis.dlq() == 0


async def test_resumed_each_of_fifty_events_runs_once_in_arrival_order(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(50)
    await vt.run_until()
    vt.now += 3 * DAY  # a long weekend
    await b.resume()
    await vt.run_until(limit=4 * DAY)

    assert b.handled() == _expected(50)
    assert b.waiting() == (0, None)
    assert b.redis.dlq() == 0


async def test_an_event_that_waited_is_known_by_where_it_was_first_read(instance, vt, monkeypatch):
    b = instance()
    known, execute = [], b.engine.execute

    async def watched(**kwargs):
        known.append(kwargs["initial_context"]["_event_entry"])
        return await execute(**kwargs)

    monkeypatch.setattr(b.engine, "execute", watched)
    await b.pause()
    await b.deliver(1, "7-0")
    await vt.run_until()
    await b.resume()
    await vt.run_until()
    await b.deliver(2, "8-0")
    await vt.run_until()
    assert known == [f"{STREAM}:7-0", f"{STREAM}:8-0"]


async def test_resumed_events_run_at_the_usual_rate(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(DEFAULT_RATE_LIMIT * 2)
    await vt.run_until()
    await b.resume()
    await vt.run_until()

    first_minute = [ref for ref, at in b.calls if at < START + 60]
    assert first_minute == _expected(DEFAULT_RATE_LIMIT)
    assert b.handled() == _expected(DEFAULT_RATE_LIMIT * 2)


async def test_a_run_in_progress_finishes_and_the_next_event_waits(instance, vt):
    b = instance(_two_steps())
    gate = _slow_second_step(b)
    await b.publish(2)
    await vt.run_until(lambda: "evt-0:s2" in b.handled())
    await b.pause()
    await b.publish(1, start=2)
    gate.set()
    await vt.run_until()

    assert b.handled() == ["evt-0:s1", "evt-0:s2"]
    assert b.waiting()[0] == 2

    await b.resume()
    await vt.run_until()
    assert b.handled() == [f"evt-{n}:{s}" for n in range(3) for s in ("s1", "s2")]


async def test_a_run_waiting_for_its_agent_does_its_later_steps_while_paused(instance, vt):
    ask = {"id": "ask", "type": "agent", "agent_id": "example-agent", "message": "go"}
    b = instance({**_definition(), "steps": [ask, *_definition()["steps"]]})
    asked, answered = asyncio.Event(), asyncio.Event()

    async def agent(step: Any, run: Any, result: Any) -> None:
        asked.set()
        await answered.wait()
        result.status = WorkflowStepStatus.COMPLETED

    with patch.object(b.engine, "_run_agent_step", side_effect=agent):
        await b.publish(1)
        await vt.run_until(asked.is_set)
        await b.pause()
        answered.set()
        await vt.run_until()
    assert b.handled() == _expected(1)


async def test_events_queued_before_the_pause_wait_too(instance, vt):
    b = instance()
    await b.publish(300)
    await vt.run_until(lambda: len(b.calls) >= 100)
    await b.pause()
    ran = len(b.calls)
    await b.publish(5, start=300)
    await vt.run_until()
    assert len(b.calls) == ran
    assert b.waiting() == (305 - ran, START)

    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(305)


async def test_paused_again_before_the_waiting_events_are_done(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(200)
    await vt.settle()
    await b.resume()
    await vt.run_until(lambda: len(b.calls) >= 30)
    await b.pause()
    ran = len(b.calls)
    await b.publish(5, start=200)
    await vt.run_until()
    assert len(b.calls) == ran
    assert b.waiting()[0] == 205 - ran

    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(205)


async def test_what_still_waits_after_the_resume_shows_when_it_arrived(instance, vt):
    b = instance(_definition(rate_limit_per_minute=10))
    await b.pause()
    await b.publish(60)
    await vt.run_until()
    vt.now += 3 * DAY
    await b.resume()
    await vt.run_until(lambda: len(b.calls) >= 10, limit=4 * DAY)
    assert b.waiting() == (50, START)
    await b.pause()
    await vt.settle()
    assert b.waiting() == (50, START)


async def test_an_event_that_arrives_after_the_resume_runs_after_those_waiting(instance, vt):
    b = instance(_definition(rate_limit_per_minute=10))
    await b.pause()
    await b.publish(150)
    await vt.settle()
    await b.resume()
    await vt.run_until(lambda: len(b.calls) >= 5)
    await b.publish(5, start=150)
    await vt.run_until()
    assert b.handled() == _expected(155)


async def test_a_workflow_that_drops_events_when_busy_keeps_them_while_paused(instance, vt):
    b = instance({**_two_steps(), "triggers": _definition(trigger={})["triggers"]})
    gate = _slow_second_step(b)
    await b.publish(1)
    await vt.run_until(lambda: "evt-0:s2" in b.handled())
    await b.publish(1, start=1)  # busy and not paused: dropped, as its trigger says
    await vt.settle()
    await b.pause()
    await b.publish(2, start=2)
    gate.set()
    await vt.run_until()
    assert b.waiting()[0] == 2

    await b.resume()
    await vt.run_until()
    started = [ref for ref in b.handled() if ref.endswith("s1")]
    assert started == ["evt-0:s1", "evt-2:s1", "evt-3:s1"]


async def test_there_is_no_limit_on_how_many_events_wait(instance, vt, monkeypatch):
    monkeypatch.setattr(workflow_backlog, "MAX_BACKLOG", 2)
    b = instance()
    await b.pause()
    await b.publish(250)
    await vt.run_until()
    assert b.waiting()[0] == 250
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(250)
    assert b.redis.dlq() == 0


async def test_an_open_breaker_loses_no_event_of_a_paused_workflow(instance, vt):
    b = instance()
    breaker = get_fleet_breakers().agent_breaker
    breaker.manual_trip(f"workflow:{WF}", reason="kept failing")
    await b.pause()
    await b.publish(3)
    await vt.run_until()
    assert b.redis.dlq() == 0
    breaker.reset(f"workflow:{WF}")
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(3)


@pytest.mark.parametrize(
    "extra",
    [
        {"trigger": {"concurrent": True}},
        {"concurrency_key": "{{ event.id }}"},
        {"concurrency_key": "{{ event.type }}"},
    ],
    ids=["concurrent", "a key per event", "one key"],
)
async def test_a_workflow_whose_runs_overlap_waits_and_runs_each_event_once(instance, vt, extra):
    b = instance(_definition(rate_limit_per_minute=60, **extra))
    await b.publish(100)
    await vt.run_until(lambda: len(b.calls) >= 60)
    await b.pause()
    await b.publish(150, start=100)
    await vt.run_until()
    assert b.waiting()[0] == 250 - len(b.calls)
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(250)


async def test_a_run_still_waiting_for_a_free_slot_does_not_start(instance, vt):
    """The engine is at its limit of runs when the event's turn comes; then the pause."""
    slot = asyncio.Event()

    @contextlib.asynccontextmanager
    async def full(lane: Any) -> Any:
        await slot.wait()
        yield

    b = instance()
    with patch("robothor.engine.workflow.run_slot", full):
        await b.publish(1)
        await vt.settle()
        await b.pause()
        slot.set()
        await vt.run_until()
        assert b.handled() == []
        assert b.waiting()[0] == 1
        await b.resume()
        await vt.run_until()
    assert b.handled() == _expected(1)


# ─── A restart ───────────────────────────────────────────────────────


async def test_a_restart_keeps_the_pause_and_the_events(instance, vt):
    b = instance()
    await b.pause(BOB)
    await b.publish(3)
    await vt.settle()
    await b.restart()
    await b.publish(2, start=3)
    await vt.run_until()
    assert b.engine.edits.paused(WF).by == BOB
    assert b.handled() == []
    assert b.waiting() == (5, START)

    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(5)


@pytest.mark.parametrize(
    "extra", [{}, {"concurrency_key": "{{ event.type }}"}], ids=["one at a time", "keyed"]
)
async def test_a_restart_while_paused_keeps_what_was_queued_before_the_pause(instance, vt, extra):
    b = instance(_definition(**extra))
    await b.publish(150)
    await vt.run_until(lambda: len(b.calls) >= 100)
    await b.pause()
    ran = len(b.calls)
    await vt.settle()
    await b.restart()
    await b.publish(5, start=150)
    await vt.run_until()
    assert len(b.calls) == ran
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(155)


async def test_a_restart_while_the_waiting_events_run_loses_and_repeats_none(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(400)
    await vt.settle()
    await b.resume()
    await vt.run_until(lambda: len(b.calls) >= 150)
    await b.restart()
    await b.publish(10, start=400)
    await vt.run_until()
    assert b.handled() == _expected(410)


async def test_what_waited_runs_although_an_update_took_the_trigger_away(instance, vt):
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.settle()
    b.data = {**_definition(), "triggers": [{"type": "cron", "cron": "0 6 * * *"}]}
    await b.restart()
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(3)
    assert b.waiting() == (0, None)


async def test_a_start_names_a_workflow_that_is_gone_while_its_events_wait(instance, vt, caplog):
    b = instance()
    await b.publish(DEFAULT_RATE_LIMIT + 2)
    await vt.settle()
    await b.pause()
    await b.publish(3, start=DEFAULT_RATE_LIMIT + 2)
    await vt.settle()
    (b.config.workspace / "docs" / "workflows" / f"{WF}.yaml").unlink()
    b.data = {**_definition(), "id": "another-flow"}
    with caplog.at_level(logging.WARNING, "robothor.engine.workflow_backlog"):
        await b.restart()
    [said] = [r.getMessage() for r in caplog.records if WF in r.getMessage()]
    assert "5 events" in said
    assert "another-flow" not in said


async def test_an_event_replayed_after_a_restart_waits_once(instance, vt):
    """Kept, and not acknowledged yet (its agents still ran) when the engine stopped."""
    b = instance()
    await b.pause()
    await b.deliver(0, "7-0")
    await b.restart()
    await b.deliver(0, "7-0")
    assert b.waiting()[0] == 1
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(1)


async def test_an_event_replayed_after_the_resume_runs_once(instance, vt):
    b = instance()
    await b.pause()
    await b.deliver(0, "7-0")
    await b.deliver(1, "8-0")
    await b.resume()
    await vt.run_until()
    await b.restart()
    await b.deliver(0, "7-0")
    await vt.run_until()
    assert b.handled() == _expected(2)


async def test_an_event_replayed_after_a_restart_runs_once_without_a_pause(instance, vt):
    b = instance()
    await b.deliver(0, "7-0")
    await vt.run_until()
    await b.restart()
    await b.deliver(0, "7-0")
    await vt.run_until()
    assert b.handled() == _expected(1)


async def test_an_event_is_remembered_for_longer_than_a_restart_replays_it() -> None:
    assert workflow_backlog.TAKEN_SECONDS > REPLAY_MAX_AGE_SECONDS


async def test_a_stop_halfway_through_putting_events_back_runs_each_once(
    instance, vt, kept, monkeypatch
):
    """Back in the backlog and still in the table: the table's copy must not run too."""
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.settle()

    def killed(tenant_id: str, ids: list[int]) -> None:
        raise Killed

    monkeypatch.setattr(workflow_waiting, "remove", killed)
    await b.resume()
    await vt.settle()
    assert b.handled() == []
    monkeypatch.setattr(workflow_waiting, "remove", kept.remove)
    vt.now += 30 * DAY  # and the engine stays down for a month
    await b.restart()
    await vt.run_until(limit=31 * DAY)
    assert b.handled() == _expected(3)
    assert kept.rows == []


# ─── Trouble ─────────────────────────────────────────────────────────


async def test_an_event_is_acknowledged_only_once_it_is_safe(instance, vt, kept):
    """Neither the database nor Redis takes it at first."""
    b = instance()
    await b.pause()
    kept.fail = 3
    with patch.object(b.redis, "xadd", side_effect=ConnectionError("out of memory")):
        await b.publish(2)
        await vt.settle()
        assert b.redis.acked == []
        await vt.run_until()
    assert len(b.redis.acked) == 2
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(2)


async def test_events_wait_in_redis_while_the_database_is_away(instance, vt, kept):
    b = instance()
    await b.pause()
    await b.publish(2)
    await vt.settle()
    kept.fail = math.inf
    await b.publish(250, start=2)
    await vt.settle()
    assert len(b.redis.acked) == 252, "safe, although the database takes nothing"
    kept.fail = 0
    assert b.waiting() == (252, START)
    vt.now += 60
    await b.publish(2, start=252)
    await vt.run_until()
    assert b.waiting() == (254, START)
    assert len(kept.rows) == 254, "where a pause has no limit"
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(254)
    assert b.waiting() == (0, None)


async def test_what_waits_is_counted_while_none_of_it_is_in_the_database(instance, vt, kept):
    """Some were queued before the pause, the rest was put aside in Redis since."""
    b = instance()
    await b.publish(DEFAULT_RATE_LIMIT + 5)
    await vt.run_until(lambda: len(b.calls) >= DEFAULT_RATE_LIMIT)
    await b.pause()
    ran = len(b.calls)
    kept.fail = math.inf
    await b.publish(2, start=DEFAULT_RATE_LIMIT + 5)
    await vt.settle()
    kept.fail = 0
    assert kept.rows == []
    assert b.waiting() == (DEFAULT_RATE_LIMIT + 7 - ran, START)


async def test_a_pause_and_a_database_that_is_away_hold_nobody_else_up(instance, vt, kept):
    b = instance()
    b.engine._workflows["other-flow"] = parse_workflow({**_definition(), "id": "other-flow"})
    b.hooks._event_triggers = {"platform": [{"agent_id": "example-agent", "event_type": EVENT}]}
    told: list[str] = []

    async def agent(trigger: Any, stream: str, event: str, envelope: Any, *failed: Any) -> None:
        told.append(envelope["id"])

    await b.pause()
    kept.fail = math.inf
    with patch.object(b.hooks, "_run_agent_trigger", side_effect=agent):
        await b.publish(3)
        await vt.settle()
    assert told == _expected(3)
    assert b.handled() == _expected(3), "the other workflow's runs"
    assert len(b.redis.acked) == 3


async def test_restarts_while_the_database_is_away_lose_and_repeat_nothing(instance, vt, kept):
    """It was paused once, long ago; whether something is left of that is not known."""
    b = instance()
    await b.pause()
    await b.resume()
    await vt.run_until()
    kept.fail = math.inf
    for n in range(3):
        await b.publish(1, start=n)
        await vt.settle()
        assert len(b.redis.acked) == n + 1
        await b.restart()
    kept.fail = 0
    await vt.run_until()
    assert b.handled() == _expected(3)


async def test_once_nothing_is_left_of_a_pause_it_runs_without_the_database(instance, vt, kept):
    b = instance()
    await b.pause()
    await b.publish(1)
    await vt.settle()
    await b.resume()
    await vt.run_until()
    await b.publish(1, start=1)
    await vt.run_until()
    kept.fail = math.inf
    for n in (2, 3):
        await b.publish(1, start=n)
        await vt.settle()  # at once: the clock stands still
        assert b.handled() == _expected(n + 1)
    kept.fail = 0

    await b.pause()
    await b.publish(2, start=4)
    await b.resume()
    await b.publish(1, start=6)
    await vt.run_until()
    assert b.handled() == _expected(7), "and the next pause is noticed"


@contextlib.contextmanager
def _first_write_hangs(answered: asyncio.Event) -> Any:
    """The first write to the table gets through only once ``answered`` is set. As in
    a thread, giving it up does not stop it. Yields the writes that were asked for."""
    asked: list[Any] = []

    async def to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        first = fn is workflow_waiting.keep and not asked
        if fn is workflow_waiting.keep:
            asked.append(args)

        async def work() -> Any:
            if first:
                await answered.wait()
            return fn(*args, **kwargs)

        return await asyncio.shield(asyncio.ensure_future(work()))

    with (
        patch.object(workflow_backlog, "DATABASE_SECONDS", 0.01, create=True),
        patch("asyncio.to_thread", new=to_thread),
    ):
        yield asked


async def test_a_database_that_hangs_holds_events_up_once_and_not_each_of_them(instance, vt):
    b = instance()
    await b.pause()
    with _first_write_hangs(asyncio.Event()) as asked:
        await b.publish(20)
        await vt.settle()
        await _real_sleep(0.05)
        await vt.settle()
        assert len(b.redis.acked) == 20
        assert len(asked) == 1
        await b.resume()
        await vt.run_until()
    assert b.handled() == _expected(20)


async def test_a_write_that_gets_through_after_its_event_has_run_does_not_run_it_again(
    instance, vt
):
    b = instance()
    await b.pause()
    answered = asyncio.Event()
    with _first_write_hangs(answered):
        await b.publish(1)
        await vt.settle()
        await _real_sleep(0.05)
        await b.resume()
        for n in (1, 2):
            await b.publish(1, start=n)
            await vt.run_until()
        assert b.handled() == _expected(3)
        answered.set()
        await vt.settle()
    await b.publish(1, start=3)
    await vt.run_until()
    assert b.waiting() == (0, None)
    vt.now += DAY
    await b.pause()
    await b.resume()
    await vt.run_until(limit=2 * DAY)
    assert b.handled() == _expected(4)


async def test_an_event_the_database_took_without_saying_so_runs_once(
    instance, vt, kept, monkeypatch
):
    b = instance()
    await b.pause()

    def broken(tenant_id: str, events: list[workflow_waiting.Waiting]) -> None:
        kept.keep(tenant_id, events)
        raise ConnectionError("the connection broke before the answer")

    monkeypatch.setattr(workflow_waiting, "keep", broken)
    await b.publish(2)
    await vt.settle()
    monkeypatch.setattr(workflow_waiting, "keep", kept.keep)
    await vt.run_until()
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(2)
    assert kept.rows == []


@pytest.mark.parametrize("call", ["oldest", "remove"])
async def test_a_database_error_while_the_events_go_back_loses_and_repeats_none(
    instance, vt, kept, monkeypatch, call
):
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.settle()
    real, tries = getattr(kept, call), itertools.count()

    def flaky(*args: Any) -> Any:
        if next(tries) < 2:
            raise ConnectionError("the database is unreachable")
        return real(*args)

    monkeypatch.setattr(workflow_waiting, call, flaky)
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(3)
    assert kept.rows == []


async def test_redis_losing_its_last_second_loses_no_event_that_went_back(instance, vt):
    """Redis writes to its disk once a second; a crash takes back what came after."""
    b = instance()
    await b.pause()
    await b.publish(3)
    await vt.settle()
    await b.resume()
    await vt.settle()
    assert await b.redis.xlen(workflow_backlog.backlog_key(b.config.tenant_id, WF)) == 3
    b.redis.streams.clear()
    b.redis.scores.clear()
    await vt.run_until()
    assert b.handled() == _expected(3)


async def test_an_event_redis_refuses_waits_when_the_pause_comes_first(instance, vt):
    """Redis refused the write, so its run is started directly, and finds the workflow paused."""
    b = instance()
    direct = b.hooks.backlog.run_now

    async def paused_first(*args: Any, **kwargs: Any) -> None:
        await b.pause()
        await direct(*args, **kwargs)

    refused = ConnectionError("out of memory")
    with (
        patch.object(b.redis, "xadd", side_effect=refused),
        patch.object(b.hooks.backlog, "run_now", paused_first),
    ):
        await b.publish(1)
        await vt.run_until()
    assert b.handled() == []
    assert b.waiting()[0] == 1
    await b.resume()
    await vt.run_until()
    assert b.handled() == _expected(1)


# ─── Nothing else starts it ──────────────────────────────────────────


@pytest.mark.parametrize("trigger", ["cron", "manual", "agent"])
async def test_no_schedule_button_or_agent_starts_a_paused_workflow(instance, trigger):
    b = instance()
    asked = {"trigger_type": trigger, "user_id": ALICE, "user_role": "owner"}
    context = {"event": {"id": "evt-0"}}
    await b.pause()
    run = await b.engine.execute(WF, initial_context=context, **asked)
    assert run.status == RunStatus.SKIPPED
    assert run.paused is True
    assert "paused" in (run.error_message or "").lower()
    b.engine._persist_run_start.assert_not_called()
    assert b.handled() == []

    await b.resume()
    run = await b.engine.execute(WF, initial_context=context, **asked)
    assert run.status == RunStatus.COMPLETED


async def test_a_run_waiting_for_an_approval_goes_on_while_paused(instance):
    """It started before the pause; the answer lets it finish."""
    b = instance()
    await b.pause()
    suspended = WorkflowRun(
        workflow_id=WF,
        status=RunStatus.AWAITING_APPROVAL,
        context={"steps": {}, "event": {"id": "evt-0"}},
    )
    with (
        patch.object(b.engine, "_load_suspended_run", return_value=(suspended, "claim")),
        patch.object(b.engine, "_claim_decided_run", return_value="claimed") as claim,
        patch("robothor.engine.approvals.begin_continuation", return_value=True) as begin,
    ):
        run = await b.engine.resume_run(suspended.id)
    claim.assert_called_once_with(suspended, "claim")
    begin.assert_called_once_with(suspended, "claim")
    assert run is not None and run.status == RunStatus.COMPLETED
    assert b.handled() == ["evt-0"]


async def test_another_workflow_runs_as_before(instance, vt):
    b = instance()
    await b.engine.edits.pause("another-flow", ALICE)
    await b.publish(3)
    await vt.run_until()
    assert b.handled() == _expected(3)


# ─── More than one engine replica ────────────────────────────────────


@pytest.fixture
def replicas(instance, monkeypatch, request) -> Any:
    """``(leader, other)``: two engines over the same files, table and Redis."""
    monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
    data = _definition(**getattr(request, "param", {}))
    leader, other = instance(data), instance(data)
    other.redis, other.calls = leader.redis, leader.calls
    other.hooks = other.new_hooks()
    leader.hooks.backlog._leader = lambda: True
    other.hooks.backlog._leader = lambda: False
    return leader, other


async def test_a_pause_taken_on_another_replica_holds_on_the_leader(replicas, vt):
    leader, other = replicas
    await leader.hooks.resume_workflow_backlog(leader.redis)
    await other.pause()
    await leader.publish(2)
    await vt.settle()
    await other.publish(2, start=2)
    await vt.run_until(lambda: vt.now - START > 60)
    assert leader.handled() == []
    assert other.waiting()[0] == 4

    await other.resume()
    await vt.run_until(lambda: len(leader.calls) >= 4)
    await other.publish(1, start=4)
    await vt.settle()
    await leader.publish(1, start=5)
    await vt.run_until(lambda: len(leader.calls) >= 6)
    await vt.run_until(lambda: vt.now - START > 300)
    await leader.hooks.backlog.stop()
    await other.hooks.backlog.stop()
    assert leader.handled() == _expected(6)


@pytest.mark.parametrize(
    "replicas",
    [{}, {"concurrency_key": "{{ event.id }}"}],
    ids=["one at a time", "a key per event"],
    indirect=True,
)
async def test_each_event_runs_once_when_the_lead_moves_during_a_pause(replicas, vt):
    """Both have read the events that were queued before it, and wait with them."""
    first, second = replicas
    lead = [first]
    for replica in replicas:
        replica.hooks.backlog._leader = lambda me=replica: lead[0] is me
        await replica.hooks.resume_workflow_backlog(replica.redis)
    count = DEFAULT_RATE_LIMIT + 3
    await first.publish(count)
    await vt.run_until(lambda: len(first.calls) >= DEFAULT_RATE_LIMIT)
    await first.pause()
    await vt.run_until(lambda: vt.now - START > 120)
    lead[0] = second
    await vt.run_until(lambda: vt.now - START > 180)
    await second.resume()
    await vt.run_until(lambda: vt.now - START > 600)
    for replica in replicas:
        await replica.hooks.backlog.stop()
    assert first.handled() == _expected(count)


async def test_what_another_replica_put_aside_runs_in_order_on_the_leader(replicas, vt, kept):
    leader, other = replicas
    await leader.hooks.resume_workflow_backlog(leader.redis)
    await leader.pause()
    kept.fail = math.inf
    await other.publish(2)
    await vt.settle()
    kept.fail = 0
    await leader.publish(1, start=2)
    await vt.settle()
    await other.resume()
    await vt.run_until(lambda: vt.now - START > 120)
    await leader.hooks.backlog.stop()
    await other.hooks.backlog.stop()
    assert leader.handled() == _expected(3)


async def test_a_schedule_on_one_replica_honours_a_pause_taken_on_another(replicas):
    leader, other = replicas
    await other.pause()
    run = await leader.engine.execute(WF, trigger_type="cron")
    assert run.status == RunStatus.SKIPPED
