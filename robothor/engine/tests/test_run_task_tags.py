"""A run's outcome merges into its task's tags; it never replaces them.

A task created by a person or another agent carries tags that mean something
to them (an area, a case key, ``escalation``). When a run started for that
task failed, finalisation wrote ``tags=[agent_id, "failed", status]``, which
replaced every existing tag and, for a failed run, wrote ``failed`` twice.
"""

from __future__ import annotations

from typing import Any

import pytest

from robothor.engine.models import AgentRun, RunStatus
from robothor.engine.run_finalizer import RunFinalizationMixin

TASK_ID = "task-tags-1"
ORIGINAL = ["escalation", "billing", "case-42"]


@pytest.fixture
def task_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """An in-memory task row that get_task reads and update_task writes."""
    store: dict[str, Any] = {
        "id": TASK_ID,
        "status": "IN_PROGRESS",
        "tags": list(ORIGINAL),
        "assigned_to_agent": "helper",
        "person_id": "person-1",
        "updates": [],
    }

    def get_task(task_id: str, tenant_id: str = "default", **_: Any) -> dict[str, Any] | None:
        return dict(store) if task_id == TASK_ID else None

    def update_task(task_id: str, **fields: Any) -> bool:
        """Tags as the DAL edits them: ``tags`` / ``add_tags`` / ``remove_tags``."""
        from robothor.crm.task_tags import apply_tag_edit

        store["updates"].append(fields)
        if any(fields.get(k) is not None for k in ("tags", "add_tags", "remove_tags")):
            store["tags"] = apply_tag_edit(
                store["tags"],
                tags=fields.get("tags"),
                add=fields.get("add_tags"),
                remove=fields.get("remove_tags"),
            ).tags
        skip = ("tenant_id", "tags", "add_tags", "remove_tags")
        store.update({k: v for k, v in fields.items() if k not in skip and v is not None})
        return True

    monkeypatch.setattr("robothor.crm.dal.get_task", get_task)
    monkeypatch.setattr("robothor.crm.dal.update_task", update_task)
    monkeypatch.setattr(
        "robothor.crm.dal.resolve_task",
        lambda task_id, **kw: store["updates"].append({"resolved": True, **kw}) or True,
    )
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: "off")
    return store


def _finalise(status: RunStatus) -> None:
    run = AgentRun(agent_id="worker", task_id=TASK_ID, tenant_id="test-tenant", status=status)
    RunFinalizationMixin._update_task_for_run(run)


@pytest.mark.parametrize(
    ("status", "status_tags"),
    [
        (RunStatus.FAILED, ["failed"]),
        (RunStatus.TIMEOUT, ["failed", "timeout"]),
    ],
)
def test_unsuccessful_run_keeps_existing_tags_and_adds_its_own_once(
    task_store, status, status_tags
):
    _finalise(status)

    tags = task_store["tags"]
    assert tags[: len(ORIGINAL)] == ORIGINAL
    assert set(tags) == {*ORIGINAL, "worker", *status_tags}
    assert len(tags) == len(set(tags)), f"duplicate tags: {tags}"
    assert task_store["status"] == "TODO"


def test_a_second_failed_run_does_not_add_the_status_tag_again(task_store):
    _finalise(RunStatus.FAILED)
    after_first = list(task_store["tags"])
    _finalise(RunStatus.FAILED)

    assert task_store["tags"] == after_first
    assert task_store["tags"].count("failed") == 1


def test_unsuccessful_run_leaves_other_caller_fields_alone(task_store):
    _finalise(RunStatus.FAILED)

    written = {k for update in task_store["updates"] for k in update}
    assert written <= {"status", "add_tags", "tenant_id", "changed_by"}
    assert task_store["assigned_to_agent"] == "helper"
    assert task_store["person_id"] == "person-1"


