"""Schedule consumers may act only after the matching run is durable."""

import asyncio
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from robothor.engine import chat_store, scheduler, tracking
from robothor.engine.models import AgentConfig, AgentRun, RunStatus, TriggerType
from robothor.engine.runtime.current import runtime_entrypoint
from robothor.engine.task_registry import get_task_registry


@pytest.fixture
def schedule(monkeypatch, engine_config):
    run = AgentRun(
        agent_id="worker",
        tenant_id=engine_config.tenant_id,
        trigger_type=TriggerType.CRON,
        status=RunStatus.COMPLETED,
        output_text="Result\nThe check passed.",
        attachments=["report"],
    )

    class Worker:
        config = engine_config

        @runtime_entrypoint
        async def execute(self, agent_id, message, trigger_type, **kwargs):
            return run

    runner = Worker()
    cron = scheduler.CronScheduler(engine_config, runner)
    agent = AgentConfig(id=run.agent_id, name="Worker", session_target="persistent")
    cron._build_payload = lambda _: "Check the record"
    cron._next_error_count = lambda _: 1
    cron._run_agent = AsyncMock()
    saved = {
        "status": "completed",
        "output_text": run.output_text,
        "tenant_id": run.tenant_id,
        "agent_id": run.agent_id,
        "id": run.id,
    }
    loop_thread = threading.get_ident()

    def read(run_id, *, tenant_id):
        assert threading.get_ident() != loop_thread
        assert tenant_id == run.tenant_id and run_id == run.id
        return saved

    sinks = Mock()
    sinks.delivery = AsyncMock()
    monkeypatch.setattr(tracking, "get_run", read)
    monkeypatch.setattr(chat_store, "load_session", lambda *a, **k: None)
    monkeypatch.setattr(chat_store, "save_exchange", sinks.history)
    monkeypatch.setattr(scheduler, "deliver", sinks.delivery)
    monkeypatch.setattr(scheduler, "update_schedule_state", sinks.schedule)
    monkeypatch.setattr(scheduler, "record_scheduled_run", sinks.outcome)

    async def execute():
        return await cron._execute_and_deliver(
            run.agent_id, run.agent_id, agent, "scheduled", downstream_agents=["next"]
        )

    return cron, execute, run, saved, sinks


async def test_only_the_scheduled_runs_own_save_blocks_publication(schedule):
    cron, execute, run, _, sinks = schedule
    registry = get_task_registry()
    gate = asyncio.Event()
    other = registry.spawn(asyncio.Event().wait(), name="persist-run:unrelated")
    writer = registry.spawn(gate.wait(), name=f"persist-run:{run.id}")
    job = asyncio.create_task(execute())
    try:
        await asyncio.wait({job}, timeout=0.15)
        assert not job.done()
        sinks.history.assert_not_called()
        sinks.schedule.assert_not_called()
        sinks.delivery.assert_not_awaited()
        gate.set()
        assert await asyncio.wait_for(job, timeout=2) is run
        await asyncio.sleep(0)
        assert not other.done()
        sinks.history.assert_called_once()
        sinks.delivery.assert_awaited_once()
        assert sinks.schedule.call_args.kwargs["last_status"] == "completed"
        cron._run_agent.assert_awaited_once_with("next")
    finally:
        gate.set()
        other.cancel()
        await asyncio.gather(other, writer, job, return_exceptions=True)


@pytest.mark.parametrize(
    "missing", ["write", "status", "output", "lookup", "tenant_id", "agent_id", "id"]
)
async def test_no_success_or_follow_on_job_without_saved_outcome(schedule, missing, monkeypatch):
    cron, execute, run, saved, sinks = schedule
    if missing == "write":
        monkeypatch.setattr(tracking, "get_run", lambda *a, **k: None)
    elif missing in {"tenant_id", "agent_id", "id"}:
        saved[missing] = "someone-else"
    elif missing == "status":
        saved["status"] = "running"
    elif missing == "output":
        saved["output_text"] = "Another answer"
    else:
        monkeypatch.setattr(tracking, "get_run", Mock(side_effect=OSError("private detail")))
    run.outcome_assessment = "successful"
    result = await execute()
    await asyncio.sleep(0)
    assert result.id == run.id and result.status == RunStatus.FAILED
    assert not result.output_text and not result.attachments
    assert result.outcome_assessment != "successful"
    assert "reconcile" in result.error_message.lower()
    assert "private detail" not in result.error_message
    assert run.status == RunStatus.COMPLETED and run.output_text == "Result\nThe check passed."
    sinks.history.assert_not_called()
    sinks.delivery.assert_awaited_once()
    assert sinks.delivery.call_args.args[1] is result
    assert sinks.schedule.call_args.kwargs["last_status"] == "failed"
    cron._run_agent.assert_not_called()


async def test_cancelling_the_schedule_does_not_cancel_its_save(schedule):
    cron, execute, run, _, sinks = schedule
    gate = asyncio.Event()
    writer = get_task_registry().spawn(gate.wait(), name=f"persist-run:{run.id}")
    job = asyncio.create_task(execute())
    try:
        await asyncio.wait({job}, timeout=0.15)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not writer.done()
        sinks.history.assert_not_called()
        sinks.delivery.assert_not_awaited()
        sinks.schedule.assert_not_called()
        cron._run_agent.assert_not_called()
    finally:
        gate.set()
        await asyncio.gather(job, writer, return_exceptions=True)


@pytest.mark.parametrize("saved", [False, True, "error"])
def test_scheduled_task_finalization_requires_a_successful_run_write(monkeypatch, saved):
    from robothor.engine import run_finalizer

    finalizer = run_finalizer.RunFinalizationMixin()
    run = AgentRun(
        task_id="assigned",
        agent_id="worker",
        trigger_type=TriggerType.CRON,
        status=RunStatus.COMPLETED,
        output_text="Report created.",
    )
    publish = Mock()
    write = Mock(side_effect=OSError()) if saved == "error" else Mock(return_value=saved)
    monkeypatch.setattr(run_finalizer, "update_run", write)
    monkeypatch.setattr(finalizer, "_update_task_for_run", publish)
    finalizer._persist_run_sync(run)
    write.assert_called_once()
    if saved is True:
        publish.assert_called_once_with(run)
    else:
        publish.assert_not_called()


async def test_user_schedule_holds_its_slot_until_the_run_write_finishes(schedule, monkeypatch):
    cron, _, run, _, _ = schedule
    release = AsyncMock()
    monkeypatch.setattr(scheduler, "try_acquire", AsyncMock(return_value=True))
    monkeypatch.setattr(scheduler, "release", release)
    gate = asyncio.Event()
    writer = get_task_registry().spawn(gate.wait(), name=f"persist-run:{run.id}")
    job = asyncio.create_task(cron._run_user_cronjob(run.agent_id, "Check", "scheduled"))
    try:
        await asyncio.wait({job}, timeout=0.15)
        assert not job.done()
        release.assert_not_awaited()
    finally:
        gate.set()
        await asyncio.gather(writer, job, return_exceptions=True)
    await job
    release.assert_awaited_once_with(run.agent_id)
