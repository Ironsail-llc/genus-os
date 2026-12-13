"""A CRM task reaching its follow-up time emits one ``task.due`` event.

``resurface_due_followups`` is the tick: it runs from the daemon watchdog and
from the scheduler's heartbeat/worker phase-0. For every open task of the
tenant whose ``follow_up_at`` has passed it publishes ``task.due`` on the
``crm`` stream and clears ``follow_up_at`` in the same transaction. The
cleared column is the "already fired" record, so the state lives in the
database (it survives a restart) and moving ``follow_up_at`` to a new time
arms the task again.

The table here is a small in-memory stand-in for ``crm_tasks`` that answers
the two statements the tick runs, so the tests can run several ticks over the
same rows.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.crm import dal

T0 = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
OPEN = ("TODO", "IN_PROGRESS", "REVIEW")


class FakeTasks:
    """``crm_tasks`` rows plus a clock, answering the tick's statements."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.now = T0
        self.history: list[tuple[Any, ...]] = []

    def add(self, task_id: str, *, tenant: str = "t1", **fields: Any) -> dict[str, Any]:
        row = {
            "id": task_id,
            "tenant_id": tenant,
            "status": "TODO",
            "deleted_at": None,
            "follow_up_at": None,
            "tags": ["example"],
            "assigned_to_agent": "example-agent",
            "person_id": "11111111-1111-1111-1111-111111111111",
            "company_id": "22222222-2222-2222-2222-222222222222",
        }
        row.update(fields)
        self.rows.append(row)
        return row

    def get(self, task_id: str) -> dict[str, Any]:
        return next(r for r in self.rows if r["id"] == task_id)

    def connection(self) -> MagicMock:
        """A fresh connection per call: nothing is carried between ticks but the rows."""
        table = self
        cur = MagicMock()
        state: dict[str, Any] = {"result": []}

        def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
            text = " ".join(sql.split())
            if text.startswith("SELECT") and "FOR UPDATE" in text:
                assert "tenant_id = %s" in text
                tenant = params[0]
                state["result"] = [
                    copy.deepcopy(r)
                    for r in table.rows
                    if r["tenant_id"] == tenant
                    and r["deleted_at"] is None
                    and r["status"] in OPEN
                    and r["follow_up_at"] is not None
                    and r["follow_up_at"] <= table.now
                ]
            elif text.startswith("UPDATE crm_tasks SET follow_up_at = NULL"):
                ids, tenant = params
                for r in table.rows:
                    if r["id"] in ids and r["tenant_id"] == tenant:
                        r["follow_up_at"] = None
            elif text.startswith("INSERT INTO crm_task_history"):
                table.history.append(params)
            else:  # pragma: no cover - a statement the stand-in does not know
                raise AssertionError(f"unexpected SQL: {text[:80]}")

        cur.execute.side_effect = execute
        cur.fetchall.side_effect = lambda: state["result"]
        conn = MagicMock()
        conn.cursor.return_value = cur
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)
        return conn


@pytest.fixture
def tasks():
    table = FakeTasks()
    with patch.object(dal, "get_connection", side_effect=lambda *a, **k: table.connection()):
        yield table


@pytest.fixture
def bus():
    published: list[dict[str, Any]] = []

    def publish(stream: str, event_type: str, payload: dict[str, Any], **kw: Any) -> str:
        published.append({"stream": stream, "type": event_type, "payload": payload, **kw})
        return f"{len(published)}-0"

    with patch("robothor.events.bus.publish", side_effect=publish) as mock:
        mock.published = published
        yield mock


def _due(bus: Any) -> list[dict[str, Any]]:
    return [e for e in bus.published if e["type"] == "task.due"]


def _tick(tasks: FakeTasks, tenant: str = "t1") -> list[str]:
    return dal.resurface_due_followups(tenant_id=tenant)


def test_a_due_task_emits_one_task_due_on_the_crm_stream(tasks, bus):
    due_at = T0 - timedelta(minutes=1)
    tasks.add("task-1", follow_up_at=due_at, tags=["example", "chase"])

    _tick(tasks)

    events = _due(bus)
    assert len(events) == 1
    event = events[0]
    assert event["stream"] == "crm"
    assert event["tenant_id"] == "t1"
    assert event["payload"] == {
        "task_id": "task-1",
        "tags": ["example", "chase"],
        "assigned_to_agent": "example-agent",
        "person_id": "11111111-1111-1111-1111-111111111111",
        "company_id": "22222222-2222-2222-2222-222222222222",
        "follow_up_at": due_at.isoformat(),
    }


def test_a_task_not_yet_due_emits_nothing(tasks, bus):
    tasks.add("task-1", follow_up_at=T0 + timedelta(minutes=5))
    tasks.add("task-2")  # no follow-up at all

    _tick(tasks)

    assert _due(bus) == []


