"""Tests for uniform fleet circuit-breakers, spend velocity, metrics, and operator API."""

from __future__ import annotations

import logging
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import APIRouter
from starlette.testclient import TestClient

from robothor.auth import tokens
from robothor.engine import budget_stops
from robothor.engine.config import EngineConfig
from robothor.engine.models import AgentConfig, AgentRun, DeliveryMode, RunStatus, StepType
from robothor.engine.workflow_edits import WorkflowEdits


class _FakeClock:
    """Deterministic monotonic clock for circuit-breaker window & cooldown tests."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _make_session(
    *,
    run_id: str = "run-fb-1",
    agent_id: str = "worker-agent",
    total_cost_usd: float = 0.0,
):
    run = SimpleNamespace(
        id=run_id,
        agent_id=agent_id,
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
    session = SimpleNamespace(
        run=run,
        run_id=run_id,
        messages=[],
        errors=[],
        interrupted_with=None,
        _step_counter=0,
    )
    session.consume_pending_steer = lambda: None
    session.consume_interrupt = lambda: None
    session.record_error = lambda r: session.errors.append(r)
    session.mark_interrupted = lambda note: setattr(session, "interrupted_with", note)
    return session


class TestBreakerSettingsDeclarations:
    """All fleet circuit-breaker settings are declared in robothor.settings.model."""

    def test_default_settings_values(self, monkeypatch):
        from robothor.settings import get_settings, reset_settings

        for var in (
            "ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS",
            "ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS",
            "ROBOTHOR_AGENT_BREAKER_ERROR_RATE",
            "ROBOTHOR_AGENT_BREAKER_MIN_SAMPLES",
            "ROBOTHOR_AGENT_BREAKER_WINDOW_SECONDS",
            "ROBOTHOR_AGENT_BREAKER_COOLDOWN_SECONDS",
            "ROBOTHOR_DAILY_COST_CAP_USD",
            "ROBOTHOR_AGENT_HOURLY_COST_CAP_USD",
        ):
            monkeypatch.delenv(var, raising=False)
        reset_settings()
        try:
            s = get_settings()
            assert s.engine.agent_breaker_consecutive_errors == 5
            assert s.engine.agent_breaker_identical_errors == 3
            assert s.engine.agent_breaker_error_rate == pytest.approx(0.60)
            assert s.engine.agent_breaker_min_samples == 5
            assert s.engine.agent_breaker_window_seconds == 3600
            assert s.engine.agent_breaker_cooldown_seconds == 900
            assert not hasattr(s.engine, "agent_breaker_mode")
            assert s.providers.daily_cost_cap_usd == pytest.approx(0.0)
            assert s.providers.agent_hourly_cost_cap_usd == pytest.approx(0.0)
            assert not hasattr(s.providers, "spend_breaker_mode")
        finally:
            reset_settings()


class TestAgentErrorBreaker:
    """Per-scope error-rate, consecutive-error, identical-error, half-open, and kill-switch."""

    def test_healthy_high_volume_traffic_never_trips(self):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(now=clock)
        for _ in range(500):
            decision = breaker.check("high-volume-agent")
            assert decision.allowed is True
            assert decision.state == "closed"
            breaker.record_outcome("high-volume-agent", ok=True)
            clock.advance(1.0)
        assert breaker.check("high-volume-agent").allowed is True

    def test_consecutive_errors_trips_open(self, caplog):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(
            consecutive_error_threshold=5,
            identical_error_threshold=0,
            error_rate_threshold=0.0,
            now=clock,
        )
        with caplog.at_level(logging.WARNING, logger="robothor.engine.fleet_breakers"):
            for i in range(4):
                breaker.record_outcome("alpha", ok=False, error=f"err-{i}")
                assert breaker.check("alpha").allowed is True
            breaker.record_outcome("alpha", ok=False, error="err-4")

        decision = breaker.check("alpha")
        assert decision.allowed is False
        assert decision.state == "open"
        assert decision.mode == "enforce"
        assert any(
            "circuit_breaker_tripped" in r.getMessage() and "scope=alpha" in r.getMessage()
            for r in caplog.records
        )

    def test_identical_error_signature_trips_early(self):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(
            consecutive_error_threshold=5,
            identical_error_threshold=3,
            error_rate_threshold=0.0,
            now=clock,
        )
        breaker.record_outcome("beta", ok=False, error="HTTP 503 upstream unavailable")
        breaker.record_outcome("beta", ok=False, error="HTTP 503 upstream unavailable")
        assert breaker.check("beta").allowed is True
        breaker.record_outcome("beta", ok=False, error="HTTP 503 upstream unavailable")
        decision = breaker.check("beta")
        assert decision.allowed is False
        assert decision.state == "open"
        assert "identical" in decision.reason

    def test_rolling_error_rate_trips_at_min_samples_and_expires(self):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(
            consecutive_error_threshold=0,
            identical_error_threshold=0,
            error_rate_threshold=0.60,
            min_samples=5,
            window_seconds=3600,
            now=clock,
        )
        # 2 ok, 2 errors -> 4 samples (< min_samples=5), stays closed
        breaker.record_outcome("gamma", ok=True)
        breaker.record_outcome("gamma", ok=False, error="e1")
        breaker.record_outcome("gamma", ok=True)
        breaker.record_outcome("gamma", ok=False, error="e2")
        assert breaker.check("gamma").allowed is True

        # 5th sample is an error -> 3/5 = 0.60 >= 0.60 -> trips open
        breaker.record_outcome("gamma", ok=False, error="e3")
        decision = breaker.check("gamma")
        assert decision.allowed is False
        assert decision.state == "open"
        assert "error_rate" in decision.reason

        # Separate scope with old failures outside rolling window stays closed
        breaker.record_outcome("delta", ok=False, error="old-1")
        breaker.record_outcome("delta", ok=False, error="old-2")
        breaker.record_outcome("delta", ok=False, error="old-3")
        clock.advance(3601.0)
        breaker.record_outcome("delta", ok=True)
        breaker.record_outcome("delta", ok=True)
        assert breaker.check("delta").allowed is True

    def test_cooldown_half_open_single_probe_and_recovery(self, caplog):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(
            consecutive_error_threshold=2,
            identical_error_threshold=0,
            error_rate_threshold=0.0,
            cooldown_seconds=900,
            now=clock,
        )
        breaker.record_outcome("probe-agent", ok=False, error="e1")
        breaker.record_outcome("probe-agent", ok=False, error="e2")
        assert breaker.check("probe-agent").allowed is False

        # Before cooldown expires, still open
        clock.advance(899.0)
        assert breaker.check("probe-agent").allowed is False

        # After cooldown, transitions to half_open and admits a single probe
        clock.advance(2.0)
        probe = breaker.check("probe-agent")
        assert probe.allowed is True
        assert probe.state == "half_open"

        # Second concurrent caller while probe is in flight is rejected
        concurrent = breaker.check("probe-agent")
        assert concurrent.allowed is False
        assert concurrent.state == "half_open"

        # Probe failure re-opens the breaker
        breaker.record_outcome("probe-agent", ok=False, error="still broken")
        assert breaker.check("probe-agent").allowed is False
        assert breaker.check("probe-agent").state == "open"

        # Advance cooldown again; probe succeeds -> closes and emits recovery log
        clock.advance(901.0)
        assert breaker.check("probe-agent").state == "half_open"
        with caplog.at_level(logging.INFO, logger="robothor.engine.fleet_breakers"):
            breaker.record_outcome("probe-agent", ok=True)
        after = breaker.check("probe-agent")
        assert after.allowed is True
        assert after.state == "closed"
        assert any(
            "circuit_breaker_recovered" in r.getMessage() and "scope=probe-agent" in r.getMessage()
            for r in caplog.records
        )

    def test_manual_kill_switch_ignores_cooldown_until_explicit_reset(self):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        clock = _FakeClock()
        breaker = AgentErrorBreaker(cooldown_seconds=60, now=clock)
        breaker.manual_trip("workflow:billing", "incident response pause")

        decision = breaker.check("workflow:billing")
        assert decision.allowed is False
        assert decision.state == "open"
        assert decision.manual is True

        # Even hours later, manual kill-switch stays open
        clock.advance(86400.0)
        still_open = breaker.check("workflow:billing")
        assert still_open.allowed is False
        assert still_open.manual is True

        # Explicit reset closes it
        breaker.reset("workflow:billing")
        recovered = breaker.check("workflow:billing")
        assert recovered.allowed is True
        assert recovered.state == "closed"
        assert recovered.manual is False

    def test_zero_consecutive_threshold_disables_in_memory_and_db_checks(self, monkeypatch):
        from datetime import UTC, datetime

        from robothor.engine.fleet_breakers import check_scheduled_breaker, get_fleet_breakers
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_AGENT_BREAKER_CONSECUTIVE_ERRORS", "0")
        monkeypatch.setenv("ROBOTHOR_AGENT_BREAKER_IDENTICAL_ERRORS", "0")
        monkeypatch.setenv("ROBOTHOR_AGENT_BREAKER_ERROR_RATE", "0.0")
        reset_settings()
        try:
            fleet = get_fleet_breakers()
            for i in range(10):
                fleet.agent_breaker.record_outcome("disabled-agent", ok=False, error=f"e-{i}")
            assert fleet.agent_breaker.check("disabled-agent").allowed is True

            agent = AgentConfig(
                id="disabled-agent", name="Disabled", delivery_mode=DeliveryMode.NONE
            )
            schedule = {"consecutive_errors": 12, "last_run_at": datetime.now(UTC)}
            with patch("robothor.engine.tracking.get_schedule", return_value=schedule):
                assert check_scheduled_breaker("disabled-agent", agent, tenant_id="t1") is False
            assert fleet.agent_breaker.check("disabled-agent").state == "closed"
        finally:
            reset_settings()

    def test_thread_safety_under_concurrent_updates(self):
        from robothor.engine.fleet_breakers import AgentErrorBreaker

        breaker = AgentErrorBreaker(consecutive_error_threshold=1000, error_rate_threshold=0.0)
        errors: list[Exception] = []

        def _worker(idx: int) -> None:
            try:
                for step in range(50):
                    breaker.record_outcome(f"agent-{idx % 4}", ok=(step % 2 == 0), error="boom")
                    breaker.check(f"agent-{idx % 4}")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


class TestSpendVelocityBreaker:
    """Rolling 1h/24h fleet & per-agent spend anomaly breaker."""

    def test_daily_and_per_agent_caps_enforce_and_recover(self):
        from robothor.engine.fleet_breakers import SpendVelocityBreaker

        clock = _FakeClock()
        breaker = SpendVelocityBreaker(
            hourly_cost_cap_usd=5.0,
            daily_cost_cap_usd=25.0,
            agent_hourly_cost_cap_usd=4.0,
            now=clock,
        )
        breaker.record_spend("agent-a", 3.5)
        assert breaker.check("agent-a").allowed is True

        # Cross per-agent hourly cap ($4.50 >= $4.00)
        breaker.record_spend("agent-a", 1.0)
        d_agent = breaker.check("agent-a")
        assert d_agent.allowed is False
        assert d_agent.state == "open"
        assert d_agent.mode == "enforce"
        assert d_agent.setting == "ROBOTHOR_AGENT_HOURLY_COST_CAP_USD"
        # Another agent is still below its own cap ($0 < $4) and fleet 24h ($4.50 < $25)
        assert breaker.check("agent-b").allowed is True

        # Crossing the legacy $5/hr reporting cap does NOT enforce a hard stop
        breaker.record_spend("agent-b", 3.0)
        breaker.record_spend("agent-c", 3.0)
        # Fleet 1h is now $10.50 (> $5.00 reporting cap), but agent-d is still allowed
        assert breaker.check("agent-d").allowed is True

        # Advance 2h -> hourly spend drops to 0, but 24h still holds $10.50
        clock.advance(7200.0)
        assert breaker.check("agent-a").allowed is True
        breaker.record_spend("agent-e", 8.0)
        clock.advance(7200.0)
        breaker.record_spend("agent-g", 7.0)
        # Now 24h fleet spend is $25.50 (>= $25.00) -> enforces fleet daily cap
        d_daily = breaker.check("agent-f")
        assert d_daily.allowed is False
        assert d_daily.setting == "ROBOTHOR_DAILY_COST_CAP_USD"

        # Advance 25h -> 24h window clears
        clock.advance(90000.0)
        assert breaker.check("agent-f").allowed is True

    def test_hourly_reporting_cap_is_informational_only(self):
        from robothor.engine.fleet_breakers import SpendVelocityBreaker

        clock = _FakeClock()
        breaker = SpendVelocityBreaker(
            hourly_cost_cap_usd=5.0,
            daily_cost_cap_usd=0.0,
            agent_hourly_cost_cap_usd=0.0,
            now=clock,
        )
        breaker.record_spend("agent-a", 12.0)
        decision = breaker.check("agent-a")
        assert decision.allowed is True
        assert decision.state == "closed"
        snap = breaker.snapshot()
        assert snap["state"] == "closed"
        assert snap["hourly_cost_cap_usd"] == pytest.approx(5.0)
        assert snap["fleet_1h_usd"] == pytest.approx(12.0)

    def test_sync_run_cost_does_not_double_count_tool_deltas(self):
        from robothor.engine.fleet_breakers import SpendVelocityBreaker

        clock = _FakeClock()
        breaker = SpendVelocityBreaker(hourly_cost_cap_usd=100.0, now=clock)
        breaker.record_spend("agent-a", 2.0, run_id="run-1")
        breaker.sync_run_cost("run-1", "agent-a", 3.5)
        breaker.sync_run_cost("run-1", "agent-a", 3.5)
        assert breaker.window_spend("agent-a")["fleet_1h_usd"] == pytest.approx(3.5)


class TestMetricsAndCircuitBreakersIntegration:
    """Prometheus metrics, budget_stops constants, and in-loop spend velocity checks."""

    def test_budget_stop_constants_and_counter(self):
        from robothor.engine import metrics

        assert budget_stops.AGENT_ERROR_BREAKER == "agent_error_breaker"
        assert budget_stops.SPEND_VELOCITY_CAP == "spend_velocity_cap"

        before = metrics.BUDGET_STOPS_TOTAL.labels(
            stop="spend_velocity_cap", mode="observe"
        )._value.get()
        session = _make_session()
        budget_stops.record(
            session,
            stop=budget_stops.SPEND_VELOCITY_CAP,
            reason="hourly spend exceeded",
            setting="ROBOTHOR_HOURLY_COST_CAP_USD",
            limit=5.0,
            observed=6.0,
            mode="observe",
        )
        after = metrics.BUDGET_STOPS_TOTAL.labels(
            stop="spend_velocity_cap", mode="observe"
        )._value.get()
        assert after == before + 1.0

    def test_stuck_loop_and_runaway_cost_emit_structured_log_and_metrics(self, monkeypatch, caplog):
        from robothor.engine import circuit_breakers as cb
        from robothor.engine import metrics
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_STUCK_LOOP_THRESHOLD", "2")
        monkeypatch.setenv("ROBOTHOR_RUNAWAY_COST_USD", "10.0")
        reset_settings()
        try:
            stuck_before = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
                breaker="stuck_loop", scope="worker-agent", mode="enforce"
            )._value.get()
            cost_before = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
                breaker="runaway_cost_cap", scope="worker-agent", mode="enforce"
            )._value.get()

            session = _make_session(total_cost_usd=0.0)
            state = cb.GuardState()
            cfg = SimpleNamespace(id="worker-agent")
            cb.record_tool_outcome(state, "read_file", {"p": "a"}, {"ok": True})
            cb.record_tool_outcome(state, "read_file", {"p": "a"}, {"ok": True})
            with caplog.at_level(logging.WARNING):
                assert cb.check_stuck_loop(session, cfg, state) is True
            assert (
                metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
                    breaker="stuck_loop", scope="worker-agent", mode="enforce"
                )._value.get()
                == stuck_before + 1.0
            )
            # One-shot per-run stop MUST NOT latch the stateful gauge to 1 (open)
            assert (
                metrics.CIRCUIT_BREAKER_STATE.labels(
                    breaker="stuck_loop", scope="worker-agent"
                )._value.get()
                == 0.0
            )
            assert any("circuit_breaker_tripped" in r.getMessage() for r in caplog.records)

            session2 = _make_session(run_id="run-fb-2", total_cost_usd=12.0)
            state2 = cb.GuardState()
            with patch("robothor.engine.circuit_breakers._spawn_runaway_cost_alert"):
                assert cb.check_runaway_cost(session2, cfg, state2) is True
            assert (
                metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
                    breaker="runaway_cost_cap", scope="worker-agent", mode="enforce"
                )._value.get()
                == cost_before + 1.0
            )
            assert (
                metrics.CIRCUIT_BREAKER_STATE.labels(
                    breaker="runaway_cost_cap", scope="worker-agent"
                )._value.get()
                == 0.0
            )
        finally:
            reset_settings()

    def test_record_tool_step_updates_spend_breaker_and_metric(self):
        from robothor.engine import circuit_breakers as cb
        from robothor.engine import metrics
        from robothor.engine.fleet_breakers import get_fleet_breakers

        before = metrics.SPEND_USD_TOTAL.labels(agent_id="worker-agent")._value.get()
        session = _make_session(run_id="run-delta-1", agent_id="worker-agent", total_cost_usd=0.0)
        state = cb.GuardState()
        cb.record_tool_step(
            state,
            session,
            "claude_code_status",
            {"job_id": "j1"},
            {"job_id": "j1", "status": "completed", "cost_usd": 1.25},
            error_msg=None,
        )
        assert session.run.total_cost_usd == pytest.approx(1.25)
        assert get_fleet_breakers().spend_breaker.window_spend("worker-agent")[
            "fleet_1h_usd"
        ] == pytest.approx(1.25)
        assert metrics.SPEND_USD_TOTAL.labels(
            agent_id="worker-agent"
        )._value.get() == pytest.approx(before + 1.25)

    def test_check_circuit_breakers_ignores_hourly_report_cap_and_enforces_configured_caps(
        self, monkeypatch
    ):
        from robothor.engine import circuit_breakers as cb
        from robothor.engine.fleet_breakers import get_fleet_breakers
        from robothor.settings import reset_settings

        monkeypatch.setenv("ROBOTHOR_HOURLY_COST_CAP_USD", "2.0")
        monkeypatch.setenv("ROBOTHOR_DAILY_COST_CAP_USD", "0.0")
        monkeypatch.setenv("ROBOTHOR_AGENT_HOURLY_COST_CAP_USD", "0.0")
        reset_settings()
        try:
            get_fleet_breakers().spend_breaker.record_spend("other-agent", 3.0)
            session = _make_session(run_id="run-rpt-1", agent_id="worker-agent", total_cost_usd=0.0)
            state = cb.GuardState()
            cfg = SimpleNamespace(id="worker-agent")

            # Crossing observe-only $2/hr reporting cap does NOT stop interactive runs
            # or duplicate spend_velocity_cap steps
            assert cb.check_circuit_breakers(session, cfg, state) is False
            assert session.run.budget_exhausted is False
            assert [
                s
                for s in session.run.steps
                if s.step_type == StepType.BUDGET_STOP and s.tool_name == "spend_velocity_cap"
            ] == []

            # Configure explicit daily spend-velocity cap -> enforces immediately
            monkeypatch.setenv("ROBOTHOR_DAILY_COST_CAP_USD", "2.5")
            reset_settings()
            session2 = _make_session(
                run_id="run-enf-1", agent_id="worker-agent", total_cost_usd=0.0
            )
            state2 = cb.GuardState()
            assert cb.check_circuit_breakers(session2, cfg, state2) is True
            assert session2.run.budget_exhausted is True
            enf_steps = [
                s
                for s in session2.run.steps
                if s.step_type == StepType.BUDGET_STOP and s.tool_name == "spend_velocity_cap"
            ]
            assert len(enf_steps) == 1
            assert enf_steps[0].tool_input["mode"] == "enforce"
            assert enf_steps[0].tool_input["setting"] == "ROBOTHOR_DAILY_COST_CAP_USD"
        finally:
            reset_settings()

    def test_run_finalizer_records_spend_for_interactive_and_subagent_runs(self, tmp_path):
        from robothor.engine import metrics
        from robothor.engine.fleet_breakers import get_fleet_breakers
        from robothor.engine.models import TriggerType
        from robothor.engine.run_finalizer import RunFinalizationMixin

        class _Finalizer(RunFinalizationMixin):
            def __init__(self, cfg: EngineConfig) -> None:
                self.config = cfg

        finalizer = _Finalizer(
            EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id="test-tenant")
        )
        interactive_before = metrics.SPEND_USD_TOTAL.labels(agent_id="chat-agent")._value.get()
        subagent_before = metrics.SPEND_USD_TOTAL.labels(agent_id="sub-worker")._value.get()

        # Pre-record a partial tool delta for the interactive run to verify deduplication
        get_fleet_breakers().spend_breaker.record_spend(
            "chat-agent", 0.40, run_id="run-interactive-1"
        )
        interactive_run = AgentRun(
            id="run-interactive-1",
            agent_id="chat-agent",
            trigger_type=TriggerType.WEBCHAT,
            status=RunStatus.COMPLETED,
            total_cost_usd=1.15,
        )
        subagent_run = AgentRun(
            id="run-sub-1",
            agent_id="sub-worker",
            parent_run_id="run-interactive-1",
            trigger_type=TriggerType.SUB_AGENT,
            status=RunStatus.COMPLETED,
            total_cost_usd=0.60,
        )

        with (
            patch.object(finalizer, "_persist_run_sync"),
            patch("robothor.engine.recent_actions.record_run"),
            patch("robothor.engine.run_person_link.emit_run_timeline_activity"),
        ):
            finalizer._finish_run(interactive_run)
            finalizer._finish_run(subagent_run)

        spend = get_fleet_breakers().spend_breaker
        assert spend.window_spend("chat-agent")["agent_1h_usd"] == pytest.approx(1.15)
        assert spend.window_spend("sub-worker")["agent_1h_usd"] == pytest.approx(0.60)
        assert spend.window_spend()["fleet_1h_usd"] == pytest.approx(1.75)
        assert metrics.SPEND_USD_TOTAL.labels(agent_id="chat-agent")._value.get() == pytest.approx(
            interactive_before + 1.15
        )
        assert metrics.SPEND_USD_TOTAL.labels(agent_id="sub-worker")._value.get() == pytest.approx(
            subagent_before + 0.60
        )


class TestSchedulerAndHooksWiring:
    """Uniform circuit-breaker wiring in scheduler.py and hooks.py."""

    def test_scheduler_trips_when_fleet_agent_or_spend_breaker_open(self, monkeypatch):
        from robothor.engine.fleet_breakers import get_fleet_breakers
        from robothor.engine.scheduler import CronScheduler
        from robothor.settings import reset_settings

        sched = CronScheduler(EngineConfig(tenant_id="test-tenant"), MagicMock())
        agent = AgentConfig(id="alice-agent", name="Alice", delivery_mode=DeliveryMode.NONE)

        # Manual kill-switch trips scheduler breaker
        get_fleet_breakers().agent_breaker.manual_trip("alice-agent", "maintenance")
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            assert sched._circuit_breaker_tripped("alice-agent", agent) is True

        # Reset allows it again
        get_fleet_breakers().agent_breaker.reset("alice-agent")
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            assert sched._circuit_breaker_tripped("alice-agent", agent) is False

        # Legacy hourly reporting cap does NOT trip scheduler via SpendVelocityBreaker
        monkeypatch.setenv("ROBOTHOR_HOURLY_COST_CAP_USD", "1.0")
        monkeypatch.setenv("ROBOTHOR_DAILY_COST_CAP_USD", "0.0")
        monkeypatch.setenv("ROBOTHOR_AGENT_HOURLY_COST_CAP_USD", "0.0")
        reset_settings()
        try:
            get_fleet_breakers().spend_breaker.record_spend("alice-agent", 2.0)
            with patch("robothor.engine.tracking.get_schedule", return_value=None):
                assert sched._circuit_breaker_tripped("alice-agent", agent) is False

            # Explicit per-agent hourly spend cap trips scheduler directly
            monkeypatch.setenv("ROBOTHOR_AGENT_HOURLY_COST_CAP_USD", "1.5")
            reset_settings()
            with patch("robothor.engine.tracking.get_schedule", return_value=None):
                assert sched._circuit_breaker_tripped("alice-agent", agent) is True
        finally:
            reset_settings()

    @pytest.mark.asyncio
    async def test_hooks_skip_tripped_agent_and_record_outcomes(self, tmp_path):
        from robothor.engine.fleet_breakers import get_fleet_breakers
        from robothor.engine.hooks import EventHooks

        config = EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id="test-tenant")
        runner = MagicMock()
        runner.execute = AsyncMock(
            return_value=AgentRun(
                id="run-hook-1",
                agent_id="hook-agent",
                status=RunStatus.FAILED,
                error_message="upstream 502",
                total_cost_usd=0.25,
            )
        )
        registry = EventHooks(config, runner)
        trigger = {"agent_id": "hook-agent", "message": "handle event", "include_payload": False}

        # When manually tripped, hook skips execution and queues agent for delayed retry
        get_fleet_breakers().agent_breaker.manual_trip("hook-agent", "paused by operator")
        failed: list[str] = []
        busy: list[str] = []
        with (
            patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new=AsyncMock()),
        ):
            await registry._run_agent_trigger(trigger, "crm", "task.created", {}, failed, busy)
        assert runner.execute.await_count == 0
        assert busy == ["hook-agent"]
        assert failed == []

        # Reset -> hook executes and records failure + spend into fleet breakers
        get_fleet_breakers().agent_breaker.reset("hook-agent")
        busy.clear()
        with (
            patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new=AsyncMock()),
            patch("robothor.engine.config.load_agent_config", return_value=None),
        ):
            await registry._run_agent_trigger(trigger, "crm", "task.created", {}, failed, busy)
        assert runner.execute.await_count == 1
        snap = get_fleet_breakers().snapshot()
        assert snap["agent_breakers"]["hook-agent"]["consecutive_errors"] == 1
        assert snap["spend_breaker"]["fleet_1h_usd"] == pytest.approx(0.25)

    @pytest.mark.asyncio
    async def test_handle_event_requeues_then_dead_letters_breaker_skipped_hook(self, tmp_path):
        from robothor.engine.fleet_breakers import get_fleet_breakers
        from robothor.engine.hooks import MAX_BUSY_REQUEUES, RETRY_AGENTS_FIELD, EventHooks

        config = EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id="test-tenant")
        runner = MagicMock()
        runner.execute = AsyncMock()
        hooks = EventHooks(config, runner)
        hooks._prefixed_to_bare = {"robothor:events:crm": "crm"}
        hooks._source_key = {"robothor:events:crm": "robothor:events:crm"}
        hooks._retry_key = {"robothor:events:crm": "robothor:events:crm:retry:engine"}
        hooks._event_triggers = {
            "crm": [
                {
                    "agent_id": "hook-agent",
                    "event_type": "task.created",
                    "message": "handle",
                    "include_payload": False,
                }
            ]
        }

        get_fleet_breakers().agent_breaker.manual_trip("hook-agent", "incident pause")
        redis_client = AsyncMock()
        spawned_coros: list[object] = []

        def _capture_spawn(coro, **_kwargs):
            spawned_coros.append(coro)
            coro.close()

        # 1. Under budget: event is scheduled for delayed requeue (never silently dropped)
        with (
            patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new=AsyncMock()),
            patch("robothor.engine.hooks.get_task_registry") as mock_reg,
        ):
            mock_reg.return_value.spawn.side_effect = _capture_spawn
            await hooks._handle_event(
                "robothor:events:crm",
                "1-0",
                {"type": "task.created", "tenant_id": "test-tenant"},
                redis_client,
                "engine",
            )
        assert runner.execute.await_count == 0
        assert len(spawned_coros) == 1
        redis_client.xack.assert_awaited_once_with("robothor:events:crm", "engine", "1-0")

        # 2. Once requeue budget is exhausted, event is moved to the stream DLQ
        redis_client.reset_mock()
        with (
            patch("robothor.engine.hooks.try_acquire", new=AsyncMock(return_value=True)),
            patch("robothor.engine.hooks.release", new=AsyncMock()),
        ):
            await hooks._handle_event(
                "robothor:events:crm",
                "2-0",
                {
                    "type": "task.created",
                    "tenant_id": "test-tenant",
                    "_busy_requeue_count": str(MAX_BUSY_REQUEUES),
                },
                redis_client,
                "engine",
            )
        assert runner.execute.await_count == 0
        redis_client.xadd.assert_awaited_once()
        dlq_stream, dlq_payload = redis_client.xadd.call_args.args[:2]
        assert dlq_stream == "robothor:events:crm:dlq"
        assert dlq_payload[RETRY_AGENTS_FIELD] == "hook-agent"
        redis_client.xack.assert_awaited_once_with("robothor:events:crm", "engine", "2-0")

    def test_half_open_single_probe_enforced_across_callers(self):
        from robothor.engine.fleet_breakers import (
            AgentErrorBreaker,
            check_hook_breaker,
            check_scheduled_breaker,
            check_workflow_breaker,
            get_fleet_breakers,
        )

        clock = _FakeClock()
        fleet = get_fleet_breakers()
        fleet.agent_breaker = AgentErrorBreaker(
            consecutive_error_threshold=2,
            identical_error_threshold=0,
            error_rate_threshold=0.0,
            cooldown_seconds=60,
            now=clock,
        )

        for scope in ("sched-a", "hook-a", "workflow:wf-a"):
            fleet.agent_breaker.record_outcome(scope, ok=False, error="e1")
            fleet.agent_breaker.record_outcome(scope, ok=False, error="e2")
        clock.advance(61.0)

        agent = AgentConfig(id="sched-a", name="Sched A", delivery_mode=DeliveryMode.NONE)
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            # First caller admitted as single probe; second concurrent caller MUST be blocked
            assert check_scheduled_breaker("sched-a", agent, tenant_id="test-tenant") is False
            assert check_scheduled_breaker("sched-a", agent, tenant_id="test-tenant") is True

        assert check_hook_breaker("hook-a", tenant_id="test-tenant") is False
        assert check_hook_breaker("hook-a", tenant_id="test-tenant") is True

        assert check_workflow_breaker("workflow:wf-a", tenant_id="test-tenant") is False
        assert check_workflow_breaker("workflow:wf-a", tenant_id="test-tenant") is True

    def test_two_scope_heartbeat_probe_resolves_parent_agent_and_releases_on_refusal(self):
        from robothor.engine.fleet_breakers import (
            AgentErrorBreaker,
            check_hook_breaker,
            check_scheduled_breaker,
            get_fleet_breakers,
            record_run_outcome,
            release_breaker_probe,
        )

        clock = _FakeClock()
        fleet = get_fleet_breakers()
        fleet.agent_breaker = AgentErrorBreaker(
            consecutive_error_threshold=2,
            identical_error_threshold=0,
            error_rate_threshold=0.0,
            cooldown_seconds=60,
            now=clock,
        )
        # Trip bare agent scope
        fleet.agent_breaker.record_outcome("main", ok=False, error="e1")
        fleet.agent_breaker.record_outcome("main", ok=False, error="e2")
        clock.advance(61.0)

        main_cfg = AgentConfig(id="main", name="Main", delivery_mode=DeliveryMode.NONE)
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            # Heartbeat sub-scope admits main's single half-open probe
            assert check_scheduled_breaker("main:heartbeat", main_cfg, tenant_id="t1") is False
        # Concurrent hook on bare main is rejected while heartbeat probe is in flight
        assert check_hook_breaker("main", tenant_id="t1") is True

        # If admission refuses the run before execution, releasing the probe lets the next try run
        release_breaker_probe("main:heartbeat", agent_id="main")
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            assert check_scheduled_breaker("main:heartbeat", main_cfg, tenant_id="t1") is False

        # Recording heartbeat success closes BOTH main:heartbeat and parent main (no stale half_open)
        record_run_outcome("main:heartbeat", agent_id="main", ok=True)
        snap = fleet.agent_breaker.snapshot()
        assert snap["main"]["state"] == "closed"
        assert check_hook_breaker("main", tenant_id="t1") is False

    def test_db_backed_scheduler_emits_trip_once_and_honors_cooldown(self):
        from datetime import UTC, datetime, timedelta

        from robothor.engine import metrics
        from robothor.engine.fleet_breakers import (
            AgentErrorBreaker,
            check_scheduled_breaker,
            get_fleet_breakers,
        )

        clock = _FakeClock()
        fleet = get_fleet_breakers()
        fleet.agent_breaker = AgentErrorBreaker(
            consecutive_error_threshold=5,
            identical_error_threshold=0,
            error_rate_threshold=0.0,
            cooldown_seconds=900,
            now=clock,
        )
        agent = AgentConfig(id="db-agent", name="DB Agent", delivery_mode=DeliveryMode.NONE)
        recent_schedule = {"consecutive_errors": 5, "last_run_at": datetime.now(UTC)}

        trips_before = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
            breaker="agent_error_breaker", scope="db-agent", mode="enforce"
        )._value.get()
        mock_create_task = MagicMock(return_value="task-1")

        with (
            patch("robothor.engine.tracking.get_schedule", return_value=recent_schedule),
            patch("robothor.crm.dal.create_task", mock_create_task),
        ):
            # 3 consecutive scheduler ticks while open
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True

        trips_after = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
            breaker="agent_error_breaker", scope="db-agent", mode="enforce"
        )._value.get()
        assert trips_after == trips_before + 1.0
        assert mock_create_task.call_count == 1

        # Advance past cooldown -> persisted DB pause stays OPEN (does NOT auto-lift for
        # slower hourly/daily cron jobs), matching agent_schedules.consecutive_errors and
        # the Automations reset-breaker contract.
        clock.advance(901.0)
        with patch("robothor.engine.tracking.get_schedule", return_value=recent_schedule):
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True

        # Cold-start with an hourly/daily job whose last_run_at is 2 hours ago MUST stay skipped
        fleet.agent_breaker.reset("db-agent")
        old_schedule = {
            "consecutive_errors": 5,
            "last_run_at": datetime.now(UTC) - timedelta(seconds=7200),
        }
        with (
            patch("robothor.engine.tracking.get_schedule", return_value=old_schedule),
            patch("robothor.crm.dal.create_task", MagicMock(return_value="task-2")) as mock_task2,
        ):
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True
            assert mock_task2.call_count == 1

        # Cron persisted pause on bare agent_id MUST NOT block heartbeat or hook triggers
        with (
            patch("robothor.engine.tracking.get_schedule", return_value=None),
        ):
            assert check_scheduled_breaker("db-agent:heartbeat", agent, tenant_id="t1") is False
        from robothor.engine.fleet_breakers import check_hook_breaker, record_run_outcome

        assert check_hook_breaker("db-agent", tenant_id="t1") is False

        # Passing hook on a DB-paused agent MUST NOT flap the persisted cron pause,
        # emit recovery/re-trip telemetry, or spawn duplicate CRM pause tasks.
        trips_before_hook = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
            breaker="agent_error_breaker", scope="db-agent", mode="enforce"
        )._value.get()
        with (
            patch("robothor.engine.fleet_breakers.emit_breaker_recovery") as mock_recovery,
            patch("robothor.engine.tracking.get_schedule", return_value=old_schedule),
            patch("robothor.crm.dal.create_task", MagicMock(return_value="task-dup")) as mock_dup,
        ):
            record_run_outcome("db-agent", agent_id="db-agent", ok=True)
            mock_recovery.assert_not_called()
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True
            mock_dup.assert_not_called()
        trips_after_hook = metrics.CIRCUIT_BREAKER_TRIPS_TOTAL.labels(
            breaker="agent_error_breaker", scope="db-agent", mode="enforce"
        )._value.get()
        assert trips_after_hook == trips_before_hook
        assert fleet.agent_breaker.snapshot()["db-agent"]["persisted_pause"] is True
        assert fleet.agent_breaker.snapshot()["db-agent"]["state"] == "open"

        # A single failing hook MUST NOT inherit the cron's DB consecutive_errors
        # streak and prematurely lock out hooks or heartbeats.
        record_run_outcome("db-agent", agent_id="db-agent", ok=False, error="transient timeout")
        assert check_hook_breaker("db-agent", tenant_id="t1") is False
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            assert check_scheduled_breaker("db-agent:heartbeat", agent, tenant_id="t1") is False

        # Manual kill-switch on bare agent_id STILL blocks heartbeat and hooks
        fleet.agent_breaker.manual_trip("db-agent", "operator kill-switch")
        with patch("robothor.engine.tracking.get_schedule", return_value=None):
            assert check_scheduled_breaker("db-agent:heartbeat", agent, tenant_id="t1") is True
        assert check_hook_breaker("db-agent", tenant_id="t1") is True
        fleet.agent_breaker.reset("db-agent")
        with patch("robothor.engine.tracking.get_schedule", return_value=old_schedule):
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is True

        # Operator resets DB consecutive_errors via Automations dashboard -> unpauses cleanly
        reset_schedule = {"consecutive_errors": 0, "last_run_at": datetime.now(UTC)}
        with patch("robothor.engine.tracking.get_schedule", return_value=reset_schedule):
            assert check_scheduled_breaker("db-agent", agent, tenant_id="t1") is False

    @pytest.mark.asyncio
    async def test_daemon_startup_warms_spend_breaker(self):
        from robothor.engine.daemon import _warm_fleet_breakers
        from robothor.engine.fleet_breakers import get_fleet_breakers

        with patch.object(
            get_fleet_breakers().spend_breaker, "seed_from_runs", return_value=7
        ) as mock_seed:
            seeded = await _warm_fleet_breakers("test-tenant")
        assert seeded == 7
        mock_seed.assert_called_once_with(tenant_id="test-tenant")

    @pytest.mark.asyncio
    async def test_workflow_backlog_drain_blocks_queued_entries_when_tripped(
        self, monkeypatch, tmp_path
    ):
        import asyncio

        from robothor.engine import workflow_backlog
        from robothor.engine.fleet_breakers import get_fleet_breakers

        monkeypatch.setattr(workflow_backlog, "ERROR_RETRY_SECONDS", 0.02)

        class _FakeStreamRedis:
            def __init__(self) -> None:
                self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
                self.hashes: dict[str, dict[str, str]] = {}
                self._seq = 0

            async def xlen(self, key: str) -> int:
                return len(self.streams.get(key, []))

            async def xadd(self, key: str, fields: dict[str, Any]) -> str:
                self._seq += 1
                msg_id = f"1700000000000-{self._seq}"
                self.streams.setdefault(key, []).append(
                    (msg_id, {str(k): str(v) for k, v in fields.items()})
                )
                return msg_id

            async def xrange(
                self,
                key: str,
                min: str = "-",  # noqa: A002
                max: str = "+",  # noqa: A002
                count: int | None = None,
            ) -> list[tuple[str, dict[str, str]]]:
                items = self.streams.get(key, [])
                if min.startswith("("):
                    after = min[1:]
                    items = [it for it in items if it[0] > after]
                return items[:count] if count is not None else list(items)

            async def xdel(self, key: str, msg_id: str) -> int:
                items = self.streams.get(key, [])
                self.streams[key] = [it for it in items if it[0] != msg_id]
                return 1

            async def hget(self, key: str, field: str) -> str | None:
                return self.hashes.get(key, {}).get(field)

            async def hsetnx(self, key: str, field: str, value: str) -> int:
                h = self.hashes.setdefault(key, {})
                if field in h:
                    return 0
                h[field] = value
                return 1

            async def hdel(self, key: str, field: str) -> int:
                return 1 if self.hashes.get(key, {}).pop(field, None) is not None else 0

        fake_redis = _FakeStreamRedis()
        wf_obj = SimpleNamespace(id="demo", concurrent=False, concurrency_key="", triggers=[])
        wf_engine = MagicMock()
        wf_engine.get_workflow.return_value = wf_obj
        wf_engine.edits = WorkflowEdits(tmp_path)
        wf_engine.first_step_free_slots.return_value = None
        wf_engine.first_step_rate_wait.return_value = 0.0
        wf_engine.reserve_first_step.return_value = None
        wf_engine.execute = AsyncMock(
            return_value=SimpleNamespace(
                id="wf-backlog-run-1",
                status=RunStatus.COMPLETED,
                error_message=None,
                total_cost_usd=0.0,
            )
        )

        # Trip BEFORE resuming a non-empty backlog (simulates kill-switch on queued work)
        from robothor.engine import metrics

        stops_before = metrics.BUDGET_STOPS_TOTAL.labels(
            stop="agent_error_breaker", mode="enforce"
        )._value.get()
        get_fleet_breakers().agent_breaker.manual_trip("workflow:demo", "kill-switch active")
        backlog = workflow_backlog.WorkflowBacklog("test-tenant", lambda: wf_engine)
        await fake_redis.xadd(
            backlog.key("demo"),
            {
                "id": "ev-queued-1",
                "type": "task.created",
                workflow_backlog.STREAM_FIELD: "crm",
                workflow_backlog.TYPE_FIELD: "task.created",
            },
        )
        await backlog.resume(fake_redis, ["demo"])
        try:
            await asyncio.sleep(0.08)
            assert wf_engine.execute.await_count == 0
            assert await fake_redis.xlen(backlog.key("demo")) == 1
            # Multiple 0.02s retry polls must emit only ONE admission budget_stop, not one per poll
            stops_after = metrics.BUDGET_STOPS_TOTAL.labels(
                stop="agent_error_breaker", mode="enforce"
            )._value.get()
            assert stops_after == stops_before + 1.0

            # Reset breaker -> queued entry now drains and executes once
            get_fleet_breakers().agent_breaker.reset("workflow:demo")
            await asyncio.sleep(0.08)
            assert wf_engine.execute.await_count == 1
            assert await fake_redis.xlen(backlog.key("demo")) == 0
        finally:
            await backlog.stop(timeout=1.0)


class TestBreakersOperatorAPI:
    """GET /api/breakers, POST /api/breakers/{scope}/trip, POST /api/breakers/{scope}/reset."""

    @pytest.fixture
    def api_client(self, tmp_path, monkeypatch):
        monkeypatch.delenv("GENUS_INSECURE_DEV_MODE", raising=False)
        monkeypatch.setenv("ROBOTHOR_ENGINE_HOST", "0.0.0.0")
        monkeypatch.setenv(
            "GENUS_AUTH_SIGNING_KEY", "engine-auth-test-key-that-is-at-least-32-bytes"
        )
        tokens.reset_signing_key_cache()

        config = EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id="test-tenant")
        from robothor.engine.health import create_health_app

        with (
            patch("robothor.engine.dashboards.get_dashboard_router", return_value=APIRouter()),
            patch("robothor.engine.dashboards.get_public_router", return_value=APIRouter()),
            patch("robothor.engine.dashboards.get_completion_router", return_value=APIRouter()),
            patch("robothor.engine.webhooks.get_webhook_router", return_value=APIRouter()),
        ):
            app = create_health_app(config, runner=None)
        return TestClient(app, raise_server_exceptions=False)

    def _headers(self, role: str) -> dict[str, str]:
        tok = tokens.issue_access_token("human-1", "test-tenant", role)
        return {"Authorization": f"Bearer {tok}"}

    def test_auth_boundaries_for_breaker_endpoints(self, api_client):
        # Unauthenticated rejected everywhere
        assert api_client.get("/api/breakers").status_code == 401
        assert api_client.post("/api/breakers/alpha/trip").status_code == 401
        assert api_client.post("/api/breakers/alpha/reset").status_code == 401

        # Member can inspect, cannot trip or reset (requires engine:control)
        assert api_client.get("/api/breakers", headers=self._headers("member")).status_code == 200
        assert (
            api_client.post("/api/breakers/alpha/trip", headers=self._headers("member")).status_code
            == 403
        )
        assert (
            api_client.post(
                "/api/breakers/alpha/reset", headers=self._headers("member")
            ).status_code
            == 403
        )

    def test_admin_trip_inspect_and_reset_roundtrip(self, api_client):
        admin = self._headers("admin")

        resp_trip = api_client.post(
            "/api/breakers/email-responder/trip",
            json={"reason": "investigating upstream errors"},
            headers=admin,
        )
        assert resp_trip.status_code == 200, resp_trip.text
        body_trip = resp_trip.json()
        assert body_trip["scope"] == "email-responder"
        assert body_trip["state"] == "open"
        assert body_trip["manual"] is True

        resp_get = api_client.get("/api/breakers", headers=admin)
        assert resp_get.status_code == 200
        snap = resp_get.json()
        assert "agent_breakers" in snap
        assert "spend_breaker" in snap
        assert "model_breakers" in snap
        assert "email-responder" in snap["manual_trips"]
        assert snap["agent_breakers"]["email-responder"]["state"] == "open"

        with patch("robothor.engine.tracking.update_schedule_state", return_value=True):
            resp_reset = api_client.post("/api/breakers/email-responder/reset", headers=admin)
        assert resp_reset.status_code == 200, resp_reset.text
        assert resp_reset.json()["state"] == "closed"

        snap2 = api_client.get("/api/breakers", headers=admin).json()
        assert "email-responder" not in snap2["manual_trips"]

    @pytest.mark.asyncio
    async def test_workflow_kill_switch_blocks_cron_and_hook_runs(self, api_client, tmp_path):
        from robothor.engine.hooks import RETRY_WORKFLOWS_FIELD, EventHooks
        from robothor.engine.scheduler import CronScheduler

        admin = self._headers("admin")
        resp = api_client.post(
            "/api/breakers/workflow:demo/trip",
            json={"reason": "incident pause"},
            headers=admin,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["scope"] == "workflow:demo"
        assert resp.json()["manual"] is True

        config = EngineConfig(workspace=tmp_path, manifest_dir=tmp_path, tenant_id="test-tenant")
        wf_engine = MagicMock()
        wf_engine.edits = WorkflowEdits(tmp_path)
        wf_engine.execute = AsyncMock(
            return_value=SimpleNamespace(
                id="wf-run-1",
                status=RunStatus.COMPLETED,
                duration_ms=42,
                error_message=None,
                total_cost_usd=0.0,
            )
        )

        # 1. Cron-triggered workflow is blocked while tripped
        sched = CronScheduler(config, MagicMock(), workflow_engine=wf_engine)
        await sched._run_workflow("demo")
        assert wf_engine.execute.await_count == 0

        # 2. Hook-triggered workflow is blocked and dead-lettered (not silently dropped)
        hooks = EventHooks(config, MagicMock(), workflow_engine=wf_engine)
        hooks._source_key = {"robothor:events:crm": "robothor:events:crm"}
        hooks.backlog.enqueue = AsyncMock(return_value=True)
        wf_obj = SimpleNamespace(id="demo", concurrent=False, concurrency_key="", triggers=[])
        redis_client = AsyncMock()
        await hooks._run_workflow(
            wf_obj,
            "crm",
            "task.created",
            {"type": "task.created", "id": "ev-1"},
            redis_client,
            "robothor:events:crm",
        )
        assert hooks.backlog.enqueue.await_count == 0
        redis_client.xadd.assert_awaited_once()
        dlq_stream, dlq_payload = redis_client.xadd.call_args.args[:2]
        assert dlq_stream == "robothor:events:crm:dlq"
        assert dlq_payload[RETRY_WORKFLOWS_FIELD] == "demo"

        # 3. Reset restores both cron and hook workflow execution
        with patch("robothor.engine.tracking.update_schedule_state", return_value=True):
            reset_resp = api_client.post("/api/breakers/workflow:demo/reset", headers=admin)
        assert reset_resp.status_code == 200, reset_resp.text

        await sched._run_workflow("demo")
        assert wf_engine.execute.await_count == 1

        await hooks._run_workflow(
            wf_obj,
            "crm",
            "task.created",
            {"type": "task.created", "id": "ev-2"},
            redis_client,
            "robothor:events:crm",
        )
        assert hooks.backlog.enqueue.await_count == 1

    def test_slash_containing_model_id_reset_and_auth(self, api_client):
        from robothor.engine.model_breaker import get_model_breaker

        model_id = "openrouter/anthropic/claude-haiku-4.5"
        mb = get_model_breaker()
        for _ in range(mb.threshold):
            mb.record_failure(model_id, "401 revoked")
        assert mb.is_open(model_id) is True

        # Member must still be forbidden on slash-containing control path
        member_resp = api_client.post(
            f"/api/breakers/{model_id}/reset", headers=self._headers("member")
        )
        assert member_resp.status_code == 403
        assert mb.is_open(model_id) is True

        # Admin reset clears ModelBreaker via public ModelBreaker.reset()
        with patch("robothor.engine.tracking.update_schedule_state", return_value=True):
            admin_resp = api_client.post(
                f"/api/breakers/{model_id}/reset", headers=self._headers("admin")
            )
        assert admin_resp.status_code == 200, admin_resp.text
        assert admin_resp.json()["scope"] == model_id
        assert mb.is_open(model_id) is False

    def test_log_injection_sanitized_on_trip_and_reset(self, api_client, caplog):
        from robothor.engine.routers.breakers import _sanitize_log_value

        # Direct unit check for CR, LF, C0/C1 control chars, and length cap
        sanitized = _sanitize_log_value("my-agent\ninjected\r\x00\x1bline")
        assert "\n" not in sanitized
        assert "\r" not in sanitized
        assert "\x00" not in sanitized
        assert "\x1b" not in sanitized
        assert len(_sanitize_log_value("x" * 500)) <= 200

        admin = self._headers("admin")
        with caplog.at_level(logging.DEBUG):
            # Starlette matches %0D (\r) inside {scope:path} and JSON body carries \n/\r/\x00
            resp_trip = api_client.post(
                "/api/breakers/my-agent%0Dinjected%09line/trip",
                json={"reason": "operator\nforged=true\r\x00note"},
                headers=admin,
            )
            assert resp_trip.status_code == 200, resp_trip.text
            trip_body = resp_trip.json()
            assert "\n" not in trip_body["scope"]
            assert "\r" not in trip_body["scope"]
            assert "\t" not in trip_body["scope"]
            assert "\n" not in trip_body["reason"]
            assert "\r" not in trip_body["reason"]
            assert "\x00" not in trip_body["reason"]

            with (
                patch(
                    "robothor.engine.model_breaker.get_model_breaker",
                    side_effect=RuntimeError("boom"),
                ),
                patch(
                    "robothor.engine.tracking.update_schedule_state",
                    side_effect=RuntimeError("db down"),
                ),
            ):
                resp_reset = api_client.post(
                    "/api/breakers/my-agent%0Dinjected%09line/reset",
                    headers=admin,
                )
            assert resp_reset.status_code == 200, resp_reset.text

        for record in caplog.records:
            if record.name in (
                "robothor.engine.routers.breakers",
                "robothor.engine.fleet_breakers",
            ):
                msg = record.getMessage()
                assert "\n" not in msg
                assert "\r" not in msg
