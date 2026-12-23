"""The schedule a workflow runs on: the one in its file, or the one an admin set in its place."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from robothor.engine import leader
from robothor.engine import workflow_schedule as schedules
from robothor.engine.config import EngineConfig
from robothor.engine.manifest_store import ManifestError
from robothor.engine.models import RunStatus
from robothor.engine.scheduler import CronScheduler
from robothor.engine.workflow import WorkflowEngine
from robothor.goals.controller import GoalController

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

WF = "nightly-report"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
SHIPPED = {"type": "cron", "cron": "0 6 * * *", "timezone": "America/New_York"}
NINE = {**SHIPPED, "cron": "15 9 * * *"}


def _text(*triggers: dict[str, Any], workflow_id: str = WF) -> str:
    steps = [{"id": "s", "type": "noop"}]
    return yaml.safe_dump({"id": workflow_id, "triggers": list(triggers), "steps": steps})


def _ship(workspace: Path, *triggers: dict[str, Any], workflow_id: str = WF) -> None:
    path = workspace / "docs" / "workflows" / f"{workflow_id}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_text(*triggers, workflow_id=workflow_id))


async def _edit(cron: CronScheduler, *triggers: dict[str, Any]) -> None:
    """An admin saves the workflow's text with these triggers instead."""
    await cron.workflow_engine.texts.save(WF, _text(*triggers), ALICE, scheduler=cron)


async def _start(workspace: Path) -> CronScheduler:
    """The scheduler as an engine's start leaves it, except that no job fires by itself."""
    config = EngineConfig(
        workspace=workspace, manifest_dir=workspace / "docs" / "agents", tenant_id="test-tenant"
    )
    engine = WorkflowEngine(config, runner=MagicMock())
    engine.load_workflows(workspace / "docs" / "workflows")
    engine.execute = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            status=RunStatus.COMPLETED, duration_ms=1, error_message=None, total_cost_usd=0.0
        )
    )
    cron = CronScheduler(config, MagicMock(), workflow_engine=engine)
    await cron._register_workflow_cron_jobs()
    cron.scheduler.start(paused=True)
    return cron


def _fires(cron: CronScheduler, workflow_id: str = WF) -> list[tuple[str, str]]:
    """Each job of the workflow: the local time and the zone it next fires at."""
    return [
        (f"{job.next_run_time:%H:%M}", str(job.next_run_time.tzinfo))
        for job in cron.scheduler.get_jobs()
        if tuple(job.args) == (workflow_id,)
    ]


async def _fire(cron: CronScheduler, workflow_id: str = WF) -> None:
    """What the scheduler does when the job's time has come."""
    job = cron.scheduler.get_job(f"workflow:{workflow_id}")
    await job.func(*job.args)


async def _until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not done():
            await asyncio.sleep(0.01)


@pytest.fixture
async def cron(tmp_path):
    _ship(tmp_path, SHIPPED)
    started = await _start(tmp_path)
    yield started
    if started.scheduler.running:
        started.scheduler.shutdown(wait=False)


@pytest.fixture
def ha(monkeypatch):
    """Two replicas share a workspace; this one is the leader unless a test says otherwise."""
    monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
    monkeypatch.setattr(schedules, "HA_RECHECK_SECONDS", 0.02)
    elector = MagicMock(is_leader=MagicMock(return_value=True))
    monkeypatch.setattr(leader, "_elector", elector)
    return elector


