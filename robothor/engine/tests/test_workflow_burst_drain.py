"""A burst of hook events for one workflow drains in order, once each, with nothing lost.

A burst of several thousand distinct events for one workflow whose first step
is a rate-limited tool call. Every event must run exactly once, in arrival
order, at the limiter's rate, and a restart in the middle of the drain must
neither lose nor repeat an event.

The burst runs through the real hook consumer (``EventHooks._handle_event``),
the real workflow engine and the real guardrail limiter, over a fake Redis, in
virtual time: every ``asyncio.sleep`` waits on a virtual clock that jumps to the
next wake-up as soon as every task is blocked, so an hour-long drain takes
seconds and its timings are exact.
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import importlib
import itertools
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis.exceptions import DataError, WatchError

from robothor.engine import dedup
from robothor.engine.guardrails import DEFAULT_RATE_LIMIT
from robothor.engine.hooks import STREAM_PREFIX, EventHooks, retry_stream_key
from robothor.engine.models import RunStatus
from robothor.engine.workflow import WorkflowEngine, parse_workflow

STREAM = f"{STREAM_PREFIX}platform"
EVENT = "platform.order.created"
GROUP = "engine"
START = 1_700_000_000.0

_real_sleep = asyncio.sleep


class VirtualTime:
    """A clock that only moves when every task is waiting on it."""

    def __init__(self) -> None:
        self.now = START
        self._timers: list[tuple[float, int, asyncio.Future[None]]] = []
        self._seq = itertools.count()

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float, result: Any = None) -> Any:
        if seconds <= 0:
            await _real_sleep(0)
            return result
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._timers, (self.now + seconds, next(self._seq), fut))
        await fut
        return result

    async def settle(self) -> None:
        """Run every ready task until all of them are blocked."""
        loop: Any = asyncio.get_running_loop()
        await _real_sleep(0)
        while loop._ready:  # noqa: SLF001 - exact quiescence for the default loop
            await _real_sleep(0)

    async def run_until(self, done: Any = None, limit: float = 24 * 3600) -> None:
        """Advance virtual time until ``done()`` (or, with no ``done``, until
        nothing waits on the clock); fail if nothing is left to wake first."""
        while True:
            await self.settle()
            if done is not None and done():
                return
            while self._timers and self._timers[0][2].done():
                heapq.heappop(self._timers)
            if not self._timers:
                if done is None:
                    return
                raise AssertionError("stalled: no task is waiting on the clock")
            when = self._timers[0][0]
            if when - START > limit:
                raise AssertionError(f"still running after {limit} virtual seconds")
            self.now = max(self.now, when)
            while self._timers and self._timers[0][0] <= self.now:
                _, _, fut = heapq.heappop(self._timers)
                if not fut.done():
                    fut.set_result(None)


class FakeRedis:
    """The stream, hash and key commands the hook consumer and the backlog use."""

    def __init__(self, vt: VirtualTime) -> None:
        self.vt = vt
        self.streams: dict[str, list[tuple[bytes, dict[bytes, bytes]]]] = {}
        self.hashes: dict[str, dict[str, int]] = {}
        self.ttls: dict[str, int] = {}
        self.maps: dict[str, dict[bytes, bytes]] = {}
        self.scores: dict[str, dict[bytes, float]] = {}
        self.acked: list[bytes] = []
        self._seq = itertools.count()
        self.on_retry: Any = None  # the consumer reading an engine's retry stream

    @staticmethod
    def _b(v: Any) -> bytes:
        return v if isinstance(v, bytes) else str(v).encode()

    async def xadd(self, key: str, fields: dict[Any, Any], **kw: Any) -> bytes:
        msg_id = f"{int(self.vt.now * 1000)}-{next(self._seq)}".encode()
        entry = {self._b(k): self._b(v) for k, v in fields.items()}
        self.streams.setdefault(key, []).append((msg_id, entry))
        if key.endswith(f":retry:{GROUP}") and self.on_retry is not None:
            self.on_retry(key, msg_id, entry)
        return msg_id

    async def xrange(
        self,
        key: str,
        min: str = "-",  # noqa: A002 - redis-py's names
        max: str = "+",  # noqa: A002
        count: int | None = None,
    ) -> list[tuple[bytes, dict[bytes, bytes]]]:
        def _key(msg_id: bytes) -> tuple[int, int]:
            a, b = msg_id.decode().split("-")
            return int(a), int(b)

        out = []
        for msg_id, entry in self.streams.get(key, []):
            if min.startswith("("):
                if _key(msg_id) <= _key(min[1:].encode()):
                    continue
            elif min != "-" and _key(msg_id) < _key(min.encode()):
                continue
            out.append((msg_id, dict(entry)))
            if count is not None and len(out) >= count:
                break
        return out

    async def xdel(self, key: str, *ids: Any) -> int:
        drop = {self._b(i) for i in ids}
        before = len(self.streams.get(key, []))
        self.streams[key] = [e for e in self.streams.get(key, []) if e[0] not in drop]
        return before - len(self.streams[key])

    async def xlen(self, key: str) -> int:
        return len(self.streams.get(key, []))

    async def xack(self, stream: str, group: str, *ids: Any) -> int:
        self.acked.extend(self._b(i) for i in ids)
        return len(ids)

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        h = self.hashes.setdefault(key, {})
        h[field] = h.get(field, 0) + amount
        return h[field]

    async def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True

    # String-valued hash fields (the backlog's started markers).
    async def hsetnx(self, key: str, field: Any, value: Any) -> int:
        fields = self.maps.setdefault(key, {})
        name = self._b(field)
        if name in fields:
            return 0
        fields[name] = self._b(value)
        return 1

    async def hget(self, key: str, field: Any) -> bytes | None:
        return self.maps.get(key, {}).get(self._b(field))

    async def hdel(self, key: str, *fields: Any) -> int:
        held = self.maps.get(key, {})
        return sum(1 for f in fields if held.pop(self._b(f), None) is not None)

    async def hkeys(self, key: str) -> list[bytes]:
        return list(self.maps.get(key, {}))

    # Sorted sets (the events a backlog has taken).
    async def zadd(self, key: str, scores: dict[Any, float]) -> int:
        self.scores.setdefault(key, {}).update({self._b(m): s for m, s in scores.items()})
        return len(scores)

    async def zscore(self, key: str, member: Any) -> float | None:
        return self.scores.get(key, {}).get(self._b(member))

    async def zmscore(self, key: str, members: list[Any]) -> list[float | None]:
        if not members:
            raise DataError("ZMSCORE members must be a non-empty list")
        return [await self.zscore(key, m) for m in members]

    async def zremrangebyscore(self, key: str, low: Any, high: Any) -> int:
        held = self.scores.get(key, {})
        gone = [m for m, s in held.items() if float(low) <= s <= float(high)]
        for member in gone:
            del held[member]
        return len(gone)

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)

    async def scan_iter(self, match: str = "*", **kw: Any) -> Any:
        prefix = match.rstrip("*")
        for key in [k for k in self.streams if k.startswith(prefix)]:
            yield key.encode()

    def dlq(self) -> int:
        return len(self.streams.get(f"{STREAM}:dlq", []))


class FakePipeline:
    """MULTI/EXEC: the commands queue up, and all of them happen at ``execute``,
    or none when a key watched since has changed (sorted sets only)."""

    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._queued: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._watched: dict[str, dict[bytes, float]] = {}
        self._direct = False  # between watch() and multi() a command answers at once

    async def __aenter__(self) -> FakePipeline:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self._queued.clear()

    async def watch(self, *keys: str) -> None:
        self._watched = {k: dict(self._redis.scores.get(k, {})) for k in keys}
        self._direct = True

    def multi(self) -> None:
        self._direct = False

    def __getattr__(self, name: str) -> Any:
        if self._direct:
            return getattr(self._redis, name)

        def queue(*args: Any, **kwargs: Any) -> FakePipeline:
            self._queued.append((name, args, kwargs))
            return self

        return queue

    async def execute(self) -> list[Any]:
        queued, self._queued = self._queued, []
        for key, seen in self._watched.items():
            if self._redis.scores.get(key, {}) != seen:
                raise WatchError("a watched key changed")
        return [await getattr(self._redis, name)(*a, **kw) for name, a, kw in queued]


def _definition(**extra: Any) -> dict[str, Any]:
    trigger: dict[str, Any] = {"type": "hook", "stream": "platform", "event_type": EVENT}
    trigger.update(extra.pop("trigger", {"requeue_if_busy": True}))
    return {
        "id": "order-flow",
        "triggers": [trigger],
        "steps": [
            {
                "id": "claim",
                "type": "tool",
                "tool_name": "create_task",
                "tool_args": {"ref": "{{ event.id }}"},
            }
        ],
        **extra,
    }


class Burst:
    """One engine's hook consumer and workflow engine over a fake Redis, in virtual time."""

    def __init__(self, engine_config: Any, vt: VirtualTime, data: dict[str, Any]) -> None:
        self.vt = vt
        self.config = engine_config
        self.redis = FakeRedis(vt)
        self.redis.on_retry = self._consume_retry
        self.calls: list[tuple[str, float]] = []  # (event id, virtual time) per tool call
        runner = MagicMock()

        async def tool(name: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
            self.calls.append((args["ref"], vt.now))
            return {"ok": True}

        runner.registry.execute = AsyncMock(side_effect=tool)
        engine = WorkflowEngine(engine_config, runner=runner)
        wf = parse_workflow(data)
        engine._workflows[wf.id] = wf
        engine._persist_run_start = MagicMock()  # type: ignore[method-assign]
        engine._persist_run_end = MagicMock()  # type: ignore[method-assign]
        engine._persist_step = MagicMock()  # type: ignore[method-assign]
        engine._persist_step_start = MagicMock()  # type: ignore[method-assign]
        engine._mark_run_running = MagicMock(  # type: ignore[method-assign]
            side_effect=lambda run: setattr(run, "status", RunStatus.RUNNING)
        )
        self.engine = engine
        self.hooks = self.new_hooks()

    def new_hooks(self) -> EventHooks:
        """A consumer wired as ``EventHooks.start`` wires it (an engine (re)start)."""
        hooks = EventHooks(self.config, MagicMock())
        hooks.workflow_engine = self.engine
        hooks._event_triggers = {"platform": []}
        retry = retry_stream_key(STREAM, GROUP)
        hooks._prefixed_to_bare = {STREAM: "platform", retry: "platform"}
        hooks._retry_key = {STREAM: retry, retry: retry}
        hooks._source_key = {retry: STREAM}
        backlog = getattr(hooks, "backlog", None)
        if backlog is not None:
            backlog.bind(self.redis)
        return hooks

    def _consume_retry(self, key: str, msg_id: bytes, entry: dict[bytes, bytes]) -> None:
        asyncio.get_running_loop().create_task(
            self.hooks._dispatch(key, msg_id, entry, self.redis, GROUP)
        )

    async def publish(self, n: int, start: int = 0) -> None:
        """``n`` distinct events read off the stream in order, as the consumer loop reads them."""
        for i in range(start, start + n):
            data = {b"type": EVENT.encode(), b"id": f"evt-{i}".encode(), b"payload": b"{}"}
            await self.hooks._dispatch(STREAM, f"{i + 1}-0".encode(), data, self.redis, GROUP)

    def handled(self) -> list[str]:
        return [ref for ref, _ in self.calls]


async def _inline(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    """``asyncio.to_thread`` on the virtual clock, which no real thread is on."""
    return fn(*args, **kwargs)


@contextlib.contextmanager
def virtual_time() -> Any:
    """Every sleep, the limiter's clock and the backlog's clock on one virtual clock."""
    clock = VirtualTime()
    fake_time = SimpleNamespace(monotonic=clock.monotonic, time=clock.time)
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("asyncio.sleep", new=clock.sleep))
        stack.enter_context(patch("asyncio.to_thread", new=_inline))
        stack.enter_context(patch("robothor.engine.guardrails.time", fake_time))
        with contextlib.suppress(ImportError):
            importlib.import_module("robothor.engine.workflow_backlog")
            stack.enter_context(patch("robothor.engine.workflow_backlog.time", fake_time))
        dedup.clear()
        yield clock
        dedup.clear()


@pytest.fixture
def vt():
    with virtual_time() as clock:
        yield clock


def _max_calls_in_any_minute(times: list[float]) -> int:
    best, lo = 0, 0
    for hi, t in enumerate(times):
        while times[lo] <= t - 60:
            lo += 1
        best = max(best, hi - lo + 1)
    return best


def _expected(n: int, start: int = 0) -> list[str]:
    return [f"evt-{i}" for i in range(start, start + n)]


EVENTS = 3000
LIMIT = DEFAULT_RATE_LIMIT  # the fleet default, whatever it is


class TestBurstDrains:
    @pytest.mark.asyncio
    async def test_a_burst_runs_every_event_once_in_arrival_order(self, engine_config, vt):
        b = Burst(engine_config, vt, _definition())
        await b.publish(EVENTS)
        await vt.run_until()

        handled = b.handled()
        out_of_order = sum(
            1 for a, c in zip(handled, handled[1:], strict=False) if int(a[4:]) > int(c[4:])
        )
        assert (b.redis.dlq(), len(handled), out_of_order) == (0, EVENTS, 0)
        assert handled == _expected(EVENTS)  # each once, in arrival order
        assert len(set(b.redis.acked)) == EVENTS
        # At the limiter's rate, and no faster.
        times = [t for _, t in b.calls]
        assert _max_calls_in_any_minute(times) <= LIMIT
        drain = times[-1] - START
        minutes = math.ceil(EVENTS / LIMIT)
        assert drain == pytest.approx((minutes - 1) * 60, abs=1)  # the limiter's rate
        # The longest any event waited is the drain itself: no event is
        # starved behind later ones.
        assert max(t - START for t in times) == drain

    @pytest.mark.asyncio
    async def test_a_concurrent_workflow_burst_starts_in_order_at_the_limit(
        self, engine_config, vt
    ):
        data = _definition(trigger={"concurrent": True}, rate_limit_per_minute=60)
        b = Burst(engine_config, vt, data)
        await b.publish(600)
        await vt.run_until()

        assert b.handled() == _expected(600)
        assert b.redis.dlq() == 0
        times = [t for _, t in b.calls]
        assert _max_calls_in_any_minute(times) <= 60
        assert times[-1] - START <= 10 * 60

    @pytest.mark.asyncio
    async def test_a_restart_mid_drain_loses_and_repeats_nothing(self, engine_config, vt):
        b = Burst(engine_config, vt, _definition())
        await b.publish(300)
        await vt.run_until(lambda: len(b.calls) >= 100)

        # The engine stops: its in-memory state is gone, Redis is not.
        await b.hooks.stop_workflow_backlog()  # type: ignore[attr-defined]
        await vt.settle()
        b.hooks = b.new_hooks()
        await b.hooks.resume_workflow_backlog(b.redis)  # type: ignore[attr-defined]
        await b.publish(50, start=300)  # and the stream goes on
        await vt.run_until()

        assert b.handled() == _expected(350)
        assert b.redis.dlq() == 0

    @pytest.mark.asyncio
    async def test_the_backlog_is_visible_while_it_drains(self, engine_config, vt):
        b = Burst(engine_config, vt, _definition())
        await b.publish(120)
        await vt.run_until(lambda: len(b.calls) >= 60)

        depth, oldest = b.hooks.backlog.stats("order-flow")  # type: ignore[attr-defined]
        assert depth == 60
        assert oldest == pytest.approx(vt.now - START, abs=1)


class TestHighAvailability:
    """Replicas share one Redis: each may write to a backlog, only the leader runs it."""

    @pytest.mark.asyncio
    async def test_only_the_leader_runs_the_backlog(self, engine_config, vt, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        leader = {"now": False}
        with patch("robothor.engine.leader.is_leader", side_effect=lambda: leader["now"]):
            b = Burst(engine_config, vt, _definition())
            await b.publish(5)
            await vt.run_until(lambda: vt.now - START > 120)
            assert b.handled() == []  # a replica keeps them, never runs them
            assert b.hooks.backlog.stats("order-flow")[0] == 5

            leader["now"] = True
            await vt.run_until(lambda: len(b.calls) >= 5)
            await b.hooks.backlog.stop()
        assert b.handled() == _expected(5)

    @pytest.mark.asyncio
    async def test_the_leader_finds_events_another_replica_wrote(
        self, engine_config, vt, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        with patch("robothor.engine.leader.is_leader", return_value=True):
            leader = Burst(engine_config, vt, _definition())
            await leader.hooks.resume_workflow_backlog(leader.redis)
            await vt.settle()  # it has looked: nothing yet, so it waits
            # Another replica, same Redis, reads the events and writes them.
            replica = leader.new_hooks()
            replica.backlog._leader = lambda: False  # its own process's verdict
            for i in range(3):
                await replica.backlog.enqueue(
                    leader.redis,
                    leader.engine.get_workflow("order-flow"),
                    "platform",
                    EVENT,
                    {"id": f"evt-{i}", "type": EVENT, "payload": "{}"},
                )
            await vt.settle()
            assert leader.handled() == []  # not woken: it has to look
            await vt.run_until(lambda: len(leader.calls) >= 3)
            await replica.backlog.stop()
            await leader.hooks.backlog.stop()
        assert leader.handled() == _expected(3)

    @pytest.mark.asyncio
    async def test_a_replica_sees_what_the_leader_drained(self, engine_config, vt, monkeypatch):
        # A follower writes events and never runs them: its view of the
        # backlog (the bound, the deferral count, the stats) is Redis's, not
        # everything it ever wrote.
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        monkeypatch.setattr("robothor.engine.workflow_backlog.MAX_BACKLOG", 3)
        with patch("robothor.engine.leader.is_leader", return_value=True):
            leader = Burst(engine_config, vt, _definition(rate_limit_per_minute=100))
            await leader.hooks.resume_workflow_backlog(leader.redis)
            replica = leader.new_hooks()
            replica.backlog._leader = lambda: False
            wf = leader.engine.get_workflow("order-flow")
            for batch in range(3):
                for i in range(3):
                    n = batch * 3 + i
                    event = {"id": f"evt-{n}", "type": EVENT, "payload": "{}"}
                    assert await replica.backlog.enqueue(leader.redis, wf, "platform", EVENT, event)
                await vt.run_until(lambda b=batch: len(leader.calls) >= (b + 1) * 3)
            await vt.settle()
            depth, _ = replica.backlog.stats("order-flow")
            await replica.backlog.stop()
            await leader.hooks.backlog.stop()
        assert leader.handled() == _expected(9)
        assert leader.redis.dlq() == 0
        assert depth <= 3  # what Redis held at its last write, not 9


class TestRedisTrouble:
    @pytest.mark.asyncio
    async def test_an_event_whose_claim_got_no_answer_still_runs(self, engine_config, vt):
        """Redis had marked it as started when the connection broke."""
        b = Burst(engine_config, vt, _definition())
        real, tries = b.redis.hsetnx, itertools.count()

        async def answer_lost(*args: Any) -> int:
            won = await real(*args)
            if next(tries) == 0:
                raise ConnectionError("connection reset by peer")
            return won

        b.redis.hsetnx = answer_lost  # type: ignore[method-assign]
        await b.publish(3)
        await vt.run_until()
        assert b.handled() == _expected(3)

    @pytest.mark.asyncio
    async def test_a_redis_error_mid_drain_neither_stalls_nor_repeats(self, engine_config, vt):
        b = Burst(engine_config, vt, _definition())
        await b.publish(90)
        await vt.run_until(lambda: len(b.calls) >= 40)
        real_xrange = b.redis.xrange
        failures = {"left": 2}

        async def flaky(*args: Any, **kwargs: Any) -> Any:
            if failures["left"]:
                failures["left"] -= 1
                raise ConnectionError("connection reset")
            return await real_xrange(*args, **kwargs)

        b.redis.xrange = flaky  # type: ignore[method-assign]
        # No new event arrives: the drain must carry on by itself.
        await vt.run_until(lambda: len(b.calls) >= 90 and not failures["left"])
        await vt.run_until()
        assert b.handled() == _expected(90)

    @pytest.mark.asyncio
    async def test_a_lost_and_regained_lead_does_not_rerun_what_is_in_flight(
        self, engine_config, vt, monkeypatch
    ):
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        leader = {"now": True}
        gate: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        data = _definition(trigger={"concurrent": True}, rate_limit_per_minute=100)
        with patch("robothor.engine.leader.is_leader", side_effect=lambda: leader["now"]):
            b = Burst(engine_config, vt, data)
            tool = b.engine.runner.registry.execute.side_effect

            async def slow(name: str, args: dict[str, Any], **kw: Any) -> Any:
                result = await tool(name, args, **kw)
                await gate
                return result

            b.engine.runner.registry.execute.side_effect = slow
            await b.publish(5)
            await vt.settle()
            assert len(b.calls) == 5  # all five in flight
            leader["now"] = False
            await vt.run_until(lambda: vt.now - START > 30)
            leader["now"] = True  # it leads again while they are still running
            await vt.run_until(lambda: vt.now - START > 60)
            gate.set_result(None)
            await vt.run_until(lambda: vt.now - START > 90)
            await b.hooks.backlog.stop()
        assert b.handled() == _expected(5)


def _two_steps() -> dict[str, Any]:
    """Step 1 acts on the world; step 2 takes a while (an agent step, a slow call)."""
    return {
        **_definition(),
        "steps": [
            {
                "id": "s1",
                "type": "tool",
                "tool_name": "create_task",
                "tool_args": {"ref": "{{ event.id }}:s1"},
            },
            {
                "id": "s2",
                "type": "tool",
                "tool_name": "slow_step",
                "tool_args": {"ref": "{{ event.id }}:s2"},
            },
        ],
    }


def _slow_second_step(b: Burst) -> asyncio.Event:
    """Step 2 blocks until the returned gate opens."""
    gate = asyncio.Event()
    record = b.engine.runner.registry.execute.side_effect

    async def tool(name: str, args: dict[str, Any], **kw: Any) -> Any:
        result = await record(name, args, **kw)
        if name == "slow_step":
            await gate.wait()
        return result

    b.engine.runner.registry.execute.side_effect = tool
    return gate


class TestAStartedRunIsNeverStartedAgain:
    """Only a run that never started may be replayed: one cut off mid-run acted already."""

    @pytest.mark.asyncio
    async def test_a_run_cut_off_by_a_stop_is_not_run_again(self, engine_config, vt, caplog):
        import logging

        b = Burst(engine_config, vt, _two_steps())
        gate = _slow_second_step(b)
        await b.publish(2)
        await vt.run_until(lambda: "evt-0:s2" in b.handled())

        # The engine stops while evt-0 is in step 2; evt-1 has not started.
        await b.hooks.backlog.stop(timeout=0)
        gate.set()
        b.hooks = b.new_hooks()
        with caplog.at_level(logging.WARNING, logger="robothor.engine.workflow_backlog"):
            await b.hooks.resume_workflow_backlog(b.redis)
            await vt.run_until()

        handled = b.handled()
        assert handled.count("evt-0:s1") == 1  # its send is never made twice
        assert handled.count("evt-0:s2") == 1
        # The run that had not started is not lost: it runs, once, in full.
        assert handled.count("evt-1:s1") == 1 and handled.count("evt-1:s2") == 1
        closed = [r.getMessage() for r in caplog.records if "evt-0" in r.getMessage()]
        assert closed and "order-flow" in closed[0]
        assert await b.redis.xlen(b.hooks.backlog.key("order-flow")) == 0

    @pytest.mark.asyncio
    async def test_a_new_leader_does_not_start_a_run_another_replica_holds(
        self, engine_config, vt, monkeypatch, caplog
    ):
        import logging

        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        b = Burst(engine_config, vt, _two_steps())
        gate = _slow_second_step(b)
        leads = {"a": True}
        first = b.hooks
        first.backlog._leader = lambda: leads["a"]
        await b.publish(1)
        await vt.run_until(lambda: "evt-0:s2" in b.handled())

        # The lead moves while the first replica's run is in step 2.
        leads["a"] = False
        second = b.new_hooks()
        second.backlog._leader = lambda: True
        with caplog.at_level(logging.WARNING, logger="robothor.engine.workflow_backlog"):
            await second.resume_workflow_backlog(b.redis)
            await vt.run_until(lambda: vt.now - START > 120)
        assert b.handled().count("evt-0:s1") == 1

        gate.set()  # the first replica's run finishes
        await vt.run_until(lambda: vt.now - START > 240)
        await first.backlog.stop(timeout=0)
        await second.backlog.stop(timeout=0)
        assert b.handled().count("evt-0:s1") == 1
        assert b.handled().count("evt-0:s2") == 1
        assert await b.redis.xlen(first.backlog.key("order-flow")) == 0


class TestTheCap:
    def test_a_backlog_holds_no_more_than_the_bus_it_copies_from(self):
        from robothor.engine import workflow_backlog
        from robothor.events.bus import MAXLEN

        assert workflow_backlog.MAX_BACKLOG <= MAXLEN
