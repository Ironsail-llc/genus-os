"""Tests for the fleet-wide runaway-token guard in runner._run_loop.

Runaway token caps and soft-token alerts are disabled by default (0): token
counts are usage telemetry, never a hard stop or alert spam trigger. Operators
who explicitly opt in via ROBOTHOR_RUNAWAY_HARD_CAP_TOKENS or
ROBOTHOR_RUNAWAY_ALERT_TOKENS still get bounded behavior.
"""

from __future__ import annotations

from robothor.engine.runner import RUNAWAY_TOKEN_ALERT, RUNAWAY_TOKEN_HARD_CAP


class TestRunawayTokenConstants:
    def test_alert_threshold_disabled_by_default(self) -> None:
        assert RUNAWAY_TOKEN_ALERT == 0

    def test_hard_cap_disabled_by_default(self) -> None:
        assert RUNAWAY_TOKEN_HARD_CAP == 0


class TestGuardLogic:
    """Pure-logic tests mirroring the disabled-by-default guard in loop_guards._runaway."""

    def _classify(
        self, used: int, alerted: bool, *, hard_cap: int = 0, alert_cap: int = 0
    ) -> tuple[str, bool]:
        if hard_cap > 0 and used >= hard_cap:
            return ("stop", alerted)
        if alert_cap > 0 and not alerted and used >= alert_cap:
            return ("alert", True)
        return ("continue", alerted)

    def test_default_disabled_never_stops_or_alerts_at_high_token_counts(self) -> None:
        action, alerted = self._classify(100_000_000, False)
        assert action == "continue"
        assert alerted is False

    def test_opt_in_soft_alert_fires_once(self) -> None:
        action, alerted = self._classify(500_000, False, alert_cap=500_000)
        assert action == "alert"
        assert alerted is True
        action2, alerted2 = self._classify(1_000_000, alerted, alert_cap=500_000)
        assert action2 == "continue"
        assert alerted2 is True

    def test_opt_in_hard_cap_stops(self) -> None:
        action, _ = self._classify(5_000_000, False, hard_cap=5_000_000)
        assert action == "stop"
