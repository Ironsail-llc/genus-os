# ruff: noqa: F811 - pytest fixtures arrive as parameters named like their imports
"""An uncertain ``escalate_case`` fences that case only, and is read back by its case key.

The shadow-mode dispatcher treats ``escalate_case`` as an outward write, so
every call goes through the effect ledger. With no declared target one call
left uncertain (a restart mid-call, a database error after the insert) would
fence every later escalation by that agent, on every case. The target is the
case key and the calling agent; the read-back finds the escalation task
tagged with that case, created by that agent.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from robothor.engine.runtime import effect_recovery, effect_tools, effects
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)

TOOL = "escalate_case"


def _args(**over: Any) -> dict[str, Any]:
    return {"summary": "Needs a person", "case": {"ticket": "T-1"}, "caseKey": "T-1", **over}


class TestTarget:
    def test_target_is_the_case_key_and_the_calling_agent(self):
        target = effect_tools.target_of(TOOL, _args(), agent_id="desk-lead")
        assert target == {"caseKey": "T-1", "agent": "desk-lead"}

    def test_without_a_case_key_the_target_names_no_case(self):
        args = _args(caseKey=None, tags=["refill", "desk"])
        target = effect_tools.target_of(TOOL, args, agent_id="desk-lead")
        assert target == {"caseKey": "", "agent": "desk-lead"}

    def test_the_fence_is_per_case_not_the_whole_tool(self):
        assert effect_tools.fences_whole_tool(TOOL) is False
        a = effect_tools.target_of(TOOL, _args(), agent_id="desk-lead")
        a_reworded = effect_tools.target_of(
            TOOL, _args(summary="Other words", case={"x": 1}), agent_id="desk-lead"
        )
        b = effect_tools.target_of(TOOL, _args(caseKey="T-2"), agent_id="desk-lead")
        other_agent = effect_tools.target_of(TOOL, _args(), agent_id="billing-lead")
        key = effect_tools.target_key
        assert key(TOOL, a) == key(TOOL, a_reworded)
        assert key(TOOL, a) != key(TOOL, b)
        assert key(TOOL, a) != key(TOOL, other_agent)

    def test_a_held_call_without_the_agent_still_names_the_case(self):
        """The shadow dispatcher records a held call by target_of(tool, args) alone."""
        target = effect_tools.target_of(TOOL, _args())
        assert target["caseKey"] == "T-1"

    def test_the_dispatch_path_passes_the_calling_agent(self):
        """effects.begin, which every dispatched write goes through, names the agent."""
        seen: dict[str, Any] = {}

        def spy(tool, args, agent_id=""):
            seen["agent_id"] = agent_id
            raise RuntimeError("stop before the database")

        with patch.object(effect_tools, "target_of", side_effect=spy), pytest.raises(RuntimeError):
            effects.begin(context(), "worker", "desk-lead", TOOL, _args())
        assert seen["agent_id"] == "desk-lead"

    def test_it_has_a_core_read_back(self):
        assert TOOL in effects.READBACK_TOOLS
        assert effect_tools.has_verifier(TOOL)
        assert effect_tools.verifier(TOOL) is not None
        assert TOOL in effect_recovery._verified_tools()


def _record(case_key: str = "T-1", agent: str = "desk-lead") -> dict[str, Any]:
    return {
        "tool_name": TOOL,
        "tenant_id": "test-tenant",
        "target": {"caseKey": case_key, "agent": agent},
        "state": "uncertain",
    }


class TestReadBack:
    def test_an_escalation_task_for_the_case_is_applied(self):
        from robothor.crm.models import task_to_dict

        task = task_to_dict(
            {"id": "task-1", "assigned_to_agent": "main", "tags": ["escalation", "case:T-1"]}
        )
        verify = effect_tools.verifier(TOOL)
        with patch("robothor.crm.dal.list_tasks", return_value=[task]) as listed:
            verdict = verify(_record())
        assert verdict.outcome == "applied" and verdict.settled is True
        assert verdict.result == {"id": "task-1", "assigned_to_agent": "main", "created": False}
        kwargs = listed.call_args.kwargs
        assert kwargs["tags"] == ["escalation", "case:T-1"]
        assert kwargs["created_by_agent"] == "desk-lead"
        assert kwargs["exclude_resolved"] is False
        assert kwargs["tenant_id"] == "test-tenant"

    def test_no_task_for_the_case_is_not_applied(self):
        verify = effect_tools.verifier(TOOL)
        with patch("robothor.crm.dal.list_tasks", return_value=[]):
            verdict = verify(_record())
        assert verdict.outcome == "not_applied" and verdict.settled is True
        assert verdict.reference

    def test_no_case_key_cannot_be_told(self):
        verify = effect_tools.verifier(TOOL)
        with patch("robothor.crm.dal.list_tasks") as listed:
            verdict = verify(_record(case_key=""))
        assert verdict.outcome == "unknown"
        listed.assert_not_called()

    def test_recover_returns_a_confirmed_escalation(self):
        record = {
            **_record(),
            "state": "confirmed",
            "resolution": {"result": {"id": "task-1", "created": False}},
        }
        scope = SimpleNamespace(tenant_id="test-tenant", principal_id="p")
        with patch.object(effects, "read", return_value=record):
            got = effect_tools.recover(scope, "effect-1")
        assert got is not None and got["id"] == "task-1" and got["recovered"] is True

    def test_the_sweep_reads_escalations_back(self):
        cursor = MagicMock()
        cursor.fetchall.return_value = []
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        with (
            patch.object(effects, "get_connection", return_value=conn),
            patch("robothor.db.connection.tenant_scope"),
        ):
            effect_tools.sweep("test-tenant")
        tools = cursor.execute.call_args.args[1][1]
        assert TOOL in tools


def _uncertain(ctx: Any, args: dict[str, Any], agent: str = "desk-lead") -> dict[str, Any]:
    row = effects.begin(ctx, "worker", agent, TOOL, args)
    assert effects.mark_dispatched(ctx, row["id"], "worker")
    assert effects.finish(ctx, row["id"], "worker", uncertain=True)
    return row


def _later(ctx: Any) -> Any:
    return replace(ctx, request_id="later-request")


def test_another_case_is_not_fenced(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, _args())
    assert (
        effects.begin(_later(ctx), "worker", "desk-lead", TOOL, _args(caseKey="T-2"))["state"]
        == "prepared"
    )


def test_the_same_case_is_fenced_however_worded(effect_db) -> None:
    ctx = context()
    _uncertain(ctx, _args())
    with pytest.raises(effects.EffectPendingError):
        effects.begin(_later(ctx), "worker", "desk-lead", TOOL, _args(summary="Reworded"))


def test_the_stored_target_names_the_case_and_agent(effect_db) -> None:
    ctx = context()
    row = _uncertain(ctx, _args())
    assert effects.read(ctx, row["id"])["target"] == {"caseKey": "T-1", "agent": "desk-lead"}


def test_a_keyless_uncertain_escalation_is_released_after_the_window(effect_db) -> None:
    """No case key, nothing to read back: it expires like an unverifiable write."""
    ctx = context()
    row = _uncertain(ctx, _args(caseKey=None))
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_runtime_effects SET updated_at = now() - interval '2 days' WHERE id=%s",
            (row["id"],),
        )
    assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 1
    assert effects.read(ctx, row["id"])["state"] != "uncertain"


def test_a_keyed_uncertain_escalation_is_left_to_its_read_back(effect_db) -> None:
    ctx = context()
    row = _uncertain(ctx, _args())
    with effect_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_runtime_effects SET updated_at = now() - interval '2 days' WHERE id=%s",
            (row["id"],),
        )
    assert effect_recovery.reconcile_unverifiable(ctx.tenant_id) == 0
