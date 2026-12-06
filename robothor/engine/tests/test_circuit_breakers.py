"""Tests for stuck-loop and runaway-spend circuit-breakers and lifted artificial clamps."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine.loop_guards import GuardState, check_iteration_guards
from robothor.engine.models import AgentConfig


def _session(total_cost_usd: float = 0.0):
    run = SimpleNamespace(
        id="run-cb-1",
        agent_id="worker-agent",
        tenant_id="test-tenant",
        input_tokens=0,
        output_tokens=0,
        outcome_notes="",
        model_used="test/model",
        total_cost_usd=total_cost_usd,
        budget_exhausted=False,
        error_message=None,
        steps=[],
    )
    s = SimpleNamespace(
        run=run,
        run_id="run-cb-1",
        messages=[],
        errors=[],
        interrupted_with=None,
    )
    s.consume_pending_steer = lambda: None
    s.consume_interrupt = lambda: None
    s.record_error = lambda r: s.errors.append(r)
    s.mark_interrupted = lambda note: setattr(s, "interrupted_with", note)
    return s


def _check(session, state: GuardState):
    return check_iteration_guards(
        session,
        SimpleNamespace(id="worker-agent"),
        watchdog=None,
        wallclock_deadline=None,
        wallclock_ceiling=1200,
        state=state,
    )


class TestHardBudgetDefault:
    def test_hard_budget_defaults_to_false(self):
        cfg = AgentConfig(id="worker", name="Worker")
        assert cfg.hard_budget is False


class TestStuckLoopCircuitBreaker:
    """Consecutive identical (tool_name, args_hash, result_hash) calls trip the breaker."""

    def test_default_threshold_trips_at_five_identical_calls(self, monkeypatch):
        from robothor.engine.loop_guards import record_tool_outcome
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", raising=False)
        reset_settings()
        try:
            session = _session()
            state = GuardState()
            for _ in range(4):
                record_tool_outcome(state, "list_tasks", {"status": "open"}, {"tasks": []})
                assert _check(session, state) is False

            record_tool_outcome(state, "list_tasks", {"status": "open"}, {"tasks": []})
            assert _check(session, state) is True
            assert state.stuck_loop_tripped is True
            assert any("stuck_loop" in e for e in session.errors)
        finally:
            reset_settings()

    def test_state_progress_resets_counter(self, monkeypatch):
        from robothor.engine.loop_guards import record_tool_outcome
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", raising=False)
        reset_settings()
        try:
            session = _session()
            state = GuardState()
            for _ in range(4):
                record_tool_outcome(state, "list_tasks", {"status": "open"}, {"tasks": []})
            # Result changes -> progress observed -> counter resets
            record_tool_outcome(state, "list_tasks", {"status": "open"}, {"tasks": [{"id": 1}]})
            assert state.consecutive_identical_calls == 1
            assert _check(session, state) is False
        finally:
            reset_settings()

    def test_threshold_zero_disables_stuck_loop_breaker(self, monkeypatch):
        from robothor.engine.loop_guards import record_tool_outcome
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", "0")
        reset_settings()
        try:
            session = _session()
            state = GuardState()
            for _ in range(12):
                record_tool_outcome(state, "list_tasks", {"status": "open"}, {"tasks": []})
            assert _check(session, state) is False
        finally:
            monkeypatch.delenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", raising=False)
            reset_settings()


class TestRunawaySpendCircuitBreaker:
    """Emergency per-run USD spend circuit breaker stops runaway spend with a critical alert."""

    def test_default_25_usd_cap_stops_run_and_alerts(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
        reset_settings()
        try:
            ok_session = _session(total_cost_usd=24.99)
            assert _check(ok_session, GuardState()) is False

            runaway_session = _session(total_cost_usd=25.00)
            state = GuardState()
            with patch("robothor.engine.circuit_breakers._spawn_runaway_cost_alert") as mock_alert:
                assert _check(runaway_session, state) is True
            mock_alert.assert_called_once()
            assert state.runaway_cost_tripped is True
            assert runaway_session.run.budget_exhausted is True
            assert any("runaway_cost" in e for e in runaway_session.errors)
        finally:
            reset_settings()

    def test_zero_disables_runaway_cost_breaker(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_RUNAWAY_COST_USD", "0")
        reset_settings()
        try:
            session = _session(total_cost_usd=100.0)
            assert _check(session, GuardState()) is False
        finally:
            monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
            reset_settings()

    def test_custom_threshold_is_respected(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_RUNAWAY_COST_USD", "10.0")
        reset_settings()
        try:
            session = _session(total_cost_usd=10.50)
            with patch("robothor.engine.circuit_breakers._spawn_runaway_cost_alert"):
                assert _check(session, GuardState()) is True
        finally:
            monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
            reset_settings()


class TestLiftedArtificialIterationClamps:
    """Plan mode and recovery helper are not artificially clipped at tiny iteration counts."""

    def test_plan_mode_iteration_clamp_is_at_least_25(self):
        from robothor.engine.runner import PLAN_MODE_MAX_ITERATIONS

        assert PLAN_MODE_MAX_ITERATIONS >= 25

    @pytest.mark.asyncio
    async def test_recovery_helper_uses_sub_agent_budget_not_hardcoded_5(self):
        from robothor.engine.run_lifecycle import RunLifecycleMixin

        mixin = RunLifecycleMixin()
        cfg = AgentConfig(id="worker", name="Worker", sub_agent_max_iterations=15)
        session = SimpleNamespace(
            run=SimpleNamespace(
                id="run-1",
                tenant_id="test-tenant",
                user_id="u-1",
                user_role="owner",
                is_benchmark=False,
            ),
            identity=None,
        )
        action = SimpleNamespace(agent_id="helper", message="Diagnose failure")
        with patch(
            "robothor.engine.tools.handlers.spawn._handle_spawn_agent",
            new=AsyncMock(return_value={"status": "completed", "output_text": "diagnosed"}),
        ) as mock_spawn:
            out = await mixin._spawn_recovery_helper(cfg, session, action)
        assert out == "diagnosed"
        spawn_args = mock_spawn.await_args.args[0]
        assert spawn_args["max_iterations"] == 15


class TestClaudeCodePollingAndBudgetOverrides:
    """Cumulative job cost polls add only deltas and respect larger explicit max_cost_usd."""

    def test_polling_claude_code_status_adds_only_cost_deltas_and_never_trips_breakers(
        self, monkeypatch
    ):
        from robothor.engine.loop_guards import record_tool_outcome, tool_cost_delta
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
        monkeypatch.delenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", raising=False)
        reset_settings()
        try:
            session = _session(total_cost_usd=0.0)
            state = GuardState()
            # Simulate polling a $12 coding job 8 times while running
            for _ in range(8):
                res = {"job_id": "job-abc", "status": "running", "cost_usd": 12.0}
                session.run.total_cost_usd += tool_cost_delta(state, "claude_code_wait", res)
                record_tool_outcome(state, "claude_code_wait", {"job_id": "job-abc"}, res)
                assert _check(session, state) is False
            assert session.run.total_cost_usd == pytest.approx(12.0)
            # Round 2 finishes at $16.50 -> adds only the $4.50 delta
            res2 = {"job_id": "job-abc", "status": "completed", "cost_usd": 16.5}
            session.run.total_cost_usd += tool_cost_delta(state, "claude_code_wait", res2)
            assert session.run.total_cost_usd == pytest.approx(16.5)
            assert _check(session, state) is False
        finally:
            reset_settings()

    def test_runaway_cost_respects_larger_explicit_agent_max_cost_usd(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
        reset_settings()
        try:
            cfg = AgentConfig(id="big-worker", name="Big", max_cost_usd=50.0, hard_budget=True)
            session = _session(total_cost_usd=30.0)
            stopped = check_iteration_guards(
                session,
                cfg,
                watchdog=None,
                wallclock_deadline=None,
                wallclock_ceiling=1200,
                state=GuardState(),
            )
            assert stopped is False
        finally:
            reset_settings()

    def test_continuous_agent_without_max_cost_not_stopped_by_default_25_usd(self, monkeypatch):
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
        reset_settings()
        try:
            cfg = AgentConfig(
                id="cont-worker", name="Continuous", continuous=True, max_cost_usd=0.0
            )
            session = _session(total_cost_usd=30.0)
            stopped = check_iteration_guards(
                session,
                cfg,
                watchdog=None,
                wallclock_deadline=None,
                wallclock_ceiling=1200,
                state=GuardState(),
            )
            assert stopped is False
        finally:
            reset_settings()

    @pytest.mark.parametrize("trigger_type", ["cron", "worker", "heartbeat", "interactive"])
    def test_runaway_cost_backstop_halts_paid_runs_with_caps_disabled_but_never_local_zero_cost(
        self, monkeypatch, trigger_type
    ):
        from robothor.engine import runner as runner_mod
        from robothor.settings import reset_settings

        monkeypatch.delenv("ROBOTHOR_RUNAWAY_COST_USD", raising=False)
        monkeypatch.setenv("ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS", "0")
        monkeypatch.setattr(runner_mod, "RUNAWAY_TOKEN_HARD_CAP", 0)
        reset_settings()
        try:
            cfg = AgentConfig(
                id=f"{trigger_type}-agent",
                name=f"{trigger_type} agent",
                safety_cap=0,
                max_cost_usd=0.0,
                continuous=False,
            )

            # Paid model hitting default $25.00 backstop is halted even with safety_cap=0
            # and ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS=0.
            paid_session = _session(total_cost_usd=25.0)
            paid_session.run.model_used = "openrouter/paid/model"
            paid_session.run.input_tokens = 1_000_000
            paid_state = GuardState()
            with patch("robothor.engine.circuit_breakers._spawn_runaway_cost_alert") as mock_alert:
                stopped = check_iteration_guards(
                    paid_session,
                    cfg,
                    watchdog=None,
                    wallclock_deadline=None,
                    wallclock_ceiling=1200,
                    state=paid_state,
                )
            assert stopped is True
            assert paid_state.runaway_cost_tripped is True
            assert paid_session.run.budget_exhausted is True
            mock_alert.assert_called_once()

            # Local $0.00 model run is never stopped by the USD backstop regardless of token count.
            local_session = _session(total_cost_usd=0.0)
            local_session.run.model_used = "ollama/local-model"
            local_session.run.input_tokens = 50_000_000
            local_session.run.output_tokens = 10_000_000
            local_state = GuardState()
            local_stopped = check_iteration_guards(
                local_session,
                cfg,
                watchdog=None,
                wallclock_deadline=None,
                wallclock_ceiling=1200,
                state=local_state,
            )
            assert local_stopped is False
            assert local_state.runaway_cost_tripped is False
        finally:
            monkeypatch.delenv("ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS", raising=False)
            reset_settings()
