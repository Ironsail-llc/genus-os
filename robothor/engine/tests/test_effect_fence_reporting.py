# ruff: noqa: F811 - pytest fixtures arrive as parameters named like their imports
"""An unknown write no longer blocks the agent from reporting it.

When a write ends with an unknown outcome, every later write in the same
request waits (the request-wide fence): the agent must not route around an
action it lost track of. Telling another agent or a person about it is not
that action. A reporting tool (``escalate_case``, ``send_notification``) is
exempt from the request-wide and goal-wide fence only; the identical-call and
same-target fences still hold for it, and nothing changes for any other tool.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from robothor.engine.runtime import effect_tools, effects
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)

WRITE = "org_tool_write"


def _write(**over: Any) -> dict[str, Any]:
    return {"tenant": "child-a", "tool": "example_write", "args": {"id": "rec-1"}, **over}


def _escalation(**over: Any) -> dict[str, Any]:
    return {
        "summary": "A write may have run",
        "case": {"record": "rec-1"},
        "caseKey": "rec-1",
        **over,
    }


def _notification(**over: Any) -> dict[str, Any]:
    return {"toAgent": "main", "subject": "A write may have run", "body": "check rec-1", **over}


def _uncertain(ctx: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    row = effects.begin(ctx, "worker", "controls-lead", tool, args)
    assert effects.mark_dispatched(ctx, row["id"], "worker")
    assert effects.finish(ctx, row["id"], "worker", uncertain=True)
    return row


def _begin(ctx: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return effects.begin(ctx, "worker", "controls-lead", tool, args)


class TestReportingIsDeclaredWithTheTool:
    def test_core_reporting_tools(self):
        assert effect_tools.is_reporting("escalate_case")
        assert effect_tools.is_reporting("send_notification")
        assert not effect_tools.is_reporting(WRITE)
        assert not effect_tools.is_reporting("create_task")

    def test_a_plugin_cannot_claim_it(self, monkeypatch):
        spec = effect_tools.EffectSpec(reporting=True)
        monkeypatch.setattr(effect_tools, "plugin_specs", lambda: {"example_plugin_tool": spec})
        assert not effect_tools.is_reporting("example_plugin_tool")


def test_reporting_an_unknown_write_in_the_same_request_goes_through(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, WRITE, _write())
    assert _begin(ctx, "escalate_case", _escalation())["state"] == "prepared"
    assert _begin(ctx, "send_notification", _notification())["state"] == "prepared"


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


def test_a_reporting_tool_keeps_its_own_same_target_fence(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, "escalate_case", _escalation())
    with pytest.raises(effects.EffectPendingError):
        _begin(ctx, "escalate_case", _escalation(summary="reworded"))
    assert _begin(ctx, "escalate_case", _escalation(caseKey="rec-2"))["state"] == "prepared"


def test_with_no_unknown_outcome_nothing_changes(effect_db) -> None:
    ctx = context()
    assert _begin(ctx, "escalate_case", _escalation())["state"] == "prepared"
    assert _begin(ctx, WRITE, _write())["state"] == "prepared"


def test_a_plugin_declaring_reporting_is_refused_at_load() -> None:
    from robothor.plugins.loader import _effect_specs

    refused = _effect_specs({"example_write": {"reporting": True}}, {"example_write"})
    assert isinstance(refused, str) and "refused" in refused


def _goal(ctx: Any, request: str = "attempt-1") -> Any:
    """A goal run: goal and budget ids set, as the goal controller sets them."""
    return replace(
        ctx, request_id=request, goal_id="goal-1", attempt_id=request, budget_id="goal-1"
    )


class TestInsideAGoalAReportingToolKeepsItsOwnFence:
    """The exemption covers other tools' unknown writes only, in every scope."""

    def test_a_reworded_escalation_of_the_same_case_is_refused(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, "escalate_case", _escalation())
        with pytest.raises(effects.EffectPendingError):
            _begin(_goal(ctx, "attempt-2"), "escalate_case", _escalation(summary="reworded"))

    def test_an_escalation_of_another_case_goes_through(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, "escalate_case", _escalation())
        later = _goal(ctx, "attempt-2")
        assert _begin(later, "escalate_case", _escalation(caseKey="rec-2"))["state"] == "prepared"

    def test_a_reworded_notification_is_refused(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, "send_notification", _notification())
        with pytest.raises(effects.EffectPendingError):
            _begin(_goal(ctx, "attempt-2"), "send_notification", _notification(subject="again"))

    def test_another_tools_unknown_write_does_not_hold_reporting(self, effect_db) -> None:
        ctx = _goal(context())
        _uncertain(ctx, WRITE, _write())
        later = _goal(ctx, "attempt-2")
        assert _begin(later, "escalate_case", _escalation())["state"] == "prepared"
        assert _begin(later, "send_notification", _notification())["state"] == "prepared"
        with pytest.raises(effects.EffectPendingError):
            _begin(later, "create_task", {"title": "do it again"})
