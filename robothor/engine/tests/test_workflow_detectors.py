"""Tests for the workflow-health detectors (stuck runs + failure streaks).

These mirror the zombie-runner detector tests: read-only observers over
workflow_runs that fire fingerprinted, deduped alerts and never mutate
state (the daemon reaper owns the state transition).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from robothor.engine import detectors


@pytest.fixture(autouse=True)
def _clear_dedup():
    detectors._dedup.clear()
    yield
    detectors._dedup.clear()


class TestStuckWorkflowDetector:
    @pytest.mark.asyncio
    async def test_fires_for_stuck_runs_with_fingerprint(self) -> None:
        stuck = [
            {
                "id": "wfrun-1",
                "workflow_id": "email-pipeline",
                "started_at": "2026-08-20T00:00:00",
                "age_s": 7200,
            }
        ]
        with (
            patch("robothor.engine.detectors.check_stuck_workflow_runs", return_value=stuck),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.stuck_workflow_detector() == 1
        mock_alert.assert_awaited_once()
        level, title, body = mock_alert.await_args.args
        assert level == "warning"
        assert "email-pipeline" in body
        assert "wfrun-1" in body
        assert mock_alert.await_args.kwargs.get("kind") == "stuck_workflow_run"
        assert mock_alert.await_args.kwargs.get("alert_id") == "workflow-stuck:wfrun-1"
        assert "workflow-stuck:wfrun-1" in detectors._dedup

    @pytest.mark.asyncio
    async def test_dedup_suppresses_repeat(self) -> None:
        stuck = [{"id": "wfrun-1", "workflow_id": "wf", "started_at": None, "age_s": 9000}]
        with (
            patch("robothor.engine.detectors.check_stuck_workflow_runs", return_value=stuck),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.stuck_workflow_detector() == 1
            assert await detectors.stuck_workflow_detector() == 0
        assert mock_alert.await_count == 1

    @pytest.mark.asyncio
    async def test_kill_switch(self, monkeypatch) -> None:
        monkeypatch.setenv("ROBOTHOR_DETECTORS_ENABLED", "0")
        with patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert:
            assert await detectors.stuck_workflow_detector() == 0
            assert await detectors.workflow_failure_streak_detector() == 0
        mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_query_failure_returns_zero(self) -> None:
        with (
            patch(
                "robothor.engine.detectors.check_stuck_workflow_runs",
                side_effect=Exception("db down"),
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.stuck_workflow_detector() == 0
        mock_alert.assert_not_called()


class TestWorkflowFailureStreakDetector:
    @pytest.mark.asyncio
    async def test_fires_for_repeated_failures(self) -> None:
        streaks = [
            {
                "workflow_id": "monthly-goal-review",
                "streak": 4,
                "last_error": "Step review failed: Agent config not found: retired-agent",
            }
        ]
        with (
            patch(
                "robothor.engine.detectors.check_workflow_failure_streaks",
                return_value=streaks,
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.workflow_failure_streak_detector() == 1
        mock_alert.assert_awaited_once()
        level, title, body = mock_alert.await_args.args
        assert level == "warning"
        assert "monthly-goal-review" in title
        assert "retired-agent" in body
        assert "workflow-failing:monthly-goal-review" in detectors._dedup

    @pytest.mark.asyncio
    async def test_dedup_suppresses_repeat(self) -> None:
        streaks = [{"workflow_id": "wf-x", "streak": 3, "last_error": "boom"}]
        with (
            patch(
                "robothor.engine.detectors.check_workflow_failure_streaks",
                return_value=streaks,
            ),
            patch("robothor.engine.alerts.alert", new=AsyncMock()) as mock_alert,
        ):
            assert await detectors.workflow_failure_streak_detector() == 1
            assert await detectors.workflow_failure_streak_detector() == 0
        assert mock_alert.await_count == 1


class TestCheckQueries:
    """The check_* helpers run real SQL against workflow_runs — verify the
    query shape with a fake connection (rows are aggregated in SQL)."""

    def test_check_stuck_workflow_runs_queries_running_rows(self) -> None:
        executed: list[str] = []

        class _Cur:
            def execute(self, sql, params=None):
                executed.append(sql)

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("robothor.db.connection.get_connection", return_value=_Conn()):
            assert detectors.check_stuck_workflow_runs() == []
        assert executed
        sql = executed[0]
        assert "workflow_runs" in sql
        assert "'running'" in sql

    def test_check_workflow_failure_streaks_queries_terminal_rows(self) -> None:
        executed: list[str] = []

        class _Cur:
            def execute(self, sql, params=None):
                executed.append(sql)

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("robothor.db.connection.get_connection", return_value=_Conn()):
            assert detectors.check_workflow_failure_streaks() == []
        assert executed
        sql = executed[0]
        assert "workflow_runs" in sql
        assert "failed" in sql

    def test_check_workflow_failure_streaks_has_recency_window(self) -> None:
        """Frozen streaks (retired/paused workflows) must not re-fire forever."""
        executed: list[tuple[str, tuple]] = []

        class _Cur:
            def execute(self, sql, params=None):
                executed.append((sql, params))

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("robothor.db.connection.get_connection", return_value=_Conn()):
            detectors.check_workflow_failure_streaks()
        sql, params = executed[0]
        assert "started_at >=" in sql
        # default window: 14 days
        assert params[0] == 14

    def test_check_workflow_failure_streaks_window_env_override(self, monkeypatch) -> None:
        monkeypatch.setenv("ROBOTHOR_WORKFLOW_STREAK_WINDOW_DAYS", "35")
        executed: list[tuple[str, tuple]] = []

        class _Cur:
            def execute(self, sql, params=None):
                executed.append((sql, params))

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("robothor.db.connection.get_connection", return_value=_Conn()):
            detectors.check_workflow_failure_streaks()
        assert executed[0][1][0] == 35

    @staticmethod
    def _conn_returning(rows):
        class _Cur:
            def execute(self, sql, params=None):
                pass

            def fetchall(self):
                return rows

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _Conn()

    def test_check_stuck_workflow_runs_uses_per_workflow_timeout(self) -> None:
        """A run inside its workflow's own (longer) budget is not stuck."""
        rows = [
            {"id": "r1", "workflow_id": "pr-review-run", "started_at": None, "age_s": 1800},
            {"id": "r2", "workflow_id": "pr-review-run", "started_at": None, "age_s": 5000},
        ]
        engine = SimpleNamespace(
            get_workflow=lambda wid: (
                SimpleNamespace(timeout_seconds=3600) if wid == "pr-review-run" else None
            )
        )
        with (
            patch("robothor.db.connection.get_connection", return_value=self._conn_returning(rows)),
            patch("robothor.engine.workflow_registry.get_workflow_engine", return_value=engine),
        ):
            stuck = detectors.check_stuck_workflow_runs()
        assert [s["id"] for s in stuck] == ["r2"]

    def test_check_stuck_workflow_runs_falls_back_to_default(self) -> None:
        """An unknown workflow keeps the calmed platform default (900s + 1200s grace)."""
        rows = [
            {"id": "r0", "workflow_id": "unknown-wf", "started_at": None, "age_s": 1600},
            {"id": "r1", "workflow_id": "unknown-wf", "started_at": None, "age_s": 2200},
        ]
        with (
            patch("robothor.db.connection.get_connection", return_value=self._conn_returning(rows)),
            patch("robothor.engine.workflow_registry.get_workflow_engine", return_value=None),
        ):
            stuck = detectors.check_stuck_workflow_runs()
        assert [s["id"] for s in stuck] == ["r1"]

    def test_check_stuck_workflow_runs_keeps_a_grace_floor_in_sql(self) -> None:
        """Young healthy runs never fill the candidate window: SQL floors at the grace."""
        executed: list[tuple[str, tuple | None]] = []

        class _Cur:
            def execute(self, sql, params=None):
                executed.append((sql, params))

            def fetchall(self):
                return []

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("robothor.db.connection.get_connection", return_value=_Conn()):
            detectors.check_stuck_workflow_runs(timeout_seconds=900, grace_seconds=600)
        sql, params = executed[0]
        assert "make_interval" in sql
        assert params == (600,)

    def test_workflow_timeout_lookup_failure_is_logged(self, caplog) -> None:
        """A failing lookup still falls back to the default, and says so."""

        def _boom() -> None:
            raise RuntimeError("registry exploded")

        with (
            caplog.at_level("DEBUG", logger="robothor.engine.detectors"),
            patch("robothor.engine.workflow_registry.get_workflow_engine", side_effect=_boom),
        ):
            assert detectors._workflow_timeout_seconds("some-wf", 900) == 900
        assert any("some-wf" in r.getMessage() for r in caplog.records)

    def test_check_stuck_workflow_runs_finds_overdue_run_behind_healthy_ones(self) -> None:
        """An overdue short-budget run is found even behind 50 older healthy runs."""
        import re

        healthy = [
            {"id": f"h{i}", "workflow_id": "long-wf", "started_at": None, "age_s": 1800}
            for i in range(50)
        ]
        overdue = {"id": "late", "workflow_id": "short-wf", "started_at": None, "age_s": 1600}
        rows = [*healthy, overdue]  # oldest first; the overdue run is row 51

        class _Cur:
            def __init__(self) -> None:
                self.limit: int | None = None

            def execute(self, sql, params=None):
                m = re.search(r"LIMIT\s+(\d+)", sql)
                self.limit = int(m.group(1)) if m else None

            def fetchall(self):
                return rows if self.limit is None else rows[: self.limit]

        class _Conn:
            def cursor(self, **kw):
                return _Cur()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        budgets = {"long-wf": 3600, "short-wf": 300}
        engine = SimpleNamespace(
            get_workflow=lambda wid: SimpleNamespace(timeout_seconds=budgets[wid])
        )
        with (
            patch("robothor.db.connection.get_connection", return_value=_Conn()),
            patch("robothor.engine.workflow_registry.get_workflow_engine", return_value=engine),
        ):
            stuck = detectors.check_stuck_workflow_runs()
        assert [s["id"] for s in stuck] == ["late"]
