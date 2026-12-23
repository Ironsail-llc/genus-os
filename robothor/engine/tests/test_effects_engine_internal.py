"""Spawning and reads are never fenced as effects.

Every run of a workflow acts as one service principal. An engine stop while
an agent was inside ``spawn_agents`` used to leave that call's effect row
uncertain, with no target: the fence then refused every later spawn of the
principal until an operator resolved it. Two runs of one workflow reading the
same skill at once refused each other the same way.

* spawning sub-agents is orchestration inside the engine, not a write to an
  outside system: it is never recorded as a fenced effect (a spawned agent's
  own outward calls are recorded under its own run);
* every tool in the read-only table bypasses the effects journal.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.engine.runtime import effect_dispatch, effects
from robothor.engine.runtime.contracts import ExecutionContext
from robothor.engine.runtime.current import active_context

PRINCIPAL = "service:workflow:example-intake"


def _tool_context(run_id: str) -> Any:
    return SimpleNamespace(
        tenant_id="test-tenant",
        run_id=run_id,
        agent_id="example-lead",
        user_id=PRINCIPAL,
        is_benchmark=False,
    )


async def _invoke(tool: str, args: dict[str, Any], request: str, run_id: str) -> Any:
    dispatched = AsyncMock(return_value={"ok": True})
    token = active_context.set(ExecutionContext("test-tenant", PRINCIPAL, request))
    try:
        result = await effect_dispatch.invoke(tool, args, _tool_context(run_id), dispatched)
    finally:
        active_context.reset(token)
    assert dispatched.await_count == 1, result
    return result


def _fenced(monkeypatch: Any) -> None:
    """The journal answers that an earlier call of the principal has an unknown outcome."""
    pending = effects.EffectPendingError("earlier-call", same_action=False)

    def begin(*_args: Any, **_kwargs: Any) -> Any:
        raise pending

    monkeypatch.setattr(effects, "begin", begin)


class TestSpawningIsNotAFencedEffect:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", ["spawn_agent", "spawn_agents"])
    async def test_a_spawn_runs_after_an_interrupted_spawn_of_the_principal(
        self, tool, monkeypatch
    ):
        _fenced(monkeypatch)
        args = {"agents": [{"agent_id": "example-worker"}]}
        assert await _invoke(tool, args, "workflow-run-b", "agent-run-b") == {"ok": True}

    @pytest.mark.parametrize("tool", ["spawn_agent", "spawn_agents"])
    def test_both_spawn_tools_are_engine_internal(self, tool):
        assert tool in effects.ENGINE_INTERNAL_TOOLS


class TestKnowledgeBaseWritesAreNotFenced:
    """A knowledge-base write goes to the engine's own store and is safe to
    repeat: the same content answers ``unchanged``, a delete of a missing
    document answers false. A save cut short by its deadline used to refuse
    every later save and delete of the principal for a day."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", ["kb_upsert_document", "kb_delete_document"])
    async def test_a_write_runs_after_a_cut_short_write_of_the_principal(self, tool, monkeypatch):
        _fenced(monkeypatch)
        args = {"collection": "example/policies", "doc_id": "refunds", "text": "Thirty days."}
        assert await _invoke(tool, args, "chat-b", "agent-run-b") == {"ok": True}

    @pytest.mark.asyncio
    async def test_a_save_is_not_admitted_to_the_journal(self, monkeypatch):
        def journal(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("a knowledge-base save was admitted to the effects journal")

        monkeypatch.setattr(effects, "begin", journal)
        args = {"collection": "example/policies", "doc_id": "refunds", "text": "Thirty days."}
        assert await _invoke("kb_upsert_document", args, "chat-a", "agent-run-a") == {"ok": True}


# ── Reads are never fenced ──

#: Read-looking engine tools that are NOT in the read-only table, each reviewed:
#: they write or reach something a plan-mode or read-only run must not.
REVIEWED_NOT_READ_ONLY = frozenset(
    {
        "get_accretion_ledger",  # reviewed: kept with its owner's classification
        "list_pending_approvals",
        "memory_vault_get",  # returns secrets: never in plan mode
        "pr_review_status",
        "toggle_conversation_status",  # a write
    }
)

_READ_SHAPED = (
    r"^(get|list|find|search|read|view|describe|lookup|fetch)_|_(view|read|search|lookup)$"
)


class TestReadsAreNeverEffects:
    @pytest.mark.asyncio
    async def test_concurrent_identical_skill_views_by_one_workflow_principal_both_run(
        self, monkeypatch
    ):
        # Several runs of one workflow start at once; their agents read the same skill.
        def journal(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("a read was admitted to the effects journal")

        monkeypatch.setattr(effects, "begin", journal)
        for request, run in (("run-a", "agent-run-a"), ("run-b", "agent-run-b")):
            result = await _invoke("skill_view", {"name": "routing"}, request, run)
            assert result == {"ok": True}

    def test_every_read_only_engine_tool_bypasses_the_journal(self):
        from robothor.engine.tools.constants import READONLY_TOOLS

        admitted = [
            name
            for name in sorted(READONLY_TOOLS)
            if not effect_dispatch._bypass(name, {}, _tool_context("run"))
        ]
        assert admitted == []

    def test_every_read_shaped_engine_tool_is_classified_read_only(self):
        """A new reading tool left out of the table would be fenced like a write."""
        from robothor.engine.tools.constants import READONLY_TOOLS
        from robothor.engine.tools.dispatch import builtin_handlers

        shaped = re.compile(_READ_SHAPED)
        missing = sorted(
            name
            for name in builtin_handlers()
            if shaped.search(name)
            and name not in READONLY_TOOLS
            and name not in REVIEWED_NOT_READ_ONLY
        )
        assert missing == []

    @pytest.mark.parametrize("tool", ["skill_view", "find_procedure"])
    def test_skill_and_procedure_reads_are_read_only(self, tool):
        from robothor.engine.tools.constants import READONLY_TOOLS

        assert tool in READONLY_TOOLS

    def test_invoke_skill_is_not_journalled_though_it_stays_out_of_plan_mode(self):
        # It only returns a skill's text, but it is how an agent reaches a
        # skill's instructions, so plan mode and the benchmark keep it out.
        from robothor.engine.tools.constants import READONLY_TOOLS

        assert "invoke_skill" not in READONLY_TOOLS
        assert effect_dispatch._bypass("invoke_skill", {"name": "x"}, _tool_context("run"))