@pytest.mark.asyncio
class TestReschedule:
    async def test_it_fires_at_the_new_time_and_not_at_the_old_one(self, cron):
        assert _fires(cron) == [("06:00", "America/New_York")]
        saved = await schedules.reschedule(cron, WF, "30 14 * * *", "Europe/London", ALICE)
        assert (saved.cron, saved.timezone, saved.by) == ("30 14 * * *", "Europe/London", ALICE)
        assert _fires(cron) == [("14:30", "Europe/London")]
        await _fire(cron)
        cron.workflow_engine.execute.assert_awaited_once()
        assert cron.workflow_engine.execute.await_args.kwargs["trigger_type"] == "cron"

    async def test_a_restart_and_a_newer_shipped_file_keep_it(self, cron, tmp_path):
        await schedules.reschedule(cron, WF, "30 14 * * *", "Europe/London", ALICE)
        _ship(tmp_path, {**SHIPPED, "cron": "0 5 * * *"})
        again = await _start(tmp_path)
        assert _fires(again) == [("14:30", "Europe/London")]

    async def test_going_back_puts_the_shipped_schedule_in_force(self, cron, tmp_path):
        await schedules.reschedule(cron, WF, "30 14 * * *", "Europe/London", ALICE)
        assert (await schedules.use_shipped(cron, WF)).cron == "30 14 * * *"
        assert _fires(cron) == [("06:00", "America/New_York")]
        assert _fires(await _start(tmp_path)) == [("06:00", "America/New_York")]
        assert await schedules.use_shipped(cron, WF) is None

    async def test_one_schedule_takes_the_place_of_several(self, cron, tmp_path):
        """A workflow has one job, so of several shipped schedules one runs at most."""
        engine = cron.workflow_engine
        engine.get_workflow(WF).triggers.append(engine.get_workflow(WF).triggers[0])
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        assert _fires(cron) == [("14:30", "UTC")]
        assert [t.cron for _, t in engine.get_workflows_for_cron()] == ["30 14 * * *"]

    async def test_a_workflow_whose_own_schedule_never_registered_can_be_given_a_working_one(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("robothor.engine.alerts.alert", AsyncMock())
        _ship(tmp_path, {**SHIPPED, "cron": "not a cron"})
        cron = await _start(tmp_path)
        assert _fires(cron) == []
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        assert _fires(cron) == [("14:30", "UTC")]

    async def test_the_triggers_in_force_name_the_schedule_that_runs(self, cron):
        engine = cron.workflow_engine
        wf = engine.get_workflow(WF)
        assert [t.cron for t in engine.triggers(wf)] == ["0 6 * * *"]
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        assert [(t.cron, t.timezone) for t in engine.triggers(wf)] == [("30 14 * * *", "UTC")]
        assert wf.triggers[0].cron == "0 6 * * *", "the shipped definition stays as it is"

    async def test_it_says_when_it_runs_next(self, cron):
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        at = schedules.next_run(cron, WF)
        assert isinstance(at, datetime)
        assert f"{at:%H:%M}" == "14:30"
        assert schedules.next_run(cron, "another-flow") is None


@pytest.mark.asyncio
class TestRefused:
    async def test_a_schedule_that_cannot_run_changes_nothing(self, cron):
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 25 * * *", "UTC", ALICE)
        assert refused.value.status_code == 422
        assert _fires(cron) == [("06:00", "America/New_York")]

    async def test_an_unknown_workflow(self, cron):
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, "another-flow", "0 7 * * *", "UTC", ALICE)
        assert refused.value.status_code == 404

    async def test_a_workflow_without_a_schedule_is_not_given_one(self, tmp_path):
        _ship(tmp_path, {"type": "hook", "stream": "example", "event_type": "order.created"})
        cron = await _start(tmp_path)
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 7 * * *", "UTC", ALICE)
        assert refused.value.status_code == 409
        assert "schedule" in str(refused.value.detail)
        assert _fires(cron) == []
        assert not (tmp_path / "brain").exists()

    async def test_a_schedule_the_deployment_manages(self, cron, tmp_path):
        """``FleetSchedules`` verifies the job it made; another trigger would stop it."""
        job = cron.scheduler.get_job(f"workflow:{WF}")
        job.modify(func=AsyncMock())
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 7 * * *", "UTC", ALICE)
        assert refused.value.status_code == 409
        assert _fires(cron) == [("06:00", "America/New_York")]
        assert not (tmp_path / "brain").exists()

    async def test_an_engine_without_a_scheduler(self, monkeypatch):
        monkeypatch.setattr("robothor.engine.daemon._ACTIVE_SCHEDULER", None)
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(None, WF, "0 7 * * *", "UTC", ALICE)
        assert refused.value.status_code == 503

    async def test_going_back_to_a_schedule_that_cannot_run(self, tmp_path, monkeypatch):
        monkeypatch.setattr("robothor.engine.alerts.alert", AsyncMock())
        _ship(tmp_path, {**SHIPPED, "cron": "not a cron"})
        cron = await _start(tmp_path)
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        with pytest.raises(ManifestError) as refused:
            await schedules.use_shipped(cron, WF)
        assert refused.value.status_code == 422
        assert _fires(cron) == [("14:30", "UTC")]
        assert _fires(await _start(tmp_path)) == [("14:30", "UTC")]


