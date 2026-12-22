"""What an admin set for a workflow: kept with the instance, in force at once and after a restart."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from robothor.engine.manifest_store import ManifestError
from robothor.engine.tests.test_offloop_sync_calls import SlowProbe, warm_executor
from robothor.engine.workflow_edits import WorkflowEdits

WF = "order-flow"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"

# What a request may put where a workflow id belongs.
NOT_IDS = ["", ".", "..", "../secrets", "a/b", "a\\b", ".hidden", "a\x00b", "a b", "a" * 200, None]


@pytest.fixture
def edits(tmp_path: Path) -> WorkflowEdits:
    return WorkflowEdits(tmp_path)


def _restarted(edits: WorkflowEdits) -> WorkflowEdits:
    again = WorkflowEdits(edits.workspace)
    again.load()
    return again


def _files(workspace: Path) -> list[Path]:
    return [p for p in (workspace / "brain" / "workflows").rglob("*") if p.is_file()]


@pytest.mark.asyncio
class TestPause:
    async def test_a_workflow_runs_until_someone_pauses_it(self, edits):
        edits.load()
        assert edits.paused(WF) is None

    async def test_a_pause_says_who_and_when(self, edits):
        mark = await edits.pause(WF, ALICE)
        assert edits.paused(WF) == mark
        assert mark.by == ALICE
        assert mark.at.endswith("+00:00")
        assert edits.paused("another-flow") is None

    async def test_pausing_a_paused_workflow_keeps_who_paused_it_first(self, edits):
        first = await edits.pause(WF, ALICE)
        assert await edits.pause(WF, BOB) == first
        assert edits.paused(WF) == first

    async def test_a_resume_says_who_and_when(self, edits):
        await edits.pause(WF, ALICE)
        mark = await edits.resume(WF, BOB)
        assert edits.paused(WF) is None
        assert edits.state(WF).resumed == mark
        assert mark.by == BOB

    async def test_resuming_a_workflow_that_runs_changes_nothing(self, edits):
        assert await edits.resume(WF, ALICE) is None
        assert edits.state(WF).resumed is None

    async def test_a_restart_reads_the_pause_and_the_resume_back(self, edits):
        await edits.pause(WF, ALICE)
        await edits.pause("another-flow", BOB)
        await edits.resume("another-flow", ALICE)
        again = _restarted(edits)
        assert again.state(WF) == edits.state(WF)
        assert again.paused(WF).by == ALICE
        assert again.paused("another-flow") is None
        assert again.state("another-flow").resumed.by == ALICE

    async def test_a_pause_that_cannot_be_read_still_holds(self, edits):
        """Nothing is lost by waiting; the page says why, and a resume mends the file."""
        await edits.pause(WF, ALICE)
        (path,) = _files(edits.workspace)
        path.write_text("{ torn")
        again = _restarted(edits)
        assert again.paused(WF) is not None
        assert "read" in again.paused(WF).reason
        await again.resume(WF, BOB)
        assert _restarted(again).paused(WF) is None

    async def test_a_waiter_goes_on_when_the_workflow_is_resumed(self, edits):
        await edits.wait_while_paused(WF)  # not paused: at once
        await edits.pause(WF, ALICE)
        waiting = [asyncio.create_task(edits.wait_while_paused(WF)) for _ in range(3)]
        await asyncio.sleep(0.05)
        assert not any(t.done() for t in waiting)
        await edits.resume(WF, ALICE)
        await asyncio.wait_for(asyncio.gather(*waiting), 5)

    async def test_a_pause_that_cannot_be_saved_is_refused(self, edits, monkeypatch):
        def full(*_: Any, **__: Any) -> None:
            raise OSError(28, "No space left on device", "/some/where")

        monkeypatch.setattr("robothor.engine.manifest_store.write_atomically", full)
        with pytest.raises(ManifestError) as refused:
            await edits.pause(WF, ALICE)
        assert "/some/where" not in str(refused.value.detail)
        assert edits.paused(WF) is None


@pytest.mark.asyncio
class TestWhereItIsKept:
    @pytest.mark.parametrize("bad", NOT_IDS)
    async def test_an_id_that_is_not_a_plain_name_is_refused(self, edits, bad):
        with pytest.raises(ManifestError) as refused:
            await edits.pause(bad, ALICE)
        assert refused.value.status_code == 422
        assert not [p for p in edits.workspace.rglob("*") if p.is_file()]

    async def test_a_linked_directory_is_not_written_through(self, edits, tmp_path_factory):
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (edits.workspace / "brain").mkdir()
        (edits.workspace / "brain" / "workflows").symlink_to(elsewhere)
        with pytest.raises(ManifestError):
            await edits.pause(WF, ALICE)
        assert list(elsewhere.iterdir()) == []

    async def test_the_shipped_files_are_not_touched(self, edits):
        shipped = edits.workspace / "docs" / "workflows" / f"{WF}.yaml"
        shipped.parent.mkdir(parents=True)
        shipped.write_text("id: order-flow\n")
        await edits.pause(WF, ALICE)
        assert shipped.read_text() == "id: order-flow\n"
        assert [p.relative_to(edits.workspace).parts[:2] for p in _files(edits.workspace)] == [
            ("brain", "workflows")
        ]

    @pytest.mark.parametrize("change", ["pause", "resume"])
    async def test_the_file_is_written_off_the_event_loop(self, edits, monkeypatch, change):
        await warm_executor()
        await edits.pause("another-flow", ALICE)
        probe = SlowProbe(asyncio.get_running_loop())
        monkeypatch.setattr("robothor.engine.manifest_store.write_atomically", probe)
        await getattr(edits, change)("another-flow" if change == "resume" else WF, ALICE)
        await probe.settle()
        probe.assert_loop_free()


@pytest.mark.asyncio
class TestMoreThanOneReplica:
    async def test_a_change_made_on_one_replica_is_read_by_the_other(self, edits, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        other = _restarted(edits)
        await edits.pause(WF, ALICE)
        assert (await other.pause_of(WF)).by == ALICE
        await other.resume(WF, BOB)
        assert await edits.pause_of(WF) is None
        assert edits.state(WF).resumed.by == BOB

    async def test_a_waiter_sees_a_resume_made_on_the_other(self, edits, monkeypatch):
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        monkeypatch.setattr("robothor.engine.workflow_edits.HA_RECHECK_SECONDS", 0.02)
        other = _restarted(edits)
        await edits.pause(WF, ALICE)
        waiting = asyncio.create_task(other.wait_while_paused(WF))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        await edits.resume(WF, ALICE)
        await asyncio.wait_for(waiting, 5)

    async def test_the_file_is_read_off_the_event_loop(self, edits, monkeypatch):
        await warm_executor()
        monkeypatch.setenv("ROBOTHOR_HA_LEADER_ENABLED", "1")
        await edits.pause(WF, ALICE)
        probe = SlowProbe(asyncio.get_running_loop(), "{}")
        monkeypatch.setattr(Path, "read_text", probe)
        await edits.pause_of(WF)
        await probe.settle()
        probe.assert_loop_free()
