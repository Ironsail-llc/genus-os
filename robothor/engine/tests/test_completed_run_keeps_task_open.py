"""A completed run leaves its task open when the agent said it is not done.

A completed run used to close its task ("Run completed: ...") whatever the
agent had done to it during the run. An agent that set a follow-up time on the
task was overruled: the task was DONE, so it never came back when the follow-up
time passed, and the next piece of work on the same case found no open task and
started a second one.

The rule, read once from the task row at finalize time:

- the task row is already DONE or CANCELLED: the agent closed it; leave it,
  and write nothing onto it.
- the run is a sub-agent's: the task is its parent's; leave it.
- the worker's checklist has pending items: leave it open, the next item
  becomes its next action.
- the task row has a follow-up time in the future: leave it open.
- otherwise close it. A status the agent wrote is not a hold. A ``TODO`` task
  is moved to ``IN_PROGRESS`` first, because the DAL resolves only
  ``IN_PROGRESS`` / ``REVIEW``, unless the task requires a human.

A completed run also takes off the failure tags an earlier failed run left
(``failed``, ``timeout``, ``cancelled``, ``agent-failed``, the agent's id);
every other tag stays.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from robothor.engine.models import AgentRun, RunStatus, RunStep, StepType, TriggerType
from robothor.engine.run_finalizer import RunFinalizationMixin

TASK_ID = "task-open-1"
AGENT = "worker"


def _iso(delta: timedelta) -> str:
    return (datetime.now(UTC) + delta).isoformat()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One task row: ``get_task`` reads it, ``update_task`` / ``resolve_task`` write it."""
    row: dict[str, Any] = {
        "id": TASK_ID,
        "status": "IN_PROGRESS",
        "tags": ["escalation", "case:42", "billing"],
        "followUpAt": None,
        "requiresHuman": False,
        "resolution": "",
        "writes": [],
        "reads": 0,
    }

    def get_task(task_id: str, tenant_id: str = "default", **_: Any) -> dict[str, Any] | None:
        row["reads"] += 1
        hidden = ("writes", "reads")
        return {k: v for k, v in row.items() if k not in hidden} if task_id == TASK_ID else None

    def update_task(task_id: str, **fields: Any) -> bool:
        row["writes"].append({"update": fields})
        for key, value in fields.items():
            if key not in ("tenant_id", "changed_by") and value is not None:
                row[key] = list(value) if key == "tags" else value
        return True

    def resolve_task(task_id: str, resolution: str, **kw: Any) -> bool | dict[str, Any]:
        # The DAL's contract: only an IN_PROGRESS or REVIEW task can be resolved.
        if row["status"] not in ("IN_PROGRESS", "REVIEW"):
            row["writes"].append({"refused": resolution})
            return {"error": f"Cannot resolve from {row['status']}", "id": task_id}
        if row["requiresHuman"]:
            row["writes"].append({"refused": resolution})
            return {"error": "Task requires human resolution", "id": task_id}
        row["writes"].append({"resolve": resolution})
        row["status"] = "DONE"
        row["resolution"] = resolution
        return True

    monkeypatch.setattr("robothor.crm.dal.get_task", get_task)
    monkeypatch.setattr("robothor.crm.dal.update_task", update_task)
    monkeypatch.setattr("robothor.crm.dal.resolve_task", resolve_task)
    monkeypatch.setattr(
        "robothor.crm.dal.set_next_action",
        lambda **kw: row["writes"].append({"next_action": kw}) or True,
    )
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: "off")
    return row


def _update_task_step(args: dict[str, Any], output: Any = None) -> RunStep:
    return RunStep(
        step_type=StepType.TOOL_CALL,
        tool_name="update_task",
        tool_input=args,
        tool_output=output if output is not None else {"success": True, "id": args.get("id")},
    )


def _finalize(
    status: RunStatus = RunStatus.COMPLETED,
    steps: list[RunStep] | None = None,
    trigger: TriggerType = TriggerType.HOOK,
    parent_run_id: str | None = None,
    pending: list[str] | None = None,
) -> AgentRun:
    run = AgentRun(
        agent_id=AGENT,
        task_id=TASK_ID,
        tenant_id="test-tenant",
        status=status,
        trigger_type=trigger,
        output_text="Handled.",
        parent_run_id=parent_run_id,
        pending_task_items=list(pending or []),
    )
    run.steps = list(steps or [])
    RunFinalizationMixin._update_task_for_run(run)
    return run


def _resolutions(row: dict[str, Any]) -> list[str]:
    return [w["resolve"] for w in row["writes"] if "resolve" in w]


# ── Follow-up time ──


def test_future_follow_up_set_in_the_run_keeps_the_task_open(store):
    follow_up = _iso(timedelta(hours=4))
    store["followUpAt"] = follow_up  # what the agent's update_task wrote

    _finalize(steps=[_update_task_step({"id": TASK_ID, "followUpAt": follow_up})])

    assert store["status"] == "IN_PROGRESS"
    assert _resolutions(store) == []
    assert store["followUpAt"] == follow_up


