"""A job a person handed over starts its agent, hooked on assignments or not."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.assistant import handoff
from robothor.engine.hooks import MAX_BUSY_REQUEUES, MAX_RETRIES, TROUBLE_DELAYS
from robothor.engine.tests.test_task_assigned_hook import (
    TASK_ID,
    FakeRedis,
    _event,
    _fire,
    _hooks,
    _make_run,
    _started,
    _task,
    _trigger,
)

JOB = "Chase order 1042."
BREAKER = "robothor.engine.fleet_breakers.check_hook_breaker"


def _job(assignee: str = "shipping", **fields: Any) -> dict:
    """The assignment of a task a person handed over, as the bridge publishes it."""
    event = _event(assignee, **fields)
    event[b"payload"] = json.dumps({**json.loads(event[b"payload"]), "handed_over": True}).encode()
    return event


def _job_copy(assignee: str = "shipping", **fields: Any) -> dict:
    return _job(_retry_agents=assignee, **fields)


@pytest.fixture
def handed(monkeypatch) -> dict[str, Any]:
    """One handed-over task, and the tasks whose chat was told of a failure."""
    seen: dict[str, Any] = {"asked": [], "failed": []}

    def job_for(tenant: str, task: str, agent: str) -> str | None:
        seen["asked"].append((tenant, task, agent))
        return JOB if (task, agent) == (TASK_ID, "shipping") else None

    monkeypatch.setattr("robothor.assistant.handoff.job_for", job_for)
    monkeypatch.setattr("robothor.assistant.handoff.next_file", lambda *_a: None)
    monkeypatch.setattr(
        "robothor.assistant.handoff.could_not_finish", lambda *a, **_: seen["failed"].append(a)
    )
    return seen


async def _waits_and_is_tried_again(engine_config: Any) -> None:
    """After a pause: three tries in a row would all meet the same failure."""
    hooks, redis, later = _hooks(engine_config), FakeRedis(), MagicMock()
    hooks._delayed_requeue = MagicMock()
    await _fire(hooks, _job("shipping"), redis, registry=later)
    assert _started(hooks) == [] and not redis.xadd.called
    assert later.spawn.call_count == 1
    _, _, copy, delay = hooks._delayed_requeue.call_args.args
    assert copy["_retry_agents"] == "shipping" and delay == TROUBLE_DELAYS[0]
    assert copy["_trouble_count"] == "1" and "_busy_requeue_count" not in copy


async def test_it_starts_an_agent_that_listens_to_nothing(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    await _fire(hooks, _job("shipping", actor="a-person"), FakeRedis())
    assert _started(hooks) == ["shipping"]
    run = hooks.runner.execute.await_args.kwargs
    assert run["message"].startswith(JOB) and run["run_task_id"] == TASK_ID
    # The agent's own account: no person, no chat, nothing to borrow.
    assert set(run) == {
        "agent_id", "message", "trigger_type", "trigger_detail", "agent_config", "run_task_id",
    }  # fmt: skip
    assert run["trigger_detail"] == "crm:task.assigned"


async def test_its_answer_goes_to_the_chat_and_to_no_channel(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    with patch("robothor.engine.hooks.deliver", new_callable=AsyncMock) as deliver:
        config = object()
        with (
            patch("robothor.engine.hooks.try_acquire", AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new_callable=AsyncMock),
            patch("robothor.engine.config.load_agent_config", return_value=config),
        ):
            hooks.runner.execute.return_value = _make_run("failed")
            await hooks._handle_event(
                "robothor:events:crm", b"1-0", _job("shipping"), FakeRedis(), "engine"
            )
    assert hooks.runner.execute.await_count == 1
    deliver.assert_not_awaited()


async def test_any_other_task_still_waits_for_its_agent(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    await _fire(hooks, _event("desk"), FakeRedis())
    assert _started(hooks) == [] and handed["asked"] == []


@pytest.mark.parametrize("ending", ["completed", "failed"])
async def test_an_ordinary_task_needs_nothing_more_than_before(
    engine_config, monkeypatch, ending
) -> None:
    """No read of who handed it over: not at the start, not when it is given up."""

    def refused(*_: Any) -> None:
        raise ConnectionError("no database")

    for name in ("job_for", "next_file", "could_not_finish"):
        monkeypatch.setattr(f"robothor.assistant.handoff.{name}", MagicMock(side_effect=refused))
    hooks, redis = _hooks(engine_config, _trigger("desk")), FakeRedis()
    hooks.runner.execute.return_value = _make_run(ending)
    await _fire(hooks, _event("desk"), redis)
    assert _started(hooks) == ["desk"]
    run = hooks.runner.execute.await_args.kwargs
    assert run["message"].startswith("Work the task assigned to you.")
    copies = [c.args[1] for c in redis.xadd.await_args_list]
    assert [c["_retry_count"] for c in copies] == ([] if ending == "completed" else ["1"])
    last = _event("desk", _retry_agents="desk", _retry_count=MAX_RETRIES)
    await _fire(hooks, last, redis, task=_task("desk"))
    assert not handoff.job_for.called and not handoff.could_not_finish.called  # type: ignore[attr-defined]


async def test_others_that_listen_start_as_well(engine_config, handed) -> None:
    watcher = {"event_type": "task.assigned", "agent_id": "watcher", "message": "Look."}
    hooks = _hooks(engine_config, watcher, _trigger("shipping"))
    await _fire(hooks, _job("shipping"), FakeRedis())
    assert sorted(_started(hooks)) == ["shipping", "watcher"]


async def test_another_agents_retry_does_not_start_the_job_again(engine_config, handed) -> None:
    watcher = {"event_type": "task.assigned", "agent_id": "watcher", "message": "Look."}
    hooks = _hooks(engine_config, watcher)
    again = _job("shipping", _retry_agents="watcher", _retry_count=MAX_RETRIES)
    hooks.runner.execute.return_value = _make_run("failed")
    await _fire(hooks, again, FakeRedis(), task=_task("shipping"))
    assert _started(hooks) == ["watcher"]
    assert handed["failed"] == [], "and its failure is not the job's"


async def test_a_job_that_is_gone_starts_nobody_it_was_for(engine_config, handed) -> None:
    hooks = _hooks(engine_config, _trigger("desk"))
    await _fire(hooks, _job("desk"), FakeRedis())
    assert _started(hooks) == []


async def test_an_agent_that_listens_is_started_once_with_the_job(engine_config, handed) -> None:
    """Not with its own words for assignments, which know nothing of the person or the files."""
    hooks = _hooks(engine_config, _trigger("shipping"))
    await _fire(hooks, _job("shipping"), FakeRedis())
    assert _started(hooks) == ["shipping"]
    assert hooks.runner.execute.await_args.kwargs["message"].startswith(JOB)


async def test_it_is_told_where_its_copies_are(engine_config, handed, monkeypatch) -> None:
    copies = [
        handoff.HandedFile("1", "order.csv", "text/csv", b"id\n1042"),
        handoff.HandedFile("2", ".env", "", b"K=v"),
    ]
    left = iter(copies)
    monkeypatch.setattr("robothor.assistant.handoff.next_file", lambda *_a: next(left, None))
    hooks = _hooks(engine_config)
    await _fire(hooks, _job("shipping"), FakeRedis())
    message = hooks.runner.execute.await_args.kwargs["message"]
    kept = {p.name: p for p in (engine_config.workspace / "inbox").rglob("*") if p.is_file()}
    assert len(kept) == 2 and message.startswith(JOB)
    for path in kept.values():
        assert str(path) in message and TASK_ID in path.parts
    assert "1042" in message.removeprefix(JOB) and "K=v" not in message


async def test_a_copy_that_cannot_be_kept_is_tried_again(
    engine_config, handed, monkeypatch
) -> None:
    monkeypatch.setattr(
        "robothor.assistant.handoff.next_file",
        lambda *_a: handoff.HandedFile("1", "a.txt", "", b"a"),
    )
    monkeypatch.setattr(
        "robothor.engine.attachments.save_attachment", MagicMock(side_effect=OSError("full"))
    )
    await _waits_and_is_tried_again(engine_config)


async def test_it_waits_for_a_busy_agent_and_is_tried_again(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    redis = FakeRedis()
    hooks.runner.execute.return_value = _make_run("failed")
    await _fire(hooks, _job("shipping"), redis)
    assert redis.xadd.await_args.args[1]["_retry_agents"] == "shipping"
    assert handed["failed"] == []
    await _fire(hooks, _job_copy("shipping"), redis, task=_task("shipping"))
    assert _started(hooks) == ["shipping", "shipping"]


async def test_an_agent_held_back_after_failures_is_not_called_busy(
    engine_config, handed, monkeypatch
) -> None:
    """A job is given up soon then. Any other assignment waits as it always did."""
    monkeypatch.setattr(BREAKER, lambda *_a, **_k: True)
    await _waits_and_is_tried_again(engine_config)
    hooks, later = _hooks(engine_config, _trigger("desk")), MagicMock()
    hooks._delayed_requeue = MagicMock()
    await _fire(hooks, _event("desk"), FakeRedis(), registry=later)
    assert hooks._delayed_requeue.call_args.args[2]["_busy_requeue_count"] == "1"


async def test_a_busy_agent_keeps_the_long_wait(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    hooks._delayed_requeue = MagicMock()
    event = _job_copy("shipping", _trouble_count=len(TROUBLE_DELAYS))
    await _fire(hooks, event, FakeRedis(), task=_task("shipping"), busy=("shipping",))
    assert hooks._delayed_requeue.call_args.args[2]["_busy_requeue_count"] == "1"
    assert handed["failed"] == []


@pytest.mark.parametrize("why", ["failed", "busy", "breaker"])
async def test_the_person_is_told_when_it_is_given_up(
    engine_config, handed, monkeypatch, why
) -> None:
    hooks = _hooks(engine_config)
    hooks.runner.execute.return_value = _make_run("failed")
    count = {
        "failed": {"_retry_count": MAX_RETRIES},
        "busy": {"_busy_requeue_count": MAX_BUSY_REQUEUES},
        "breaker": {"_trouble_count": len(TROUBLE_DELAYS)},
    }[why]
    if why == "breaker":
        monkeypatch.setattr(BREAKER, lambda *_a, **_k: True)
    busy = ("shipping",) if why == "busy" else ()
    await _fire(
        hooks, _job_copy("shipping", **count), FakeRedis(), task=_task("shipping"), busy=busy
    )
    assert handed["failed"] == [("test-tenant", TASK_ID, "shipping")]


async def test_a_database_that_is_down_fails_the_event_not_the_loop(
    engine_config, monkeypatch
) -> None:
    def down(*_: Any) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr("robothor.assistant.handoff.job_for", down)
    await _waits_and_is_tried_again(engine_config)


def test_every_engine_reads_assignments() -> None:
    from robothor.engine.hooks import platform_streams

    assert "crm" in platform_streams()
