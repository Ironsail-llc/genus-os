"""A queued hook starts only after its workflow run receipt is recorded."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from robothor.engine.tests.test_workflow_burst_drain import Burst, _definition, virtual_time
from robothor.engine.workflow import WorkflowEngine


@pytest.fixture
def vt():
    with virtual_time() as clock:
        yield clock


@pytest.mark.asyncio
async def test_failed_insert_keeps_event_for_one_later_start(engine_config, vt, caplog):
    burst = Burst(engine_config, vt, _definition())
    burst.engine._persist_run_start = WorkflowEngine._persist_run_start.__get__(burst.engine)
    available = False
    inserts = 0
    attempt_times: list[float] = []
    attempt_ids: list[str] = []
    reserved: list[float | None] = []
    released: list[float | None] = []
    reserve = burst.engine.reserve_first_step
    release = burst.engine.release_first_step

    def reserve_slot(wf):
        stamp = reserve(wf)
        reserved.append(stamp)
        return stamp

    def release_slot(wf, stamp):
        released.append(stamp)
        return release(wf, stamp)

    burst.engine.reserve_first_step = reserve_slot
    burst.engine.release_first_step = release_slot

    def connection():
        nonlocal inserts
        conn = MagicMock()
        cursor = conn.__enter__.return_value.cursor.return_value

        def execute(sql, args):
            nonlocal inserts
            assert "INSERT INTO workflow_runs" in sql
            inserts += 1
            attempt_times.append(vt.monotonic())
            attempt_ids.append(str(args[0]))
            if not available:
                raise RuntimeError("synthetic database insert failed")

        cursor.execute.side_effect = execute
        return conn

    with patch("robothor.db.connection.get_connection", side_effect=connection):
        await burst.publish(1)
        await vt.run_until(lambda: inserts >= 1)
        await vt.settle()
        assert burst.handled() == []
        assert await burst.redis.xlen(burst.hooks.backlog.key("order-flow")) == 1
        assert await burst.redis.hget(burst.hooks.backlog.started_key("order-flow"), "1-0") is None
        assert burst.engine._rate_slots == {}
        assert released == reserved[:1] and released[0] is not None
        warnings = [
            r.getMessage()
            for r in caplog.records
            if "Failed to persist workflow run start" in r.getMessage()
        ]
        assert len(warnings) == 1 and "order-flow" in warnings[0] and attempt_ids[0] in warnings[0]
        assert "synthetic database insert failed" not in caplog.text
        assert "RuntimeError" in warnings[0]

        await vt.run_until(lambda: inserts >= 2)
        await vt.settle()
        assert attempt_times[1] - attempt_times[0] >= 5
        assert burst.handled() == []
        assert burst.engine._rate_slots == {}
        assert released == reserved[:2]
        warnings = [
            r.getMessage()
            for r in caplog.records
            if "Failed to persist workflow run start" in r.getMessage()
        ]
        assert len(warnings) == 2

        available = True
        await vt.run_until(lambda: len(burst.handled()) == 1)
        await vt.settle()

    assert burst.handled() == ["evt-0"]
    assert await burst.redis.xlen(burst.hooks.backlog.key("order-flow")) == 0
    assert burst.engine._rate_slots == {}
    assert burst.hooks.backlog._inflight.get("order-flow", set()) == set()
    assert released == reserved[:2] and len(reserved) == 3


@pytest.mark.asyncio
async def test_successful_insert_keeps_ordinary_once_only_start(engine_config, vt):
    burst = Burst(engine_config, vt, _definition())
    await burst.publish(1)
    await vt.run_until()
    assert burst.handled() == ["evt-0"]
    assert await burst.redis.xlen(burst.hooks.backlog.key("order-flow")) == 0


@pytest.mark.asyncio
async def test_keyed_entries_survive_stop_while_start_is_unrecorded(engine_config, vt):
    burst = Burst(engine_config, vt, _definition(concurrency_key="{{ event.type }}"))
    burst.engine._persist_run_start = WorkflowEngine._persist_run_start.__get__(burst.engine)
    available = False
    attempts = 0

    def connection():
        conn = MagicMock()
        cursor = conn.__enter__.return_value.cursor.return_value

        def execute(sql, args):
            nonlocal attempts
            assert "INSERT INTO workflow_runs" in sql
            attempts += 1
            if not available:
                raise RuntimeError("simulated insert failure")

        cursor.execute.side_effect = execute
        return conn

    with patch("robothor.db.connection.get_connection", side_effect=connection):
        await burst.publish(2)
        await vt.run_until(lambda: attempts >= 1)
        await vt.settle()
        assert burst.handled() == []
        old = burst.hooks.backlog
        await old.stop(timeout=0)
        assert burst.handled() == []
        assert await burst.redis.xlen(old.key("order-flow")) == 2
        assert await burst.redis.hget(old.started_key("order-flow"), "1-0") is None
        assert old._inflight.get("order-flow", set()) == set()
        assert old._chains.get("order-flow", {}) == {}
        assert burst.engine._rate_slots == {}

        available = True
        burst.hooks = burst.new_hooks()
        await burst.hooks.resume_workflow_backlog(burst.redis)
        await vt.run_until(lambda: len(burst.handled()) == 2)
        await vt.settle()

    assert burst.handled() == ["evt-0", "evt-1"]
    assert await burst.redis.xlen(burst.hooks.backlog.key("order-flow")) == 0
    assert burst.engine._rate_slots == {}