def test_no_follow_up_closes_the_task_as_today(store):
    _finalize()

    assert store["status"] == "DONE"
    assert _resolutions(store) == ["Run completed: Handled."]


def test_follow_up_in_the_past_closes_the_task_as_today(store):
    store["followUpAt"] = _iso(-timedelta(minutes=5))

    _finalize()

    assert store["status"] == "DONE"
    assert _resolutions(store) == ["Run completed: Handled."]


def test_naive_future_follow_up_is_read_as_utc(store):
    store["followUpAt"] = (datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None).isoformat()

    _finalize()

    assert store["status"] == "IN_PROGRESS"


def test_unparseable_follow_up_closes_as_today(store):
    store["followUpAt"] = "not a time"

    _finalize()

    assert store["status"] == "DONE"


@pytest.mark.parametrize("mode", ["off", "observe", "alert", "enforce"])
def test_future_follow_up_holds_in_every_verification_mode(store, monkeypatch, mode):
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: mode)
    store["followUpAt"] = _iso(timedelta(days=1))

    _finalize()

    assert store["status"] == "IN_PROGRESS"
    assert _resolutions(store) == []


# ── A status write is not a hold: only a future follow-up is ──


@pytest.mark.parametrize("status", ["TODO", "REVIEW", "IN_PROGRESS"])
def test_status_write_without_a_follow_up_closes_the_task(store, status):
    store["status"] = status  # what the agent's update_task wrote
    _finalize(steps=[_update_task_step({"id": TASK_ID, "status": status})])

    assert store["status"] == "DONE"
    assert _resolutions(store) == ["Run completed: Handled."]


def test_in_progress_with_a_future_follow_up_keeps_the_task_open(store):
    follow_up = _iso(timedelta(hours=1))
    store["followUpAt"] = follow_up

    _finalize(
        steps=[_update_task_step({"id": TASK_ID, "status": "IN_PROGRESS", "followUpAt": follow_up})]
    )

    assert store["status"] == "IN_PROGRESS"
    assert _resolutions(store) == []


@pytest.mark.parametrize("now_value", [None, "past"])
def test_follow_up_set_in_the_run_but_gone_by_finalize_closes(store, now_value):
    """Set in the future during the run, then cleared or passed: the row decides."""
    set_then = _iso(timedelta(hours=1))
    store["followUpAt"] = None if now_value is None else _iso(-timedelta(seconds=1))

    _finalize(steps=[_update_task_step({"id": TASK_ID, "followUpAt": set_then})])

    assert store["status"] == "DONE"


# ── A task in TODO (assigned, or re-opened by a failed run) ──


@pytest.mark.parametrize("mode", ["off", "observe", "alert", "enforce"])
@pytest.mark.parametrize("trigger", [TriggerType.HOOK, TriggerType.EVENT])
def test_untouched_todo_task_is_closed(store, monkeypatch, mode, trigger):
    """The DAL resolves only IN_PROGRESS / REVIEW; the finalizer moves TODO first."""
    monkeypatch.setattr("robothor.engine.feature_flags.run_verification_mode", lambda: mode)
    store["status"] = "TODO"

    _finalize(trigger=trigger)

    assert store["status"] == "DONE"
    assert len(_resolutions(store)) == 1


def test_todo_task_with_a_future_follow_up_stays_todo(store):
    store["status"] = "TODO"
    store["followUpAt"] = _iso(timedelta(hours=1))

    _finalize()

    assert store["status"] == "TODO"
    assert _resolutions(store) == []


def test_retry_after_a_failed_run_closes_without_the_agent_touching_it(store):
    _finalize(status=RunStatus.FAILED)
    assert store["status"] == "TODO"

    _finalize()

    assert store["status"] == "DONE"
    assert _resolutions(store) == ["Run completed: Handled."]


def test_a_todo_task_that_requires_a_human_is_not_moved(store):
    """The resolve is refused for it, so moving it would strand it IN_PROGRESS."""
    store["status"] = "TODO"
    store["requiresHuman"] = True

    _finalize()

    assert store["status"] == "TODO"
    assert all("status" not in w.get("update", {}) for w in store["writes"])


def test_the_task_is_read_once_per_closure(store):
    store["tags"] = ["case:42", AGENT, "failed"]
    store["status"] = "TODO"

    _finalize()

    assert store["reads"] == 1
    assert store["status"] == "DONE"


# ── A sub-agent run works on its parent's task ──


@pytest.mark.parametrize("status", ["TODO", "IN_PROGRESS"])
def test_a_sub_agent_run_does_not_close_its_parents_task(store, status):
    store["status"] = status

    _finalize(parent_run_id="parent-run-1", pending=["Check reply"])

    assert store["status"] == status
    assert _resolutions(store) == []
    assert store["writes"] == []


# ── The agent closed it itself ──


@pytest.mark.parametrize("closed", ["DONE", "CANCELLED"])
def test_a_task_the_agent_closed_stays_as_the_agent_left_it(store, closed):
    store["status"] = closed
    store["resolution"] = "agent's own words"

    _finalize()

    assert store["status"] == closed
    assert store["resolution"] == "agent's own words"
    assert _resolutions(store) == []


