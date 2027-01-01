"""A job a person handed over starts its agent, hooked on assignments or not."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.hooks import MAX_BUSY_REQUEUES, MAX_RETRIES
from robothor.engine.tests.test_task_assigned_hook import (
    TASK_ID,
    FakeRedis,
    _copy,
    _event,
    _fire,
    _hooks,
    _make_run,
    _started,
    _task,
    _trigger,
)

JOB = "Chase order 1042."


@pytest.fixture
def handed(monkeypatch) -> dict[str, Any]:
    """One handed-over task, and the tasks whose chat was told of a failure."""
    seen: dict[str, Any] = {"asked": [], "failed": []}

    def job_for(tenant: str, task: str, agent: str) -> str | None:
        seen["asked"].append((tenant, task, agent))
        return JOB if (task, agent) == (TASK_ID, "shipping") else None

    monkeypatch.setattr("robothor.assistant.handoff.job_for", job_for)
    monkeypatch.setattr(
        "robothor.assistant.handoff.could_not_finish", lambda *a: seen["failed"].append(a)
    )
    return seen


async def test_it_starts_an_agent_that_listens_to_nothing(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    await _fire(hooks, _event("shipping", actor="a-person"), FakeRedis())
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
                "robothor:events:crm", b"1-0", _event("shipping"), FakeRedis(), "engine"
            )
    assert hooks.runner.execute.await_count == 1
    deliver.assert_not_awaited()


async def test_any_other_task_still_waits_for_its_agent(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    await _fire(hooks, _event("desk"), FakeRedis())
    assert _started(hooks) == [] and len(handed["asked"]) == 1


async def test_an_agent_that_listens_is_started_once_its_own_way(engine_config, handed) -> None:
    hooks = _hooks(engine_config, _trigger("shipping"))
    await _fire(hooks, _event("shipping"), FakeRedis())
    assert _started(hooks) == ["shipping"] and handed["asked"] == []


async def test_it_waits_for_a_busy_agent_and_is_tried_again(engine_config, handed) -> None:
    hooks = _hooks(engine_config)
    redis = FakeRedis()
    hooks.runner.execute.return_value = _make_run("failed")
    await _fire(hooks, _event("shipping"), redis)
    assert redis.xadd.await_args.args[1]["_retry_agents"] == "shipping"
    assert handed["failed"] == []
    await _fire(hooks, _copy("shipping"), redis, task=_task("shipping"))
    assert _started(hooks) == ["shipping", "shipping"]


@pytest.mark.parametrize("why", ["failed", "busy"])
async def test_the_person_is_told_when_it_is_given_up(engine_config, handed, why) -> None:
    hooks = _hooks(engine_config)
    hooks.runner.execute.return_value = _make_run("failed")
    count = {
        "failed": {"_retry_count": MAX_RETRIES},
        "busy": {"_busy_requeue_count": MAX_BUSY_REQUEUES},
    }[why]
    busy = ("shipping",) if why == "busy" else ()
    await _fire(hooks, _copy("shipping", **count), FakeRedis(), task=_task("shipping"), busy=busy)
    assert handed["failed"] == [("test-tenant", TASK_ID)]


async def test_a_database_that_is_down_fails_the_event_not_the_loop(
    engine_config, monkeypatch
) -> None:
    def down(*_: Any) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr("robothor.assistant.handoff.job_for", down)
    hooks = _hooks(engine_config)
    redis = FakeRedis()
    await _fire(hooks, _event("shipping"), redis)
    assert redis.xadd.await_args.args[1]["_retry_agents"] == "shipping"


def test_every_engine_reads_assignments() -> None:
    from robothor.engine.hooks import platform_streams

    assert "crm" in platform_streams()