@pytest.mark.asyncio
class TestAnEditedText:
    """The schedule in a text an admin saved (``workflow_texts``)."""

    async def test_it_fires_at_the_time_in_the_new_text(self, cron, tmp_path):
        await _edit(cron, NINE)
        assert _fires(cron) == [("09:15", "America/New_York")]
        assert _fires(await _start(tmp_path)) == [("09:15", "America/New_York")]
        await _fire(cron)
        cron.workflow_engine.execute.assert_awaited_once()
        await cron.workflow_engine.texts.use_shipped(WF, BOB, scheduler=cron)
        assert _fires(cron) == [("06:00", "America/New_York")]

    async def test_a_text_without_a_schedule_ends_it(self, cron, tmp_path):
        await _edit(cron)
        assert _fires(cron) == []
        assert _fires(await _start(tmp_path)) == []
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 7 * * *", "UTC", ALICE)
        assert refused.value.status_code == 409

    async def test_a_text_can_give_a_workflow_its_first_schedule(self, tmp_path):
        _ship(tmp_path)
        cron = await _start(tmp_path)
        assert _fires(cron) == []
        await _edit(cron, NINE)
        assert _fires(cron) == [("09:15", "America/New_York")]
        await _fire(cron)
        cron.workflow_engine.execute.assert_awaited_once()

    async def test_the_schedule_set_on_the_page_goes_on(self, cron):
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE)
        await _edit(cron, NINE)
        assert _fires(cron) == [("14:30", "UTC")]
        await schedules.use_shipped(cron, WF)
        assert _fires(cron) == [("09:15", "America/New_York")], "the one in its text"

    async def test_a_schedule_opened_before_the_edit_is_not_saved_over_it(self, cron):
        opened = schedules.stamp(schedules.shipped(cron.workflow_engine.get_workflow(WF)))
        await _edit(cron, NINE)
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 7 * * *", "UTC", BOB, written_from=opened)
        assert refused.value.status_code == 409
        assert "15 9 * * *" in refused.value.detail
        assert _fires(cron) == [("09:15", "America/New_York")]

    async def test_a_schedule_saved_while_an_edit_takes_it_away_is_refused(self, cron):
        edited, refused = await asyncio.gather(
            _edit(cron),
            schedules.reschedule(cron, WF, "0 7 * * *", "UTC", BOB),
            return_exceptions=True,
        )
        assert edited is None
        assert isinstance(refused, ManifestError)
        assert refused.status_code == 409
        assert _fires(cron) == []
        assert cron.workflow_engine.edits.schedule(WF) is None

    async def test_a_workflow_the_deployment_sets_is_not_edited(self, cron, tmp_path):
        cron.scheduler.get_job(f"workflow:{WF}").modify(func=AsyncMock())
        engine = cron.workflow_engine
        for change in (_edit(cron, NINE), engine.texts.use_shipped(WF, ALICE, scheduler=cron)):
            with pytest.raises(ManifestError) as refused:
                await change
            assert refused.value.status_code == 422
            assert "deployment" in refused.value.detail
        assert (await engine.texts.document(WF, cron))["locked"] == refused.value.detail
        assert _fires(cron) == [("06:00", "America/New_York")]
        assert not (tmp_path / "brain").exists()


