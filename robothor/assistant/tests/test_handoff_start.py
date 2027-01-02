"""How a job from a private chat starts, and what its chat is told when it never does.

The engine's own trigger on a real Postgres: nothing in its way stands in.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock

import pytest

from robothor.assistant import handoff
from robothor.assistant.tests.test_handoff import (  # noqa: F401 - pytest fixtures
    JOB,
    chat,
    papers,
    said,
    send,
    told,
)
from robothor.assistant.tests.test_handoff_endings import end, hold_open, run  # noqa: F401
from robothor.db.connection import current_tenant_scope
from robothor.engine import handed_over, hooks
from robothor.engine.models import RunStatus
from robothor.engine.tests.conftest import engine_config  # noqa: F401 - pytest fixture
from robothor.engine.tests.test_handed_over_job import _job_copy
from robothor.engine.tests.test_task_assigned_hook import (
    TASK_ID,
    FakeRedis,
    _fire,
    _hooks,
    _started,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def job(ours, db_conn, chat, papers):  # noqa: F811
    return send(ours.actor("member"), chat, file_ids=list(papers.values()))


@pytest.fixture
def last(ours, chat):  # noqa: F811
    return lambda: said(ours, chat)[-1]["content"]


@pytest.fixture
def engine(ours, engine_config):  # noqa: F811
    return _hooks(replace(engine_config, tenant_id=ours.tenant))


def long_ago(db_conn, job, hours: int) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE assistant_handoffs SET sent_at = now() - %s * interval '1 hour' "
            "WHERE task_id = %s",
            (hours, job["taskId"]),
        )
        cur.execute(
            "UPDATE agent_runs SET created_at = now() - %s * interval '1 hour', "
            "completed_at = now() - %s * interval '1 hour' WHERE task_id = %s",
            (hours, hours, job["taskId"]),
        )


async def test_the_agent_starts_with_every_file_of_the_job(ours, job, tmp_path) -> None:
    trigger = await handed_over.trigger_for(ours.tenant, job["taskId"], "shipping", tmp_path)
    assert trigger is not None and JOB in trigger["message"]
    kept = {p: p.read_bytes() for p in (tmp_path / "inbox").rglob("*") if p.is_file()}
    assert sorted(kept.values()) == [b"a.txt", b"b.txt"]
    for path in kept:
        assert str(path) in trigger["message"]


async def test_the_files_are_read_one_by_one_and_leave_nothing_open(
    ours, job, tmp_path, monkeypatch
) -> None:
    """Twenty of 25 MB would not fit in memory together."""
    calls: list[Any] = []
    real = asyncio.to_thread

    async def watched(work: Any, *args: Any, **more: Any) -> Any:
        def inside() -> Any:
            before = current_tenant_scope()
            got = work(*args, **more)
            assert current_tenant_scope() == before
            return got

        calls.append(await real(inside))
        return calls[-1]

    monkeypatch.setattr(handed_over.asyncio, "to_thread", watched)
    assert await handed_over.trigger_for(ours.tenant, job["taskId"], "shipping", tmp_path)
    read = [c for c in calls if isinstance(c, handoff.HandedFile)]
    assert [f.name for f in read] == ["a.txt", "b.txt"]


async def _last_try(engine, job) -> None:
    event = _job_copy("shipping", _busy_requeue_count=hooks.MAX_BUSY_REQUEUES)
    event[b"payload"] = event[b"payload"].replace(TASK_ID.encode(), job["taskId"].encode())
    event[b"tenant_id"] = engine.config.tenant_id.encode()
    await _fire(engine, event, FakeRedis(), task={"id": job["taskId"]})


async def test_a_job_whose_files_cannot_be_kept_is_given_up_and_the_person_told(
    ours, chat, engine, job, last, monkeypatch  # noqa: F811
) -> None:  # fmt: skip
    monkeypatch.setattr(
        "robothor.engine.attachments.save_attachment", MagicMock(side_effect=OSError("full"))
    )
    await _last_try(engine, job)
    assert _started(engine) == []
    assert "could not start" in last() and "still open" in last() and job["taskId"] in last()
    assert len(said(ours, chat)) == 3


def test_the_person_is_told_within_the_hour() -> None:
    waits = [hooks.busy_requeue_delay(n) for n in range(hooks.MAX_BUSY_REQUEUES)]
    assert 45 * 60 < sum(waits) < 60 * 60


@pytest.mark.parametrize("why", ["never started", "its last run failed"])
def test_a_job_that_was_given_up_unheard_is_found_by_the_daily_clean_up(
    ours, chat, db_conn, job, run, last, why  # noqa: F811
) -> None:  # fmt: skip
    """The engine stopped while the job waited for another try, or the database was away."""
    if why != "never started":
        end(run(), None, RunStatus.FAILED)
    assert handoff.answer_missed() == 0, "it may still be tried again"
    long_ago(db_conn, job, 3)
    assert handoff.answer_missed() == 1
    expected = "could not start" if why == "never started" else "could not finish"
    assert expected in last() and "still open" in last()
    assert handoff.answer_missed() == 0, "said once"
    assert len(said(ours, chat)) == 3


def test_a_job_that_runs_or_was_heard_is_left_alone(ours, chat, db_conn, job, run) -> None:  # noqa: F811
    going = run()
    long_ago(db_conn, job, 3)
    assert handoff.answer_missed() == 0, "it is being worked on"
    hold_open(ours, job)
    end(going, "Which order?")
    long_ago(db_conn, job, 3)
    assert handoff.answer_missed() == 0, "the chat has its question"
    assert len(said(ours, chat)) == 3


def test_what_was_said_when_it_was_given_up_is_not_said_again(ours, chat, db_conn, job) -> None:  # noqa: F811
    handoff.could_not_finish(ours.tenant, job["taskId"], "shipping")
    handoff.could_not_finish(ours.tenant, job["taskId"], "shipping")
    long_ago(db_conn, job, 3)
    assert handoff.answer_missed() == 0
    assert len(said(ours, chat)) == 3
