# ruff: noqa: F811 - pytest fixtures arrive as parameters named like their imports
"""An interrupted workflow agent step does not leave the whole workflow fenced.

Every run of a workflow acts as one service principal. An engine stop while
its agent was inside ``spawn_agents`` used to leave that call's effect row
uncertain, with no target: the fence then refused every later ``spawn_agents``
of every run of the workflow, on any key, until an operator resolved it.

* spawning sub-agents is orchestration inside the engine, not a write to an
  outside system: it is never recorded as a fenced effect (a spawned agent's
  own outward calls are recorded under its own run);
* when a workflow resume supersedes an interrupted agent run, the rows it left
  for such engine-internal calls are settled ``not_applied``;
* a real outward write left uncertain stays uncertain, fencing its own target
  and only that.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from robothor.engine.runtime import effect_dispatch, effects
from robothor.engine.runtime.contracts import ExecutionContext
from robothor.engine.runtime.current import active_context
from robothor.engine.tests.test_effect_fence_scope import (  # noqa: F401
    TOOL,
    _begin,
    _uncertain,
    declared,
)
from robothor.engine.tests.test_runtime_effects import (  # noqa: F401
    context,
    effect_db,
    private_database,
)

PRINCIPAL = "service:workflow:example-intake"


def _tool_context(run_id: str) -> Any:
    return SimpleNamespace(
        tenant_id="test-tenant",
        run_id=run_id,
        agent_id="example-lead",
        user_id=PRINCIPAL,
        is_benchmark=False,
    )


async def _spawn(request: str, run_id: str, monkeypatch: Any) -> dict[str, Any]:
    """One ``spawn_agents`` call by the workflow's lead agent, through effect admission."""
    pending = effects.EffectPendingError("earlier-spawn", same_action=False)

    def fenced(*_args: Any, **_kwargs: Any) -> Any:
        # What the journal answers today: an earlier spawn_agents of this
        # principal has an unknown outcome.
        raise pending

    monkeypatch.setattr(effects, "begin", fenced)
    dispatched = AsyncMock(return_value={"spawned": 2})
    token = active_context.set(ExecutionContext("test-tenant", PRINCIPAL, request))
    try:
        result = await effect_dispatch.invoke(
            "spawn_agents",
            {"agents": [{"agent_id": "example-worker"}]},
            _tool_context(run_id),
            dispatched,
        )
    finally:
        active_context.reset(token)
    assert dispatched.await_count == 1, result
    return result


class TestSpawningIsNotAFencedEffect:
    @pytest.mark.asyncio
    async def test_a_lead_on_another_key_can_spawn_after_an_interruption(self, monkeypatch):
        # Another run of the same workflow (another concurrency key): another request.
        assert await _spawn("workflow-run-key-b", "agent-run-b", monkeypatch) == {"spawned": 2}

    @pytest.mark.asyncio
    async def test_the_resumed_step_can_spawn_again(self, monkeypatch):
        # The resumed run keeps its id, so its new agent run shares the request.
        assert await _spawn("workflow-run-key-a", "agent-run-a2", monkeypatch) == {"spawned": 2}

    @pytest.mark.parametrize("tool", ["spawn_agent", "spawn_agents"])
    def test_both_spawn_tools_are_engine_internal(self, tool):
        assert tool in effects.ENGINE_INTERNAL_TOOLS


class TestASupersededRunsEngineInternalEffects:
    def _ctx(self, request: str = "workflow-run-key-a") -> ExecutionContext:
        return replace(context(), principal_id=PRINCIPAL, request_id=request)

    def test_its_spawn_rows_are_settled_not_applied(self, effect_db, declared):
        ctx = self._ctx()
        # A row an earlier engine recorded for the interrupted spawn.
        row = _uncertain(ctx, {"agents": []}, tool="spawn_agents", run="agent-run-a")
        settled = effects.settle_engine_internal(
            ctx.tenant_id, ["agent-run-a"], note="superseded by workflow resume of run r1"
        )
        assert settled == 1
        record = effects.read(ctx, row["id"])
        assert record["state"] == "not_applied"
        assert "workflow resume" in record["resolution"]["note"]
        # Nothing about spawning is fenced for the workflow any more.
        later = replace(ctx, request_id="workflow-run-key-b")
        assert effects.begin(later, "agent-run-b", "main", "spawn_agents", {"agents": []})

    def test_a_real_outward_write_stays_uncertain_and_fences_only_its_target(
        self, effect_db, declared
    ):
        ctx = self._ctx()
        row = _uncertain(ctx, {"thread_id": "thread-1", "text": "hello"}, run="agent-run-a")
        assert (
            effects.settle_engine_internal(
                ctx.tenant_id, ["agent-run-a"], note="superseded by workflow resume of run r1"
            )
            == 0
        )
        assert effects.read(ctx, row["id"])["state"] == "uncertain"
        other_key = replace(ctx, request_id="workflow-run-key-b")
        assert _begin(other_key, {"thread_id": "thread-2", "text": "hi"})["state"] == "prepared"
        with pytest.raises(effects.EffectPendingError):
            _begin(other_key, {"thread_id": "thread-1", "text": "hello, again"})

    def test_another_runs_rows_are_left_alone(self, effect_db, declared):
        ctx = self._ctx()
        row = _uncertain(ctx, {"agents": []}, tool="spawn_agents", run="agent-run-other")
        assert effects.settle_engine_internal(ctx.tenant_id, ["agent-run-a"], note="x") == 0
        assert effects.read(ctx, row["id"])["state"] == "uncertain"


def test_the_fenced_tool_is_the_plugin_message_tool():
    assert TOOL not in effects.ENGINE_INTERNAL_TOOLS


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
        # Several cases of one workflow start at once; their leads read the same skill.
        def journal(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("a read was admitted to the effects journal")

        monkeypatch.setattr(effects, "begin", journal)
        for request, run in (("case-a", "lead-a"), ("case-b", "lead-b")):
            dispatched = AsyncMock(return_value={"skill": "routing"})
            token = active_context.set(ExecutionContext("test-tenant", PRINCIPAL, request))
            try:
                result = await effect_dispatch.invoke(
                    "skill_view", {"name": "routing"}, _tool_context(run), dispatched
                )
            finally:
                active_context.reset(token)
            assert result == {"skill": "routing"} and dispatched.await_count == 1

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
        import re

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