@pytest.mark.asyncio
class TestTwoPeopleAtOnce:
    """A change says which schedule it was made from, and never undoes another unseen."""

    async def test_a_change_made_from_a_schedule_that_is_gone(self, cron):
        opened = schedules.stamp(schedules.shipped(cron.workflow_engine.get_workflow(WF)))
        await schedules.reschedule(cron, WF, "30 14 * * *", "UTC", ALICE, written_from=opened)
        for late in (
            schedules.reschedule(cron, WF, "0 7 * * *", "UTC", BOB, written_from=opened),
            schedules.use_shipped(cron, WF, written_from=opened),
        ):
            with pytest.raises(ManifestError) as refused:
                await late
            assert refused.value.status_code == 409
            assert "30 14 * * * (UTC)" in str(refused.value.detail), "it says what it is now"
        assert _fires(cron) == [("14:30", "UTC")]
        now = schedules.stamp(cron.workflow_engine.edits.schedule(WF))
        await schedules.use_shipped(cron, WF, written_from=now)
        assert _fires(cron) == [("06:00", "America/New_York")]

    async def test_of_two_saves_from_the_same_read_one_is_kept(self, cron, tmp_path):
        opened = schedules.stamp(schedules.shipped(cron.workflow_engine.get_workflow(WF)))
        saved, refused = await asyncio.gather(
            schedules.reschedule(cron, WF, "0 7 * * *", "UTC", ALICE, written_from=opened),
            schedules.reschedule(cron, WF, "0 8 * * *", "UTC", BOB, written_from=opened),
            return_exceptions=True,
        )
        assert (saved.cron, saved.by) == ("0 7 * * *", ALICE)
        assert isinstance(refused, ManifestError)
        assert refused.status_code == 409
        assert _fires(cron) == [("07:00", "UTC")]
        assert _fires(await _start(tmp_path)) == [("07:00", "UTC")]

    async def test_a_change_made_on_another_replica_meanwhile(self, ha, cron, tmp_path):
        other = await _start(tmp_path)
        opened = schedules.stamp(schedules.shipped(cron.workflow_engine.get_workflow(WF)))
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        with pytest.raises(ManifestError) as refused:
            await schedules.reschedule(cron, WF, "0 7 * * *", "UTC", BOB, written_from=opened)
        assert refused.value.status_code == 409


