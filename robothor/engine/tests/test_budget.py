"""Tests for token/cost budget controls."""

from __future__ import annotations

import pytest

from robothor.engine.models import AgentConfig, AgentRun
from robothor.engine.runtime.budget import MonetaryBudget
from robothor.engine.session import AgentSession


class TestSessionBudgetCheck:
    def test_ok_when_no_budget(self):
        session = AgentSession("t")
        assert session.check_budget(0) == "ok"

    def test_ok_when_under_token_budget(self):
        session = AgentSession("t")
        session.run.input_tokens = 500
        session.run.output_tokens = 200
        assert session.check_budget(token_budget=1000) == "ok"

    def test_warning_when_approaching_token_budget(self):
        session = AgentSession("t")
        session.run.input_tokens = 700
        session.run.output_tokens = 200  # 900 total, 80% of 1000
        assert session.check_budget(token_budget=1000) == "warning"

    def test_exhausted_when_over_token_budget(self):
        session = AgentSession("t")
        session.run.input_tokens = 800
        session.run.output_tokens = 300  # 1100 > 1000
        assert session.check_budget(token_budget=1000) == "exhausted"

    def test_cost_not_enforced(self):
        """Cost is tracked but not enforced — high cost does not trigger exhaustion."""
        session = AgentSession("t")
        session.run.total_cost_usd = 100.0  # Very high cost
        assert session.check_budget() == "ok"

    def test_token_exhausted_with_high_cost(self):
        """Token budget exhaustion still works even with high cost."""
        session = AgentSession("t")
        session.run.input_tokens = 2000
        session.run.output_tokens = 0
        session.run.total_cost_usd = 0.001
        assert session.check_budget(token_budget=1000) == "exhausted"


class TestBudgetAgentConfig:
    def test_defaults_are_zero(self):
        config = AgentConfig(id="x", name="x")
        assert config.token_budget == 0

    def test_custom_values(self):
        config = AgentConfig(
            id="x",
            name="x",
            token_budget=50000,
        )
        assert config.token_budget == 50000


class TestBudgetAgentRun:
    def test_defaults(self):
        run = AgentRun()
        assert run.token_budget == 0
        assert run.cost_budget_usd == 0.0  # Still on AgentRun for tracking
        assert run.budget_exhausted is False


class TestMonetaryBudget:
    """Actual USD spend tracker with optional cap (None = unlimited)."""

    def test_unlimited_budget_never_exhausts(self):
        budget = MonetaryBudget(None)
        budget.record_cost(5000.0)
        assert budget.spent_usd == pytest.approx(5000.0)
        assert not budget.exhausted
        budget.check_admitted()

    def test_zero_cost_local_models_never_exhaust_monetary_budget(self):
        budget = MonetaryBudget(1.0)
        for _ in range(100):
            budget.record_cost(0.0)
            budget.record_cost(None)
        assert budget.spent_usd == pytest.approx(0.0)
        assert not budget.exhausted
        budget.check_admitted()

    def test_actual_usd_spend_stops_when_limit_reached(self):
        budget = MonetaryBudget(1.0)
        budget.check_admitted()
        budget.record_cost(0.6)
        budget.check_admitted()
        budget.record_cost(0.4)
        assert budget.exhausted
        with pytest.raises(ValueError, match="monetary budget exhausted"):
            budget.check_admitted()

    def test_negative_limit_is_rejected(self):
        with pytest.raises(ValueError, match="limit"):
            MonetaryBudget(-1.0)
