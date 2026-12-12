"""A completed run leaves its task open when the agent said it is not done.

A completed run used to close its task ("Run completed: ...") whatever the
agent had done to it during the run. An agent that set a follow-up time on the
task, or set its status itself, was overruled: the task was DONE, so it never
came back when the follow-up time passed, and the next piece of work on the
same case found no open task and started a second one.

The rule, read at finalize time:

- the task row is already DONE or CANCELLED: the agent closed it; leave it.
- the task row has a follow-up time in the future: leave it open.
- the agent called ``update_task`` on this task during the run with a status
  other than DONE: leave it open.
- otherwise close it exactly as before.

A completed run also takes off the failure tags an earlier failed run left
(``failed``, ``agent-failed``, the agent's id, ``timeout``); every other tag
stays.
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
        "resolution": "",
        "writes": [],
    }

    def get_task(task_id: str, tenant_id: str = "default", **_: Any) -> dict[str, Any] | None:
        return {k: v for k, v in row.items() if k != "writes"} if task_id == TASK_ID else None

    def update_task(task_id: str, **fields: Any) -> bool:
        row["writes"].append({"update": fields})
        for key, value in fields.items():
            if key not in ("tenant_id", "changed_by") and value is not None:
                row[key] = list(value) if key == "tags" else value
        return True

    def resolve_task(task_id: str, resolution: str, **kw: Any) -> bool:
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
) -> AgentRun:
    run = AgentRun(
        agent_id=AGENT,
        task_id=TASK_ID,
        tenant_id="test-tenant",
        status=status,
        trigger_type=trigger,
        output_text="Handled.",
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


# ── Status the agent set itself ──


@pytest.mark.parametrize("status", ["TODO", "REVIEW", "review"])
def test_agent_handing_the_task_back_keeps_it_open(store, status):
    _finalize(steps=[_update_task_step({"id": TASK_ID, "status": status})])

    assert store["status"] != "DONE"
    assert _resolutions(store) == []


@pytest.mark.parametrize("status", ["IN_PROGRESS", "in_progress"])
def test_protocol_in_progress_alone_closes_the_task_as_today(store, status):
    """The task protocol marks a task IN_PROGRESS before working it; that is no hold."""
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


def test_retry_after_a_failed_run_closes_when_the_agent_reopens_it(store):
    """Failed run -> TODO; next run marks IN_PROGRESS per the protocol and finishes."""
    _finalize(status=RunStatus.FAILED)
    assert store["status"] == "TODO"
    store["status"] = "IN_PROGRESS"  # the agent's protocol write, applied

    _finalize(steps=[_update_task_step({"id": TASK_ID, "status": "IN_PROGRESS"})])

    assert store["status"] == "DONE"
    assert _resolutions(store) == ["Run completed: Handled."]


def test_status_set_through_the_tool_call_wrapper_counts(store):
    step = RunStep(
        step_type=StepType.TOOL_CALL,
        tool_name="tool_call",
        tool_input={
            "name": "update_task",
            "arguments": {"id": TASK_ID, "status": "REVIEW"},
        },
        tool_output={"success": True, "id": TASK_ID},
    )

    _finalize(steps=[step])

    assert _resolutions(store) == []


def test_status_set_on_another_task_does_not_hold_this_one(store):
    _finalize(steps=[_update_task_step({"id": "other-task", "status": "REVIEW"})])

    assert _resolutions(store) == ["Run completed: Handled."]


@pytest.mark.parametrize(
    "output",
    [
        {"success": False, "id": TASK_ID},
        {"success": {"error": "bad transition"}, "id": TASK_ID},
        {"error": "denied"},
    ],
)
def test_a_status_write_that_failed_does_not_hold_the_task(store, output):
    _finalize(steps=[_update_task_step({"id": TASK_ID, "status": "REVIEW"}, output)])

    assert _resolutions(store) == ["Run completed: Handled."]


def test_an_update_without_a_status_does_not_hold_the_task(store):
    _finalize(steps=[_update_task_step({"id": TASK_ID, "body": "notes"})])

    assert _resolutions(store) == ["Run completed: Handled."]


@pytest.mark.parametrize(
    ("first", "last", "held"),
    [("IN_PROGRESS", "REVIEW", True), ("REVIEW", "IN_PROGRESS", False)],
)
def test_the_last_status_the_agent_set_decides(store, first, last, held):
    steps = [
        _update_task_step({"id": TASK_ID, "status": first}),
        _update_task_step({"id": TASK_ID, "status": last}),
    ]

    _finalize(steps=steps)

    assert (_resolutions(store) == []) is held


# ── The agent closed it itself ──


@pytest.mark.parametrize("closed", ["DONE", "CANCELLED"])
def test_a_task_the_agent_closed_stays_as_the_agent_left_it(store, closed):
    store["status"] = closed
    store["resolution"] = "agent's own words"

    _finalize()

    assert store["status"] == closed
    assert store["resolution"] == "agent's own words"
    assert _resolutions(store) == []


# ── Unchanged paths ──


@pytest.mark.parametrize("status", [RunStatus.FAILED, RunStatus.TIMEOUT])
def test_failed_run_handling_is_unchanged(store, status):
    store["followUpAt"] = _iso(timedelta(hours=4))

    _finalize(status=status)

    updates = [w["update"] for w in store["writes"] if "update" in w]
    assert updates == [
        {"status": "TODO", "tags": [AGENT, "failed", status.value], "tenant_id": "test-tenant"}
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


# ── Failure tags cleared by a later completed run ──

FAILURE_LEFTOVERS = [AGENT, "failed", "timeout", "agent-failed"]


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


@pytest.mark.xfail(
    strict=True,
    reason="a failed run still replaces the task's tags; passes once it merges them",
)
def test_case_tag_survives_a_failed_run_then_a_follow_up_run(store):
    _finalize(status=RunStatus.FAILED)
    store["status"] = "IN_PROGRESS"
    store["followUpAt"] = _iso(timedelta(minutes=30))
    _finalize()

    assert "case:42" in store["tags"]