@pytest.mark.asyncio
class TestMoreThanOneReplica:
    async def test_the_leader_follows_a_schedule_set_on_another_replica(self, ha, cron, tmp_path):
        other = await _start(tmp_path)
        following = schedules.start_following(cron)
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        await _until(lambda: _fires(cron) == [("14:30", "UTC")])
        await schedules.use_shipped(other, WF)
        await _until(lambda: _fires(cron) == [("06:00", "America/New_York")])
        following.cancel()

    async def test_a_workflow_whose_file_has_a_broken_schedule_holds_up_no_other(
        self, ha, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("robothor.engine.alerts.alert", AsyncMock())
        names = [f"flow-{n}" for n in range(6)]
        for name in names:
            _ship(tmp_path, SHIPPED, workflow_id=name)
        _ship(tmp_path, {**SHIPPED, "cron": "not a cron"}, workflow_id="broken-flow")
        cron, other = await _start(tmp_path), await _start(tmp_path)
        for name in names:
            await schedules.reschedule(other, name, "30 14 * * *", "UTC", ALICE)
        following = schedules.start_following(cron)
        await _until(lambda: all(_fires(cron, n) == [("14:30", "UTC")] for n in names))
        following.cancel()

    async def test_it_goes_on_following_after_a_read_that_failed(
        self, ha, cron, tmp_path, monkeypatch
    ):
        other = await _start(tmp_path)
        edits, reload = cron.workflow_engine.edits, cron.workflow_engine.edits.reload
        monkeypatch.setattr(edits, "reload", AsyncMock(side_effect=[OSError("gone"), None]))
        following = schedules.start_following(cron)
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        await _until(lambda: edits.reload.await_count == 2)
        monkeypatch.setattr(edits, "reload", reload)
        await _until(lambda: _fires(cron) == [("14:30", "UTC")])
        following.cancel()

    async def test_it_follows_from_the_scheduler_s_start_to_its_stop(self, ha, cron, tmp_path):
        other = await _start(tmp_path)
        cron.scheduler.shutdown(wait=False)
        with (
            patch("robothor.engine.scheduler.delete_stale_schedules", return_value=[]),
            patch.object(GoalController, "serve", AsyncMock()),
        ):
            running = asyncio.create_task(cron.start())
            await _until(lambda: _fires(cron) == [("06:00", "America/New_York")])
            await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
            await _until(lambda: _fires(cron) == [("14:30", "UTC")])
            await cron.stop()
            running.cancel()
        assert cron._follow_task.done()

    async def test_the_old_time_starts_nothing_once_another_replica_changed_it(
        self, ha, cron, tmp_path
    ):
        other = await _start(tmp_path)
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        await _fire(cron)  # the old time comes round before this replica has looked
        cron.workflow_engine.execute.assert_not_awaited()
        assert _fires(cron) == [("14:30", "UTC")]
        await _fire(cron)
        cron.workflow_engine.execute.assert_awaited_once()

    async def test_the_leader_follows_a_text_saved_on_another_replica(self, ha, cron, tmp_path):
        other = await _start(tmp_path)
        following = schedules.start_following(cron)
        await _edit(other, NINE)
        await _until(lambda: _fires(cron) == [("09:15", "America/New_York")])
        await _edit(other)
        await _until(lambda: _fires(cron) == [])
        await other.workflow_engine.texts.use_shipped(WF, ALICE, scheduler=other)
        await _until(lambda: _fires(cron) == [("06:00", "America/New_York")])
        following.cancel()

    async def test_the_old_time_starts_nothing_once_another_replica_changed_the_text(
        self, ha, cron, tmp_path
    ):
        other = await _start(tmp_path)
        await _edit(other, NINE)
        await _fire(cron)  # the old time comes round before this replica has looked
        cron.workflow_engine.execute.assert_not_awaited()
        assert _fires(cron) == [("09:15", "America/New_York")]

    async def test_the_old_time_starts_nothing_once_the_text_has_no_schedule(
        self, ha, cron, tmp_path
    ):
        other = await _start(tmp_path)
        job = cron.scheduler.get_job(f"workflow:{WF}")
        await _edit(other)
        for _ in ("the job is still there", "it has ended meanwhile"):
            await job.func(*job.args)
        cron.workflow_engine.execute.assert_not_awaited()
        assert _fires(cron) == []

    async def test_the_old_time_starts_nothing_although_the_list_showed_the_new_one(
        self, ha, cron, tmp_path
    ):
        """Opening the list reads the new schedule on this replica and moves no job."""
        other = await _start(tmp_path)
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        assert (await cron.workflow_engine.edits.refresh(WF)).schedule.cron == "30 14 * * *"
        await _fire(cron)
        cron.workflow_engine.execute.assert_not_awaited()
        assert _fires(cron) == [("14:30", "UTC")]

    async def test_the_old_time_starts_nothing_when_the_one_who_follows_moves_the_job(
        self, ha, cron, tmp_path, monkeypatch
    ):
        """The old time comes round while ``follow`` reads the change, so that one goes first."""
        other = await _start(tmp_path)
        await schedules.reschedule(other, WF, "30 14 * * *", "UTC", ALICE)
        edits, reading, go_on = cron.workflow_engine.edits, asyncio.Event(), asyncio.Event()

        async def reload() -> None:
            async with edits._lock:
                reading.set()
                await go_on.wait()
                await asyncio.to_thread(edits.load)

        monkeypatch.setattr(edits, "reload", reload)
        following = schedules.start_following(cron)
        await reading.wait()
        fired = asyncio.create_task(_fire(cron))
        await asyncio.sleep(0.05)  # it waits for the same lock
        go_on.set()
        await fired
        following.cancel()
        cron.workflow_engine.execute.assert_not_awaited()
        assert _fires(cron) == [("14:30", "UTC")]

    async def test_a_time_whose_job_is_gone_by_now_starts_nothing(self, ha, cron, monkeypatch):
        engine, refresh = cron.workflow_engine, cron.workflow_engine.edits.refresh

        async def it_goes(workflow_id: str) -> Any:
            engine.get_workflow(workflow_id).triggers.clear()
            cron.scheduler.remove_job(f"workflow:{workflow_id}")
            return await refresh(workflow_id)

        monkeypatch.setattr(engine.edits, "refresh", it_goes)
        await _fire(cron)
        engine.execute.assert_not_awaited()

    async def test_only_the_leader_runs_the_schedule(self, ha, cron):
        ha.is_leader.return_value = False
        await _fire(cron)
        cron.workflow_engine.execute.assert_not_awaited()

    async def test_one_replica_has_nobody_to_follow(self, cron):
        assert schedules.start_following(cron) is None
