"""A job a person handed over starts its agent, hooked on assignments or not."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.assistant import handoff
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
    monkeypatch.setattr("robothor.assistant.handoff.files_for", lambda *_a: iter(()))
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


async def test_an_agent_that_listens_is_started_once_with_the_job(engine_config, handed) -> None:
    """Not with its own words for assignments, which know nothing of the person or the files."""
    hooks = _hooks(engine_config, _trigger("shipping"))
    await _fire(hooks, _event("shipping"), FakeRedis())
    assert _started(hooks) == ["shipping"]
    assert hooks.runner.execute.await_args.kwargs["message"].startswith(JOB)


async def test_it_is_told_where_its_copies_are(engine_config, handed, monkeypatch) -> None:
    copies = [
        handoff.HandedFile("1", "order.csv", "text/csv", b"id\n1042"),
        handoff.HandedFile("2", ".env", "", b"K=v"),
    ]
    monkeypatch.setattr("robothor.assistant.handoff.files_for", lambda *_a: iter(copies))
    hooks = _hooks(engine_config)
    await _fire(hooks, _event("shipping"), FakeRedis())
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
        "robothor.assistant.handoff.files_for",
        lambda *_a: iter([handoff.HandedFile("1", "a.txt", "", b"a")]),
    )
    monkeypatch.setattr(
        "robothor.engine.attachments.save_attachment", MagicMock(side_effect=OSError("full"))
    )
    hooks, redis = _hooks(engine_config), FakeRedis()
    await _fire(hooks, _event("shipping"), redis)
    assert _started(hooks) == []
    assert redis.xadd.await_args.args[1]["_retry_agents"] == "shipping"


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