def test_tags_already_present_are_not_duplicated(task_store):
    task_store["tags"] = ["worker", "failed", "billing"]
    _finalise(RunStatus.FAILED)

    assert task_store["tags"] == ["worker", "failed", "billing"]


def test_successful_run_does_not_touch_tags(task_store):
    _finalise(RunStatus.COMPLETED)

    assert task_store["tags"] == ORIGINAL
    assert all("tags" not in update for update in task_store["updates"])
    assert any(update.get("resolved") for update in task_store["updates"])


def test_unreadable_task_is_still_reopened_without_touching_tags(task_store, monkeypatch):
    def broken_read(*_: Any, **__: Any) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("robothor.crm.dal.get_task", broken_read)
    _finalise(RunStatus.FAILED)

    assert task_store["status"] == "TODO"
    assert task_store["tags"] == ORIGINAL
    assert all("tags" not in update for update in task_store["updates"])


@pytest.mark.parametrize("current_status", ["IN_PROGRESS", "REVIEW", "DONE"])
def test_cancelled_run_merges_its_tag_but_leaves_the_task_status_alone(task_store, current_status):
    """A cancel is a restart, an operator stop or a budget kill: not a re-open."""
    task_store["status"] = current_status
    _finalise(RunStatus.CANCELLED)

    tags = task_store["tags"]
    assert tags[: len(ORIGINAL)] == ORIGINAL
    assert set(tags) == {*ORIGINAL, "worker", "cancelled"}
    assert len(tags) == len(set(tags))
    assert task_store["status"] == current_status
    assert all("status" not in update for update in task_store["updates"])


def test_a_second_cancelled_run_adds_nothing(task_store):
    _finalise(RunStatus.CANCELLED)
    after_first = list(task_store["tags"])
    _finalise(RunStatus.CANCELLED)

    assert task_store["tags"] == after_first


def test_cancelled_run_on_an_unreadable_task_writes_nothing(task_store, monkeypatch):
    def broken_read(*_: Any, **__: Any) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("robothor.crm.dal.get_task", broken_read)
    _finalise(RunStatus.CANCELLED)

    assert task_store["updates"] == []


def test_timed_out_run_on_a_done_task_leaves_it_done_and_only_adds_tags(task_store):
    """A late timeout must not re-open work that is already finished."""
    task_store["status"] = "DONE"
    _finalise(RunStatus.TIMEOUT)

    assert task_store["status"] == "DONE"
    assert all("status" not in update for update in task_store["updates"])
    assert task_store["tags"] == [*ORIGINAL, "worker", "failed", "timeout"]


def test_failed_run_reopens_an_in_progress_task_with_the_agent_as_changed_by(monkeypatch):
    """The re-open goes through the real DAL and its history row names the agent."""
    from unittest.mock import MagicMock

    cur = MagicMock()
    cur.fetchone.return_value = {"status": "IN_PROGRESS"}
    cur.rowcount = 1
    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)

    monkeypatch.setattr(
        "robothor.crm.dal.get_task",
        lambda task_id, **_: {"id": task_id, "status": "IN_PROGRESS", "tags": list(ORIGINAL)},
    )
    monkeypatch.setattr("robothor.crm.dal.get_connection", lambda: conn)
    monkeypatch.setattr("robothor.crm.dal._safe_audit", lambda *a, **k: None)
    monkeypatch.setattr("robothor.crm.dal._publish_room_task", lambda *a, **k: None)

    _finalise(RunStatus.FAILED)

    updates = [c.args for c in cur.execute.call_args_list if "UPDATE crm_tasks" in c.args[0]]
    assert updates and "TODO" in updates[0][1]
    history = [c.args for c in cur.execute.call_args_list if "crm_task_history" in c.args[0]]
    assert len(history) == 1
    _id, task_id, from_status, to_status, changed_by, *_ = history[0][1]
    assert (task_id, from_status, to_status) == (TASK_ID, "IN_PROGRESS", "TODO")
    assert changed_by == "worker"
