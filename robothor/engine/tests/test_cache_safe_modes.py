"""Tests for prefix-cache preservation across mode transitions and background review."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from robothor.engine import background_review
from robothor.engine.models import AgentConfig, TriggerType
from robothor.engine.prompts import DEEP_PLAN_PREAMBLE, EXECUTION_MODE_PREAMBLE, PLAN_MODE_PREAMBLE
from robothor.engine.session import ENGINE_CONTEXT_ROLE, AgentSession
from robothor.engine.toolset_prep import combine_engine_context, prepare_toolset


def _mock_registry() -> MagicMock:
    reg = MagicMock()
    reg.build_for_agent.return_value = [{"function": {"name": "read_file"}}]
    reg.get_tool_names.return_value = ["read_file", "write_file"]
    reg.build_readonly_for_agent.return_value = [{"function": {"name": "read_file"}}]
    reg.get_readonly_tool_names.return_value = ["read_file"]
    return reg


class TestCacheSafeModeTransitions:
    @pytest.mark.asyncio
    async def test_plan_and_deep_plan_leave_system_prompt_unchanged_and_emit_mode_context(
        self,
    ) -> None:
        cfg = AgentConfig(id="worker", name="Worker")
        reg = _mock_registry()
        identity = "STATIC IDENTITY PROMPT"

        shallow = await prepare_toolset(
            registry=reg,
            agent_config=cfg,
            system_prompt=identity,
            readonly_mode=True,
            deep_plan=False,
            agent_id="worker",
        )
        deep = await prepare_toolset(
            registry=reg,
            agent_config=cfg,
            system_prompt=identity,
            readonly_mode=True,
            deep_plan=True,
            agent_id="worker",
        )

        # System prompt stays byte-identical across modes for prefix caching
        assert shallow.system_prompt == identity
        assert deep.system_prompt == identity
        assert PLAN_MODE_PREAMBLE[:30] in shallow.mode_context
        assert "`read_file`" in shallow.mode_context
        assert DEEP_PLAN_PREAMBLE[:30] in deep.mode_context
        assert shallow.mode_context != deep.mode_context

    def test_execution_mode_preamble_routes_into_engine_context(self) -> None:
        combined = combine_engine_context(
            "WARMUP CONTEXT",
            "",
            execution_mode=True,
            readonly_mode=False,
        )
        assert EXECUTION_MODE_PREAMBLE.strip() in combined
        assert "WARMUP CONTEXT" in combined

        session = AgentSession(agent_id="worker", trigger_type=TriggerType.MANUAL)
        session.start(
            system_prompt="STATIC IDENTITY PROMPT",
            user_message="Execute step 1",
            tools_provided=["read_file"],
            engine_context=combined,
        )
        # System message is unpolluted by execution-mode preamble; mode directive lives in ENGINE_CONTEXT_ROLE
        assert session.messages[0]["content"].startswith("STATIC IDENTITY PROMPT")
        assert EXECUTION_MODE_PREAMBLE.strip() not in session.messages[0]["content"]
        assert session._cached_system_prompt == "STATIC IDENTITY PROMPT"
        dev_msgs = [m for m in session.messages if m["role"] == ENGINE_CONTEXT_ROLE]
        assert len(dev_msgs) == 1
        assert EXECUTION_MODE_PREAMBLE.strip() in dev_msgs[0]["content"]

    @pytest.mark.asyncio
    async def test_background_review_forwards_cached_system_prompt_override(self) -> None:
        session = AgentSession(agent_id="main", trigger_type=TriggerType.MANUAL)
        session.start(
            system_prompt="STATIC IDENTITY PROMPT",
            user_message="Work on task",
            tools_provided=[],
        )
        decision = background_review.ReviewDecision(
            should_review=True, review_memory=True, review_skills=False
        )
        mock_spawn = AsyncMock(return_value={"status": "completed"})
        with (
            patch.object(background_review, "is_rip_enabled", return_value=True),
            patch.object(background_review, "_fork_skip_reason", return_value=None),
            patch(
                "robothor.engine.tools.handlers.spawn._handle_spawn_agent",
                mock_spawn,
            ),
        ):
            await background_review.spawn_background_review(session, decision=decision)

        mock_spawn.assert_awaited_once()
        # Same agent ("main" == "main") passes cached prompt via keyword-only internal param
        assert "system_prompt_override" not in mock_spawn.await_args.args[0]
        assert mock_spawn.await_args.kwargs["_system_prompt_override"] == "STATIC IDENTITY PROMPT"

    @pytest.mark.asyncio
    async def test_background_review_does_not_forward_prompt_to_different_agent(self) -> None:
        session = AgentSession(agent_id="worker", trigger_type=TriggerType.MANUAL)
        session.start(
            system_prompt="WORKER IDENTITY PROMPT",
            user_message="Work on task",
            tools_provided=[],
        )
        decision = background_review.ReviewDecision(
            should_review=True, review_memory=True, review_skills=False
        )
        mock_spawn = AsyncMock(return_value={"status": "completed"})
        with (
            patch.object(background_review, "is_rip_enabled", return_value=True),
            patch.object(background_review, "_fork_skip_reason", return_value=None),
            patch(
                "robothor.engine.tools.handlers.spawn._handle_spawn_agent",
                mock_spawn,
            ),
        ):
            await background_review.spawn_background_review(
                session, decision=decision, reviewer_agent_id="main"
            )

        assert mock_spawn.await_args.kwargs["_system_prompt_override"] is None

    @pytest.mark.asyncio
    async def test_spawn_agent_ignores_tool_arg_system_prompt_override(self) -> None:
        from robothor.engine.models import AgentRun, RunStatus, SpawnContext
        from robothor.engine.tools.handlers import spawn as spawn_mod

        fake_run = AgentRun(id="child-1", agent_id="child", status=RunStatus.COMPLETED)
        fake_runner = MagicMock()
        fake_runner.config = MagicMock()
        fake_runner.execute = AsyncMock(return_value=fake_run)
        child_cfg = AgentConfig(id="child", name="Child")
        ctx = SpawnContext(
            parent_run_id="parent-1",
            parent_agent_id="parent",
            correlation_id="corr-1",
            nesting_depth=0,
            max_nesting_depth=2,
            max_spawn_batch=5,
        )
        token = spawn_mod._current_spawn_context.set(ctx)
        try:
            with (
                patch(
                    "robothor.engine.spawn_release.load_child_config",
                    new_callable=AsyncMock,
                    return_value=(child_cfg, None),
                ),
                patch(
                    "robothor.engine.dedup.try_acquire", new_callable=AsyncMock, return_value=True
                ),
                patch("robothor.engine.dedup.release", new_callable=AsyncMock),
            ):
                await spawn_mod._handle_spawn_agent(
                    {
                        "agent_id": "child",
                        "message": "do work",
                        "system_prompt_override": "INJECTED EVIL PROMPT",
                    },
                    agent_id="parent",
                    _runner=fake_runner,
                )
        finally:
            spawn_mod._current_spawn_context.reset(token)

        exec_kwargs = fake_runner.execute.await_args.kwargs
        assert exec_kwargs.get("system_prompt_override") is None