def test_two_ticks_still_emit_once(tasks, bus):
    tasks.add("task-1", follow_up_at=T0 - timedelta(minutes=1))

    _tick(tasks)
    tasks.now += timedelta(minutes=1)
    _tick(tasks)

    assert len(_due(bus)) == 1


def test_moving_follow_up_at_arms_it_again(tasks, bus):
    tasks.add("task-1", follow_up_at=T0 - timedelta(minutes=1))
    _tick(tasks)

    later = T0 + timedelta(hours=2)
    tasks.get("task-1")["follow_up_at"] = later
    _tick(tasks)
    assert len(_due(bus)) == 1  # not due yet at the new time

    tasks.now = later + timedelta(seconds=30)
    _tick(tasks)
    _tick(tasks)

    events = _due(bus)
    assert len(events) == 2
    assert events[1]["payload"]["follow_up_at"] == later.isoformat()


def test_clearing_follow_up_at_disarms_it(tasks, bus):
    tasks.add("task-1", follow_up_at=T0 + timedelta(minutes=5))
    tasks.get("task-1")["follow_up_at"] = None
    tasks.now += timedelta(minutes=10)

    _tick(tasks)

    assert _due(bus) == []


@pytest.mark.parametrize(
    "fields",
    [{"status": "DONE"}, {"deleted_at": T0 - timedelta(hours=1)}],
    ids=["resolved", "deleted"],
)
def test_a_resolved_or_deleted_task_emits_nothing(tasks, bus, fields):
    tasks.add("task-1", follow_up_at=T0 - timedelta(minutes=1), **fields)

    _tick(tasks)

    assert _due(bus) == []


def test_a_task_that_fell_due_while_the_engine_was_down_is_emitted_once_after_start(tasks, bus):
    # The task fell due an hour ago; no tick ran (the engine was down).
    tasks.add("task-1", follow_up_at=T0 - timedelta(hours=1))

    # First start: the first tick emits it.
    _tick(tasks)
    # Restart: nothing in this process remembers the first emission; every
    # tick opens a fresh connection and reads the rows again.
    _tick(tasks)
    _tick(tasks)

    assert len(_due(bus)) == 1


def test_two_tenants_are_isolated(tasks, bus):
    tasks.add("task-a", tenant="t1", follow_up_at=T0 - timedelta(minutes=1))
    tasks.add("task-b", tenant="t2", follow_up_at=T0 - timedelta(minutes=1))

    _tick(tasks, "t1")

    events = _due(bus)
    assert [(e["payload"]["task_id"], e["tenant_id"]) for e in events] == [("task-a", "t1")]
    assert tasks.get("task-b")["follow_up_at"] is not None  # still armed for t2

    _tick(tasks, "t2")

    events = _due(bus)
    assert [(e["payload"]["task_id"], e["tenant_id"]) for e in events] == [
        ("task-a", "t1"),
        ("task-b", "t2"),
    ]


def test_a_failed_publish_leaves_the_task_armed_for_the_next_tick(tasks, bus):
    tasks.add("task-1", follow_up_at=T0 - timedelta(minutes=1))
    good = bus.side_effect
    bus.side_effect = lambda *a, **k: None  # the bus is enabled but Redis did not take it

    _tick(tasks)
    assert tasks.get("task-1")["follow_up_at"] is not None

    bus.side_effect = good
    _tick(tasks)
    _tick(tasks)

    assert len(_due(bus)) == 1


def test_a_refused_publish_ends_the_tick_so_one_tick_tries_the_bus_once(tasks, bus):
    """With Redis down, each publish is a fresh connection attempt made while
    the tick holds the due rows' locks: the first refusal stops the tick, and
    every due task stays armed for the next one."""
    for n in range(3):
        tasks.add(f"task-{n}", follow_up_at=T0 - timedelta(minutes=1))
    bus.side_effect = lambda *a, **k: None

    assert _tick(tasks) == []

    assert bus.call_count == 1
    assert all(tasks.get(f"task-{n}")["follow_up_at"] is not None for n in range(3))


def test_the_due_rows_are_locked_skipping_rows_another_tick_holds(tasks, bus):
    """Overlapping ticks do not queue behind each other's publish."""
    seen: list[str] = []
    real = tasks.connection

    def recording() -> MagicMock:
        conn = real()
        cur = conn.cursor.return_value
        inner = cur.execute.side_effect

        def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
            seen.append(" ".join(sql.split()))
            return inner(sql, params)

        cur.execute.side_effect = execute
        return conn

    with patch.object(dal, "get_connection", side_effect=lambda *a, **k: recording()):
        dal.resurface_due_followups("t1")
    select = next(s for s in seen if s.startswith("SELECT"))
    assert select.endswith("FOR UPDATE SKIP LOCKED")
