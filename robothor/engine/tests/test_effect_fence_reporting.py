# ruff: noqa: F811 - pytest fixtures arrive as parameters named like their imports
"""An unknown write no longer blocks the agent from reporting it.

When a write ends with an unknown outcome, every later write in the same
request waits (the request-wide fence): the agent must not route around an
action it lost track of. Notifying another agent about it is not that action.
A reporting tool (``effects.REPORTING_TOOLS``: ``escalate_case``,
``send_notification``) is
exempt from the request-wide and goal-wide fence for other tools' unknown
writes only; its own unknown calls, the identical call and the same-target
fence still hold it, and nothing changes for any other tool.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from robothor.engine.runtime import effects
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)

WRITE = "org_tool_write"
REPORT = "send_notification"


def _write(**over: Any) -> dict[str, Any]:
    return {"tenant": "child-a", "tool": "example_write", "args": {"id": "rec-1"}, **over}


def _escalation(**over: Any) -> dict[str, Any]:
    return {"summary": "A write may have run", "case": {"record": "rec-1"}, **over}


def _notification(**over: Any) -> dict[str, Any]:
    return {"toAgent": "main", "subject": "A write may have run", "body": "check rec-1", **over}


def _uncertain(ctx: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    row = effects.begin(ctx, "worker", "example-agent", tool, args)
    assert effects.mark_dispatched(ctx, row["id"], "worker")
    assert effects.finish(ctx, row["id"], "worker", uncertain=True)
    return row


def _begin(ctx: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return effects.begin(ctx, "worker", "example-agent", tool, args)


def test_the_reporting_tools_are_a_core_list():
    assert frozenset({"escalate_case", REPORT}) == effects.REPORTING_TOOLS
    assert WRITE not in effects.REPORTING_TOOLS
    assert "create_task" not in effects.REPORTING_TOOLS


def test_a_plugin_declaring_reporting_is_refused_at_load() -> None:
    from robothor.plugins.loader import _effect_specs

    refused = _effect_specs({"example_write": {"reporting": True}}, {"example_write"})
    assert isinstance(refused, str) and "refused" in refused


def test_reporting_an_unknown_write_in_the_same_request_goes_through(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, WRITE, _write())
    assert _begin(ctx, "escalate_case", _escalation())["state"] == "prepared"
    assert _begin(ctx, REPORT, _notification())["state"] == "prepared"


def test_a_reworded_escalation_after_an_unknown_one_in_the_same_request_is_refused(
    effect_db,
) -> None:
    ctx = context()
    _uncertain(ctx, "escalate_case", _escalation())
    with pytest.raises(effects.EffectPendingError):
        _begin(ctx, "escalate_case", _escalation(summary="Reworded"))


def test_another_write_in_the_same_request_is_still_refused(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, WRITE, _write())
    with pytest.raises(effects.EffectPendingError):
        _begin(ctx, "create_task", {"title": "do it again"})


def test_the_same_write_again_is_still_refused(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, WRITE, _write())
    with pytest.raises(effects.EffectPendingError):
        _begin(replace(ctx, request_id="later"), WRITE, _write())


def test_another_write_on_the_same_target_is_still_refused(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, WRITE, _write())
    with pytest.raises(effects.EffectPendingError):
        _begin(replace(ctx, request_id="later"), WRITE, _write(args={"id": "rec-1", "x": 1}))


def test_a_reworded_notification_after_an_unknown_one_in_the_same_request_is_refused(
    effect_db,
) -> None:
    ctx = context()
    _uncertain(ctx, REPORT, _notification())
    with pytest.raises(effects.EffectPendingError):
        _begin(ctx, REPORT, _notification(subject="Did the write run?"))


def test_with_no_unknown_outcome_nothing_changes(effect_db) -> None:
    ctx = context()
    assert _begin(ctx, REPORT, _notification())["state"] == "prepared"
    assert _begin(ctx, WRITE, _write())["state"] == "prepared"


def _goal(ctx: Any, request: str = "attempt-1") -> Any:
    """A goal run: goal and budget ids set, as the goal controller sets them."""
    return replace(
        ctx, request_id=request, goal_id="goal-1", attempt_id=request, budget_id="goal-1"
    )


class TestInsideAGoalAReportingToolKeepsItsOwnFence:
    """The exemption covers other tools' unknown writes only, in every scope."""

    def test_a_reworded_notification_is_refused(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, REPORT, _notification())
        with pytest.raises(effects.EffectPendingError):
            _begin(_goal(ctx, "attempt-2"), REPORT, _notification(subject="again"))

    def test_another_tools_unknown_write_does_not_hold_reporting(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, WRITE, _write())
        later = _goal(ctx, "attempt-2")
        assert _begin(later, REPORT, _notification())["state"] == "prepared"
        with pytest.raises(effects.EffectPendingError):
            _begin(later, "create_task", {"title": "do it again"})


def _for_a_person(**over: Any) -> dict[str, Any]:
    return {"title": "Please check rec-1", "requiresHuman": True, **over}


class TestATaskForAPerson:
    """Asking a person to look is a report, like the two reporting tools: no agent
    starts on it, so it cannot route around the lost action. A task for an
    agent can, and still waits."""

    def test_another_tools_unknown_write_does_not_hold_it(self, effect_db) -> None:
        ctx = context()
        _uncertain(ctx, WRITE, _write())
        assert _begin(ctx, "create_task", _for_a_person())["state"] == "prepared"

    def test_nor_inside_a_goal(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, WRITE, _write())
        later = _goal(ctx, "attempt-2")
        assert _begin(later, "create_task", _for_a_person())["state"] == "prepared"

    @pytest.mark.parametrize(
        "task",
        [
            {"title": "do it again"},
            {"title": "do it again", "requiresHuman": False},
            {"title": "do it again", "requiresHuman": "false"},
            {"title": "do it again", "assignedToAgent": "example-agent"},
            _for_a_person(assignedToAgent="example-agent"),
        ],
    )
    def test_any_other_task_still_waits(self, effect_db, task) -> None:
        ctx = context()
        _uncertain(ctx, WRITE, _write())
        with pytest.raises(effects.EffectPendingError):
            _begin(ctx, "create_task", task)

    def test_its_own_unknown_call_still_holds_it(self, effect_db) -> None:
        ctx = context()
        _uncertain(ctx, "create_task", _for_a_person())
        with pytest.raises(effects.EffectPendingError):
            _begin(ctx, "create_task", _for_a_person(title="Reworded"))