@pytest.mark.parametrize("closed", ["DONE", "CANCELLED"])
def test_a_closed_task_gets_no_next_action_from_a_pending_checklist(store, closed):
    store["status"] = closed

    _finalize(pending=["Check reply"])

    assert not any("next_action" in w for w in store["writes"])
    assert store["status"] == closed


# ── Unchanged paths ──


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.TIMEOUT])
def test_failed_run_handling_is_unchanged(store, status):
    store["followUpAt"] = _iso(timedelta(hours=4))

    _finalize(status=status)

    updates = [w["update"] for w in store["writes"] if "update" in w]
    # The outcome tags are merged into the task's own (task-tags-merged branch).
    merged = list(
        dict.fromkeys(["escalation", "case:42", "billing", AGENT, "failed", status.value])
    )
    assert updates == [
        {"status": "TODO", "tags": merged, "changed_by": AGENT, "tenant_id": "test-tenant"}
    ]
    assert _resolutions(store) == []


def test_unreadable_task_closes_as_today(store, monkeypatch):
    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("robothor.crm.dal.get_task", broken)

    _finalize(steps=[_update_task_step({"id": TASK_ID, "status": "REVIEW"})])

    assert _resolutions(store) == ["Run completed: Handled."]


def test_pending_checklist_still_keeps_the_task_open(store):
    run = AgentRun(
        agent_id=AGENT,
        task_id=TASK_ID,
        tenant_id="test-tenant",
        status=RunStatus.COMPLETED,
        pending_task_items=["Check reply"],
    )
    RunFinalizationMixin._update_task_for_run(run)

    assert _resolutions(store) == []
    assert any("next_action" in w for w in store["writes"])


@pytest.mark.parametrize("status", [RunStatus.COMPLETED, RunStatus.FAILED])
def test_a_run_without_a_task_id_touches_no_task(store, status):
    """A run that carries no task (an event-started run, say) reads and writes nothing."""
    run = AgentRun(agent_id=AGENT, tenant_id="test-tenant", status=status, output_text="x")
    RunFinalizationMixin._update_task_for_run(run)

    assert store["reads"] == 0
    assert store["writes"] == []


# ── Failure tags cleared by a later completed run ──

FAILURE_LEFTOVERS = [AGENT, "failed", "timeout", "cancelled", "agent-failed"]


@pytest.mark.parametrize("trigger", [TriggerType.HOOK, TriggerType.EVENT])
def test_completed_run_removes_the_failure_tags_together(store, trigger):
    store["tags"] = ["escalation", "case:42", *FAILURE_LEFTOVERS, "billing"]

    _finalize(trigger=trigger)

    assert store["tags"] == ["escalation", "case:42", "billing"]


def test_failure_tags_are_cleared_even_when_the_task_stays_open(store):
    store["tags"] = ["case:42", AGENT, "failed"]
    store["followUpAt"] = _iso(timedelta(hours=2))

    _finalize()

    assert store["tags"] == ["case:42"]
    assert store["status"] == "IN_PROGRESS"


def test_no_failure_marker_means_no_tag_write(store):
    store["tags"] = [AGENT, "scheduled", "auto"]

    _finalize()

    assert store["tags"] == [AGENT, "scheduled", "auto"]
    assert all("tags" not in w.get("update", {}) for w in store["writes"])


def test_another_agents_tag_is_kept(store):
    store["tags"] = ["case:42", "other-agent", "failed"]

    _finalize()

    assert store["tags"] == ["case:42", "other-agent"]


# ── The chain: follow-up inside an assigned run ──


def test_follow_up_chain_keeps_one_open_task_for_the_case(store):
    """Fail, then a run that sets a follow-up: one open task, clean tags, still due.

    The pieces that start the agent when the time passes (``task.due``) and
    that look a case key up when it escalates again are not in this module;
    what they need from the finalizer is that the task is still open, still
    carries its follow-up time, and is the only task. Whether its ``case:`` tag
    survives the failed run is the failed branch's business: see the next test.
    """
    _finalize(status=RunStatus.FAILED)
    assert store["status"] == "TODO"

    follow_up = _iso(timedelta(minutes=30))
    store["status"] = "IN_PROGRESS"
    store["followUpAt"] = follow_up
    _finalize(
        steps=[_update_task_step({"id": TASK_ID, "status": "IN_PROGRESS", "followUpAt": follow_up})]
    )

    assert store["status"] in ("TODO", "IN_PROGRESS", "REVIEW")  # open: a due sweep can pick it
    assert store["followUpAt"] == follow_up
    assert not {"failed", AGENT} & set(store["tags"])
    assert _resolutions(store) == []


def test_case_tag_survives_a_failed_run_then_a_follow_up_run(store):
    _finalize(status=RunStatus.FAILED)
    store["status"] = "IN_PROGRESS"
    store["followUpAt"] = _iso(timedelta(minutes=30))
    _finalize()

    assert "case:42" in store["tags"]
